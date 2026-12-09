"""Timers and reminders. They survive a restart and announce themselves on screen,
as a desktop notification, and out loud when a speech engine is installed."""

import json
import os
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

from . import control, events

STATE_FILE = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "pideck" / "reminders.json"
MAX_ITEMS = 50
MAX_SECONDS = 60 * 60 * 24 * 30  # 30 days

_lock = threading.Lock()
_items = None
_thread = None


def _load():
    global _items
    if _items is None:
        try:
            _items = [i for i in json.loads(Path(STATE_FILE).read_text()) if isinstance(i, dict) and "due" in i]
        except (OSError, ValueError):
            _items = []
    return _items


def _save():
    path = Path(STATE_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(_items))
    tmp.replace(path)


def speak(text):
    engine = shutil.which("espeak-ng") or shutil.which("espeak")
    if engine:
        threading.Thread(target=subprocess.run, daemon=True, args=([engine, "-v", "en-gb", "-s", "165"],),
                         kwargs={"input": text[:600], "text": True, "capture_output": True, "timeout": 60}).start()


def add(seconds, label="Timer"):
    seconds = int(seconds)
    if not 1 <= seconds <= MAX_SECONDS:
        raise ValueError("Pick a time between one second and 30 days.")
    label = (str(label or "Timer").strip() or "Timer")[:120]
    with _lock:
        items = _load()
        if len(items) >= MAX_ITEMS:
            raise ValueError("Too many reminders; cancel some first.")
        item = {"id": uuid.uuid4().hex[:8], "label": label, "due": time.time() + seconds, "created": time.time()}
        items.append(item)
        _save()
    start()
    events.publish({"type": "reminders"})
    return item


def cancel(item_id):
    with _lock:
        items = _load()
        before = len(items)
        items[:] = [i for i in items if i["id"] != item_id and i["label"].lower() != str(item_id).lower()]
        changed = len(items) != before
        if changed:
            _save()
    if changed:
        events.publish({"type": "reminders"})
    return changed


def upcoming():
    with _lock:
        now = time.time()
        return sorted(({**i, "in_seconds": max(0, int(i["due"] - now))} for i in _load()), key=lambda i: i["due"])


def describe_wait(seconds):
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} s"
    minutes, s = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} min" + (f" {s} s" if s and minutes < 5 else "")
    hours, m = divmod(minutes, 60)
    if hours < 48:
        return f"{hours} h" + (f" {m} min" if m else "")
    return f"{hours // 24} days"


def _fire(item):
    text = item["label"] if item["label"] != "Timer" else "Your timer is done."
    events.publish({"type": "reminder", "text": text, "id": item["id"]})
    control.notify("Reminder", text, "critical")
    speak(f"Reminder: {text}")


def check():
    """Fire everything that's due. Returns the fired items."""
    with _lock:
        now = time.time()
        items = _load()
        due = [i for i in items if i["due"] <= now]
        if due:
            items[:] = [i for i in items if i["due"] > now]
            _save()
    for item in due:
        _fire(item)
    return due


def _loop():
    while True:
        try:
            check()
        except Exception as exc:  # keep the timer thread alive whatever happens
            print(f"reminders: {exc}")
        time.sleep(2)


def start():
    global _thread
    if _thread is None or not _thread.is_alive():
        _thread = threading.Thread(target=_loop, daemon=True, name="reminders")
        _thread.start()
