"""Every app installed on the Pi (from its .desktop files) and the web browsers.

The launcher's own catalog (catalog.json) is a short, curated list. This module
finds everything else: whatever shows up in the Pi menu, Flatpaks included, so
the assistant can open any of it by name.
"""

import configparser
import glob
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import urllib.parse
from pathlib import Path

HOME = Path.home()
XDG_DATA_HOME = Path(os.environ.get("XDG_DATA_HOME", HOME / ".local" / "share"))
DESKTOP_DIRS = [
    XDG_DATA_HOME / "applications",
    Path("/usr/local/share/applications"),
    Path("/usr/share/applications"),
    XDG_DATA_HOME / "flatpak" / "exports" / "share" / "applications",
    Path("/var/lib/flatpak/exports/share/applications"),
]
ICON_ROOTS = [
    Path("/usr/share/icons"), Path("/usr/share/pixmaps"), XDG_DATA_HOME / "icons",
    Path("/var/lib/flatpak/exports/share/icons"), XDG_DATA_HOME / "flatpak" / "exports" / "share" / "icons",
]
ICON_THEMES = ("PiXflat", "hicolor", "Adwaita", "Papirus")
ICON_SIZES = ("64x64", "48x48", "128x128", "256x256", "scalable", "32x32")
ICON_EXT = (".png", ".svg", ".xpm")
# Apps never offered: PiDeck itself and things that only make sense from a terminal.
SKIP_IDS = {"pideck"}
ID_RE = re.compile(r"^[A-Za-z0-9._+-]{1,200}$")
FIELD_CODE_RE = re.compile(r"^%[fFuUdDnNickvm]$")

CATEGORY_GROUPS = [
    ("Internet", {"Network", "WebBrowser", "Email", "Chat", "InstantMessaging"}),
    ("Media", {"AudioVideo", "Audio", "Video", "Player", "Music"}),
    ("Games", {"Game"}),
    ("Office", {"Office", "WordProcessor", "Spreadsheet", "Presentation"}),
    ("Graphics", {"Graphics", "Photography", "2DGraphics", "3DGraphics"}),
    ("Programming", {"Development", "IDE"}),
    ("Education", {"Education", "Science"}),
    ("System", {"System", "Settings", "Monitor", "TerminalEmulator", "PackageManager"}),
    ("Accessories", {"Utility", "Accessories", "TextEditor", "FileManager", "Archiving"}),
]

_lock = threading.Lock()
_cache = {"stamp": None, "apps": []}


# -- desktop entries -----------------------------------------------------

def _group(categories):
    cats = set(categories)
    for name, members in CATEGORY_GROUPS:
        if cats & members:
            return name
    return "Other"


def _truthy(value):
    return str(value).strip().lower() == "true"


def parse_desktop(path):
    """Read one .desktop file. Returns a dict, or None when it isn't a visible app."""
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str
    try:
        parser.read(path, encoding="utf-8")
    except (configparser.Error, UnicodeDecodeError, OSError):
        return None
    if not parser.has_section("Desktop Entry"):
        return None
    e = parser["Desktop Entry"]
    if e.get("Type", "Application") != "Application" or not e.get("Exec") or not e.get("Name"):
        return None
    if _truthy(e.get("NoDisplay")) or _truthy(e.get("Hidden")):
        return None
    try_exec = e.get("TryExec")
    if try_exec and not (shutil.which(try_exec) or os.access(try_exec, os.X_OK)):
        return None
    app_id = Path(path).name.removesuffix(".desktop")
    if app_id in SKIP_IDS or not ID_RE.match(app_id):
        return None
    categories = [c for c in e.get("Categories", "").split(";") if c]
    return {
        "id": app_id,
        "name": e.get("Name").strip()[:80],
        "comment": (e.get("Comment") or e.get("GenericName") or "").strip()[:160],
        "keywords": [k for k in e.get("Keywords", "").lower().split(";") if k][:20],
        "categories": categories,
        "group": _group(categories),
        "icon": (e.get("Icon") or "").strip(),
        "exec": e.get("Exec").strip(),
        "terminal": _truthy(e.get("Terminal")),
        "path": str(path),
        "flatpak": "flatpak" in str(path),
    }


def _stamp():
    out = []
    for d in DESKTOP_DIRS:
        try:
            out.append((str(d), d.stat().st_mtime_ns))
        except OSError:
            pass
    return tuple(out)


