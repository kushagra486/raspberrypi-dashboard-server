"""Local AI models through Ollama: which to install on a Pi, and which does what job.

Roles:
  assistant  the agent itself when offline; needs tool calling
  quick      short answers and summaries; the smallest fast model
  code       writing and explaining code and shell commands
  files      describing and sorting files

Run `python -m pideck.models setup` to pull a set sized for this Pi's memory
and assign the roles.
"""

import json
import re
import sys
import threading
import urllib.error
import urllib.request

import psutil

from .config import load_settings, save_settings

ROLES = ("assistant", "quick", "code", "files")
MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9._:/-]{0,79}$")

# Approximate download size and the total RAM it is comfortable with.
CATALOG = [
    {"name": "qwen2.5:0.5b", "size_gb": 0.4, "min_ram_gb": 2, "roles": ["quick"],
     "about": "Tiny and fast. Short answers, summaries, simple sorting."},
    {"name": "gemma3:1b", "size_gb": 0.8, "min_ram_gb": 2, "roles": ["quick", "files"],
     "about": "Google's small model. Good writing for its size."},
    {"name": "llama3.2:1b", "size_gb": 1.3, "min_ram_gb": 4, "roles": ["quick", "files"],
     "about": "Meta's small model. Chat and summaries."},
    {"name": "qwen2.5:1.5b", "size_gb": 1.0, "min_ram_gb": 4, "roles": ["assistant", "files"],
     "about": "Smallest model that handles tool calls reasonably. Assistant on a 4 GB Pi."},
    {"name": "qwen2.5-coder:1.5b", "size_gb": 1.0, "min_ram_gb": 4, "roles": ["code"],
     "about": "Code, scripts and shell commands."},
    {"name": "qwen3:1.7b", "size_gb": 1.4, "min_ram_gb": 4, "roles": ["assistant", "quick"],
     "about": "Newer Qwen with tool calls and optional step-by-step thinking (slower)."},
    {"name": "qwen2.5:3b", "size_gb": 1.9, "min_ram_gb": 8, "roles": ["assistant"],
     "about": "Most reliable offline assistant for a Pi 5 with 8 GB."},
    {"name": "llama3.2:3b", "size_gb": 2.0, "min_ram_gb": 8, "roles": ["assistant", "files"],
     "about": "Meta's 3B model with tool calls."},
    {"name": "phi4-mini", "size_gb": 2.5, "min_ram_gb": 8, "roles": ["code", "files"],
     "about": "Microsoft's 3.8B model. Reasoning, maths and code. Slow on a Pi 4."},
]

_pulls = {}            # name -> {"status", "completed", "total", "error"}
_pulls_lock = threading.Lock()


def _url(path):
    return load_settings()["ai"]["ollama_url"].rstrip("/") + path


