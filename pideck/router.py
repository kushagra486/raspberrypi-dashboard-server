"""Which AI answers which question, and a log of who answered.

classify() looks at the question (no model involved, it's a few word
patterns) and names a task. order() then sorts the cloud providers so the
ones best at that task come first: quick questions go to the fastest,
code to the strongest coder, long reasoning to the biggest free models.
Claude and the local model keep their place at the end of the chain.

The log holds the last few dozen routes (question shortened, task, model,
how long it took, which providers were skipped and why) for the launcher's
AI Router panel and the phone. Questions stay on the Pi.
"""

import collections
import itertools
import re
import threading
import time

from . import events
from .speed import SLOW_MS

TASKS = {
    "quick": "Quick answer",
    "code": "Code",
    "reasoning": "Reasoning",
    "writing": "Writing",
    "system": "Pi and system",
    "general": "General",
    "voice": "Spoken answer",
}

# Best first. Providers missing a key are skipped later.
PREFER = {
    "quick": ["groq", "cloudflare", "gemini", "mistral", "nvidia", "openrouter"],
    "code": ["nvidia", "openrouter", "groq", "gemini", "mistral", "cloudflare"],
    "reasoning": ["openrouter", "nvidia", "gemini", "groq", "mistral", "cloudflare"],
    "writing": ["gemini", "mistral", "openrouter", "nvidia", "groq", "cloudflare"],
    # Tool-heavy chats about the Pi: the provider with the full tool set first.
    "system": ["gemini", "groq", "nvidia", "mistral", "openrouter", "cloudflare"],
    "general": ["gemini", "groq", "nvidia", "openrouter", "mistral", "cloudflare"],
    # Spoken questions: fastest first. Measured speed (speed.py) decides; this is the tie-break.
    "voice": ["groq", "cloudflare", "gemini", "mistral", "nvidia", "openrouter"],
}

# Tasks where measured speed matters more than which model is best at the topic.
FAST_TASKS = {"quick", "voice"}

_RULES = [
    ("code", r"\b(code|script|python|javascript|bash|function|regex|bug|compile|stack ?trace|"
             r"sql|json|yaml|dockerfile|kotlin|java|c\+\+|refactor|debug)\b"),
    ("system", r"\b(pi|raspberry|cpu|ram|memory|disk|storage|temperature|temp|service|container|"
               r"docker|update|upgrade|clean ?up|reboot|restart|wifi|wi-fi|volume|brightness|display|"
               r"open|launch|close|install|logs?|process)\b"),
    ("reasoning", r"\b(why|explain|compare|analy[sz]e|pros and cons|plan|strategy|prove|"
                  r"step by step|calculate|reason|difference between|should i)\b"),
    ("writing", r"\b(write|draft|email|letter|essay|poem|story|summari[sz]e|rewrite|translate|caption)\b"),
]


def classify(text):
    """(task, why) for a question. Pure."""
    t = text.lower()
    for task, pattern in _RULES:
        m = re.search(pattern, t)
        if m:
            return task, f'mentions "{m.group(0)}"'
    if len(t.split()) <= 8:
        return "quick", "short question"
    return "general", "no special topic"


def order(chain, task, estimate=None):
    """The chain sorted for this task. Pure.

    Without `estimate` (name -> expected ms): cloud providers are sorted by how good they are
    at the task, and Claude and local keep their slots. With it, response times count too:
    for spoken answers the whole chain goes fastest first; for quick ones the cloud providers
    do; for every other task a provider that has turned slow or keeps failing moves behind
    the others.
    """
    prefer = PREFER.get(task, PREFER["general"])
    if estimate and task == "voice":
        return sorted(chain, key=lambda c: (estimate(c), prefer.index(c) if c in prefer else len(prefer)))
    clouds = [c for c in chain if c in prefer]
    if estimate and task in FAST_TASKS:
        key = lambda c: (estimate(c), prefer.index(c))          # noqa: E731
    elif estimate:
        key = lambda c: (estimate(c) > SLOW_MS, prefer.index(c))  # noqa: E731
    else:
        key = prefer.index
    ranked = iter(sorted(clouds, key=key))
    return [next(ranked) if c in prefer else c for c in chain]


# -- route log ----------------------------------------------------------------

_log = collections.deque(maxlen=40)
_ids = itertools.count(1)
_lock = threading.Lock()


def start(question, task, why, backend, model):
    """Record that `backend` is now answering. Returns the route id."""
    route = {"id": next(_ids), "question": question.strip()[:140], "task": task,
             "task_label": TASKS.get(task, task), "why": why, "backend": backend, "model": model,
             "started": time.time(), "ms": None, "status": "answering", "skipped": []}
    with _lock:
        _log.appendleft(route)
    events.publish({"type": "route", "route": dict(route)})
    return route["id"]


def switched(route_id, failed, reason, backend, model):
    """The answering backend failed and another took over."""
    with _lock:
        route = next((r for r in _log if r["id"] == route_id), None)
        if not route:
            return
        route["skipped"].append({"backend": failed, "reason": reason[:120]})
        route["backend"], route["model"] = backend, model
        snapshot = dict(route)
    events.publish({"type": "route", "route": snapshot})


def waiting(route_id, is_waiting=True):
    """The answer is paused on an approval card (or resumed after it)."""
    with _lock:
        route = next((r for r in _log if r["id"] == route_id), None)
        if not route or route["status"] not in ("answering", "waiting for approval"):
            return
        route["status"] = "waiting for approval" if is_waiting else "answering"
        snapshot = dict(route)
    events.publish({"type": "route", "route": snapshot})


def finish(route_id, status="answered"):
    with _lock:
        route = next((r for r in _log if r["id"] == route_id), None)
        if not route or route["status"] not in ("answering", "waiting for approval"):
            return
        route["status"] = status
        route["ms"] = int((time.time() - route["started"]) * 1000)
        snapshot = dict(route)
    events.publish({"type": "route", "route": snapshot})


def clear():
    with _lock:
        _log.clear()


def recent(limit=20):
    with _lock:
        return [dict(r, skipped=list(r["skipped"])) for r in list(_log)[:limit]]


def current():
    """The route being answered right now, if any."""
    with _lock:
        # A route still "answering" after five minutes was abandoned (the Pi restarted, a crash).
        live = next((r for r in _log if r["status"] == "answering" and time.time() - r["started"] < 300), None)
        return dict(live) if live else None
