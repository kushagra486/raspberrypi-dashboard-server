"""Watches the Pi and speaks up: heat, low voltage, a full disk, low memory,
unhealthy containers, failed services. Also runs the daily jobs: the
housekeeping report (local model) and the morning briefing.

One background thread, a check every minute; each kind of alert repeats at
most once per cooldown. Recent alerts are kept for the launcher (/api/alerts).
"""

import datetime
import shutil
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

import psutil

from . import control, events
from .config import load_settings

INTERVAL = 60
COOLDOWN = {"voltage": 6 * 3600, "hot": 3600, "disk": 6 * 3600, "memory": 1800,
            "containers": 3600, "services": 6 * 3600}
recent = deque(maxlen=30)
_last = {}
_ran_today = {}
_started = False
_lock = threading.Lock()


def _out(cmd, timeout=10):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def temperature():
    try:
        return int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000
    except (OSError, ValueError):
        return None


def throttled():
    """The firmware's throttle flags, or None where vcgencmd isn't available."""
    if not shutil.which("vcgencmd"):
        return None
    text = _out(["vcgencmd", "get_throttled"])
    try:
        return int(text.strip().split("=")[1], 16)
    except (IndexError, ValueError):
        return None


def checks():
    """[(kind, level, text)] for everything wrong right now."""
    found = []
    flags = throttled() if load_settings()["alerts"].get("voltage", True) else None
    if flags is not None and flags & 0x1:
        found.append(("voltage", "critical", "The power supply voltage is too low. Use the official 27 watt "
                                             "USB-C supply, or the Pi may crash or corrupt its SD card."))
    temp = temperature()
    if temp is not None and temp >= 80:
        found.append(("hot", "critical", f"The Pi is at {temp:.0f} degrees and slowing itself down. "
                                         "Check the fan and airflow."))
    usage = shutil.disk_usage("/")
    if usage.used / usage.total >= 0.9:
        found.append(("disk", "normal", f"The SD card is {usage.used * 100 // usage.total}% full. "
                                        "Storage can free some space."))
    mem, swap = psutil.virtual_memory(), psutil.swap_memory()
    if mem.available < 200 * 1024 ** 2 and swap.percent > 80:
        found.append(("memory", "normal", "Memory is almost full, so things will feel slow. "
                                          "Close an app or two."))
    try:
        bad = [c["name"] for c in control.containers() if c["health"] == "unhealthy"]
    except (control.Missing, RuntimeError, OSError, subprocess.SubprocessError):
        bad = []
    if bad:
        found.append(("containers", "normal", "Unhealthy containers: " + ", ".join(bad[:5]) + "."))
    failed = [w for w in _out(["systemctl", "--failed", "--no-legend", "--plain"]).split()
              if w.endswith(".service")]
    if failed:
        found.append(("services", "normal", "Failed services: " + ", ".join(failed[:5]) + "."))
    return found


def raise_alert(kind, level, text, speak=True):
    now = time.time()
    with _lock:
        if now - _last.get(kind, 0) < COOLDOWN.get(kind, 3600):
            return False
        _last[kind] = now
        recent.appendleft({"kind": kind, "level": level, "text": text, "time": now})
    events.publish({"type": "alert", "level": level, "text": text})
    control.notify("JARVIS", text, level)
    if speak and load_settings()["alerts"].get("speak", True):
        from . import speech
        speech.say(text, interrupt=False)
    return True


def _due(job, at):
    """True once a day, at or after HH:MM local time."""
    now = datetime.datetime.now()
    try:
        hh, mm = (int(x) for x in str(at).split(":"))
    except ValueError:
        return False
    today = now.date().isoformat()
    if _ran_today.get(job) == today or (now.hour, now.minute) < (hh, mm):
        return False
    _ran_today[job] = today
    return True


def tick():
    settings = load_settings()
    if settings["alerts"].get("enabled", True):
        for kind, level, text in checks():
            raise_alert(kind, level, text)
    house = settings["housekeeping"]
    # The nightly report waits for a quiet Pi (load under 1.5), up to the end of the day.
    if house.get("enabled", True) and psutil.getloadavg()[0] < 1.5 and _due("housekeeping", house.get("time")):
        from . import housekeeper
        threading.Thread(target=housekeeper.run, daemon=True).start()
    brief = settings["briefing"]
    if brief.get("enabled") and _due("briefing", brief.get("time")):
        from . import briefing, speech
        text = briefing.compose()
        events.publish({"type": "briefing", "text": text})
        speech.say(text, interrupt=False)


def _loop():
    while True:
        try:
            tick()
        except Exception as exc:  # keep watching whatever one check does
            print(f"monitor: {exc}", flush=True)
        time.sleep(INTERVAL)


def start():
    global _started
    with _lock:
        if _started:
            return
        _started = True
    # Housekeeping doesn't run straight after start-up, only at its time.
    threading.Thread(target=_loop, daemon=True, name="pideck-monitor").start()
