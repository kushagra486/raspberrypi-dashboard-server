"""Desktop control beyond apps: open windows, media players, clipboard, screenshots,
notifications, Bluetooth, Docker containers and the weather.

Each feature uses a small command-line tool and says how to install it when it's missing:
wlrctl (windows), playerctl (media), wl-clipboard, grim (screenshots), libnotify-bin.
"""

import json
import os
import re
import shutil
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path

PACKAGES = {"wlrctl": "wlrctl", "playerctl": "playerctl", "wl-paste": "wl-clipboard", "wl-copy": "wl-clipboard",
            "grim": "grim", "notify-send": "libnotify-bin", "bluetoothctl": "bluez", "docker": "docker.io"}
MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")
CONTAINER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,120}$")
MATCH_RE = re.compile(r"^[^\n\r:]{1,120}$")
PLAYER_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
SCREENSHOT_DIR = Path.home() / "Pictures" / "Screenshots"
CLIP_LIMIT = 4000


class Missing(RuntimeError):
    pass


def _need(tool):
    path = shutil.which(tool)
    if not path:
        raise Missing(f"{tool} isn't installed (sudo apt install {PACKAGES.get(tool, tool)}).")
    return path


def _run(args, timeout=10, input=None):
    proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout, input=input)
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


# -- windows (wlr-foreign-toplevel, works on labwc and wayfire) ----------

def windows():
    exe = _need("wlrctl")
    code, out, err = _run([exe, "toplevel", "list"])
    if code != 0:
        raise RuntimeError(err or "Couldn't list windows.")
    result = []
    for line in out.splitlines():
        app_id, _, title = line.partition(":")
        if app_id.strip():
            result.append({"app_id": app_id.strip()[:80], "title": title.strip()[:160]})
    return result


def window_action(action, match):
    """focus / minimize / maximize / fullscreen / close the window whose app id or title matches."""
    if action not in {"focus", "minimize", "maximize", "fullscreen", "close"}:
        raise ValueError("Unknown window action.")
    match = (match or "").strip()
    if not MATCH_RE.match(match):
        raise ValueError("Say which window (its app name or part of its title).")
    exe = _need("wlrctl")
    wins = windows()
    low = match.lower()
    hit = (next((w for w in wins if w["app_id"].lower() == low), None)
           or next((w for w in wins if low in w["app_id"].lower()), None)
           or next((w for w in wins if low in w["title"].lower()), None))
    if not hit:
        names = ", ".join(sorted({w["app_id"] for w in wins})) or "none"
        raise ValueError(f"No open window matches '{match}'. Open: {names}.")
    selector = f"app_id:{hit['app_id']}" if hit["app_id"].lower() == low or low in hit["app_id"].lower() \
        else f"title:{hit['title']}"
    code, _, err = _run([exe, "toplevel", action, selector])
    if code != 0:
        raise RuntimeError(err or f"Couldn't {action} {hit['app_id']}.")
    return f"{action.capitalize()}: {hit['title'] or hit['app_id']}"


# -- media players (MPRIS: browsers, VLC, Kodi, Spotify) ------------------

MEDIA_ACTIONS = {"play", "pause", "play-pause", "next", "previous", "stop"}
FORMAT = "{{playerName}}\t{{status}}\t{{artist}}\t{{title}}\t{{album}}"


def players():
    exe = _need("playerctl")
    code, out, _ = _run([exe, "-a", "metadata", "--format", FORMAT])
    result = []
    for line in out.splitlines() if code == 0 else []:
        parts = (line.split("\t") + [""] * 5)[:5]
        result.append({"player": parts[0], "status": parts[1], "artist": parts[2][:120],
                       "title": parts[3][:160], "album": parts[4][:120]})
    return result


def now_playing():
    try:
        found = players()
    except Missing:
        return None
    playing = [p for p in found if p["status"] == "Playing"]
    return (playing or found or [None])[0]


def media(action, player=None):
    if action == "status":
        found = players()
        if not found:
            return "Nothing is playing."
        return "; ".join(f"{p['player']}: {p['status']} {p['title']}" + (f" by {p['artist']}" if p["artist"] else "")
                         for p in found)
    if action not in MEDIA_ACTIONS:
        raise ValueError("Unknown media action.")
    exe = _need("playerctl")
    args = [exe]
    if player:
        if not PLAYER_RE.match(player):
            raise ValueError("Bad player name.")
        args += ["-p", player]
    code, _, err = _run(args + [action])
    if code != 0:
        raise RuntimeError(err or "No media player is running.")
    time.sleep(0.3)
    current = now_playing()
    return f"{action}: done" + (f". {current['status']}: {current['title']}" if current and current["title"] else "")


def seek(seconds, player=None):
    exe = _need("playerctl")
    args = [exe] + (["-p", player] if player and PLAYER_RE.match(player) else [])
    sign = "+" if seconds >= 0 else "-"
    _run(args + ["position", f"{abs(int(seconds))}{sign}"])
    return f"Moved {seconds:+d} s"


# -- clipboard -----------------------------------------------------------

def clipboard_get():
    exe = _need("wl-paste")
    code, out, err = _run([exe, "--no-newline", "--type", "text"], timeout=5)
    if code != 0:
        return ""
    return out[:CLIP_LIMIT]


