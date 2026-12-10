"""JARVIS's voice, made on the Pi itself.

Piper (a small neural text-to-speech engine) with a British male voice when it's
installed, else espeak-ng's male voice. Nothing leaves the Pi.

scripts/pideck-install.sh puts Piper in ~/.local/share/pideck/piper and the voice
in ~/.local/share/pideck/voices.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from . import events
from .config import load_settings

DATA = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "pideck"
PIPER_DIR = DATA / "piper"
VOICES_DIR = DATA / "voices"
DEFAULT_VOICE = "en_GB-alan-medium"
MALE_VOICES = {
    "en_GB-alan-medium": "Alan (British, calm)",
    "en_GB-northern_english_male-medium": "Northern English",
    "en_US-ryan-high": "Ryan (American)",
    "en_GB-alba-medium": "Alba (Scottish, female)",
}
VOICE_RE = re.compile(r"^[A-Za-z]{2}_[A-Z]{2}-[a-z_]+-(?:x_low|low|medium|high)$")
MAX_CHARS = 1200

_lock = threading.Lock()
_current = []          # running processes, so new speech can cut old speech off
_generation = [0]


def piper_binary():
    # pip's piper-tts in PiDeck's own environment, a standalone Piper, or one on PATH.
    for candidate in (Path(sys.executable).parent / "piper", PIPER_DIR / "piper", shutil.which("piper")):
        if candidate and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def installed_voices():
    return sorted(p.name.removesuffix(".onnx") for p in VOICES_DIR.glob("*.onnx")
                  if p.with_suffix(".onnx.json").exists())


def player():
    for exe, args in (("aplay", ["-q", "-t", "raw", "-f", "S16_LE", "-c", "1", "-r"]),
                      ("pw-play", ["--format", "s16", "--channels", "1", "--rate"])):
        if shutil.which(exe):
            return exe, args
    return None


def status():
    settings = load_settings()["speech"]
    voices = installed_voices()
    engine = "piper" if piper_binary() and voices and player() else (
        "espeak" if shutil.which("espeak-ng") or shutil.which("espeak") else None)
    if settings["engine"] == "espeak" and engine == "piper":
        engine = "espeak"
    return {"engine": engine, "voice": settings["voice"] if settings["voice"] in voices else (voices[0] if voices else None),
            "voices": [{"id": v, "label": MALE_VOICES.get(v, v)} for v in voices], "rate": settings["rate"]}


def clean(text):
    """Strip what shouldn't be read out: markdown, links, emoji, code."""
    text = re.sub(r"```.*?```", " (code shown on screen) ", str(text or ""), flags=re.S)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", "a link", text)
    text = re.sub(r"[*_#>|~]+", " ", text)
    text = re.sub(r"[^\w\s.,;:!?'\"()%°/&+-]", " ", text)
    return re.sub(r"\s+", " ", text).strip()[:MAX_CHARS]


def stop():
    with _lock:
        _generation[0] += 1
        procs, _current[:] = list(_current), []
    for p in procs:
        try:
            p.kill()
        except OSError:
            pass


def _speak_piper(text, voice, rate):
    model = VOICES_DIR / f"{voice}.onnx"
    try:
        rate_hz = json.loads(model.with_suffix(".onnx.json").read_text())["audio"]["sample_rate"]
    except (OSError, ValueError, KeyError):
        rate_hz = 22050
    exe, args = player()
    length = f"{1 / max(0.5, min(float(rate), 2.0)):.2f}"
    synth = subprocess.Popen([piper_binary(), "--model", str(model), "--output-raw", "--length_scale", length,
                              "--sentence_silence", "0.15"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    play = subprocess.Popen([exe, *args, str(rate_hz)], stdin=synth.stdout,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    synth.stdout.close()
    return [synth, play], lambda: (synth.stdin.write(text.encode()), synth.stdin.close())


def _speak_espeak(text, rate):
    engine = shutil.which("espeak-ng") or shutil.which("espeak")
    # en-gb+m3: a deeper male variant.
    proc = subprocess.Popen([engine, "-v", "en-gb+m3", "-s", str(int(160 * float(rate))), "-p", "38"],
                            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return [proc], lambda: (proc.stdin.write(text.encode()), proc.stdin.close())


def _pause_listening(paused):
    try:
        from . import voice
        voice.manager.pause(paused)
    except Exception:  # voice may not be set up; speaking still works
        pass


def _run(text, generation, then=None):
    info = status()
    if not info["engine"]:
        return
    events.publish({"type": "speech", "state": "start"})
    _pause_listening(True)  # don't let the wake word hear JARVIS talking
    try:
        with _lock:
            if generation != _generation[0]:
                return
            if info["engine"] == "piper":
                procs, feed = _speak_piper(text, info["voice"], info["rate"])
            else:
                procs, feed = _speak_espeak(text, info["rate"])
            _current.extend(procs)
        try:
            feed()
        except (BrokenPipeError, OSError):
            pass
        for p in procs:
            try:
                p.wait(timeout=180)
            except subprocess.TimeoutExpired:
                p.kill()
    finally:
        with _lock:
            _current[:] = [p for p in _current if p.poll() is None]
        _pause_listening(False)
        events.publish({"type": "speech", "state": "end"})
        if then and generation == _generation[0]:
            try:
                then()
            except Exception:  # a follow-up must never break speech
                pass


def say(text, interrupt=True, then=None):
    """Speak in the background. Returns False when there's nothing to say or no engine.
    `then` runs after the speech ends (unless something else interrupted it)."""
    text = clean(text)
    if not text or not status()["engine"]:
        return False
    if interrupt:
        stop()
    with _lock:
        generation = _generation[0]
    threading.Thread(target=_run, args=(text, generation, then), daemon=True, name="speech").start()
    return True