def _request(path, body=None, method=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(_url(path), data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=timeout)


def total_ram_gb():
    return psutil.virtual_memory().total / 1024 ** 3


def recommended(ram_gb=None):
    """Role -> model name for a Pi with this much RAM."""
    ram_gb = total_ram_gb() if ram_gb is None else ram_gb
    if ram_gb >= 7:
        return {"assistant": "qwen2.5:3b", "quick": "llama3.2:1b", "code": "qwen2.5-coder:1.5b", "files": "llama3.2:1b"}
    if ram_gb >= 3.5:
        return {"assistant": "qwen2.5:1.5b", "quick": "qwen2.5:0.5b", "code": "qwen2.5:1.5b", "files": "qwen2.5:1.5b"}
    return {"assistant": "qwen2.5:0.5b", "quick": "qwen2.5:0.5b", "code": "qwen2.5:0.5b", "files": "qwen2.5:0.5b"}


def roles():
    ai = load_settings()["ai"]
    out = dict(ai.get("roles") or {})
    out["assistant"] = ai["local_model"]
    return out


def installed():
    try:
        with _request("/api/tags") as resp:
            models = json.load(resp).get("models", [])
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return None, f"Ollama isn't running ({exc}). Install it with: scripts/pideck-install.sh --models"
    return [{"name": m["name"], "bytes": m.get("size", 0)} for m in models], None


def overview():
    models, error = installed()
    with _pulls_lock:
        pulls = {k: dict(v) for k, v in _pulls.items()}
    ram = total_ram_gb()
    return {
        "installed": models or [], "error": error, "roles": roles(), "pulls": pulls,
        "ram_gb": round(ram, 1), "recommended": recommended(ram),
        "catalog": [{**m, "fits": m["min_ram_gb"] <= ram + 0.5} for m in CATALOG],
    }


def _pull(name, progress=None):
    with _request("/api/pull", {"model": name, "name": name, "stream": True}, timeout=3600) as resp:
        for line in resp:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("error"):
                raise RuntimeError(msg["error"])
            if progress:
                progress(msg)


def pull(name):
    """Start downloading a model in the background."""
    if not isinstance(name, str) or not MODEL_RE.match(name):
        raise ValueError("Invalid model name.")
    with _pulls_lock:
        if name in _pulls and _pulls[name]["status"] not in ("done", "failed"):
            return
        _pulls[name] = {"status": "starting", "completed": 0, "total": 0, "error": None}

    def update(msg):
        with _pulls_lock:
            _pulls[name].update(status=msg.get("status", ""), completed=msg.get("completed", _pulls[name]["completed"]),
                                total=msg.get("total", _pulls[name]["total"]))

    def run():
        try:
            _pull(name, update)
            with _pulls_lock:
                _pulls[name]["status"] = "done"
        except (urllib.error.URLError, OSError, RuntimeError, ValueError) as exc:
            with _pulls_lock:
                _pulls[name].update(status="failed", error=str(exc))

    threading.Thread(target=run, daemon=True).start()


def delete(name):
    with _request("/api/delete", {"model": name, "name": name}, method="DELETE"):
        pass


def available_mb():
    """MemAvailable from /proc/meminfo, in MB (None if unknown)."""
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except OSError:
        pass
    return None


def needed_mb(model):
    """Rough memory a model needs once loaded: its download size plus working room."""
    size = next((m["size_gb"] for m in CATALOG if m["name"] == model), 1.0)
    return int(size * 1024) + 400


def ask(role, prompt, system=None, light=False):
    """One-off question to the model assigned to `role`, without tools.

    light=True is for background chores: two CPU threads, a small context,
    the model unloaded half a minute later, and it refuses to start when the
    Pi hasn't the free memory (loading it then would push the desktop into
    swap and freeze it for minutes).
    """
    model = roles().get(role) or roles()["assistant"]
    if light:
        free = available_mb()
        if free is not None and free < needed_mb(model):
            raise ConnectionError(f"Not enough free memory for {model} right now "
                                  f"({free} MB free, about {needed_mb(model)} MB needed)")
    messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    body = {"model": model, "messages": messages, "stream": False}
    if light:
        body.update(keep_alive="30s", options={"num_thread": 2, "num_ctx": 2048})
    try:
        with _request("/api/chat", body, timeout=600) as resp:
            return json.load(resp)["message"]["content"]
    except (urllib.error.URLError, OSError, KeyError, ValueError) as exc:
        raise ConnectionError(f"Local model {model} unavailable: {exc}") from exc


def setup(ram_gb=None):
    """Pull the recommended set for this Pi and save the role assignment."""
    picks = recommended(ram_gb)
    for name in dict.fromkeys(picks.values()):
        print(f"Pulling {name}…", flush=True)
        last = [0]

        def progress(msg, last=last):
            if msg.get("total") and msg.get("completed"):
                pct = int(msg["completed"] * 100 / msg["total"])
                if pct >= last[0] + 10:
                    last[0] = pct
                    print(f"  {pct}%", flush=True)
        _pull(name, progress)
    save_settings({"ai": {"local_model": picks["assistant"],
                          "roles": {r: picks[r] for r in ROLES if r != "assistant"}}})
    print("Roles: " + ", ".join(f"{r}={m}" for r, m in picks.items()))


if __name__ == "__main__":
    if sys.argv[1:2] == ["setup"]:
        setup()
    else:
        for role, model in recommended().items():
            print(f"{role:10} {model}")
