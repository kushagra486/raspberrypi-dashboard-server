"""How much of each AI provider's daily allowance JARVIS has used today.

Every answer JARVIS gets from a provider is counted here (requests and tokens, per
provider, per day), and kept for a week in ~/.config/pideck/usage.json. No question
or answer text is stored: only counts.

Daily limits come from, best first:
  1. what the provider itself reports (Groq sends its requests-per-day limit and what
     is left with every answer; OpenRouter says whether the key is on the free tier),
  2. a limit set in Customize > AI (settings ai.daily_limits),
  3. the provider's published free-tier allowance below.
Free tiers change every few months, so these are a guide, not a promise.
"""

import datetime as dt
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

from .config import CONFIG_DIR, load_settings

USAGE_FILE = CONFIG_DIR / "usage.json"
KEEP_DAYS = 7

# Published free-tier allowances. requests/tokens per day; None means no daily cap.
# "reset" is the time zone whose midnight starts the provider's new day.
LIMITS = {
    "gemini": {"requests": 250, "tokens": None, "reset": "America/Los_Angeles",
               "note": "Free tier: about 250 requests a day for Flash models."},
    "groq": {"requests": 1000, "tokens": 200000, "reset": "UTC",
             "note": "Free tier: about 1,000 requests a day; Groq reports the exact figure."},
    "openrouter": {"requests": 50, "tokens": None, "reset": "UTC",
                   "note": "Free models: 50 requests a day, or 1,000 once the account has bought $10 of credit."},
    "mistral": {"requests": None, "tokens": None, "reset": "UTC",
                "note": "Experiment plan: no daily cap, about 1 request a second."},
    "nvidia": {"requests": None, "tokens": None, "reset": "UTC",
               "note": "Developer access: no daily cap, about 40 requests a minute."},
    "cloudflare": {"requests": None, "tokens": None, "reset": "UTC",
                   "note": "10,000 neurons a day (a few hundred answers, depending on length)."},
    "claude": {"requests": None, "tokens": None, "reset": "UTC",
               "note": "Pay as you go: no daily cap, billed per token."},
    "local": {"requests": None, "tokens": None, "reset": None,
              "note": "Runs on this Pi: unlimited and free."},
}
NAMES = {"claude": "Claude", "local": "Local model (Ollama)"}

_lock = threading.Lock()
_live = {}          # provider -> {"limit": n, "remaining": n, "reset_in": s, "at": t} reported by the provider
_limited = {}       # provider -> time it last said "rate limit reached"
_openrouter = {"at": 0, "free": None}


def _day(provider, now=None):
    zone = LIMITS.get(provider, {}).get("reset")
    now = now or dt.datetime.now(dt.timezone.utc)
    return (now.astimezone(ZoneInfo(zone)) if zone else now.astimezone()).date().isoformat()


def seconds_to_reset(provider, now=None):
    zone = LIMITS.get(provider, {}).get("reset")
    if not zone:
        return None
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(ZoneInfo(zone))
    midnight = dt.datetime.combine(now.date() + dt.timedelta(days=1), dt.time(), now.tzinfo)
    return int((midnight - now).total_seconds())


def _load():
    try:
        data = json.loads(USAGE_FILE.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = USAGE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, separators=(",", ":")))
    os.replace(tmp, USAGE_FILE)


def _duration(text):
    """Groq's reset header: '2m59.56s', '7.66s' or '1h2m3s' -> seconds."""
    total = 0.0
    for value, unit in re.findall(r"([\d.]+)(ms|h|m|s)", text or ""):
        total += float(value) * {"h": 3600, "m": 60, "s": 1, "ms": 0.001}[unit]
    return int(total) if total else None


