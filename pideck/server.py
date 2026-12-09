"""PiDeck server: the launcher page and its local API.

Run from the repository root:

    python -m pideck.server

It listens on 127.0.0.1 only. Every request must name localhost in its Host
header (this blocks DNS-rebinding pages), and every request that changes
something must carry the random token the launcher page was served with.
"""

import hmac
import os
import re
import secrets
import shutil
import subprocess
import threading
from pathlib import Path

from flask import Flask, abort, jsonify, render_template, request

from . import agent, apps, tools
from .config import CONFIG_DIR, load_settings, save_settings

HOST = "127.0.0.1"
PORT = int(os.environ.get("PIDECK_PORT", "8765"))
TOKEN = os.environ.get("PIDECK_TOKEN") or secrets.token_urlsafe(32)
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]{1,60}$")
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

app = Flask(__name__, static_folder="static", template_folder="static")


def load_env_file(path=CONFIG_DIR / "env"):
    """Read KEY=value lines (e.g. ANTHROPIC_API_KEY) from ~/.config/pideck/env."""
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.removeprefix("export ").strip()
        os.environ.setdefault(key, value.strip().strip("'\""))


@app.before_request
def check_request():
    if request.host not in ALLOWED_HOSTS:
        abort(403)
    if request.method != "GET":
        sent = request.headers.get("X-PiDeck-Token", "")
        if not hmac.compare_digest(sent, TOKEN):
            abort(403)


@app.after_request
def no_framing(response):
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400)
    return data


# -- pages ---------------------------------------------------------------

@app.route("/")
def launcher():
    return render_template("launcher.html", token=TOKEN)


@app.route("/healthz")
def healthz():
    return {"status": "ok"}


# -- apps ----------------------------------------------------------------

@app.route("/api/apps")
def list_apps():
    hidden = set(load_settings()["hidden_apps"])
    return jsonify([{**a, "hidden": a["id"] in hidden} for a in apps.load_catalog()])


@app.post("/api/launch/<app_id>")
def launch(app_id):
    ok, message = apps.launch(app_id)
    return jsonify({"ok": ok, "message": message}), (200 if ok else 400)


@app.post("/api/apps/<app_id>/install")
def install(app_id):
    entry = apps.find(app_id)
    package = entry and entry.get("package")
    if not package or not PACKAGE_RE.match(package):
        return jsonify({"ok": False, "message": "This app can't be installed from here."}), 400
    if not shutil.which("apt-get"):
        return jsonify({"ok": False, "message": "apt-get not found."}), 400
    proc = subprocess.run(
        ["sudo", "-n", "apt-get", "install", "-y", package],
        capture_output=True, text=True, timeout=1800,
    )
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-3:]
        return jsonify({"ok": False, "message": " ".join(tail) or "Install failed."}), 500
    return jsonify({"ok": True, "message": f"Installed {package}."})


# -- stats ---------------------------------------------------------------

@app.route("/api/stats")
def stats():
    from app import collect_stats  # the dashboard module at the repo root
    return jsonify(collect_stats())


# -- settings ------------------------------------------------------------

