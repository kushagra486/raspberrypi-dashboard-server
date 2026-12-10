"""Storage manager: drives, a file index, projects, cleanup and sorting.

Ideas borrowed from desktop tools:
  ncdu / Baobab / WinDirStat  where the space goes, by folder and by type
  BleachBit                   caches and trash
  czkawka / fdupes            duplicates, empty folders, broken links, big files
  kondo / npkill              build output in old projects (node_modules, target, .venv…)
  Stacer                      what installed software and the system use
  organize / Hazel            rules that sort loose files into folders

Nothing is deleted outright: personal files go to the desktop Trash (so they can
be restored from the file manager), and only regenerable things (caches, build
output, empty folders, broken links) are removed. Every clean-up is chosen by
the user from a list of findings.
"""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import psutil

HOME = Path.home()
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", HOME / ".local" / "share")) / "pideck"
INDEX_DB = DATA_DIR / "index.db"
TRASH = Path(os.environ.get("XDG_DATA_HOME", HOME / ".local" / "share")) / "Trash"
MAX_FILES = 500_000
DAY = 86400

CATEGORY_EXT = {
    "video": "mp4 mkv avi mov webm m4v wmv flv mpg mpeg ts 3gp",
    "audio": "mp3 flac wav ogg opus m4a aac wma aiff mid midi",
    "image": "jpg jpeg png gif webp bmp tiff tif svg heic raw cr2 nef ico psd xcf",
    "document": "pdf doc docx odt rtf txt md epub mobi xls xlsx ods csv ppt pptx odp tex",
    "code": "py js ts jsx tsx c h cpp hpp rs go java kt rb php sh bash html css scss json yaml yml toml ini lua sql ipynb",
    "archive": "zip tar gz tgz bz2 xz 7z rar zst",
    "disk image": "iso img dmg qcow2 vdi vmdk",
    "installer": "deb appimage rpm apk exe msi flatpakref whl",
    "game rom": "nes sfc smc gba gb gbc n64 z64 nds md gen sms gg pce cue chd psx pbp",
    "ai model": "gguf onnx safetensors pt pth bin tflite ckpt",
    "database": "db sqlite sqlite3",
}
EXT_CATEGORY = {ext: cat for cat, exts in CATEGORY_EXT.items() for ext in exts.split()}

PROJECT_MARKERS = {
    ".git": "git", "package.json": "node", "pyproject.toml": "python", "requirements.txt": "python",
    "setup.py": "python", "Cargo.toml": "rust", "go.mod": "go", "CMakeLists.txt": "c/c++",
    "Makefile": "make", "pom.xml": "java", "build.gradle": "java", "platformio.ini": "embedded",
}
ARTIFACT_DIRS = {
    "node_modules", "target", "build", "dist", ".venv", "venv", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".gradle", ".next", ".nuxt", ".parcel-cache", ".tox", ".pio", "cmake-build-debug",
}
SKIP_DIRS = {"/proc", "/sys", "/dev", "/run", "/tmp", "/var/lib/docker", "/snap", "/boot/firmware", "/lost+found"}
# Never read, move or delete these, even if asked.
PROTECTED_PARTS = {".ssh", ".gnupg", ".password-store", "keyrings", ".pki"}
PROTECTED_PATHS = [HOME / ".config" / "anthropic", HOME / ".config" / "pideck", HOME / ".config" / "chromium",
                   HOME / ".mozilla", HOME / ".local" / "share" / "pideck"]
PROTECTED_NAME = re.compile(r"(^id_[a-z0-9]+(\.pub)?$|\.pem$|\.key$|^\.env$|^\.netrc$|^\.git-credentials$)", re.I)
PARTIAL_DOWNLOAD = re.compile(r"\.(part|crdownload|download|tmp)$", re.I)
DEVICE_RE = re.compile(r"^/dev/(sd[a-z]\d*|mmcblk\d+p\d+|nvme\d+n\d+p\d+)$")


