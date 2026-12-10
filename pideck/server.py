"""PiDeck server: the launcher page and its local API.

Run from the repository root:

    python -m pideck.server

It listens on 127.0.0.1 only. Every request must name localhost in its Host
header (this blocks DNS-rebinding pages), and every request that changes
something must carry the random token the launcher page was served with.
"""

import hmac
import json
import os
import queue
import re
import secrets
import shutil
import signal
import subprocess
import threading
from pathlib import Path

from flask import Flask, Response, abort, jsonify, render_template, request, send_file

from . import (agent, appindex, apps, briefing, cloudflare, connectivity, control, desktop, events, github, handsfree, housekeeper,
               memory, models, monitor, phone, providers, reminders, router, speech, speed, storage, syssettings, tools,
               usage, voice)
from .config import CONFIG_DIR, load_settings, save_settings

HOST = "127.0.0.1"
PORT = int(os.environ.get("PIDECK_PORT", "8765"))
TOKEN = os.environ.get("PIDECK_TOKEN") or secrets.token_urlsafe(32)
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]{1,60}$")
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

app = Flask(__name__, static_folder="static", template_folder="static")
app.json.sort_keys = False  # keep the order the phone sent its status in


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
        if look.get("motion") in ("full", "lite", "off"):
            clean["motion"] = look["motion"]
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
    sp = data.get("speech")
    if isinstance(sp, dict):
        clean = {}
        if sp.get("engine") in ("auto", "espeak"):
            clean["engine"] = sp["engine"]
        if isinstance(sp.get("voice"), str) and speech.VOICE_RE.match(sp["voice"]):
            clean["voice"] = sp["voice"]
        if isinstance(sp.get("rate"), (int, float)) and 0.5 <= sp["rate"] <= 2.0:
            clean["rate"] = float(sp["rate"])
        out["speech"] = clean
    ai = data.get("ai")
    if isinstance(ai, dict):
        clean = {}
        if ai.get("backend") in ("auto", "cloud", "local"):
            clean["backend"] = ai["backend"]
        if isinstance(ai.get("instant_commands"), bool):
            clean["instant_commands"] = ai["instant_commands"]
        if ai.get("effort") in ("low", "medium", "high"):
            clean["effort"] = ai["effort"]
        for key in ("cloud_model", "local_model"):
            if isinstance(ai.get(key), str) and re.match(r"^[\w.:/-]{1,80}$", ai[key]):
                clean[key] = ai[key]
        if isinstance(ai.get("roles"), dict):
            clean["roles"] = {r: m for r, m in ai["roles"].items()
                              if r in models.ROLES and r != "assistant" and isinstance(m, str) and models.MODEL_RE.match(m)}
        url = ai.get("ollama_url")
        if isinstance(url, str) and re.match(r"^http://(127\.0\.0\.1|localhost)(:\d+)?/?$", url):
            clean["ollama_url"] = url.rstrip("/")
        chain = ai.get("chain")
        allowed = set(providers.PROVIDERS) | {"claude", "local"}
        if isinstance(chain, list) and chain and all(c in allowed for c in chain):
            clean["chain"] = list(dict.fromkeys(chain))
        pm = ai.get("provider_models")
        if isinstance(pm, dict):
            clean["provider_models"] = {k: v for k, v in pm.items()
                                        if k in providers.PROVIDERS and isinstance(v, str)
                                        and re.match(r"^@?[\w.:/-]{0,80}$", v) and v}
        if ai.get("routing") in ("task", "chain"):
            clean["routing"] = ai["routing"]
        dl = ai.get("daily_limits")
        if isinstance(dl, dict):
            # 0 means "use the provider's published allowance".
            clean["daily_limits"] = {k: v for k, v in dl.items() if k in usage.LIMITS
                                     and isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 1000000}
        out["ai"] = clean
    gh = data.get("github")
    if isinstance(gh, dict):
        clean = {}
        if isinstance(gh.get("widget"), bool):
            clean["widget"] = gh["widget"]
        if isinstance(gh.get("repos"), list) and all(isinstance(r, str) and github.REPO_RE.match(r) for r in gh["repos"]):
            clean["repos"] = list(dict.fromkeys(gh["repos"]))[:8]
        out["github"] = clean
    se = data.get("search")
    if isinstance(se, dict) and se.get("engine") in appindex.SEARCH_ENGINES:
        out["search"] = {"engine": se["engine"]}
    for section, keys in (("alerts", ("enabled", "speak", "voltage")), ("housekeeping", ("enabled",)),
                          ("briefing", ("enabled",))):
        sec = data.get(section)
        if isinstance(sec, dict):
            clean = {k: sec[k] for k in keys if isinstance(sec.get(k), bool)}
            if isinstance(sec.get("time"), str) and re.match(r"^([01]\d|2[0-3]):[0-5]\d$", sec["time"]):
                clean["time"] = sec["time"]
            out[section] = clean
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
    v = data.get("voice")
    if isinstance(v, dict):
        clean = {}
        if isinstance(v.get("enabled"), bool):
            clean["enabled"] = v["enabled"]
        if v.get("wake_engine") in ("openwakeword", "vosk"):
            clean["wake_engine"] = v["wake_engine"]
        if v.get("stt") in ("vosk", "whisper"):
            clean["stt"] = v["stt"]
        if v.get("whisper_model") in ("tiny.en", "base.en", "small.en"):
            clean["whisper_model"] = v["whisper_model"]
        for key, pattern in (("wake_word", r"^[a-z0-9_]{1,40}$"), ("wake_phrase", r"^[a-z ]{2,40}$"),
                             ("mic", r"^[\w:,=.-]{1,80}$")):
            if isinstance(v.get(key), str) and re.match(pattern, v[key]):
                clean[key] = v[key]
        if isinstance(v.get("sensitivity"), (int, float)) and 0.1 <= v["sensitivity"] <= 0.95:
            clean["sensitivity"] = float(v["sensitivity"])
        out["voice"] = clean
    ph = data.get("phone")
    if isinstance(ph, dict):
        clean = {}
        if isinstance(ph.get("bridge"), bool):
            clean["bridge"] = ph["bridge"]
        if isinstance(ph.get("control"), bool):
            clean["control"] = ph["control"]
        if isinstance(ph.get("mic"), bool):
            clean["mic"] = ph["mic"]
        if isinstance(ph.get("port"), int) and 1024 < ph["port"] < 65536 and ph["port"] != PORT:
            clean["port"] = ph["port"]
        out["phone"] = clean
    if isinstance(data.get("keep_desktop_panel"), bool):
        out["keep_desktop_panel"] = data["keep_desktop_panel"]
    return out


