"""Your phone's microphone as the Pi's microphone.

The NØVA app streams raw 16 kHz mono 16-bit audio to the phone bridge
(POST /phone/mic, chunked, same key and LAN-only rules as the rest of the
bridge). The audio goes into a named pipe that PipeWire turns into a normal
input device, "Phone microphone (NØVA)", which becomes the Pi's default
microphone. So everything that records on the Pi hears the phone: JARVIS's
wake word and speech-to-text, browser calls, `arecord`.

Off until "Use my phone as this Pi's microphone" is on (phone.mic). When the
phone stops streaming, a real microphone that was the default before gets
its place back; if the Pi has none, the phone stays the default.
"""

import errno
import os
import shutil
import subprocess
import threading
import time

from . import events
from .config import load_settings

SOURCE = "pideck_phone_mic"
DESCRIPTION = "Phone microphone (NØVA)"
RATE = 16000
CHUNK_MAX = 64 * 1024


def _runtime_dir():
    return os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"


def fifo_path():
    return os.path.join(_runtime_dir(), "pideck-phone-mic")


def _pactl(*args, timeout=8):
    if not shutil.which("pactl"):
        raise RuntimeError("pactl not found (PipeWire's PulseAudio tools)")
    env = dict(os.environ, XDG_RUNTIME_DIR=_runtime_dir())
    out = subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=timeout, env=env)
    if out.returncode != 0:
        raise RuntimeError((out.stderr or out.stdout or "pactl failed").strip()[:200])
    return out.stdout.strip()


def is_real_source(name):
    """A microphone someone would want back: not a speaker monitor, the null sink or our own pipe."""
    return bool(name) and not name.endswith(".monitor") and name != SOURCE and not name.startswith("auto_null")


class PhoneMic:
    def __init__(self, pactl=_pactl):
        self.pactl = pactl
        self.lock = threading.Lock()
        self.module = None
        self.previous = None
        self.device = None
        self.started = None
        self.bytes = 0
        self.level = 0
        self.stream_id = 0
        self.fd = None
        self.error = None

    # -- the PipeWire source ----------------------------------------------------

    def ensure_source(self):
        """Create the pipe-backed input once; reuse it if PipeWire already has it."""
        listing = self.pactl("list", "short", "sources")
        if any(line.split("\t")[1:2] == [SOURCE] for line in listing.splitlines()):
            return
        path = fifo_path()
        if os.path.exists(path) and not os.path.isfile(path):
            os.unlink(path)
        self.module = self.pactl(
            "load-module", "module-pipe-source", f"source_name={SOURCE}", f"file={path}",
            "format=s16le", f"rate={RATE}", "channels=1",
            f"source_properties=device.description=\"{DESCRIPTION}\"")

    def make_default(self):
        current = self.pactl("get-default-source")
        if current != SOURCE:
            self.previous = current
            self.pactl("set-default-source", SOURCE)

    def restore_default(self):
        """Give a real microphone its place back; otherwise the phone stays the default."""
        if is_real_source(self.previous):
            try:
                self.pactl("set-default-source", self.previous)
            except RuntimeError:
                pass
        self.previous = None

    # -- streaming ----------------------------------------------------------------

    def begin(self, device):
        with self.lock:
            self.stream_id += 1
            sid = self.stream_id
            self.ensure_source()
            self.make_default()
            if self.fd is None:
                self.fd = _open_pipe()
            self.device, self.started, self.bytes, self.error = device, time.time(), 0, None
        events.publish({"type": "alert", "level": "info", "text": f"Using {device}'s microphone"})
        _restart_voice()
        return sid

    def write(self, sid, data):
        if sid != self.stream_id or self.fd is None:
            return False                 # a newer stream took over
        data = data[: len(data) - len(data) % 2]
        try:
            os.write(self.fd, data)
        except BlockingIOError:
            pass
        except OSError as exc:
            if exc.errno not in (errno.EAGAIN, errno.EPIPE):
                raise
        self.bytes += len(data)
        if data:
            samples = memoryview(data).cast("h")
            step = max(1, len(samples) // 64)
            self.level = max(abs(samples[i]) for i in range(0, len(samples), step))
        return True

    def end(self, sid):
        with self.lock:
            if sid != self.stream_id:
                return
            seconds = int(time.time() - (self.started or time.time()))
            device = self.device
            self.device = self.started = None
            self.level = 0
            if self.fd is not None:
                try:
                    os.close(self.fd)
                except OSError:
                    pass
                self.fd = None
            self.restore_default()
        events.publish({"type": "alert", "level": "info", "text": f"{device or 'Phone'} microphone off after {seconds} s"})
        _restart_voice()

    def status(self):
        return {"enabled": bool(load_settings()["phone"].get("mic")), "streaming": self.device is not None,
                "device": self.device, "since": self.started, "seconds_of_audio": self.bytes // (RATE * 2),
                "level": self.level, "source": DESCRIPTION, "error": self.error}


def _open_pipe(wait=2.0):
    """Non-blocking: if PipeWire stops reading, audio is dropped rather than stalling the bridge."""
    deadline = time.time() + wait
    while True:
        try:
            return os.open(fifo_path(), os.O_WRONLY | os.O_NONBLOCK)
        except OSError as exc:
            if exc.errno != errno.ENXIO or time.time() > deadline:   # ENXIO: nobody reading yet
                raise
            time.sleep(0.05)


def _restart_voice():
    """JARVIS's listener opens the default microphone when it starts, so start it again on the new one."""
    threading.Thread(target=_restart_voice_now, daemon=True, name="phone-mic-voice").start()


def _restart_voice_now():
    try:
        from . import voice
        m = voice.manager
        was_listening = bool(m.thread and m.thread.is_alive() and m.wake_mode)
        if was_listening:
            m.stop()
            m.thread.join(timeout=10)
        if was_listening or (load_settings()["voice"].get("enabled") and not (m.thread and m.thread.is_alive())):
            m.start(wake=True)
    except Exception:  # noqa: BLE001 - voice engines may be missing; the mic still works for other apps
        pass


def read_chunked(rfile, on_data, max_chunk=CHUNK_MAX):
    """Read an HTTP chunked body, handing each chunk to on_data. Returns total bytes; stops if on_data returns False."""
    total = 0
    while True:
        line = rfile.readline(64)
        if not line:
            break
        size_text = line.split(b";")[0].strip()
        try:
            size = int(size_text, 16)
        except ValueError:
            raise ValueError("bad chunk size")
        if size == 0:
            rfile.readline(64)
            break
        if size > max_chunk:
            raise ValueError("chunk too large")
        data = rfile.read(size)
        rfile.readline(8)
        if len(data) < size:
            break
        total += size
        if on_data(data) is False:
            break
    return total


mic = PhoneMic()
