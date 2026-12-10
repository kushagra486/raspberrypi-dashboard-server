"""Settings stored in ~/.config/pideck/settings.json, merged over defaults."""

import copy
import json
import os
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("PIDECK_CONFIG_DIR", Path.home() / ".config" / "pideck"))
SETTINGS_FILE = CONFIG_DIR / "settings.json"

DEFAULTS = {
    "appearance": {
        "theme": "dark",            # dark | light | auto
        "accent": "#35d0ff",
        "wallpaper": "grid",        # grid | hex | stars | plain, or an https image URL
        "tile_size": "medium",      # small | medium | large
        "clock_24h": True,
        "show_stats": True,
        "user_name": "",
        "assistant_name": "JARVIS",
        "voice": False,             # speak the assistant's replies
        "boot_animation": True,
        "motion": "full",           # full | lite (lighter on the Pi) | off
    },
    "modes": ["home", "apps", "work", "watch", "play", "stream", "ai", "smart", "system"],
    "hidden_apps": [],
    "favorites": ["youtube", "kodi", "retroarch", "agent"],
    "ai": {
        "backend": "auto",          # auto (follow chain) | cloud (Claude) | local
        "cloud_model": "claude-opus-5-5",
        "effort": "medium",
        "local_model": "qwen2.5:3b",
        "ollama_url": "http://127.0.0.1:11434",
        "roles": {"quick": "qwen2.5:0.5b", "code": "qwen2.5:1.5b", "files": "qwen2.5:1.5b"},
        "instant_commands": True,   # run plain commands ("open firefox", "pause", "timer 5 min") without a model
        # Tried in order; free providers need a key in ~/.config/pideck/env (Customize > AI).
        "chain": ["gemini", "groq", "nvidia", "openrouter", "mistral", "cloudflare", "claude", "local"],
        "routing": "task",          # task (pick the provider per question) | chain (always in chain order)
        "provider_models": {},      # e.g. {"groq": "llama-3.3-70b-versatile"}; empty = pick automatically
        "daily_limits": {},         # your own requests-a-day budget per provider, e.g. {"mistral": 500}
    },
    "github": {
        "repos": [],                # owner/name to show Actions and commit history for; empty = most recently pushed
        "widget": True,             # the GitHub card on the home screen
    },
    "search": {
        "engine": "google",         # the top bar's web search
    },
    "cloudflare": {
        "account_id": "",           # set by the Cloudflare panel; the sign-in itself stays with wrangler
        "signed_in": False,         # last known state, so the AI router needn't start wrangler to check
    },
    "alerts": {
        "enabled": True,            # watch heat, voltage, disk, memory, containers, services
        "speak": True,
        "voltage": True,            # the low-voltage / "use the 27 watt supply" warning
    },
    "housekeeping": {
        "enabled": True,            # nightly report written by the local model; never deletes anything
        "time": "03:30",
    },
    "briefing": {
        "enabled": False,           # speak the morning briefing at this time
        "time": "08:00",
    },
    "voice": {
        "enabled": False,           # listen for the wake word when PiDeck starts
        "wake_engine": "vosk",      # vosk (any phrase) | openwakeword (fixed words)
        "wake_word": "hey_jarvis",  # openWakeWord model name
        # The Pi answers "Hey Friday" itself. "Hey JARVIS" is for the phone (the NØVA app asks the
        # Pi and answers on the phone) and "Hey NØVA" is the phone's own assistant, so with the
        # phone as this Pi's microphone each name wakes exactly one of them.
        "wake_phrase": "hey friday",
        "stt": "vosk",              # vosk (light) | whisper (more accurate, slower)
        "whisper_model": "base.en",
        "mic": "default",           # ALSA device, see `arecord -L`
        "sensitivity": 0.5,
    },
    "speech": {
        "engine": "auto",           # auto (Piper's natural voice if installed, else espeak-ng) | espeak
        "voice": "en_GB-alan-medium",  # a Piper voice in ~/.local/share/pideck/voices
        "rate": 1.0,                # 0.5 (slow) to 2.0 (fast)
    },
    "phone": {
        "bridge": False,            # accept status updates from your phone on the home network
        "control": False,           # let the paired phone run RAM boost, clean-ups, AI mode and JARVIS chat
        "mic": False,               # the phone's microphone becomes this Pi's default microphone (phonemic.py)
        "port": 8766,
    },
    "gpio_devices": [
        # {"name": "Desk lamp", "pin": 17, "icon": "💡"}
    ],
    "keep_desktop_panel": False,
}

ALLOWED_TOP_KEYS = set(DEFAULTS)


def _merge(base, override):
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(out.get(key), dict) and isinstance(value, dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load_settings():
    try:
        data = json.loads(SETTINGS_FILE.read_text())
    except (OSError, ValueError):
        data = {}
    return _merge(DEFAULTS, {k: v for k, v in data.items() if k in ALLOWED_TOP_KEYS})


def save_settings(changes):
    """Merge `changes` into the stored settings and return the result."""
    current = load_settings()
    merged = _merge(current, {k: v for k, v in changes.items() if k in ALLOWED_TOP_KEYS})
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(merged, indent=2))
    tmp.replace(SETTINGS_FILE)
    return merged