def human(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def category(name):
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return EXT_CATEGORY.get(ext, "other")


def allowed_roots():
    roots = [HOME, Path("/mnt")]
    roots += [Path(p.mountpoint) for p in psutil.disk_partitions() if p.mountpoint.startswith(("/media/", "/mnt/"))]
    return roots


def is_protected(path):
    path = Path(path)
    if any(part in PROTECTED_PARTS for part in path.parts) or PROTECTED_NAME.search(path.name):
        return True
    return any(path == p or p in path.parents for p in PROTECTED_PATHS)


def check_path(path, must_exist=True):
    """Resolve a user/agent-supplied path and make sure we may touch it."""
    p = Path(os.path.expanduser(str(path))).resolve()
    if must_exist and not p.exists():
        raise ValueError(f"{p} doesn't exist.")
    if not any(p == r or r in p.parents for r in allowed_roots()):
        raise ValueError(f"{p} is outside your home folder and external drives.")
    if is_protected(p):
        raise ValueError(f"{p} holds keys or private settings; PiDeck won't touch it.")
    return p


def dir_size(path):
    total = 0
    stack = [str(path)]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        pass
        except OSError:
            pass
    return total


# ---------------------------------------------------------------- drives

def drives():
    out, seen = [], set()
    for p in psutil.disk_partitions():
        if p.fstype in ("squashfs", "tmpfs", "overlay") or p.device in seen:
            continue
        seen.add(p.device)
        try:
            u = psutil.disk_usage(p.mountpoint)
        except OSError:
            continue
        out.append({"device": p.device, "mountpoint": p.mountpoint, "fstype": p.fstype, "mounted": True,
                    "total": u.total, "used": u.used, "free": u.free, "percent": u.percent,
                    "removable": p.mountpoint.startswith("/media/")})
    if shutil.which("lsblk"):
        try:
            tree = json.loads(subprocess.run(
                ["lsblk", "-J", "-b", "-o", "PATH,SIZE,TYPE,MOUNTPOINT,LABEL,FSTYPE,RM"],
                capture_output=True, text=True, timeout=10).stdout)
        except (ValueError, subprocess.SubprocessError, OSError):
            tree = {}

        def walk(nodes):
            for n in nodes or []:
                if n.get("type") == "part" and n.get("fstype") and not n.get("mountpoint") and n["path"] not in seen:
                    out.append({"device": n["path"], "label": n.get("label") or "", "fstype": n["fstype"],
                                "mounted": False, "total": int(n.get("size") or 0),
                                "removable": bool(n.get("rm"))})
                walk(n.get("children"))
        walk(tree.get("blockdevices"))
    return out


def mount(device, unmount=False):
    if not DEVICE_RE.match(device or ""):
        raise ValueError("Not a drive partition.")
    if not shutil.which("udisksctl"):
        raise RuntimeError("udisksctl not found (sudo apt install udisks2).")
    proc = subprocess.run(["udisksctl", "unmount" if unmount else "mount", "-b", device, "--no-user-interaction"],
                          capture_output=True, text=True, timeout=60)
    msg = (proc.stdout or proc.stderr).strip()
    if proc.returncode:
        raise RuntimeError(msg or "udisksctl failed")
    return msg


# ---------------------------------------------------------------- index

def _db():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(INDEX_DB, timeout=30)
    con.executescript("""
        CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, size INT, mtime REAL, atime REAL,
            category TEXT, top TEXT, project TEXT);
        CREATE TABLE IF NOT EXISTS projects (path TEXT PRIMARY KEY, kind TEXT, size INT, mtime REAL,
            artifacts_bytes INT, artifacts TEXT);
        CREATE TABLE IF NOT EXISTS extras (kind TEXT, path TEXT);
        CREATE TABLE IF NOT EXISTS dups (grp TEXT, path TEXT, size INT);
        CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE INDEX IF NOT EXISTS files_size ON files(size);
    """)
    return con


class Scanner:
    def __init__(self):
        self.lock = threading.Lock()
        self.state = {"running": False, "phase": "idle", "root": None, "files": 0, "bytes": 0,
                      "error": None, "finished": None}

    def status(self):
        with self.lock:
            return dict(self.state)

    def start(self, root=None):
        root = check_path(root or HOME)
        with self.lock:
            if self.state["running"]:
                raise RuntimeError("A scan is already running.")
            self.state.update(running=True, phase="indexing", root=str(root), files=0, bytes=0, error=None)
        threading.Thread(target=self._run, args=(root,), daemon=True).start()
        return self.status()

    def _set(self, **kw):
        with self.lock:
            self.state.update(kw)

    def _run(self, root):
        try:
            self.scan(root)
            self._set(phase="duplicates")
            self.find_duplicates()
            self._set(running=False, phase="done", finished=time.time())
        except Exception as exc:  # report, don't crash the server
            self._set(running=False, phase="failed", error=str(exc))

    def scan(self, root):
        con = _db()
        with con:
            con.execute("DELETE FROM files")
            con.execute("DELETE FROM projects")
            con.execute("DELETE FROM extras")
            con.execute("DELETE FROM dups")
        rows, count, total = [], 0, 0
        projects = []          # (path, kind)
        root_s = str(root)
        stack = [(root_s, None)]
        skip = SKIP_DIRS | {str(HOME / ".cache"), str(TRASH)}
        while stack:
            current, project = stack.pop()
            try:
                entries = list(os.scandir(current))
            except OSError:
                continue
            names = {e.name for e in entries}
            kind = next((k for m, k in PROJECT_MARKERS.items() if m in names), None)
            if kind and current != root_s and project is None:
                project = current
                projects.append((current, kind))
            for e in entries:
                try:
                    if e.is_symlink():
                        if not os.path.exists(e.path):
                            con.execute("INSERT INTO extras VALUES ('broken_link', ?)", (e.path,))
                        continue
                    if e.is_dir():
                        if e.path in skip or is_protected(e.path):
                            continue
                        if e.name in ARTIFACT_DIRS and project:
                            continue   # measured per project below
                        stack.append((e.path, project))
                    elif e.is_file():
                        st = e.stat()
                        rel = os.path.relpath(e.path, root_s)
                        top = rel.split(os.sep, 1)[0] if os.sep in rel else "(top level)"
                        rows.append((e.path, st.st_size, st.st_mtime, st.st_atime, category(e.name), top, project))
                        count += 1
                        total += st.st_size
                except OSError:
                    continue
            if current != root_s and not names:
                con.execute("INSERT INTO extras VALUES ('empty_dir', ?)", (current,))
            if len(rows) >= 5000:
                with con:
                    con.executemany("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?)", rows)
                rows = []
                self._set(files=count, bytes=total)
            if count >= MAX_FILES:
                break
        with con:
            con.executemany("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?)", rows)
        self._set(files=count, bytes=total, phase="projects")
        for path, kind in projects:
            artifacts = {}
            for name in ARTIFACT_DIRS:
                p = os.path.join(path, name)
                if os.path.isdir(p) and not os.path.islink(p):
                    artifacts[p] = dir_size(p)
            files_size, mtime = con.execute(
                "SELECT COALESCE(SUM(size),0), COALESCE(MAX(mtime),0) FROM files WHERE project = ?", (path,)).fetchone()
            art = sum(artifacts.values())
            with con:
                con.execute("INSERT OR REPLACE INTO projects VALUES (?,?,?,?,?,?)",
                            (path, kind, files_size + art, mtime, art, json.dumps(artifacts)))
        with con:
            con.execute("INSERT OR REPLACE INTO meta VALUES ('root', ?)", (root_s,))
            con.execute("INSERT OR REPLACE INTO meta VALUES ('scanned_at', ?)", (str(time.time()),))
        con.close()

    def find_duplicates(self, min_size=1024 * 1024):
        con = _db()
        groups = con.execute(
            "SELECT size FROM files WHERE size >= ? GROUP BY size HAVING COUNT(*) > 1", (min_size,)).fetchall()
        dups = []
        for (size,) in groups:
            paths = [r[0] for r in con.execute("SELECT path FROM files WHERE size = ?", (size,))]
            by_hash = {}
            for p in paths:
                h = _hash(p, partial=True)
                if h:
                    by_hash.setdefault(h, []).append(p)
            for same in by_hash.values():
                if len(same) < 2:
                    continue
                full = {}
                for p in same:
                    h = _hash(p)
                    if h:
                        full.setdefault(h, []).append(p)
                for h, ps in full.items():
                    if len(ps) > 1:
                        dups += [(h, p, size) for p in ps]
        with con:
            con.executemany("INSERT INTO dups VALUES (?,?,?)", dups)
        con.close()


def _hash(path, partial=False):
    h = hashlib.blake2b(digest_size=16)
    try:
        with open(path, "rb") as f:
            if partial:
                h.update(f.read(65536))
            else:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


scanner = Scanner()


def summary():
    if not INDEX_DB.exists():
        return {"scanned": False}
    con = _db()
    meta = dict(con.execute("SELECT key, value FROM meta").fetchall())
    if "scanned_at" not in meta:
        return {"scanned": False}
    cats = [{"category": c, "bytes": b, "files": n} for c, b, n in con.execute(
        "SELECT category, SUM(size), COUNT(*) FROM files GROUP BY category ORDER BY SUM(size) DESC")]
    folders = [{"folder": t, "bytes": b, "files": n} for t, b, n in con.execute(
        "SELECT top, SUM(size), COUNT(*) FROM files GROUP BY top ORDER BY SUM(size) DESC LIMIT 15")]
    largest = [{"path": p, "bytes": s, "category": c, "modified": m} for p, s, c, m in con.execute(
        "SELECT path, size, category, mtime FROM files ORDER BY size DESC LIMIT 20")]
    projects = [{"path": p, "kind": k, "bytes": s, "modified": m, "artifacts_bytes": a}
                for p, k, s, m, a in con.execute(
                    "SELECT path, kind, size, mtime, artifacts_bytes FROM projects ORDER BY size DESC LIMIT 40")]
    total, files = con.execute("SELECT COALESCE(SUM(size),0), COUNT(*) FROM files").fetchone()
    con.close()
    return {"scanned": True, "root": meta.get("root"), "scanned_at": float(meta["scanned_at"]),
            "total_bytes": total, "files": files, "categories": cats, "folders": folders,
            "largest": largest, "projects": projects}


def folder_digest(path, limit=40):
    """What a folder holds: types, sizes, sample names and the start of a few text files."""
    p = check_path(path)
    if not p.is_dir():
        raise ValueError(f"{p} isn't a folder.")
    cats, names, texts, total = {}, [], [], 0
    for i, e in enumerate(sorted(p.iterdir(), key=lambda x: x.name.lower())):
        if is_protected(e):
            continue
        try:
            size = dir_size(e) if e.is_dir() else e.stat().st_size
        except OSError:
            continue
        total += size
        cat = "folder" if e.is_dir() else category(e.name)
        c = cats.setdefault(cat, [0, 0])
        c[0] += 1
        c[1] += size
        if len(names) < limit:
            names.append(f"{e.name}{'/' if e.is_dir() else ''} ({human(size)})")
        if e.is_file() and cat in ("document", "code") and size < 2_000_000 and len(texts) < 4:
            head = peek(e, 600)
            if head.get("text"):
                texts.append(f"--- {e.name}\n{head['text']}")
    lines = [f"{p}: {human(total)}", "By type: " + ", ".join(
        f"{k} {v[0]} ({human(v[1])})" for k, v in sorted(cats.items(), key=lambda kv: -kv[1][1]))]
    lines += ["Items: " + "; ".join(names)] + texts
    return "\n".join(lines)


def peek(path, max_bytes=4000):
    p = check_path(path)
    if p.is_dir():
        return {"path": str(p), "folder": True}
    st = p.stat()
    info = {"path": str(p), "bytes": st.st_size, "category": category(p.name),
            "modified": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="minutes")}
    try:
        with open(p, "rb") as f:
            data = f.read(max_bytes)
    except OSError as exc:
        info["error"] = str(exc)
        return info
    if b"\0" not in data:
        info["text"] = data.decode("utf-8", "replace")
    return info


