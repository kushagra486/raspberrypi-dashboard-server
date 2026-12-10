"""Cloudflare on JARVIS OS: the account, its Workers, and Workers AI as a free AI for JARVIS.

The Pi signs in with Cloudflare's own tool, wrangler (`wrangler login`, approved in the
browser), the same way GitHub uses the GitHub CLI. PiDeck never stores the sign-in: when it
needs to call Cloudflare it asks wrangler for the current token (wrangler refreshes it), and
the token never reaches the launcher page or the assistant.

Wrangler lives in ~/.local/share/pideck/wrangler (scripts/install-wrangler.sh), or on PATH.
"""

import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from .config import load_settings, save_settings

API = "https://api.cloudflare.com/client/v4/"
LOCAL_WRANGLER = Path.home() / ".local" / "share" / "pideck" / "wrangler" / "node_modules" / ".bin" / "wrangler"
ACCOUNT_RE = re.compile(r"^[0-9a-f]{32}$")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
NOVA_WORKER = "andorid-ai-standby"     # the NØVA app's AI proxy (its /v1/health is public)
DASHBOARD = "https://dash.cloudflare.com/"

_lock = threading.Lock()
_cache = {}


class NotSignedIn(RuntimeError):
    pass


def wrangler_path():
    if LOCAL_WRANGLER.exists():
        return str(LOCAL_WRANGLER)
    return shutil.which("wrangler")


def _env():
    # No usage reports and no colour codes. stdin is closed, so it never waits on a prompt.
    return {**os.environ, "WRANGLER_SEND_METRICS": "false", "NO_COLOR": "1"}


def _wrangler(*args, timeout=60):
    exe = wrangler_path()
    if not exe:
        raise RuntimeError("Wrangler isn't installed. Run scripts/install-wrangler.sh on the Pi.")
    return subprocess.run([exe, *args], capture_output=True, text=True, timeout=timeout, env=_env(),
                          cwd=str(Path.home()), stdin=subprocess.DEVNULL)


def _cached(key, ttl, fn):
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    value = fn()
    with _lock:
        _cache[key] = (time.time(), value)
    return value


def forget_cache():
    with _lock:
        _cache.clear()


def parse_whoami(text):
    """`wrangler whoami --json` -> {email, accounts: [{id, name}]}; tolerant of small format changes."""
    data = json.loads(text)
    if data.get("loggedIn") is False:
        raise NotSignedIn("Cloudflare isn't signed in on this Pi. Use Sign in on the Cloudflare panel.")
    accounts = data.get("accounts") or []
    out = []
    for a in accounts:
        aid = a.get("id") or a.get("account_id")
        if aid and ACCOUNT_RE.match(aid):
            out.append({"id": aid, "name": (a.get("name") or a.get("account_name") or aid)[:80]})
    return {"email": data.get("email") or (data.get("user") or {}).get("email"),
            "auth": data.get("authType") or data.get("auth_type") or "", "accounts": out}


def parse_token(text):
    """`wrangler auth token --json` -> the token ({"type": "oauth"|"api_token", "token": ...})."""
    try:
        data = json.loads(text[text.find("{"):])
    except ValueError:
        return None
    value = data.get("token") if isinstance(data, dict) else None
    return value if isinstance(value, str) and len(value) >= 20 else None


def whoami():
    def run():
        proc = _wrangler("whoami", "--json", timeout=45)
        start = proc.stdout.find("{")
        if start < 0:
            raise NotSignedIn("Cloudflare isn't signed in on this Pi. Use Sign in on the Cloudflare panel.")
        return parse_whoami(proc.stdout[start:])
    return _cached("whoami", 300, run)


def account_id():
    """The account JARVIS uses: the one picked in the panel, else the first one."""
    chosen = (load_settings().get("cloudflare") or {}).get("account_id") or ""
    if ACCOUNT_RE.match(chosen):
        return chosen
    accounts = whoami()["accounts"]
    if not accounts:
        raise RuntimeError("This Cloudflare login has no accounts.")
    save_settings({"cloudflare": {"account_id": accounts[0]["id"]}})
    return accounts[0]["id"]


def signed_in_quick():
    """Cheap check for the AI router: a remembered account and wrangler present. No process started."""
    chosen = (load_settings().get("cloudflare") or {}).get("account_id") or ""
    return bool(ACCOUNT_RE.match(chosen) and wrangler_path() and (load_settings().get("cloudflare") or {}).get("signed_in"))