def all_apps():
    """Every visible app, first file wins (user entries override system ones)."""
    stamp = _stamp()
    with _lock:
        if _cache["stamp"] == stamp:
            return _cache["apps"]
    seen, apps = set(), []
    for d in DESKTOP_DIRS:
        for path in sorted(glob.glob(str(d / "*.desktop"))):
            app_id = Path(path).name.removesuffix(".desktop")
            if app_id in seen:
                continue
            seen.add(app_id)  # a hidden user entry also hides the system one
            entry = parse_desktop(path)
            if entry:
                apps.append(entry)
    apps.sort(key=lambda a: a["name"].lower())
    with _lock:
        _cache.update(stamp=stamp, apps=apps)
    return apps


def get(app_id):
    return next((a for a in all_apps() if a["id"] == app_id), None)


def public(app):
    return {k: app[k] for k in ("id", "name", "comment", "group", "flatpak")} | {"has_icon": bool(app["icon"])}


def _score(app, words):
    name = app["name"].lower()
    hay = " ".join([name, app["id"].lower(), app["comment"].lower(), " ".join(app["keywords"]),
                    " ".join(app["categories"]).lower()])
    phrase = " ".join(words)
    if name == phrase or app["id"].lower() == phrase:
        return 100
    if not all(w in hay for w in words):
        return 0
    score = 10
    if name.startswith(phrase):
        score += 50
    elif phrase in name:
        score += 30
    score += sum(5 for w in words if w in name)
    return score


def search(query, limit=10):
    words = [w for w in re.split(r"\s+", (query or "").lower().strip()) if w]
    if not words:
        return []
    scored = sorted(((s, a) for a in all_apps() if (s := _score(a, words))), key=lambda p: (-p[0], p[1]["name"]))
    return [a for _, a in scored[:limit]]


def best_match(query):
    found = search(query, 2)
    if not found:
        return None
    return found[0]


def command_for(app):
    """The Exec line as an argument list, with %f/%u-style field codes removed."""
    parts = []
    for token in shlex.split(app["exec"]):
        if FIELD_CODE_RE.match(token):
            continue
        parts.append(token.replace("%%", "%"))
    if app["terminal"]:
        term = next((t for t in ("x-terminal-emulator", "lxterminal", "foot") if shutil.which(t)), None)
        if term:
            parts = [term, "-e", *parts]
    return parts


def _spawn(command):
    subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def launch(app_id):
    app = get(app_id)
    if not app:
        return False, f"No installed app called '{app_id}'."
    try:
        if shutil.which("gtk-launch") and not app["terminal"]:
            _spawn(["gtk-launch", app["id"]])
        else:
            _spawn(command_for(app))
    except (OSError, ValueError) as exc:
        return False, f"Couldn't start {app['name']}: {exc}"
    return True, f"Opening {app['name']}."


# -- icons ---------------------------------------------------------------

_icon_cache = {}


def _under_roots(path):
    try:
        real = Path(path).resolve()
    except OSError:
        return False
    return any(real.is_relative_to(r.resolve()) for r in ICON_ROOTS if r.exists())


def icon_path(app_id):
    if app_id in _icon_cache:
        return _icon_cache[app_id]
    app = get(app_id)
    found = None
    name = app["icon"] if app else ""
    if name.startswith("/"):
        if Path(name).is_file() and _under_roots(name) and name.endswith(ICON_EXT):
            found = name
    elif name and "/" not in name:
        candidates = []
        for root in ICON_ROOTS:
            for theme in ICON_THEMES:
                for size in ICON_SIZES:
                    for ext in ICON_EXT[:2]:
                        candidates.append(root / theme / size / "apps" / f"{name}{ext}")
            for ext in ICON_EXT:
                candidates.append(root / f"{name}{ext}")
        found = next((str(c) for c in candidates if c.is_file()), None)
    _icon_cache[app_id] = found
    return found


# -- browsers ------------------------------------------------------------

BROWSERS = [
    {"id": "chromium", "name": "Chromium", "bins": ("chromium", "chromium-browser"),
     "bookmarks": HOME / ".config" / "chromium" / "Default" / "Bookmarks", "private": "--incognito"},
    {"id": "brave", "name": "Brave", "bins": ("brave-browser", "brave"),
     "bookmarks": HOME / ".config" / "BraveSoftware" / "Brave-Browser" / "Default" / "Bookmarks",
     "private": "--incognito"},
    {"id": "firefox", "name": "Firefox", "bins": ("firefox", "firefox-esr"),
     "places": HOME / ".mozilla" / "firefox", "private": "--private-window"},
]
SEARCH_ENGINES = {
    "google": "https://www.google.com/search?q={}",
    "duckduckgo": "https://duckduckgo.com/?q={}",
    "bing": "https://www.bing.com/search?q={}",
    "brave": "https://search.brave.com/search?q={}",
    "youtube": "https://www.youtube.com/results?search_query={}",
    "wikipedia": "https://en.wikipedia.org/w/index.php?search={}",
    "maps": "https://www.google.com/maps/search/{}",
    "images": "https://www.google.com/search?tbm=isch&q={}",
    "news": "https://news.google.com/search?q={}",
    "github": "https://github.com/search?q={}",
    "amazon": "https://www.amazon.com/s?k={}",
    "reddit": "https://www.reddit.com/search/?q={}",
}
URL_RE = re.compile(r"^https?://[^\s]{1,2000}$")


