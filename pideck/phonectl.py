"""What a paired phone can see and do through the phone bridge (phone.py).

Status (any phone holding the bridge key): the Pi's live numbers, alerts,
the housekeeping summary, failed services, and the AI router's recent
routes, for the NØVA app's Desk panel.

Control (only while "Allow phone control" is on in PiDeck → Phone):
  ram_boost      unload the local AI model and report what uses memory
  clean_preview  list clean-ups that only remove caches or move files to the Trash
  clean          carry out some of those (the phone asks first)
  ai_mode        auto / cloud / local, and task routing on or off
  ask            talk to JARVIS; anything that needs approval comes back as a
                 card the phone must answer (approve), exactly as on screen
Every control action shows a notice on the Pi's screen.
"""

import json
import time
import urllib.request

import psutil

from . import agent, events, housekeeper, monitor, router, storage
from .config import load_settings, save_settings

# Clean-ups the phone may run: caches (rebuilt when needed) and moves to the Trash.
SAFE_ACTIONS = {"empty_dir", "trash", "empty_trash"}
_phone_sessions = {}     # device -> agent session id


class Denied(Exception):
    """Phone control is off, or the request isn't allowed."""


def _mb(n):
    return int(n / 1048576)


def dashboard():
    """Everything the phone's Desk panel shows. Nothing here changes the Pi."""
    mem = psutil.virtual_memory()
    swap = psutil.swap_memory()
    disk = psutil.disk_usage("/")
    out = {
        "time": time.time(),
        "cpu": psutil.cpu_percent(interval=0.2),
        "load": list(psutil.getloadavg()),
        "memory": {"percent": mem.percent, "available_mb": _mb(mem.available), "total_mb": _mb(mem.total),
                   "swap_percent": swap.percent},
        "disk": {"percent": disk.percent, "free_gb": round(disk.free / 1024 ** 3, 1)},
        "temp_c": monitor.temperature(),
        "throttled_now": bool(load_settings()["alerts"].get("voltage", True) and (monitor.throttled() or 0) & 0x1),
        "alerts": [{"text": a["text"], "level": a["level"], "at": a["time"]} for a in list(monitor.recent)[:5]],
        "control": bool(load_settings()["phone"].get("control")),
    }
    rep = housekeeper.report()
    if rep:
        f = rep.get("facts", {})
        out["housekeeping"] = {"lines": rep.get("plain") or housekeeper.plain_summary(f),
                               "cleanable": f.get("cleanable_total"), "at": rep.get("finished")}
        out["crashes"] = {"failed_services": f.get("failed_services", []),
                          "unhealthy_containers": f.get("unhealthy_containers", []),
                          "log_errors": (f.get("log_errors") or {}).get("total", 0)}
    ai = load_settings()["ai"]
    out["ai"] = {"mode": ai.get("backend"), "routing": ai.get("routing", "task"),
                 "current": router.current(), "routes": router.recent(8), "models": agent.model_list()}
    return out


def _require_control():
    if not load_settings()["phone"].get("control"):
        raise Denied("Phone control is off. Turn it on in PiDeck → Phone.")


def _announce(device, text):
    events.publish({"type": "alert", "level": "info", "text": f"{device or 'Phone'}: {text}"})


def top_memory(n=5):
    procs = {}
    for p in psutil.process_iter(["name", "memory_info"]):
        try:
            name = p.info["name"] or "?"
            procs[name] = procs.get(name, 0) + p.info["memory_info"].rss
        except (psutil.Error, TypeError, AttributeError):
            continue
    return [{"name": k, "mb": _mb(v)} for k, v in sorted(procs.items(), key=lambda kv: -kv[1])[:n]]


def ram_boost():
    """Free what can be freed without closing anyone's work: the local AI model."""
    before = psutil.virtual_memory().available
    unloaded = []
    url = load_settings()["ai"].get("ollama_url", "http://127.0.0.1:11434")
    try:
        with urllib.request.urlopen(url + "/api/ps", timeout=3) as resp:
            loaded = [m["name"] for m in json.load(resp).get("models", [])]
        for name in loaded:
            req = urllib.request.Request(url + "/api/generate", data=json.dumps({"model": name, "keep_alive": 0}).encode(),
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=10).close()
            unloaded.append(name)
    except (OSError, ValueError, KeyError):
        pass
    time.sleep(1)
    after = psutil.virtual_memory().available
    return {"freed_mb": max(0, _mb(after - before)), "available_mb": _mb(after), "unloaded": unloaded,
            "top": top_memory(), "note": "Close one of the biggest apps above to free more."}


def clean_preview():
    items = [f for f in storage.findings() if f["action"] in SAFE_ACTIONS]
    return {"items": [{"id": f["id"], "title": f["title"], "detail": f["detail"],
                       "size": storage.human(f["bytes"]), "bytes": f["bytes"]} for f in items[:20]],
            "total": storage.human(sum(f["bytes"] for f in items))}


def clean(ids):
    safe = [i for i in ids if storage._findings.get(i, {}).get("action") in SAFE_ACTIONS]
    freed, done, errors = storage.clean(safe)
    skipped = len(ids) - len(safe)
    if skipped:
        errors.append(f"{skipped} item(s) can only be cleaned on the Pi itself.")
    return {"freed": storage.human(freed), "done": done, "errors": errors}


def ai_mode(mode=None, routing=None):
    ai = {}
    if mode in ("auto", "cloud", "local"):
        ai["backend"] = mode
    if routing in ("task", "chain"):
        ai["routing"] = routing
    if not ai:
        raise Denied("mode must be auto, cloud or local; routing task or chain")
    saved = save_settings({"ai": ai})["ai"]
    return {"mode": saved["backend"], "routing": saved.get("routing", "task")}


def _session(device):
    sid = _phone_sessions.get(device)
    session = agent.get_session(sid)
    session.origin = "phone"
    _phone_sessions[device] = session.id
    return session


def control(device, data):
    """Run one control action. Raises Denied when it isn't allowed."""
    _require_control()
    action = data.get("action")
    if action == "ram_boost":
        out = ram_boost()
        _announce(device, f"RAM boost freed {out['freed_mb']} MB")
    elif action == "clean_preview":
        out = clean_preview()
    elif action == "clean":
        ids = data.get("ids")
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise Denied("ids must be a list")
        out = clean(ids[:50])
        _announce(device, f"cleaned up {out['freed']}")
    elif action == "ai_mode":
        out = ai_mode(data.get("mode"), data.get("routing"))
        _announce(device, f"AI mode {out['mode']}, routing {out['routing']}")
    elif action == "ask":
        text = str(data.get("text") or "").strip()[:1000]
        if not text:
            raise Denied("text is required")
        _announce(device, f"asked JARVIS: {text[:80]}")
        if agent.is_stop_command(text):
            out = {**agent.abort_all(), "events": [{"type": "assistant", "text": "Stopped."}], "pending": []}
        else:
            # The phone reads the answer aloud, so it's a spoken question unless the app says otherwise.
            out = _session(device).send(text, voice=data.get("voice") is not False)
    elif action == "abort":
        out = agent.abort_all()
        _announce(device, "stopped JARVIS")
    elif action == "approve":
        decisions = data.get("decisions")
        if not isinstance(decisions, dict):
            raise Denied("decisions must be an object")
        out = _session(device).resolve({str(k): v is True for k, v in decisions.items()})
    else:
        raise Denied("unknown action")
    return out
