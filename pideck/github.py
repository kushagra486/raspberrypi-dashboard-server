"""GitHub on the JARVIS screen: notifications, pull requests, Actions runs, commit
history, recent activity, repos and the sign-in settings.

Uses the GitHub CLI's own login (`gh auth login`), so no token ever passes through
PiDeck or the assistant. Almost everything is read-only. The few changes (re-run or
cancel a workflow run, mark notifications read, sign out, the git name and email)
are buttons on the Pi's own screen; JARVIS's tools can't reach them.
"""

import json
import re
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


REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}$")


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


def _repo(name):
    if not isinstance(name, str) or not REPO_RE.match(name):
        raise ValueError("Pick a repository like owner/name.")
    return name


def watched(limit=4):
    """The repos to show Actions and history for: chosen in settings, else the most recently pushed."""
    from .config import load_settings
    chosen = [r for r in (load_settings().get("github") or {}).get("repos") or [] if REPO_RE.match(str(r))]
    if chosen:
        return chosen[:8]
    return [r["name"] for r in repos(limit)]


def _when(iso):
    return iso or ""


def actions(repo_names=None, per_repo=5):
    runs = []
    for name in repo_names or watched():
        try:
            data = _api(f"repos/{_repo(name)}/actions/runs?per_page={per_repo}", ttl=60)
        except (RuntimeError, ValueError) as exc:
            if isinstance(exc, NotSignedIn):
                raise
            continue
        for r in (data or {}).get("workflow_runs", []):
            runs.append({"repo": name, "id": r["id"], "name": (r.get("name") or r.get("display_title") or "")[:80],
                         "title": (r.get("display_title") or "")[:120], "branch": (r.get("head_branch") or "")[:60],
                         "event": r.get("event"), "status": r.get("status"), "conclusion": r.get("conclusion"),
                         "number": r.get("run_number"), "when": _when(r.get("created_at")), "url": r.get("html_url")})
    runs.sort(key=lambda r: r["when"], reverse=True)
    return runs[:20]


def history(repo=None, limit=15):
    """Recent commits: one repo, or the newest across the watched repos."""
    names = [_repo(repo)] if repo else watched()
    out = []
    for name in names:
        try:
            items = _api(f"repos/{name}/commits?per_page={min(limit, 30)}", ttl=120)
        except (RuntimeError, ValueError) as exc:
            if isinstance(exc, NotSignedIn):
                raise
            continue
        for c in items or []:
            commit = c.get("commit") or {}
            author = (c.get("author") or {}).get("login") or (commit.get("author") or {}).get("name") or ""
            out.append({"repo": name, "sha": (c.get("sha") or "")[:7], "author": author[:40],
                        "message": (commit.get("message") or "").split("\n", 1)[0][:140],
                        "when": _when((commit.get("author") or {}).get("date")), "url": c.get("html_url")})
    out.sort(key=lambda c: c["when"], reverse=True)
    return out[:limit]


def _write(args):
    proc = subprocess.run([_gh(), *args], capture_output=True, text=True, timeout=30)
    with _lock:
        _cache.clear()
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout).strip()[-200:] or "GitHub refused that.")
    return proc.stdout


def run_action(repo, run_id, action):
    if action not in ("rerun", "rerun-failed", "cancel"):
        raise ValueError("Use rerun, rerun-failed or cancel.")
    if not isinstance(run_id, int) or run_id <= 0:
        raise ValueError("Pick a run from the list.")
    path = {"rerun": "rerun", "rerun-failed": "rerun-failed-jobs", "cancel": "cancel"}[action]
    _write(["api", "-X", "POST", f"repos/{_repo(repo)}/actions/runs/{run_id}/{path}"])
    return {"rerun": "Started the run again.", "rerun-failed": "Re-running the failed jobs.",
            "cancel": "Cancelling the run."}[action]


def mark_notifications_read():
    _write(["api", "-X", "PUT", "notifications", "-f", "read=true"])
    return "Marked all notifications as read."


def parse_auth_status(text):
    out = {"signed_in": "Logged in to" in text}
    for key, pattern in (("login", r"account (\S+)"), ("protocol", r"Git operations protocol: (\S+)"),
                         ("scopes", r"Token scopes: (.+)"), ("stored", r"\(([^)]+)\)")):
        m = re.search(pattern, text)
        if m:
            out[key] = m.group(1).strip().replace("'", "")
    if "stored" in out:
        out["stored"] = "system keyring" if "keyring" in out["stored"] else "a private file (only you can read it)"
    return out


def git_identity():
    def get(key):
        proc = subprocess.run(["git", "config", "--global", key], capture_output=True, text=True, timeout=5)
        return proc.stdout.strip()
    return {"name": get("user.name"), "email": get("user.email")} if shutil.which("git") else {}


def set_git_identity(name, email):
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or "\n" in name:
        raise ValueError("Enter your name for commits.")
    if not isinstance(email, str) or not EMAIL_RE.match(email.strip()):
        raise ValueError("Enter the email for commits.")
    for key, value in (("user.name", name.strip()), ("user.email", email.strip())):
        subprocess.run(["git", "config", "--global", key, value], check=True, timeout=5)
    return "Saved the name and email git puts on your commits."


def settings():
    proc = subprocess.run([_gh(), "auth", "status", "-h", "github.com"], capture_output=True, text=True, timeout=15)
    out = parse_auth_status(proc.stdout + proc.stderr)
    out["git"] = git_identity()
    from .config import load_settings
    out["prefs"] = load_settings().get("github") or {}
    try:
        out["available_repos"] = [r["name"] for r in repos(30)] if out["signed_in"] else []
    except (RuntimeError, ValueError):
        out["available_repos"] = []
    return out


def set_protocol(protocol):
    if protocol not in ("https", "ssh"):
        raise ValueError("Use https or ssh.")
    _write(["config", "set", "git_protocol", protocol, "-h", "github.com"])
    return f"Git will use {protocol} for GitHub."


def sign_out():
    _write(["auth", "logout", "-h", "github.com"])
    return "Signed out of GitHub on this Pi."


def widget():
    """The home screen's GitHub card: the latest Actions runs and commits."""
    try:
        account()
    except NotSignedIn as exc:
        return {"signed_in": False, "message": str(exc)}
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as exc:
        return {"signed_in": None, "message": str(exc)}
    out = {"signed_in": True}
    for key, fn in (("actions", actions), ("history", history)):
        try:
            out[key] = fn()
        except (RuntimeError, OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
            out[key] = None
            out.setdefault("problems", []).append(f"{key}: {exc}")
    return out


def overview():
    try:
        me = account()
    except NotSignedIn as exc:
        return {"signed_in": False, "message": str(exc)}
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as exc:
        return {"signed_in": None, "message": str(exc)}
    out = {"signed_in": True, "account": me}
    for key, fn in (("notifications", notifications), ("pull_requests", pull_requests),
                    ("actions", actions), ("history", history), ("activity", activity), ("repos", repos)):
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