def _clean_settings(data):
    """Keep only values of the right shape; drop anything else."""
    out = {}
    look = data.get("appearance")
    if isinstance(look, dict):
        clean = {}
        if look.get("theme") in ("dark", "light", "auto"):
            clean["theme"] = look["theme"]
        if isinstance(look.get("accent"), str) and HEX_COLOR_RE.match(look["accent"]):
            clean["accent"] = look["accent"]
        if isinstance(look.get("wallpaper"), str) and len(look["wallpaper"]) < 500:
            clean["wallpaper"] = look["wallpaper"]
        if look.get("tile_size") in ("small", "medium", "large"):
            clean["tile_size"] = look["tile_size"]
        for key in ("clock_24h", "show_stats", "voice", "boot_animation"):
            if isinstance(look.get(key), bool):
                clean[key] = look[key]
        if isinstance(look.get("user_name"), str):
            clean["user_name"] = look["user_name"][:40]
        name = look.get("assistant_name")
        if isinstance(name, str) and re.match(r"^[\w .'-]{1,24}$", name):
            clean["assistant_name"] = name.strip()
        out["appearance"] = clean
    for key in ("modes", "hidden_apps", "favorites"):
        value = data.get(key)
        if isinstance(value, list) and all(isinstance(v, str) and len(v) < 40 for v in value):
            out[key] = value[:50]
    ai = data.get("ai")
    if isinstance(ai, dict):
        clean = {}
        if ai.get("backend") in ("auto", "cloud", "local"):
            clean["backend"] = ai["backend"]
        if ai.get("effort") in ("low", "medium", "high"):
            clean["effort"] = ai["effort"]
        for key in ("cloud_model", "local_model"):
            if isinstance(ai.get(key), str) and re.match(r"^[\w.:/-]{1,80}$", ai[key]):
                clean[key] = ai[key]
        url = ai.get("ollama_url")
        if isinstance(url, str) and re.match(r"^http://(127\.0\.0\.1|localhost)(:\d+)?/?$", url):
            clean["ollama_url"] = url.rstrip("/")
        out["ai"] = clean
    devices = data.get("gpio_devices")
    if isinstance(devices, list):
        clean = []
        for dev in devices[:28]:
            if not isinstance(dev, dict):
                continue
            pin, name = dev.get("pin"), dev.get("name")
            if isinstance(pin, int) and pin in tools.GPIO_PINS and isinstance(name, str) and name:
                clean.append({"name": name[:40], "pin": pin, "icon": str(dev.get("icon") or "🔌")[:4]})
        out["gpio_devices"] = clean
    if isinstance(data.get("keep_desktop_panel"), bool):
        out["keep_desktop_panel"] = data["keep_desktop_panel"]
    return out


@app.route("/api/settings", methods=["GET", "POST"])
def settings():
    if request.method == "POST":
        return jsonify(save_settings(_clean_settings(body())))
    data = load_settings()
    data["cloud_ready"] = agent.cloud_credentials_present()
    return jsonify(data)


# -- agent ---------------------------------------------------------------

@app.post("/api/agent/chat")
def agent_chat():
    data = body()
    text = str(data.get("text") or "").strip()
    if not text:
        abort(400)
    session = agent.get_session(data.get("session"))
    return jsonify(session.send(text[:4000]))


@app.post("/api/agent/approve")
def agent_approve():
    data = body()
    decisions = data.get("decisions")
    if not isinstance(decisions, dict):
        abort(400)
    session = agent.get_session(data.get("session"))
    return jsonify(session.resolve({str(k): v is True for k, v in decisions.items()}))


# -- voice ---------------------------------------------------------------

@app.post("/api/speak")
def speak():
    """Read text aloud with espeak-ng, for when the browser has no voices."""
    text = str(body().get("text") or "").strip()[:600]
    engine = shutil.which("espeak-ng") or shutil.which("espeak")
    if not text or not engine:
        return jsonify({"ok": False, "message": "No speech engine (sudo apt install espeak-ng)."}), 400
    threading.Thread(target=subprocess.run, daemon=True, args=([engine, "-v", "en-gb", "-s", "165"],),
                     kwargs={"input": text, "text": True, "capture_output": True, "timeout": 120}).start()
    return jsonify({"ok": True})


# -- GPIO ----------------------------------------------------------------

@app.route("/api/gpio")
def gpio_list():
    return jsonify(tools.gpio_devices())


@app.post("/api/gpio/<int:pin>")
def gpio_set(pin):
    known = {d["pin"] for d in load_settings()["gpio_devices"]}
    if pin not in known:
        return jsonify({"ok": False, "message": "Add this pin as a device in Customize first."}), 400
    try:
        tools.gpio_write(pin, bool(body().get("on")))
    except (RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        return jsonify({"ok": False, "message": str(exc)}), 500
    return jsonify({"ok": True})


def main():
    load_env_file()
    app.run(host=HOST, port=PORT, threaded=True)


if __name__ == "__main__":
    main()