def read_headers(provider, headers):
    """Keep a provider's own daily-limit figures from its response headers."""
    if not headers:
        return
    get = lambda name: headers.get(name) if hasattr(headers, "get") else None  # noqa: E731
    limit = remaining = reset = None
    if provider == "groq":     # Groq's "requests" headers are per day
        limit, remaining = get("x-ratelimit-limit-requests"), get("x-ratelimit-remaining-requests")
        reset = _duration(get("x-ratelimit-reset-requests"))
    else:
        limit = get("x-ratelimit-limit-requests-day") or get("x-ratelimit-limit-requests-1d")
        remaining = get("x-ratelimit-remaining-requests-day") or get("x-ratelimit-remaining-requests-1d")
    try:
        if limit is not None and remaining is not None:
            with _lock:
                _live[provider] = {"limit": int(limit), "remaining": int(remaining), "reset_in": reset,
                                   "at": time.time()}
    except ValueError:
        pass


def record(provider, tokens=0, headers=None, limited=False):
    """Count one request to `provider` (tokens: prompt plus answer, when the provider says)."""
    if provider not in LIMITS:
        return
    read_headers(provider, headers)
    with _lock:
        if limited:
            _limited[provider] = time.time()
        data = _load()
        day = data.setdefault(_day(provider), {})
        entry = day.setdefault(provider, {"requests": 0, "tokens": 0, "limited": 0})
        if limited:
            entry["limited"] = entry.get("limited", 0) + 1
        else:
            entry["requests"] += 1
            entry["tokens"] += max(0, int(tokens or 0))
        for old in sorted(data)[:-KEEP_DAYS]:
            del data[old]
        try:
            _save(data)
        except OSError:
            pass


def _openrouter_free():
    """Ask OpenRouter whether this key is on the free tier (50 a day) or has credit (1,000 a day)."""
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        return None
    with _lock:
        if time.time() - _openrouter["at"] < 600:
            return _openrouter["free"]
        _openrouter["at"] = time.time()
    req = urllib.request.Request("https://openrouter.ai/api/v1/key",
                                 headers={"Authorization": f"Bearer {key}", "User-Agent": "PiDeck"})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            free = json.load(resp).get("data", {}).get("is_free_tier")
    except (urllib.error.URLError, OSError, ValueError, AttributeError):
        free = None
    with _lock:
        _openrouter["free"] = free
    return free


def summary(providers_status=(), fetch_live=True):
    """One row per provider that has a key, is in use, or was used today."""
    custom = load_settings()["ai"].get("daily_limits") or {}
    data = _load()
    days = sorted(data)[-KEEP_DAYS:]
    status = {p["id"]: p for p in providers_status}
    rows = []
    for pid, base in LIMITS.items():
        st = status.get(pid, {})
        today = data.get(_day(pid), {}).get(pid, {})
        used = today.get("requests", 0)
        if not (st.get("has_key") or used or (pid in ("claude", "local") and st.get("in_chain"))):
            continue
        limit, source = base["requests"], "published"
        if pid == "openrouter" and fetch_live:
            free = _openrouter_free()
            if free is False:
                limit = 1000
        if isinstance(custom.get(pid), int) and custom[pid] > 0:
            limit, source = custom[pid], "yours"
        reset = seconds_to_reset(pid)
        with _lock:
            live = dict(_live.get(pid) or {})
            limited_at = _limited.get(pid, 0)
        left = None
        if live and time.time() - live["at"] < 6 * 3600:
            limit, left, source = live["limit"], live["remaining"], "live"
            reset = live.get("reset_in") or reset
        elif limit:
            left = max(0, limit - used)
        rows.append({
            "id": pid, "name": st.get("name") or NAMES.get(pid, pid), "requests": used,
            "tokens": today.get("tokens", 0), "token_limit": base.get("tokens"),
            "limit": limit, "left": left, "source": source,
            "percent": None if not limit else min(100, round(100 * (limit - left) / limit)) if left is not None else None,
            "reset_in": reset, "note": base["note"],
            "rate_limited": bool(limited_at and time.time() - limited_at < 3600) or bool(st.get("cooling_down")),
            "week": [data.get(d, {}).get(pid, {}).get("requests", 0) for d in days],
            "has_key": bool(st.get("has_key", pid == "local")),
        })
    rows.sort(key=lambda r: (r["limit"] is None, -(r["percent"] or 0), r["name"]))
    return {"providers": rows, "days": days,
            "total_requests": sum(r["requests"] for r in rows), "total_tokens": sum(r["tokens"] for r in rows)}