# ---------------------------------------------------------------- findings and cleaning

_findings = {}


def _finding(kind, title, detail, size, paths, action):
    fid = hashlib.sha1((kind + "|" + "|".join(sorted(paths))).encode()).hexdigest()[:12]
    item = {"id": fid, "kind": kind, "title": title, "detail": detail, "bytes": size,
            "paths": paths, "action": action}
    _findings[fid] = item
    return item


def findings():
    """Things that could be cleaned up, biggest first. Nothing is changed here."""
    _findings.clear()
    out = []
    now = time.time()
    cache = HOME / ".cache"
    if cache.is_dir():
        for d in cache.iterdir():
            if d.is_dir() and not d.is_symlink() and d.name != "pideck":
                size = dir_size(d)
                if size > 20 * 1024 ** 2:
                    out.append(_finding("cache", f"Cache: {d.name}", "Apps rebuild this when needed.",
                                        size, [str(d)], "empty_dir"))
    trash_files = TRASH / "files"
    if trash_files.is_dir():
        size = dir_size(trash_files)
        if size:
            out.append(_finding("trash", "Trash", "Files you already deleted.", size, [str(TRASH)], "empty_trash"))
    downloads = HOME / "Downloads"
    if downloads.is_dir():
        old = [e for e in downloads.iterdir() if e.is_file() and now - e.stat().st_mtime > 90 * DAY]
        if old:
            out.append(_finding("old_downloads", f"{len(old)} downloads older than 90 days",
                                "Moved to Trash, so you can still restore them.",
                                sum(e.stat().st_size for e in old), [str(e) for e in old], "trash"))
    if INDEX_DB.exists():
        con = _db()
        groups = {}
        for h, p, s in con.execute("SELECT grp, path, size FROM dups ORDER BY grp, length(path)"):
            groups.setdefault(h, []).append((p, s))
        for copies in groups.values():
            keep, rest = copies[0][0], [p for p, _ in copies[1:] if os.path.exists(p)]
            if rest:
                out.append(_finding("duplicates", f"Duplicate of {Path(keep).name}",
                                    f"Keeps {keep}; extra copies go to Trash.",
                                    copies[0][1] * len(rest), rest, "trash"))
        for path, art, mtime, artifacts in con.execute(
                "SELECT path, artifacts_bytes, mtime, artifacts FROM projects WHERE artifacts_bytes > ?",
                (10 * 1024 ** 2,)):
            idle = (now - mtime) / DAY if mtime else 999
            if idle > 30:
                dirs = [p for p in json.loads(artifacts) if os.path.isdir(p)]
                out.append(_finding("build_output", f"Build output in {Path(path).name}",
                                    f"Untouched for {int(idle)} days. node_modules, .venv and similar are rebuilt by the project's install step.",
                                    art, dirs, "delete"))
        big = [(p, s) for p, s in con.execute(
            "SELECT path, size FROM files WHERE size > ? AND atime < ? ORDER BY size DESC LIMIT 30",
            (500 * 1024 ** 2, now - 180 * DAY))]
        for p, s in big:
            out.append(_finding("large_unused", f"Large file not opened in 6 months: {Path(p).name}",
                                p, s, [p], "trash"))
        empty = [r[0] for r in con.execute("SELECT path FROM extras WHERE kind='empty_dir'") if os.path.isdir(r[0])]
        if empty:
            out.append(_finding("empty_dirs", f"{len(empty)} empty folders", "Removed.", 0, empty, "rmdir"))
        broken = [r[0] for r in con.execute("SELECT path FROM extras WHERE kind='broken_link'")]
        if broken:
            out.append(_finding("broken_links", f"{len(broken)} broken shortcuts (symlinks)",
                                "Links pointing to files that no longer exist.", 0, broken, "unlink"))
        con.close()
    out.sort(key=lambda f: -f["bytes"])
    return out


