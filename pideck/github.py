"""GitHub on the JARVIS screen: notifications, pull requests, recent activity and repos.

Uses the GitHub CLI's own login (`gh auth login`), so no token ever passes through
PiDeck or the assistant. Read-only: nothing here changes anything on GitHub.
"""

import json
import shutil
import subprocess
import threading
import time

CACHE_SECONDS = 90
_cache = {}
_lock = threading.Lock()


class NotSignedIn(RuntimeError):
    pass


def _gh():
    exe = shutil.which("gh")
    if not exe:
        raise RuntimeError("The GitHub CLI isn't installed (sudo apt install gh).")
    return exe


def _api(path, ttl=CACHE_SECONDS):
    with _lock:
        hit = _cache.get(path)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    proc = subprocess.run([_gh(), "api", "-H", "Accept: application/vnd.github+json", path],
                          capture_output=True, text=True, timeout=20)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()
        if "401" in err or "auth login" in err or "Bad credentials" in err:
            raise NotSignedIn("GitHub isn't signed in on this Pi. Use Sign in on the GitHub panel.")
        raise RuntimeError(err[-200:] or "GitHub didn't answer.")
    data = json.loads(proc.stdout or "null")
    with _lock:
        _cache[path] = (time.time(), data)
    return data


def _html_url(api_url):
    """Turn an API URL from a notification into the page a person would open."""
    if not api_url:
        return "https://github.com/notifications"
    url = api_url.replace("https://api.github.com/repos/", "https://github.com/")
    return url.replace("/pulls/", "/pull/").replace("/commits/", "/commit/")


def account():
    me = _api("user", ttl=600)
    return {"login": me.get("login"), "name": me.get("name") or me.get("login"),
            "avatar": me.get("avatar_url"), "url": me.get("html_url")}


def notifications(limit=20):
    items = _api(f"notifications?per_page={min(limit, 50)}")
    return [{"repo": n["repository"]["full_name"], "title": (n["subject"].get("title") or "")[:160],
             "type": n["subject"].get("type"), "reason": n.get("reason"), "updated": n.get("updated_at"),
             "unread": n.get("unread", True), "url": _html_url(n["subject"].get("url"))} for n in items or []]


def pull_requests():
    def pick(query):
        found = _api(f"search/issues?per_page=15&q={query}")
        return [{"repo": i["repository_url"].rsplit("/repos/", 1)[-1], "title": i["title"][:160],
                 "number": i["number"], "url": i["html_url"], "updated": i["updated_at"],
                 "draft": bool(i.get("draft"))} for i in (found or {}).get("items", [])]
    return {"mine": pick("is:open+is:pr+author:@me+archived:false"),
            "review_requested": pick("is:open+is:pr+review-requested:@me+archived:false")}


EVENT_WORDS = {
    "PushEvent": "pushed to", "PullRequestEvent": "pull request in", "IssuesEvent": "issue in",
    "IssueCommentEvent": "commented in", "CreateEvent": "created", "DeleteEvent": "deleted a branch in",
    "WatchEvent": "starred", "ForkEvent": "forked", "ReleaseEvent": "released", "PullRequestReviewEvent": "reviewed in",
    "PullRequestReviewCommentEvent": "review comment in",
}


def activity(limit=15):
    login = account()["login"]
    events = _api(f"users/{login}/events?per_page={min(limit, 30)}")
    out = []
    for e in events or []:
        payload = e.get("payload") or {}
        detail = ""
        if e["type"] == "PushEvent":
            n = payload.get("size") or len(payload.get("commits") or [])
            detail = f"{n} commit{'s' if n != 1 else ''} to {str(payload.get('ref', '')).removeprefix('refs/heads/')}"
        elif e["type"] in ("PullRequestEvent", "IssuesEvent"):
            item = payload.get("pull_request") or payload.get("issue") or {}
            detail = f"{payload.get('action', '')} #{item.get('number', '')} {item.get('title', '')}"[:160]
        out.append({"what": EVENT_WORDS.get(e["type"], e["type"].removesuffix("Event").lower()),
                    "repo": e["repo"]["name"], "detail": detail, "when": e.get("created_at")})
    return out


def repos(limit=10):
    items = _api(f"user/repos?sort=pushed&per_page={min(limit, 30)}")
    return [{"name": r["full_name"], "private": r["private"], "pushed": r.get("pushed_at"),
             "open_issues": r.get("open_issues_count", 0), "url": r["html_url"]} for r in items or []]


def overview():
    try:
        me = account()
    except NotSignedIn as exc:
        return {"signed_in": False, "message": str(exc)}
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as exc:
        return {"signed_in": None, "message": str(exc)}
    out = {"signed_in": True, "account": me}
    for key, fn in (("notifications", notifications), ("pull_requests", pull_requests),
                    ("activity", activity), ("repos", repos)):
        try:
            out[key] = fn()
        except (RuntimeError, OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
            out[key] = None
            out.setdefault("problems", []).append(f"{key}: {exc}")
    return out


def sign_in():
    """Open a terminal running GitHub's own browser sign-in. The user finishes it in Brave."""
    exe = _gh()
    term = next((t for t in ("x-terminal-emulator", "lxterminal", "foot") if shutil.which(t)), None)
    if not term:
        raise RuntimeError("No terminal app found to run the sign-in.")
    subprocess.Popen([term, "-e", "sh", "-c",
                      f'{exe} auth login -h github.com -p https -w; echo; echo "Done. You can close this window."; sleep 30'],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    with _lock:
        _cache.clear()
    return "Opened GitHub sign-in in a terminal: copy the code it shows, then approve it in the browser."
