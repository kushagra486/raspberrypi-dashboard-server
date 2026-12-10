"""How fast each AI answers, so spoken and quick questions go to the fastest.

Every answer JARVIS gets is timed (record) and failures are counted (failed).
A rolling average per backend becomes an estimate the router sorts by: for
spoken questions the whole chain is ranked by expected response time, and for
other tasks a backend that has turned slow or keeps failing drops behind the
others. probe() sends a five-token "Reply with OK." to every keyed cloud
provider to refresh the numbers; PiDeck does that shortly after it starts
and then every 30 minutes (a few dozen tiny requests a day, well inside the
free tiers). The local model is timed only on real questions, so a probe
never loads it into the Pi's memory. Numbers are kept in
~/.config/pideck/ai-speed.json.
"""

import json
import threading
import time

from . import config

ALPHA = 0.3                    # weight of the newest measurement
DEFAULT_MS = {"claude": 4000, "local": 9000}
CLOUD_DEFAULT_MS = 2500        # a cloud provider never timed yet
SLOW_MS = 10_000               # slower than this drops behind for every task
PROBE_EVERY = 30 * 60

_lock = threading.Lock()
_stats = None
_last_save = [0.0]


def _file():
    return config.CONFIG_DIR / "ai-speed.json"


def _load():
    global _stats
    if _stats is None:
        try:
            data = json.loads(_file().read_text())
            _stats = {k: v for k, v in data.items() if isinstance(v, dict) and isinstance(v.get("ms"), (int, float))}
        except (OSError, ValueError):
            _stats = {}
    return _stats


def _save(force=False):
    now = time.time()
    if not force and now - _last_save[0] < 60:
        return
    _last_save[0] = now
    try:
        _file().parent.mkdir(parents=True, exist_ok=True)
        _file().write_text(json.dumps(_stats))
    except OSError:
        pass


def record(name, ms):
    """A successful answer from `name` that took `ms` milliseconds."""
    with _lock:
        stats = _load()
        s = stats.get(name)
        if s:
            s["ms"] = round(s["ms"] * (1 - ALPHA) + ms * ALPHA)
            s["n"] += 1
        else:
            stats[name] = s = {"ms": round(ms), "n": 1}
        s["fails"], s["last_ms"], s["at"] = 0, round(ms), time.time()
        _save()


def failed(name):
    with _lock:
        s = _load().setdefault(name, {"ms": DEFAULT_MS.get(name, CLOUD_DEFAULT_MS), "n": 0})
        s["fails"] = s.get("fails", 0) + 1
        s["at"] = time.time()
        _save()


def estimate(name):
    """Expected response time in ms. Each recent failure in a row counts as half as slow again."""
    with _lock:
        s = _load().get(name)
        if not s:
            return DEFAULT_MS.get(name, CLOUD_DEFAULT_MS)
        return s["ms"] * (1 + 0.5 * min(s.get("fails", 0), 6))


def snapshot():
    with _lock:
        return {k: dict(v) for k, v in _load().items()}


def reset():
    global _stats
    with _lock:
        _stats = {}
        _save(force=True)


def probe(names=None):
    """Time a tiny request on each keyed cloud provider (in parallel). Returns {name: ms or error}."""
    from . import providers
    names = [n for n in (names or providers.PROVIDERS) if n in providers.PROVIDERS and providers.has_key(n)]
    out = {}

    def one(name):
        start = time.monotonic()
        try:
            providers.test(name)
        except providers.ProviderError as exc:
            failed(name)
            out[name] = exc.reason
            return
        ms = (time.monotonic() - start) * 1000
        record(name, ms)
        out[name] = round(ms)

    threads = [threading.Thread(target=one, args=(n,), daemon=True) for n in names]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=40)
    with _lock:
        _save(force=True)
    return out


def start_probing():
    """Probe soon after start-up, then every 30 minutes, while some cloud provider has a key."""
    def loop():
        time.sleep(20)
        while True:
            try:
                probe()
            except Exception:  # noqa: BLE001 - a probe must never stop the loop
                pass
            time.sleep(PROBE_EVERY)
    threading.Thread(target=loop, daemon=True, name="ai-speed").start()