def clipboard_set(text):
    exe = _need("wl-copy")
    text = str(text)[:20000]
    subprocess.Popen([exe], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, text=True).communicate(text, timeout=5)
    return f"Copied {len(text)} characters to the clipboard."


# -- screenshots and notifications --------------------------------------

def screenshot():
    exe = _need("grim")
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    path = SCREENSHOT_DIR / time.strftime("screenshot-%Y%m%d-%H%M%S.png")
    code, _, err = _run([exe, str(path)], timeout=20)
    if code != 0:
        raise RuntimeError(err or "Screenshot failed.")
    return str(path)


def notify(title, body="", urgency="normal"):
    exe = shutil.which("notify-send")
    if not exe:
        return False
    try:
        _run([exe, "-a", "PiDeck", "-u", urgency, str(title)[:120], str(body)[:400]], timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


# -- Bluetooth -----------------------------------------------------------

def bluetooth(action="list", address=None):
    exe = _need("bluetoothctl")
    if action == "list":
        _, paired, _ = _run([exe, "devices", "Paired"])
        _, connected, _ = _run([exe, "devices", "Connected"])
        live = {line.split()[1] for line in connected.splitlines() if line.startswith("Device ")}
        out = []
        for line in paired.splitlines():
            parts = line.split(" ", 2)
            if len(parts) == 3 and parts[0] == "Device":
                out.append({"address": parts[1], "name": parts[2][:80], "connected": parts[1] in live})
        return out
    if action not in {"connect", "disconnect"}:
        raise ValueError("Use list, connect or disconnect.")
    if not MAC_RE.match(address or ""):
        known = bluetooth("list")
        hit = next((d for d in known if (address or "").lower() in d["name"].lower()), None) if address else None
        if not hit:
            raise ValueError("Say which paired device: " + (", ".join(d["name"] for d in known) or "none paired"))
        address = hit["address"]
    code, out, err = _run([exe, action, address], timeout=25)
    ok = code == 0 and "fail" not in out.lower()
    return (f"{action.capitalize()}ed {address}." if ok else f"Couldn't {action} {address}: {(err or out)[-200:]}")


# -- Docker --------------------------------------------------------------

def containers():
    exe = _need("docker")
    code, out, err = _run([exe, "ps", "-a", "--format", "{{json .}}"], timeout=15)
    if code != 0:
        raise RuntimeError(err or "Docker isn't reachable.")
    result = []
    for line in out.splitlines():
        try:
            c = json.loads(line)
        except ValueError:
            continue
        status = c.get("Status", "")
        health = "healthy" if "(healthy)" in status else "unhealthy" if "unhealthy" in status else \
            "starting" if "health: starting" in status else ""
        result.append({"name": c.get("Names", "")[:80], "image": c.get("Image", "")[:80],
                       "state": c.get("State", ""), "status": status[:80], "health": health})
    return result


def restart_container(name):
    if not CONTAINER_RE.match(name or ""):
        raise ValueError("Bad container name.")
    exe = _need("docker")
    code, _, err = _run([exe, "restart", name], timeout=120)
    if code != 0:
        raise RuntimeError(err or f"Couldn't restart {name}.")
    return f"Restarted {name}."


# -- weather (wttr.in, no key needed) -----------------------------------

_weather_cache = {}


def weather(place=""):
    place = re.sub(r"[^\w ,.-]", "", place or "")[:60].strip()
    cached = _weather_cache.get(place)
    if cached and time.time() - cached[0] < 900:
        return cached[1]
    url = "https://wttr.in/" + urllib.parse.quote(place) + "?format=j1"
    req = urllib.request.Request(url, headers={"User-Agent": "PiDeck"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.load(resp)
    now = data["current_condition"][0]
    area = (data.get("nearest_area") or [{}])[0]
    where = ", ".join(x[0]["value"] for x in (area.get("areaName"), area.get("country")) if x) or place
    days = []
    for d in data.get("weather", [])[:3]:
        desc = d["hourly"][4]["weatherDesc"][0]["value"] if len(d.get("hourly", [])) > 4 else ""
        days.append({"date": d["date"], "min_c": int(d["mintempC"]), "max_c": int(d["maxtempC"]), "summary": desc,
                     "rain_chance": max(int(h.get("chanceofrain", 0)) for h in d.get("hourly", [{}]))})
    out = {
        "place": where, "temp_c": int(now["temp_C"]), "feels_like_c": int(now["FeelsLikeC"]),
        "summary": now["weatherDesc"][0]["value"], "humidity": int(now["humidity"]),
        "wind_kmh": int(now["windspeedKmph"]), "forecast": days,
    }
    _weather_cache[place] = (time.time(), out)
    return out


# -- everything the launcher shows in one call --------------------------

def overview():
    out = {}
    for key, fn in (("windows", windows), ("media", now_playing)):
        try:
            out[key] = fn()
        except (Missing, RuntimeError, OSError, subprocess.SubprocessError) as exc:
            out[key] = None
            out.setdefault("missing", []).append(str(exc))
    return out


def tool_status():
    return {tool: bool(shutil.which(tool)) for tool in
            ("wlrctl", "playerctl", "wl-copy", "grim", "notify-send", "bluetoothctl", "docker")}


def session_env_ok():
    return bool(os.environ.get("WAYLAND_DISPLAY"))