def token():
    """The current API token from wrangler (it refreshes an expired one). Kept in memory for 10 minutes."""
    def run():
        proc = _wrangler("auth", "token", "--json", timeout=45)
        if proc.returncode != 0:
            raise NotSignedIn("Cloudflare isn't signed in on this Pi.")
        value = parse_token(proc.stdout)
        if not value:
            raise NotSignedIn("Wrangler didn't return a token.")
        return value
    return _cached("token", 600, run)


def _api(path, ttl=60):
    def run():
        req = urllib.request.Request(API + path, headers={"Authorization": f"Bearer {token()}", "User-Agent": "PiDeck"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.load(resp)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                forget_cache()
                raise RuntimeError("Cloudflare refused that (the sign-in may lack this permission).") from exc
            raise RuntimeError(f"Cloudflare answered HTTP {exc.code}.") from exc
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise RuntimeError(f"Couldn't reach Cloudflare: {exc}") from exc
        if not data.get("success", True):
            raise RuntimeError("; ".join(e.get("message", "") for e in data.get("errors", []))[:200] or "Cloudflare said no.")
        return data.get("result")
    return _cached("api:" + path, ttl, run)


def _health(url):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "PiDeck"}), timeout=8) as resp:
            body = json.load(resp)
        return {"ok": True, "detail": ", ".join(f"{k}: {v}" for k, v in body.items()
                                                if isinstance(v, (str, int, bool)))[:160]}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {"ok": False, "detail": str(exc)[:120]}


def workers():
    acct = account_id()
    scripts = _api(f"accounts/{acct}/workers/scripts") or []
    try:
        sub = (_api(f"accounts/{acct}/workers/subdomain", ttl=3600) or {}).get("subdomain")
    except RuntimeError:
        sub = None
    out = []
    for s in scripts[:20]:
        name = s.get("id") or ""
        if not NAME_RE.match(name):
            continue
        url = f"https://{name}.{sub}.workers.dev" if sub else None
        item = {"name": name, "modified": s.get("modified_on"), "created": s.get("created_on"), "url": url,
                "dashboard": f"{DASHBOARD}{acct}/workers/services/view/{name}/production",
                "nova": name == NOVA_WORKER}
        if item["nova"] and url:
            item["health"] = _cached("health:" + url, 120, lambda u=url: _health(u + "/v1/health"))
        out.append(item)
    out.sort(key=lambda w: w["modified"] or "", reverse=True)
    out.sort(key=lambda w: not w["nova"])          # NØVA's Worker first, then newest
    return {"subdomain": sub, "items": out}


def overview():
    out = {"installed": bool(wrangler_path()), "signed_in": False, "dashboard": DASHBOARD}
    if not out["installed"]:
        out["message"] = "Wrangler isn't installed on this Pi yet (scripts/install-wrangler.sh)."
        return out
    try:
        me = whoami()
    except NotSignedIn as exc:
        save_settings({"cloudflare": {"signed_in": False}})
        out["message"] = str(exc)
        return out
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as exc:
        out["message"] = str(exc)
        return out
    out.update(signed_in=True, email=me["email"], accounts=me["accounts"])
    try:
        out["account"] = account_id()
        save_settings({"cloudflare": {"signed_in": True}})
        out["workers"] = workers()
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as exc:
        out.setdefault("problems", []).append(str(exc))
    out["dashboard"] = f"{DASHBOARD}{out.get('account', '')}"
    return out


def choose_account(aid):
    if not isinstance(aid, str) or aid not in {a["id"] for a in whoami()["accounts"]}:
        raise ValueError("Pick one of your accounts.")
    save_settings({"cloudflare": {"account_id": aid}})
    forget_cache()
    return "JARVIS now uses this Cloudflare account."


def sign_in():
    """Open a terminal running `wrangler login`. Cloudflare's page opens in the Pi's browser; press Allow."""
    exe = wrangler_path()
    if not exe:
        raise RuntimeError("Wrangler isn't installed. Run scripts/install-wrangler.sh on the Pi.")
    term = next((t for t in ("x-terminal-emulator", "lxterminal", "foot") if shutil.which(t)), None)
    if not term:
        raise RuntimeError("No terminal app found to run the sign-in.")
    subprocess.Popen([term, "-e", "sh", "-c",
                      f'"{exe}" login; echo; echo "Done. You can close this window."; sleep 20'],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, env=_env())
    forget_cache()
    return "Opened Cloudflare sign-in: approve it in the browser that opens on the Pi."


def sign_out():
    proc = _wrangler("logout", timeout=30)
    forget_cache()
    save_settings({"cloudflare": {"signed_in": False}})
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout).strip()[-200:] or "Couldn't sign out.")
    return "Signed out of Cloudflare on this Pi."