def _bin(browser):
    return next((shutil.which(b) for b in browser["bins"] if shutil.which(b)), None)


def default_browser():
    try:
        out = subprocess.run(["xdg-settings", "get", "default-web-browser"],
                             capture_output=True, text=True, timeout=5).stdout.lower()
    except (OSError, subprocess.SubprocessError):
        out = ""
    for b in BROWSERS:
        if b["id"] in out and _bin(b):
            return b["id"]
    return next((b["id"] for b in BROWSERS if _bin(b)), None)


def browsers():
    default = default_browser()
    return [{"id": b["id"], "name": b["name"], "default": b["id"] == default} for b in BROWSERS if _bin(b)]


def normalize_url(url):
    url = (url or "").strip()
    if url and "://" not in url and re.match(r"^[\w.-]+\.[a-z]{2,}(/\S*)?$", url, re.I):
        url = "https://" + url
    if not URL_RE.match(url):
        raise ValueError("Only http(s) links can be opened.")
    return url


def open_url(url, browser=None, mode="tab"):
    url = normalize_url(url)
    pick = browser or default_browser()
    b = next((x for x in BROWSERS if x["id"] == pick), None)
    exe = _bin(b) if b else None
    if b and not exe:
        raise ValueError(f"{b['name']} isn't installed. Installed: "
                         + ", ".join(x["name"] for x in browsers()))
    if not exe:
        _spawn(["xdg-open", url])
        return f"Opened {url}"
    args = [exe]
    if mode == "window":
        args.append("--new-window")
    elif mode == "private":
        args.append(b["private"])
    elif mode == "app" and b["id"] != "firefox":
        args.append(f"--app={url}")
        _spawn(args)
        return f"Opened {url} in {b['name']} (app window)"
    args.append(url)
    _spawn(args)
    return f"Opened {url} in {b['name']}"


def search_url(query, engine="google"):
    template = SEARCH_ENGINES.get(engine)
    if not template:
        raise ValueError(f"Unknown search engine. Use one of: {', '.join(SEARCH_ENGINES)}")
    return template.format(urllib.parse.quote_plus((query or "").strip()[:300]))


def web_search(query, engine="google", browser=None):
    if not (query or "").strip():
        raise ValueError("Nothing to search for.")
    return open_url(search_url(query, engine), browser)


def _chromium_bookmarks(path, source):
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return []
    out = []

    def walk(node, folder):
        if node.get("type") == "url" and URL_RE.match(node.get("url", "")):
            out.append({"title": node.get("name", "")[:120], "url": node["url"][:500],
                        "folder": folder, "browser": source})
        for child in node.get("children", []) or []:
            walk(child, node.get("name", folder) if node.get("type") == "folder" else folder)

    for root in (data.get("roots") or {}).values():
        if isinstance(root, dict):
            walk(root, root.get("name", ""))
    return out


def _firefox_bookmarks(base):
    out = []
    for places in glob.glob(str(Path(base) / "*" / "places.sqlite"))[:3]:
        # Firefox locks its database while running; read a copy.
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "places.sqlite"
            try:
                shutil.copy2(places, copy)
                con = sqlite3.connect(f"file:{copy}?mode=ro", uri=True)
                rows = con.execute(
                    "SELECT b.title, p.url FROM moz_bookmarks b JOIN moz_places p ON p.id = b.fk "
                    "WHERE b.type = 1 AND p.url LIKE 'http%' LIMIT 2000").fetchall()
                con.close()
            except (OSError, sqlite3.Error):
                continue
        out += [{"title": (t or "")[:120], "url": u[:500], "folder": "", "browser": "firefox"} for t, u in rows]
    return out


def bookmarks(query="", limit=20):
    items = []
    for b in BROWSERS:
        if b.get("bookmarks"):
            items += _chromium_bookmarks(b["bookmarks"], b["id"])
        if b.get("places"):
            items += _firefox_bookmarks(b["places"])
    words = [w for w in (query or "").lower().split() if w]
    if words:
        items = [i for i in items if all(w in (i["title"] + " " + i["url"]).lower() for w in words)]
    seen, unique = set(), []
    for i in items:
        if i["url"] not in seen:
            seen.add(i["url"])
            unique.append(i)
    return unique[:limit]
