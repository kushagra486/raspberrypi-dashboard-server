"""Basic computer control: links and files, volume, processes, typing, power, Wi-Fi, startup services."""

import os
import re
import shutil
import subprocess

import psutil

from . import storage

URL_RE = re.compile(r"^https?://[^\s]{1,2000}$")


def _spawn(cmd):
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def open_url(url):
    if not URL_RE.match(url or ""):
        raise ValueError("Only http(s) links can be opened.")
    _spawn(["xdg-open", url])
    return f"Opened {url}"


def open_path(path):
    p = storage.check_path(path)
    _spawn(["xdg-open", str(p)])
    return f"Opened {p}"


def speakable_volume(wpctl_out):
    """'Volume: 0.80 [MUTED]' (wpctl) -> 'Volume 80%, muted.'"""
    m = re.search(r"Volume:\s*([\d.]+)", wpctl_out or "")
    if not m:
        return (wpctl_out or "").strip()
    return f"Volume {round(float(m.group(1)) * 100)}%" + (", muted." if "MUTED" in wpctl_out else ".")


def volume(level=None, mute=None):
    if shutil.which("wpctl"):
        sink = "@DEFAULT_AUDIO_SINK@"
        if level is not None:
            subprocess.run(["wpctl", "set-volume", sink, f"{max(0, min(int(level), 100))}%"], check=True)
        if mute is not None:
            subprocess.run(["wpctl", "set-mute", sink, "1" if mute else "0"], check=True)
        return speakable_volume(subprocess.run(["wpctl", "get-volume", sink], capture_output=True, text=True).stdout)
    if shutil.which("amixer"):
        if level is not None:
            subprocess.run(["amixer", "-q", "sset", "Master", f"{max(0, min(int(level), 100))}%"], check=True)
        if mute is not None:
            subprocess.run(["amixer", "-q", "sset", "Master", "mute" if mute else "unmute"], check=True)
        out = subprocess.run(["amixer", "sget", "Master"], capture_output=True, text=True).stdout
        m = re.search(r"\[(\d+%)\].*?\[(on|off)\]", out)
        return f"Volume {m.group(1)}, {'on' if m.group(2) == 'on' else 'muted'}" if m else out.strip()
    raise RuntimeError("No volume control found (wpctl or amixer).")


def processes(limit=10):
    procs = list(psutil.process_iter(["pid", "name", "username", "memory_info", "cmdline"]))
    for p in procs:
        try:
            p.cpu_percent(None)
        except psutil.Error:
            pass
    psutil.cpu_percent(0.5)
    rows = []
    for p in procs:
        try:
            rows.append({"pid": p.pid, "name": p.info["name"], "user": p.info["username"],
                         "cpu": round(p.cpu_percent(None), 1),
                         "memory_mb": round((p.info["memory_info"].rss if p.info["memory_info"] else 0) / 2 ** 20)})
        except psutil.Error:
            continue
    by_cpu = sorted(rows, key=lambda r: -r["cpu"])[:limit]
    by_mem = sorted(rows, key=lambda r: -r["memory_mb"])[:limit]
    return {"top_cpu": by_cpu, "top_memory": by_mem}


def kill_process(pid):
    pid = int(pid)
    if pid <= 1 or pid in (os.getpid(), os.getppid()):
        raise ValueError("That process can't be stopped from here.")
    p = psutil.Process(pid)
    if p.username() != psutil.Process().username():
        raise ValueError("That process belongs to another user (or the system).")
    name = p.name()
    p.terminate()
    try:
        p.wait(5)
    except psutil.TimeoutExpired:
        p.kill()
    return f"Stopped {name} ({pid})."


def power(action):
    if action == "logout":
        return logout()
    if action not in ("reboot", "poweroff", "suspend"):
        raise ValueError("action must be reboot, poweroff, suspend or logout")
    proc = subprocess.run(["systemctl", action], capture_output=True, text=True)
    if proc.returncode:
        proc = subprocess.run(["sudo", "-n", "systemctl", action], capture_output=True, text=True)
    return f"{action} requested." if proc.returncode == 0 else (proc.stderr.strip() or f"{action} failed")


def logout():
    """End the desktop session and go back to the login screen."""
    if os.environ.get("LABWC_PID") and shutil.which("labwc"):
        cmd = ["labwc", "--exit"]
    elif os.environ.get("XDG_SESSION_ID"):
        cmd = ["loginctl", "terminate-session", os.environ["XDG_SESSION_ID"]]
    else:
        raise RuntimeError("Can't tell which desktop session to end.")
    proc = subprocess.run(cmd, capture_output=True, text=True)
    return "Logging out." if proc.returncode == 0 else (proc.stderr.strip() or "Log out failed")


def type_text(text):
    text = str(text)[:2000]
    if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wtype"):
        subprocess.run(["wtype", "--", text], check=True)
    elif shutil.which("xdotool"):
        subprocess.run(["xdotool", "type", "--", text], check=True)
    else:
        raise RuntimeError("Typing needs wtype (Wayland) or xdotool (X11): sudo apt install wtype")
    return f"Typed {len(text)} characters."


def wifi():
    if not shutil.which("nmcli"):
        return "nmcli not found."
    out = subprocess.run(["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL,SECURITY", "dev", "wifi"],
                         capture_output=True, text=True, timeout=20).stdout
    nets = [line.split(":") for line in out.splitlines() if line]
    active = [n for n in nets if n[0] == "yes"]
    lines = [f"Connected to {active[0][1]} ({active[0][2]}% signal)" if active else "Not connected to Wi-Fi."]
    lines += [f"{n[1] or '(hidden)'}: {n[2]}%" for n in nets[:10] if n[0] != "yes"]
    return "\n".join(lines)


def startup_items():
    services = []
    if shutil.which("systemctl"):
        out = subprocess.run(["systemctl", "list-unit-files", "--type=service", "--state=enabled", "--no-legend"],
                             capture_output=True, text=True).stdout
        services = [line.split()[0] for line in out.splitlines() if line.strip()]
    autostart = []
    for d in (storage.HOME / ".config" / "autostart", "/etc/xdg/autostart"):
        d = storage.Path(d)
        if d.is_dir():
            autostart += [f"{f.name} ({'user' if storage.HOME in f.parents else 'system'})" for f in d.glob("*.desktop")]
    return {"services": services, "autostart": autostart}


def disable_service(name):
    if not re.match(r"^[A-Za-z0-9@._-]{1,100}$", name or ""):
        raise ValueError("Invalid service name.")
    proc = subprocess.run(["sudo", "-n", "systemctl", "disable", "--now", name], capture_output=True, text=True)
    return (proc.stdout + proc.stderr).strip() or f"Disabled {name}."