@app.route("/api/settings", methods=["GET", "POST"])
def settings():
    if request.method == "POST":
        return jsonify(save_settings(_clean_settings(body())))
    data = load_settings()
    data["cloud_ready"] = agent.cloud_ready()
    data["speech_engine"] = speech.status()["engine"]
    return jsonify(data)


# -- agent ---------------------------------------------------------------

@app.post("/api/agent/chat")
def agent_chat():
    data = body()
    text = str(data.get("text") or "").strip()
    if not text:
        abort(400)
    if agent.is_stop_command(text):
        # Handled here, not by the chat, which may be busy with the very turn to stop.
        result = agent.abort_all()
        return jsonify({"session": data.get("session"), "backend": "instant", "events": [
            {"type": "assistant", "text": "Stopped." if result["turns"] or result["commands"] else "Nothing to stop."}],
            "pending": [], "aborted": True})
    session = agent.get_session(data.get("session"))
    return jsonify(session.send(text[:4000], voice=data.get("voice") is True))


@app.post("/api/abort")
def abort_everything():
    """The abort key: stop JARVIS's current answer, the commands it runs and its voice."""
    return jsonify(agent.abort_all())


@app.post("/api/agent/approve")
def agent_approve():
    data = body()
    decisions = data.get("decisions")
    if not isinstance(decisions, dict):
        abort(400)
    session = agent.get_session(data.get("session"))
    return jsonify(session.resolve({str(k): v is True for k, v in decisions.items()}))


