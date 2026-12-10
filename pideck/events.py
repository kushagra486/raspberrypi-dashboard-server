"""A tiny publish/subscribe bus. The launcher listens on /api/events (server-sent events)."""

import queue
import threading

_subscribers = []
_lock = threading.Lock()


def subscribe():
    q = queue.Queue(maxsize=100)
    with _lock:
        _subscribers.append(q)
    return q


def unsubscribe(q):
    with _lock:
        if q in _subscribers:
            _subscribers.remove(q)


def publish(event):
    with _lock:
        subs = list(_subscribers)
    for q in subs:
        try:
            q.put_nowait(event)
        except queue.Full:
            pass


def listeners():
    """How many screens (launcher pages) are listening right now."""
    with _lock:
        return len(_subscribers)
