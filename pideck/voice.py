"""Offline voice input: wake word, end-of-speech detection and speech-to-text.

Audio comes from `arecord` (ALSA, works with PipeWire on Pi OS) as 16 kHz mono
16-bit frames of 80 ms. In standby the wake-word detector sees every frame;
after "Hey Jarvis" (or push-to-talk) the command is recorded until you stop
talking, transcribed on the Pi, and published as a "heard" event. The
launcher sends that text to the assistant just like typed text.

Engines (installed with `scripts/pideck-install.sh --voice`):
  wake word   openWakeWord (pre-trained "hey_jarvis" and others) or a Vosk phrase
  speech      Vosk small English model (~40 MB, fast) or faster-whisper (more accurate)
Nothing leaves the Pi.
"""

import json
import math
import os
import shutil
import subprocess
import threading
from array import array
from pathlib import Path

from . import events
from .config import load_settings

RATE = 16000
FRAME_SAMPLES = 1280                     # 80 ms, the size openWakeWord expects
FRAME_BYTES = FRAME_SAMPLES * 2
FRAME_MS = FRAME_SAMPLES * 1000 // RATE
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "pideck"
VOSK_MODEL_DIR = DATA_DIR / "vosk-model"


def rms(frame):
    samples = array("h", frame)
    if not samples:
        return 0.0
    return math.sqrt(sum(s * s for s in samples) / len(samples))


class Endpointer:
    """Collects a spoken command and decides when it has ended."""

    def __init__(self, silence_ms=900, max_ms=12000, start_timeout_ms=5000, min_level=350, preroll_frames=4):
        self.silence_frames = silence_ms // FRAME_MS
        self.max_frames = max_ms // FRAME_MS
        self.start_timeout = start_timeout_ms // FRAME_MS
        self.min_level = min_level
        self.preroll = preroll_frames
        self.reset()

    def reset(self):
        self.frames, self.seen, self.quiet, self.started = [], 0, 0, False
        self.floor = None

    def feed(self, frame):
        """Returns None while listening, "done" when the command ended, "timeout" if nobody spoke."""
        level = rms(frame)
        self.seen += 1
        # Noise floor: follows quiet levels down at once, creeps up slowly.
        self.floor = level if self.floor is None or level < self.floor else self.floor + (level - self.floor) * 0.02
        loud = level > max(self.min_level, self.floor * 2.5)
        self.frames.append(frame)
        if not self.started:
            self.frames = self.frames[-self.preroll:]
            if loud:
                self.started = True
            elif self.seen >= self.start_timeout:
                return "timeout"
            return None
        self.quiet = 0 if loud else self.quiet + 1
        if self.quiet >= self.silence_frames or len(self.frames) >= self.max_frames:
            return "done"
        return None

    def audio(self):
        return b"".join(self.frames)


# ---------------------------------------------------------------- audio and engines