# -- live events (voice) -----------------------------------------------

@app.route("/api/events")
def event_stream():
    q = events.subscribe()

    def stream():
        try:
            yield "retry: 3000\n\n"
            while True:
                try:
                    event = q.get(timeout=15)
                    yield f"data: {json.dumps(event)}\n\n"
                except queue.Empty:
                    yield ": keep-alive\n\n"
        finally:
            events.unsubscribe(q)

    return Response(stream(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.route("/api/voice", methods=["GET", "POST"])
def voice_state():
    if request.method == "POST":
        on = bool(body().get("enabled"))
        try:
            voice.manager.start(wake=True) if on else voice.manager.stop()
        except RuntimeError as exc:
            return jsonify({"ok": False, "message": str(exc), **voice.manager.status()}), 400
    return jsonify(voice.manager.status())


@app.post("/api/voice/listen")
def voice_listen():
    try:
        return jsonify(voice.manager.listen_now())
    except RuntimeError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400


@app.post("/api/voice/pause")
def voice_pause():
    voice.manager.pause(bool(body().get("paused")))
    return jsonify({"ok": True})


# -- storage -------------------------------------------------------------

def _storage_call(fn, *args):
    try:
        return jsonify(fn(*args))
    except (ValueError, RuntimeError, OSError) as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400


@app.route("/api/storage/drives")
def storage_drives():
    return jsonify(storage.drives())


@app.post("/api/storage/mount")
def storage_mount():
    data = body()
    return _storage_call(lambda: {"ok": True, "message": storage.mount(str(data.get("device")), bool(data.get("unmount")))})


@app.route("/api/storage/scan", methods=["GET", "POST"])
def storage_scan():
    if request.method == "POST":
        return _storage_call(storage.scanner.start, body().get("path") or None)
    return jsonify(storage.scanner.status())


@app.route("/api/storage/summary")
def storage_summary():
    return jsonify({**storage.summary(), "system": storage.system_usage(), "software": storage.packages(20)})


@app.route("/api/storage/findings")
def storage_findings():
    return jsonify(storage.findings())


@app.post("/api/storage/clean")
def storage_clean():
    ids = body().get("ids")
    if not isinstance(ids, list):
        abort(400)
    freed, done, errors = storage.clean([str(i) for i in ids])
    return jsonify({"freed": freed, "done": done, "errors": errors})


@app.post("/api/storage/organize")
def storage_organize():
    data = body()
    mode = data.get("mode") if data.get("mode") in ("library", "subfolders") else "library"
    return _storage_call(storage.organize_plan, data.get("path") or str(storage.HOME / "Downloads"), mode)


@app.post("/api/storage/organize/apply")
def storage_organize_apply():
    return _storage_call(lambda: {"moved": len(storage.apply_plan(str(body().get("plan"))))})


@app.post("/api/storage/organize/undo")
def storage_organize_undo():
    return _storage_call(lambda: {"restored": storage.undo_last()})


# -- local models --------------------------------------------------------

# -- phone ---------------------------------------------------------------

@app.route("/api/phone")
def phone_overview():
    return jsonify(phone.overview(details=request.args.get("quick") != "1"))


@app.post("/api/phone/kde")
def phone_kde():
    data = body()
    try:
        return jsonify({"ok": True, "message": phone.kde_action(data.get("device"), data.get("action"), data.get("url"))})
    except (ValueError, RuntimeError) as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400


@app.post("/api/phone/bridge")
def phone_bridge():
    on = bool(body().get("enabled"))
    port = load_settings()["phone"]["port"]
    try:
        state = phone.bridge.start(port) if on else phone.bridge.stop()
    except RuntimeError as exc:
        return jsonify({"ok": False, "message": str(exc), **phone.bridge.status()}), 400
    save_settings({"phone": {"bridge": on}})
    return jsonify({"ok": True, **state})


@app.post("/api/phone/bridge/key")
def phone_bridge_key():
    key = phone.bridge.rekey() if body().get("rotate") else phone.bridge_key()
    return jsonify({"key": key})


@app.post("/api/phone/forget")
def phone_forget():
    device = body().get("device")
    if not isinstance(device, str):
        abort(400)
    phone.forget(device)
    return jsonify({"ok": True})


@app.route("/api/models")
def models_overview():
    return jsonify(models.overview())


@app.post("/api/models/pull")
def models_pull():
    return _storage_call(lambda: models.pull(str(body().get("name"))) or {"ok": True})


@app.post("/api/models/delete")
def models_delete():
    name = str(body().get("name"))
    if not models.MODEL_RE.match(name):
        abort(400)
    try:
        models.delete(name)
    except OSError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    return jsonify({"ok": True})


# -- voice ---------------------------------------------------------------

@app.post("/api/speak")
def speak():
    """Read text aloud on the Pi in JARVIS's voice (Piper, else espeak-ng)."""
    data = body()
    if data.get("stop"):
        speech.stop()
        return jsonify({"ok": True})
    then = voice.manager.follow_up if data.get("listen_after") is True else None
    if not speech.say(str(data.get("text") or ""), then=then):
        return jsonify({"ok": False, "message": "No speech engine. Run the installer again, or sudo apt install espeak-ng."}), 400
    return jsonify({"ok": True, "engine": speech.status()["engine"]})


@app.route("/api/speech")
def speech_status():
    return jsonify(speech.status())


# -- system settings -------------------------------------------------------

@app.route("/api/system-settings")
def system_settings():
    return jsonify(syssettings.overview())


@app.post("/api/system-settings/audio")
def system_audio():
    try:
        return jsonify({"ok": True, "message": syssettings.set_audio_output(str(body().get("device") or ""))})
    except (ValueError, RuntimeError) as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400


@app.post("/api/system-settings/browser")
def system_browser():
    try:
        return jsonify({"ok": True, "message": syssettings.set_default_browser(str(body().get("browser") or ""))})
    except (ValueError, RuntimeError) as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400


# -- every installed app, browsers, windows, media, reminders -------------

@app.route("/api/installed")
def installed_apps():
    return jsonify({"apps": [appindex.public(a) for a in appindex.all_apps()],
                    "groups": [g for g, _ in appindex.CATEGORY_GROUPS] + ["Other"]})


@app.route("/api/installed/<app_id>/icon")
def installed_icon(app_id):
    path = appindex.icon_path(app_id) if appindex.ID_RE.match(app_id) else None
    if not path:
        abort(404)
    resp = send_file(path, max_age=86400)
    resp.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'"
    return resp


@app.post("/api/installed/<app_id>/open")
def installed_open(app_id):
    ok, message = appindex.launch(app_id)
    return jsonify({"ok": ok, "message": message}), (200 if ok else 400)


@app.route("/api/browsers")
def browser_list():
    return jsonify({"browsers": appindex.browsers(), "engines": sorted(appindex.SEARCH_ENGINES)})


@app.post("/api/browse")
def browse():
    data = body()
    try:
        if data.get("query"):
            message = appindex.web_search(str(data["query"]), str(data.get("engine") or "google"),
                                          data.get("browser") or None)
        else:
            message = appindex.open_url(str(data.get("url") or ""), data.get("browser") or None,
                                        data.get("mode") if data.get("mode") in ("tab", "window", "app", "private") else "tab")
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    return jsonify({"ok": True, "message": message})


@app.route("/api/bookmarks")
def bookmark_list():
    return jsonify(appindex.bookmarks(request.args.get("q", ""), 40))


@app.route("/api/desktop")
def desktop_overview():
    out = control.overview()
    out["reminders"] = reminders.upcoming()
    out["tools"] = control.tool_status()
    return jsonify(out)


# -- AI providers, memory, housekeeping, alerts -----------------------------

@app.route("/api/ai/providers")
def ai_providers():
    return jsonify({"providers": providers.status(), "claude": agent.cloud_credentials_present(),
                    "chain": load_settings()["ai"]["chain"]})


@app.post("/api/ai/keys")
def ai_key():
    # Typed on the Pi's own screen; stored in ~/.config/pideck/env (0600), never sent back.
    data = body()
    key = data.get("key")
    try:
        providers.save_key(str(data.get("provider")), None if key in (None, "") else key)
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    return jsonify({"ok": True, "message": "Key saved." if key else "Key removed."})


@app.post("/api/ai/test")
def ai_test():
    provider = body().get("provider")
    if provider not in providers.PROVIDERS:
        return jsonify({"ok": False, "message": "Unknown provider."}), 400
    try:
        model = providers.test(provider)
    except providers.ProviderError as exc:
        return jsonify({"ok": False, "message": str(exc)})
    return jsonify({"ok": True, "message": f"Working: {model}."})


@app.route("/api/ai/routes")
def ai_routes():
    """The AI router: models in use, which question went where, who is answering now."""
    ai = load_settings()["ai"]
    return jsonify({"routing": ai.get("routing", "task"), "mode": ai.get("backend"),
                    "tasks": router.TASKS, "models": agent.model_list(),
                    "current": router.current(), "routes": router.recent(), "speed": speed.snapshot()})


@app.route("/api/ai/speed", methods=["GET", "POST"])
def ai_speed():
    """Measured response times; POST times every keyed cloud provider now."""
    if request.method == "POST":
        return jsonify({"ok": True, "probe": speed.probe(), "speed": speed.snapshot()})
    return jsonify({"speed": speed.snapshot()})


@app.route("/api/memory")
def memory_list():
    return jsonify({"facts": memory.facts()})


@app.post("/api/memory")
def memory_change():
    data = body()
    try:
        if data.get("forget"):
            return jsonify({"ok": True, "message": memory.forget(data["forget"])})
        return jsonify({"ok": True, "message": memory.remember(data.get("text"))})
    except ValueError as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400


@app.route("/api/housekeeping")
def housekeeping_get():
    return jsonify({"report": housekeeper.report()})


@app.post("/api/housekeeping")
def housekeeping_run():
    threading.Thread(target=housekeeper.run, daemon=True).start()
    return jsonify({"ok": True, "message": "Housekeeping started; the report appears in a minute or two."})


@app.route("/api/alerts")
def alerts_list():
    return jsonify({"alerts": list(monitor.recent)})


@app.route("/api/briefing")
def briefing_get():
    return jsonify({"text": briefing.compose()})


@app.post("/api/power")
def power_do():
    # A button the user pressed (and confirmed) on the launcher itself.
    action = body().get("action")
    if action not in ("reboot", "poweroff", "suspend", "logout"):
        return jsonify({"ok": False, "message": "Unknown action."}), 400
    try:
        return jsonify({"ok": True, "message": desktop.power(action)})
    except (RuntimeError, OSError) as exc:
        return jsonify({"ok": False, "message": str(exc)}), 500


@app.post("/api/windows")
def window_do():
    data = body()
    action = data.get("action")
    if action not in ("focus", "minimize", "maximize", "fullscreen", "close"):
        return jsonify({"ok": False, "message": "Unknown action."}), 400
    try:
        message = control.window_action(action, str(data.get("window") or ""))
    except (ValueError, RuntimeError, control.Missing) as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    return jsonify({"ok": True, "message": message})


@app.post("/api/media")
def media_do():
    data = body()
    try:
        message = control.media(str(data.get("action") or "status"), data.get("player") or None)
    except (ValueError, RuntimeError, control.Missing) as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400
    return jsonify({"ok": True, "message": message, "now": control.now_playing()})


@app.route("/api/reminders", methods=["GET", "POST"])
def reminder_list():
    if request.method == "POST":
        data = body()
        try:
            if data.get("cancel"):
                return jsonify({"ok": reminders.cancel(str(data["cancel"]))})
            item = reminders.add(int(data.get("seconds") or 0), str(data.get("label") or "Timer"))
        except (ValueError, TypeError) as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400
        return jsonify({"ok": True, "item": item})
    return jsonify(reminders.upcoming())


@app.route("/api/weather")
def weather_now():
    try:
        return jsonify(control.weather(request.args.get("place", "")))
    except (OSError, ValueError, KeyError, IndexError) as exc:
        return jsonify({"ok": False, "message": f"Weather unavailable: {exc}"}), 503


@app.route("/api/containers")
def container_list():
    try:
        return jsonify(control.containers())
    except (RuntimeError, control.Missing, OSError, subprocess.SubprocessError) as exc:
        return jsonify({"ok": False, "message": str(exc)}), 503


# -- GitHub ------------------------------------------------------------------

@app.route("/api/github")
def github_overview():
    return jsonify(github.overview())


@app.post("/api/github/signin")
def github_signin():
    try:
        return jsonify({"ok": True, "message": github.sign_in()})
    except (RuntimeError, OSError) as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400


def _gh_call(fn):
    try:
        return jsonify({"ok": True, "message": fn()})
    except github.NotSignedIn as exc:
        return jsonify({"ok": False, "message": str(exc)}), 401
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400


@app.route("/api/github/widget")
def github_widget():
    if not (load_settings().get("github") or {}).get("widget", True):
        return jsonify({"signed_in": None, "hidden": True})
    return jsonify(github.widget())


@app.route("/api/github/history")
def github_history():
    try:
        return jsonify({"commits": github.history(request.args.get("repo") or None)})
    except (ValueError, RuntimeError) as exc:
        return jsonify({"commits": [], "message": str(exc)}), 400


@app.route("/api/github/settings", methods=["GET", "POST"])
def github_settings():
    if request.method == "GET":
        try:
            return jsonify(github.settings())
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            return jsonify({"signed_in": False, "message": str(exc)})
    data = body()
    if "protocol" in data:
        return _gh_call(lambda: github.set_protocol(data.get("protocol")))
    return _gh_call(lambda: github.set_git_identity(data.get("name"), data.get("email")))


@app.post("/api/github/run")
def github_run():
    data = body()
    return _gh_call(lambda: github.run_action(data.get("repo"), data.get("id"), data.get("action")))


@app.post("/api/github/notifications/read")
def github_mark_read():
    return _gh_call(github.mark_notifications_read)


@app.post("/api/github/signout")
def github_signout():
    return _gh_call(github.sign_out)


# -- Cloudflare: account, Workers, Workers AI ---------------------------------
# The sign-in stays with wrangler on the Pi; no token ever goes to the page.

def _cf_call(fn, *args):
    try:
        return jsonify({"ok": True, "message": fn(*args)})
    except cloudflare.NotSignedIn as exc:
        return jsonify({"ok": False, "message": str(exc)}), 401
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400


@app.route("/api/cloudflare")
def cloudflare_overview():
    if request.args.get("refresh"):
        cloudflare.forget_cache()
    return jsonify(cloudflare.overview())


@app.post("/api/cloudflare/signin")
def cloudflare_signin():
    return _cf_call(cloudflare.sign_in)


@app.post("/api/cloudflare/signout")
def cloudflare_signout():
    return _cf_call(cloudflare.sign_out)


@app.post("/api/cloudflare/account")
def cloudflare_account():
    return _cf_call(cloudflare.choose_account, (request.get_json(silent=True) or {}).get("account"))


# -- Connectivity: Wi-Fi, Bluetooth, sound, screen ---------------------------

def _connect_call(fn):
    try:
        return jsonify({"ok": True, "message": fn()})
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        return jsonify({"ok": False, "message": str(exc)}), 400


@app.route("/api/connect")
def connect_overview():
    return jsonify(connectivity.overview())


@app.post("/api/connect/wifi")
def connect_wifi():
    data = body()
    action = data.get("action")
    if action in ("on", "off"):
        return _connect_call(lambda: syssettings.radio("wifi", action == "on"))
    if action == "rescan":
        try:
            return jsonify({"ok": True, "wifi": connectivity.wifi(rescan=True)})
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400
    if action == "join":
        return _connect_call(lambda: connectivity.wifi_join(data.get("ssid"), data.get("password") or None))
    if action == "forget":
        return _connect_call(lambda: connectivity.wifi_forget(data.get("ssid")))
    abort(400)


@app.post("/api/connect/bluetooth")
def connect_bluetooth():
    data = body()
    action = data.get("action")
    if action in ("on", "off"):
        return _connect_call(lambda: syssettings.radio("bluetooth", action == "on"))
    if action == "scan":
        try:
            return jsonify({"ok": True, "nearby": connectivity.bt_scan()})
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            return jsonify({"ok": False, "message": str(exc)}), 400
    return _connect_call(lambda: connectivity.bt_action(action, data.get("address")))


@app.post("/api/connect/sound")
def connect_sound():
    data = body()
    if data.get("fix"):
        return _connect_call(lambda: handsfree.heal_audio() or "Sound is already working.")
    if data.get("output") is not None:
        return _connect_call(lambda: syssettings.set_audio_output(str(data["output"])))
    level = data.get("volume")
    if level is not None and (not isinstance(level, (int, float)) or isinstance(level, bool)):
        abort(400)
    mute = data.get("mute") if isinstance(data.get("mute"), bool) else None
    return _connect_call(lambda: connectivity.set_volume(level, mute))


@app.post("/api/connect/screen")
def connect_screen():
    data = body()
    level = data.get("brightness")
    if isinstance(level, (int, float)) and not isinstance(level, bool) and 0 <= level <= 100:
        return _connect_call(lambda: handsfree.brightness(level=int(level)))
    abort(400)


# -- AI usage: each provider's daily allowance --------------------------------

@app.route("/api/ai/usage")
def ai_usage():
    ai = load_settings()["ai"]
    status = providers.status() + [
        {"id": "claude", "name": "Claude", "has_key": agent.cloud_credentials_present(),
         "in_chain": "claude" in ai.get("chain", [])},
        {"id": "local", "name": "Local model (Ollama)", "has_key": "local" in ai.get("chain", []), "in_chain": True},
    ]
    return jsonify(usage.summary(status))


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


_headless_session = [None]


def _answer_heard(text):
    """What the microphone heard, when no launcher page is open to show it: answer and speak here."""
    try:
        if agent.is_stop_command(text):
            agent.abort_all()
            speech.say("Stopped.")
            return
        session = agent.get_session(_headless_session[0])
        _headless_session[0] = session.id
        result = session.send(text[:4000], voice=True)
        # Spoken to with no screen open: the voice is the only answer, so always speak.
        speech.say(agent.spoken_text(result), then=voice.manager.follow_up if result.get("expect_reply") else None)
    except Exception as exc:  # never take the voice loop down
        print(f"Voice command failed: {exc}")


def _abort_signal(_signum, _frame):
    # Sent by scripts/pideck-abort.sh (the Super+Escape key). Work off the signal handler.
    threading.Thread(target=agent.abort_all, daemon=True, name="abort").start()


def main():
    load_env_file()
    reminders.start()
    monitor.start()
    speed.start_probing()
    signal.signal(signal.SIGUSR1, _abort_signal)
    voice.manager.headless = _answer_heard
    # The screen's speakers are sometimes missed at boot (sound goes nowhere): fix that once.
    threading.Timer(25, handsfree.heal_audio).start()
    if load_settings()["voice"]["enabled"]:
        try:
            voice.manager.start(wake=True)
        except RuntimeError as exc:
            print(f"Voice not started: {exc}")
    ph = load_settings()["phone"]
    if ph["bridge"]:
        try:
            phone.bridge.start(ph["port"])
        except RuntimeError as exc:
            print(f"Phone bridge not started: {exc}")
    app.run(host=HOST, port=PORT, threaded=True)


if __name__ == "__main__":
    main()
