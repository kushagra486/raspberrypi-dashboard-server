"""App catalog: what the launcher shows, whether it's installed, and how to start it."""

import json
import shutil
import subprocess
from pathlib import Path

CATALOG_FILE = Path(__file__).with_name("catalog.json")
BROWSERS = ("chromium-browser", "chromium")

# Started by the "Classic desktop" tile to bring back the stock Pi OS desktop.
DESKTOP_COMMANDS = (
    ["pcmanfm", "--desktop", "--profile", "LXDE-pi"],
    ["wf-panel-pi"],
)


def browser():
    return next((b for b in BROWSERS if shutil.which(b)), BROWSERS[0])


def _resolve(value):
    return value.replace("{browser}", browser()) if isinstance(value, str) else value


def load_catalog():
    apps = json.loads(CATALOG_FILE.read_text())
    for entry in apps:
        if "command" in entry:
            entry["command"] = [_resolve(part) for part in entry["command"]]
        if "needs" in entry:
            entry["needs"] = _resolve(entry["needs"])
        entry["installed"] = "builtin" in entry or bool(shutil.which(entry.get("needs", "")))
    return apps


def find(app_id):
    return next((a for a in load_catalog() if a["id"] == app_id), None)


def _spawn(command):
    return subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def launch(app_id):
    """Start an app. Returns (ok, message)."""
    app = find(app_id)
    if app is None:
        return False, f"Unknown app '{app_id}'."
    if app.get("builtin") == "desktop":
        started = [c[0] for c in DESKTOP_COMMANDS if shutil.which(c[0]) and _spawn(c)]
        return bool(started), "Started " + ", ".join(started) if started else "Desktop tools not found."
    if app.get("builtin"):
        return True, f"Open the {app['name']} panel in the launcher."
    if not app["installed"]:
        hint = f" Install it with: sudo apt install {app['package']}" if app.get("package") else ""
        return False, f"{app['name']} isn't installed.{hint}"
    try:
        _spawn(app["command"])
    except OSError as exc:
        return False, f"Couldn't start {app['name']}: {exc}"
    return True, f"Started {app['name']}."