class MicSource:
    def __init__(self, device="default"):
        if not shutil.which("arecord"):
            raise RuntimeError("arecord not found (sudo apt install alsa-utils).")
        self.proc = subprocess.Popen(
            ["arecord", "-q", "-D", device, "-f", "S16_LE", "-r", str(RATE), "-c", "1", "-t", "raw"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def __iter__(self):
        while True:
            frame = self.proc.stdout.read(FRAME_BYTES)
            if len(frame) < FRAME_BYTES:
                return
            yield frame

    def close(self):
        self.proc.terminate()


class OpenWakeWord:
    def __init__(self, word, threshold=0.5):
        try:
            import numpy as np
            from openwakeword.model import Model
        except ImportError as exc:
            raise RuntimeError("openWakeWord isn't installed (scripts/pideck-install.sh --voice).") from exc
        self.np = np
        self.model = Model(wakeword_models=[word], inference_framework="onnx")
        self.threshold = threshold

    def detect(self, frame):
        scores = self.model.predict(self.np.frombuffer(frame, dtype=self.np.int16))
        return max(scores.values(), default=0) >= self.threshold

    def reset(self):
        self.model.reset()


def _vosk_model():
    try:
        from vosk import Model, SetLogLevel
    except ImportError as exc:
        raise RuntimeError("Vosk isn't installed (scripts/pideck-install.sh --voice).") from exc
    if not VOSK_MODEL_DIR.is_dir():
        raise RuntimeError(f"No Vosk model in {VOSK_MODEL_DIR} (scripts/pideck-install.sh --voice).")
    SetLogLevel(-1)
    return Model(str(VOSK_MODEL_DIR))


def wake_heard(text, phrase, final):
    """The wake phrase anywhere, or just its last word ("friday") said on its own."""
    text = " ".join(text.lower().split())
    return bool(text) and (phrase in text or (final and text == phrase.split()[-1]))


class VoskWake:
    """Wake on any phrase the Vosk model knows. Lighter than openWakeWord, less exact."""

    def __init__(self, phrase, model=None):
        from vosk import KaldiRecognizer
        self.phrase = phrase.lower().strip()
        self.name = self.phrase.split()[-1]          # "friday" alone also works, once it's a whole utterance
        words = [self.phrase] + ([self.name] if self.name != self.phrase else []) + ["[unk]"]
        self.rec = KaldiRecognizer(model or _vosk_model(), RATE, json.dumps(words))

    def detect(self, frame):
        final = self.rec.AcceptWaveform(frame)
        text = json.loads(self.rec.Result()).get("text", "") if final else json.loads(self.rec.PartialResult()).get("partial", "")
        if wake_heard(text, self.phrase, final):
            self.rec.Reset()
            return True
        return False

    def reset(self):
        self.rec.Reset()


class VoskSTT:
    def __init__(self, model=None):
        self.model = model or _vosk_model()

    def transcribe(self, pcm):
        from vosk import KaldiRecognizer
        rec = KaldiRecognizer(self.model, RATE)
        rec.AcceptWaveform(pcm)
        return json.loads(rec.FinalResult()).get("text", "")


class WhisperSTT:
    def __init__(self, size="base.en"):
        try:
            import numpy as np
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise RuntimeError("faster-whisper isn't installed (scripts/pideck-install.sh --whisper).") from exc
        self.np = np
        self.model = WhisperModel(size, device="cpu", compute_type="int8")

    def transcribe(self, pcm):
        audio = self.np.frombuffer(pcm, dtype=self.np.int16).astype(self.np.float32) / 32768
        segments, _ = self.model.transcribe(audio, language="en", beam_size=1, vad_filter=False)
        return "".join(s.text for s in segments).strip()


# ---------------------------------------------------------------- the loop

class VoiceManager:
    """States: off, standby (waiting for the wake word), listening, transcribing."""

    def __init__(self, publish=events.publish):
        self.publish = publish
        self.lock = threading.Lock()
        self.state = "off"
        self.error = None
        self.thread = None
        self.stop_flag = threading.Event()
        self.force_listen = threading.Event()
        self.paused = threading.Event()
        self.wake_mode = False
        self.factory = self._build      # replaced in tests
        self.headless = None            # handles what was heard when no launcher page is open

    def status(self):
        return {"state": self.state, "error": self.error, "wake": self.wake_mode}

    def _set(self, state):
        self.state = state
        self.publish({"type": "voice", "state": state})

    def _build(self, wake):
        cfg = load_settings()["voice"]
        source = MicSource(cfg["mic"])
        try:
            shared = _vosk_model() if cfg["stt"] == "vosk" or cfg["wake_engine"] == "vosk" else None
            stt = WhisperSTT(cfg["whisper_model"]) if cfg["stt"] == "whisper" else VoskSTT(shared)
            detector = None
            if wake:
                detector = (VoskWake(cfg["wake_phrase"], shared) if cfg["wake_engine"] == "vosk"
                            else OpenWakeWord(cfg["wake_word"], float(cfg["sensitivity"])))
        except Exception:
            source.close()
            raise
        return source, detector, stt

    def start(self, wake=True):
        """Begin standby (wake=True) or a single push-to-talk command (wake=False)."""
        with self.lock:
            if self.thread and self.thread.is_alive():
                if not wake:
                    self.force_listen.set()
                return self.status()
            self.error = None
            try:
                parts = self.factory(wake)
            except Exception as exc:  # missing engine, no microphone…
                self.error = str(exc)
                self.publish({"type": "voice_error", "text": self.error})
                raise RuntimeError(self.error) from exc
            self.wake_mode = wake
            self.stop_flag.clear()
            if not wake:
                self.force_listen.set()
            self.thread = threading.Thread(target=self._run, args=parts, daemon=True)
            self.thread.start()
        return self.status()

    def listen_now(self):
        return self.start(wake=False)

    def stop(self):
        self.stop_flag.set()
        self.wake_mode = False

    def follow_up(self):
        """Listen once more without the wake word (JARVIS just asked a question)."""
        if self.thread and self.thread.is_alive() and self.wake_mode:
            self.force_listen.set()
            return True
        return False

    def pause(self, paused):
        (self.paused.set if paused else self.paused.clear)()

    def _run(self, source, detector, stt):
        ep = Endpointer()
        listening = False
        self._set("standby" if detector else "listening")
        try:
            for frame in source:
                if self.stop_flag.is_set():
                    break
                if self.paused.is_set() and not listening:
                    continue
                if not listening:
                    if self.force_listen.is_set() or (detector and detector.detect(frame)):
                        self.force_listen.clear()
                        listening = True
                        ep.reset()
                        self._set("listening")
                    continue
                result = ep.feed(frame)
                if result is None:
                    continue
                listening = False
                if result == "done":
                    self._set("transcribing")
                    try:
                        text = stt.transcribe(ep.audio()).strip()
                    except Exception as exc:
                        self.publish({"type": "voice_error", "text": f"Speech recognition failed: {exc}"})
                        text = ""
                    if text:
                        self.publish({"type": "heard", "text": text})
                        if self.headless and not events.listeners():
                            # No launcher page open (kiosk closed): answer from here.
                            threading.Thread(target=self.headless, args=(text,), daemon=True).start()
                else:
                    self.publish({"type": "voice_error", "text": "I didn't hear anything."})
                if detector is None:
                    break                     # push-to-talk: one command only
                detector.reset()
                self._set("standby")
        finally:
            source.close()
            self.wake_mode = False
            self._set("off")


manager = VoiceManager()