def system_usage():
    """Space used by the system itself, cleaned by the maintenance script, not here."""
    info = {}
    apt = Path("/var/cache/apt/archives")
    if apt.is_dir():
        info["apt_cache"] = dir_size(apt)
    if shutil.which("journalctl"):
        out = subprocess.run(["journalctl", "--disk-usage"], capture_output=True, text=True).stdout
        m = re.search(r"([\d.]+)([KMGT])", out)
        if m:
            info["journal"] = int(float(m.group(1)) * 1024 ** " KMGT".index(m.group(2)))
    if shutil.which("apt-get"):
        out = subprocess.run(["apt-get", "-s", "autoremove"], capture_output=True, text=True).stdout
        info["autoremovable_packages"] = len(re.findall(r"^Remv ", out, re.M))
    return info


def packages(top=25):
    """Installed software by size: Debian packages and Flatpaks."""
    out = []
    if shutil.which("dpkg-query"):
        proc = subprocess.run(["dpkg-query", "-W", "-f=${Installed-Size}\t${Package}\t${binary:Summary}\n"],
                              capture_output=True, text=True)
        for line in proc.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) == 3 and parts[0].isdigit():
                out.append({"name": parts[1], "bytes": int(parts[0]) * 1024, "about": parts[2], "source": "apt"})
    if shutil.which("flatpak"):
        proc = subprocess.run(["flatpak", "list", "--app", "--columns=application,size"],
                              capture_output=True, text=True)
        for line in proc.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) == 2:
                m = re.match(r"([\d.]+)\s*([kMGT]?B)", parts[1])
                if m:
                    mult = {"B": 1, "kB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}[m.group(2)]
                    out.append({"name": parts[0], "bytes": int(float(m.group(1)) * mult), "about": "", "source": "flatpak"})
    out.sort(key=lambda p: -p["bytes"])
    return out[:top]


def _trash(path):
    """Move to the freedesktop.org Trash so the file manager can restore it."""
    path = Path(path)
    home_dev = HOME.stat().st_dev
    if path.stat().st_dev == home_dev:
        base = TRASH
    else:
        mount_point = path
        while not os.path.ismount(mount_point):
            mount_point = mount_point.parent
        base = mount_point / f".Trash-{os.getuid()}"
    (base / "files").mkdir(parents=True, exist_ok=True)
    (base / "info").mkdir(parents=True, exist_ok=True)
    name, n = path.name, 1
    while (base / "files" / name).exists() or (base / "info" / f"{name}.trashinfo").exists():
        name = f"{path.stem}.{n}{path.suffix}"
        n += 1
    (base / "info" / f"{name}.trashinfo").write_text(
        f"[Trash Info]\nPath={quote(str(path))}\nDeletionDate={datetime.now().strftime('%Y-%m-%dT%H:%M:%S')}\n")
    shutil.move(str(path), base / "files" / name)


def clean(ids):
    """Carry out the chosen findings. Returns (bytes freed, done, errors)."""
    freed, done, errors = 0, [], []
    for fid in ids:
        item = _findings.get(fid)
        if not item:
            errors.append(f"{fid}: unknown or stale finding; refresh the list.")
            continue
        try:
            if item["action"] == "empty_trash":
                for sub in ("files", "info"):
                    d = TRASH / sub
                    if d.is_dir():
                        shutil.rmtree(d)
                        d.mkdir()
            else:
                for raw in item["paths"]:
                    if not os.path.lexists(raw):
                        continue
                    if item["action"] == "unlink":   # a broken link can't be resolved; check its folder
                        p = check_path(Path(raw).parent) / Path(raw).name
                    else:
                        p = check_path(raw)
                    if item["action"] == "trash":
                        _trash(p)
                    elif item["action"] == "empty_dir":
                        for child in p.iterdir():
                            shutil.rmtree(child) if child.is_dir() and not child.is_symlink() else child.unlink()
                    elif item["action"] == "delete":
                        if p.name not in ARTIFACT_DIRS:
                            raise ValueError(f"{p} isn't build output")
                        shutil.rmtree(p)
                    elif item["action"] == "rmdir":
                        os.rmdir(p)
                    elif item["action"] == "unlink":
                        if not os.path.islink(p):
                            raise ValueError(f"{p} isn't a link")
                        os.unlink(p)
            freed += item["bytes"]
            done.append(item["title"])
            _findings.pop(fid, None)
        except (OSError, ValueError, shutil.Error) as exc:
            errors.append(f"{item['title']}: {exc}")
    return freed, done, errors


# ---------------------------------------------------------------- sorting

def _xdg(name, fallback):
    if shutil.which("xdg-user-dir"):
        out = subprocess.run(["xdg-user-dir", name], capture_output=True, text=True).stdout.strip()
        if out and out != str(HOME):
            return Path(out)
    return HOME / fallback


LIBRARY = {
    "video": ("VIDEOS", "Videos"), "audio": ("MUSIC", "Music"), "image": ("PICTURES", "Pictures"),
    "document": ("DOCUMENTS", "Documents"),
}
SUBFOLDER = {
    "video": "Videos", "audio": "Music", "image": "Pictures", "document": "Documents", "code": "Code",
    "archive": "Archives", "disk image": "Disk images", "installer": "Installers", "game rom": "ROMs",
    "ai model": "AI models", "database": "Data",
}
_plans = {}
UNDO_FILE = DATA_DIR / "organize-undo.json"


def organize_plan(folder, mode="library"):
    """Propose moves for the loose files in `folder`. mode: library (to ~/Videos, ~/Music…) or subfolders."""
    src = check_path(folder)
    if not src.is_dir():
        raise ValueError(f"{src} isn't a folder.")
    moves = []
    for e in sorted(src.iterdir()):
        if not e.is_file() or e.name.startswith(".") or PARTIAL_DOWNLOAD.search(e.name) or is_protected(e):
            continue
        cat = category(e.name)
        if mode == "library" and cat in LIBRARY:
            dest_dir = _xdg(*LIBRARY[cat])
        elif cat in SUBFOLDER:
            dest_dir = src / SUBFOLDER[cat]
        else:
            continue
        if dest_dir == src:
            continue
        moves.append({"from": str(e), "to": str(dest_dir / e.name), "category": cat, "bytes": e.stat().st_size})
    plan_id = uuid.uuid4().hex[:10]
    _plans[plan_id] = moves
    return {"plan": plan_id, "folder": str(src), "mode": mode, "moves": moves}


def apply_plan(plan_id):
    moves = _plans.pop(plan_id, None)
    if moves is None:
        raise ValueError("Unknown or used plan; make a new one.")
    done = []
    for m in moves:
        src = check_path(m["from"])
        dest = Path(m["to"])
        check_path(dest.parent, must_exist=False)
        dest.parent.mkdir(parents=True, exist_ok=True)
        n = 1
        while dest.exists():
            dest = dest.with_name(f"{Path(m['to']).stem} ({n}){Path(m['to']).suffix}")
            n += 1
        shutil.move(str(src), dest)
        done.append({"from": str(src), "to": str(dest)})
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    UNDO_FILE.write_text(json.dumps(done))
    return done


def undo_last():
    try:
        done = json.loads(UNDO_FILE.read_text())
    except (OSError, ValueError):
        raise ValueError("Nothing to undo.")
    restored = 0
    for m in reversed(done):
        if os.path.exists(m["to"]) and not os.path.exists(m["from"]):
            shutil.move(m["to"], m["from"])
            restored += 1
    UNDO_FILE.unlink()
    return restored
