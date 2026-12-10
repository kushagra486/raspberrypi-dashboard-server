"""App catalog: what the launcher shows, whether it's installed, and how to start it."""

import json
import os
import shutil
import subprocess
from pathlib import Path

CATALOG_FILE = Path(__file__).with_name("catalog.json")
BROWSERS = ("brave-browser", "chromium-browser", "chromium")

# Started by the "Classic desktop" tile to bring back the stock Pi OS desktop.
# Each entry lists alternatives; the first one installed is used.
DESKTOP_COMMANDS = (
    (["pcmanfm-pi"], ["pcmanfm", "--desktop", "--profile", "LXDE-pi"]),
    (["wf-panel-pi"],),
)
# While this file exists, pideck-session.sh doesn't reopen the launcher window.
# scripts/pideck-open.sh (the "PiDeck" menu entry) removes it.
CLASSIC_FLAG = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "pideck" / "classic-desktop"
KIOSK_PROFILE = Path.home() / ".config" / "pideck" / "chromium"


def _running(name):
    return subprocess.run(["pgrep", "-u", str(os.getuid()), "-x", name[:15]],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def classic_desktop():
    """Bring back the Pi OS taskbar and desktop icons and step the launcher aside."""
    started = []
    for options in DESKTOP_COMMANDS:
        cmd = next((c for c in options if shutil.which(c[0])), None)
        if cmd and not _running(cmd[0]):
            _spawn(cmd)
            started.append(cmd[0])
    CLASSIC_FLAG.parent.mkdir(parents=True, exist_ok=True)
    CLASSIC_FLAG.touch()
    # Close the launcher window a moment after answering this request.
    _spawn(["sh", "-c", 'sleep 1; pkill -f -- "--user-data-dir=$1"', "sh", str(KIOSK_PROFILE)])
    return True, ("Classic desktop is back. To come back, open PiDeck from the Pi menu (System > PiDeck)."
                  + (f" Started {', '.join(started)}." if started else ""))


def browser():
    return next((b for b in BROWSERS if shutil.which(b)), BROWSERS[0])


def _resolve(value):
    return value.replace("{browser}", browser()) if isinstance(value, str) else value


def load_catalog():
    from . import appindex
    apps = json.loads(CATALOG_FILE.read_text())
    for entry in apps:
        if "command" in entry:
            entry["command"] = [_resolve(part) for part in entry["command"]]
        if "needs" in entry:
            entry["needs"] = _resolve(entry["needs"])
        if "desktop" in entry:
            # An app from the Pi menu (e.g. Claude): launched and drawn from its .desktop file.
            entry["installed"] = appindex.get(entry["desktop"]) is not None
            if entry["installed"] and appindex.icon_path(entry["desktop"]):
                entry["icon_url"] = f"/api/installed/{entry['desktop']}/icon"
        else:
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
        return classic_desktop()
    if app.get("builtin"):
        return True, f"Open the {app['name']} panel in the launcher."
    if app.get("desktop") and app["installed"]:
        from . import appindex
        return appindex.launch(app["desktop"])
    if not app["installed"]:
        hint = f" Install it with: sudo apt install {app['package']}" if app.get("package") else ""
        return False, f"{app['name']} isn't installed.{hint}"
    try:
        _spawn(app["command"])
    except OSError as exc:
        return False, f"Couldn't start {app['name']}: {exc}"
    return True, f"Started {app['name']}."
