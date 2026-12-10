"""System settings JARVIS can read and change: sound output, display, Wi-Fi,
Bluetooth power, time zone and the default browser.

Changes that can cut the screen or the network off (display mode, switching
or turning off Wi-Fi, time zone) go through the launcher's approval card.
For anything else, JARVIS opens the matching settings app.
"""

import re
import shutil
import subprocess

from . import appindex

OUTPUT_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
MODE_RE = re.compile(r"^(\d{3,5})x(\d{3,5})(?:@(\d{2,3}(?:\.\d+)?))?$")
ZONE_RE = re.compile(r"^[A-Za-z_]+(?:/[A-Za-z0-9_+-]+){0,2}$")
TRANSFORMS = {"normal", "90", "180", "270", "flipped", "flipped-90", "flipped-180", "flipped-270"}


def _run(args, timeout=15):
    proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    return proc.returncode, proc.stdout, proc.stderr.strip()


def _need(tool, package):
    path = shutil.which(tool)
    if not path:
        raise RuntimeError(f"{tool} isn't installed (sudo apt install {package}).")
    return path


# -- sound output ----------------------------------------------------------

def parse_sinks(status_text):
    """Audio outputs from `wpctl status`: [{id, name, default, volume}]."""
    out, inside = [], False
    for line in status_text.splitlines():
        clean = line.replace("│", " ").replace("├", " ").replace("└", " ").replace("─", " ")
        if re.match(r"^\s*Sinks:", clean):
            inside = True
            continue
        if inside and re.match(r"^\s*(Sources|Filters|Streams|Sink endpoints|Source endpoints):", clean):
            break
        m = inside and re.match(r"^\s*(\*)?\s*(\d+)\.\s+(.+?)(?:\s+\[vol:\s*([\d.]+)(\s+MUTED)?\])?\s*$", clean)
        if m:
            out.append({"id": int(m.group(2)), "name": m.group(3).strip()[:80], "default": bool(m.group(1)),
                        "volume": round(float(m.group(4)) * 100) if m.group(4) else None,
                        "muted": bool(m.group(5))})
    return out


def audio_outputs():
    exe = _need("wpctl", "wireplumber")
    code, out, err = _run([exe, "status"])
    if code != 0:
        raise RuntimeError(err or "Couldn't read the sound settings.")
    return parse_sinks(out)


def set_audio_output(device):
    outputs = audio_outputs()
    device = str(device).strip().lower()
    hit = next((o for o in outputs if str(o["id"]) == device), None) or \
        next((o for o in outputs if device and device in o["name"].lower()), None)
    if not hit:
        raise ValueError("No such sound output. Available: " + "; ".join(o["name"] for o in outputs))
    code, _, err = _run([shutil.which("wpctl"), "set-default", str(hit["id"])])
    if code != 0:
        raise RuntimeError(err or "Couldn't switch the sound output.")
    return f"Sound now plays through {hit['name']}."


# -- display ---------------------------------------------------------------

def parse_randr(text):
    outputs, cur = [], None
    for line in text.splitlines():
        if line and not line.startswith(" "):
            name = line.split(" ", 1)[0]
            desc = line.split(" ", 1)[1].strip('" ') if " " in line else ""
            cur = {"output": name, "description": desc[:80], "enabled": True, "modes": [], "current": None,
                   "scale": 1.0, "transform": "normal"}
            outputs.append(cur)
            continue
        if cur is None:
            continue
        s = line.strip()
        m = re.match(r"^(\d+)x(\d+) px, ([\d.]+) Hz(.*)$", s)
        if m:
            mode = f"{m.group(1)}x{m.group(2)}@{round(float(m.group(3)))}"
            if mode not in cur["modes"]:
                cur["modes"].append(mode)
            if "current" in m.group(4):
                cur["current"] = mode
        elif s.startswith("Enabled:"):
            cur["enabled"] = s.endswith("yes")
        elif s.startswith("Scale:"):
            try:
                cur["scale"] = float(s.split(":", 1)[1])
            except ValueError:
                pass
        elif s.startswith("Transform:"):
            cur["transform"] = s.split(":", 1)[1].strip()
    return outputs


def displays():
    exe = _need("wlr-randr", "wlr-randr")
    code, out, err = _run([exe])
    if code != 0:
        raise RuntimeError(err or "Couldn't read the display settings.")
    return parse_randr(out)


def set_display(output, mode=None, scale=None, rotation=None):
    if not OUTPUT_RE.match(output or ""):
        raise ValueError("Say which screen (e.g. HDMI-A-1).")
    known = {d["output"]: d for d in displays()}
    if output not in known:
        raise ValueError("No such screen. Connected: " + ", ".join(known))
    args = [shutil.which("wlr-randr"), "--output", output]
    if mode:
        m = MODE_RE.match(str(mode))
        if not m:
            raise ValueError("Mode looks like 1920x1080 or 1920x1080@60.")
        if not any(x.startswith(f"{m.group(1)}x{m.group(2)}") for x in known[output]["modes"]):
            raise ValueError(f"{output} supports: {', '.join(known[output]['modes'])}")
        args += ["--mode", f"{m.group(1)}x{m.group(2)}" + (f"@{m.group(3)}Hz" if m.group(3) else "")]
    if scale is not None:
        scale = float(scale)
        if not 0.5 <= scale <= 3:
            raise ValueError("Scale goes from 0.5 to 3.")
        args += ["--scale", str(scale)]
    if rotation is not None:
        if str(rotation) not in TRANSFORMS:
            raise ValueError("Rotation is one of: " + ", ".join(sorted(TRANSFORMS)))
        args += ["--transform", str(rotation)]
    if len(args) == 3:
        raise ValueError("Nothing to change.")
    code, _, err = _run(args)
    if code != 0:
        raise RuntimeError(err or "The screen didn't accept that.")
    return f"Changed {output}. This lasts until the next restart; Screen Configuration keeps it for good."


# -- Wi-Fi and radios ------------------------------------------------------

def wifi_networks():
    exe = _need("nmcli", "network-manager")
    _, saved, _ = _run([exe, "-t", "-f", "NAME,TYPE", "connection", "show"])
    known = [line.rsplit(":", 1)[0].replace("\\:", ":") for line in saved.splitlines()
             if line.endswith(":802-11-wireless")]
    _, scan, _ = _run([exe, "-t", "-f", "ACTIVE,SSID,SIGNAL,SECURITY", "device", "wifi", "list"], timeout=20)
    seen = []
    for line in scan.splitlines():
        parts = re.split(r"(?<!\\):", line)
        if len(parts) >= 4 and parts[1]:
            ssid = parts[1].replace("\\:", ":")
            same = next((s for s in seen if s["ssid"] == ssid[:64]), None)
            if same:
                # One network, several access points: it's connected if any of them is.
                same["active"] = same["active"] or parts[0] == "yes"
                same["signal"] = max(same["signal"], int(parts[2] or 0))
                continue
            seen.append({"ssid": ssid[:64], "active": parts[0] == "yes", "signal": int(parts[2] or 0),
                         "secure": bool(parts[3]), "saved": ssid in known})
    _, radio, _ = _run([exe, "radio", "wifi"])
    return {"wifi_on": radio.strip() == "enabled", "saved": known, "in_range": seen[:15]}


def wifi_connect(name):
    """Switch to a network the Pi already knows. New networks (they need a password) go through the
    Wi-Fi menu, so passwords never pass through the assistant."""
    info = wifi_networks()
    if name not in info["saved"]:
        raise ValueError("Only saved networks can be joined from here: " + ", ".join(info["saved"])
                         + ". Join new ones from the Wi-Fi menu.")
    code, out, err = _run([shutil.which("nmcli"), "connection", "up", "id", name], timeout=45)
    if code != 0:
        raise RuntimeError((err or out).strip()[-200:] or f"Couldn't join {name}.")
    return f"Connected to {name}."


def radio(kind, on):
    if kind == "wifi":
        code, _, err = _run([_need("nmcli", "network-manager"), "radio", "wifi", "on" if on else "off"])
    elif kind == "bluetooth":
        code, _, err = _run([_need("bluetoothctl", "bluez"), "power", "on" if on else "off"])
    else:
        raise ValueError("Use wifi or bluetooth.")
    if code != 0:
        raise RuntimeError(err or f"Couldn't switch {kind}.")
    return f"{kind.capitalize()} {'on' if on else 'off'}."


# -- time zone and default browser ----------------------------------------

def timezone():
    code, out, _ = _run(["timedatectl", "show", "-p", "Timezone", "--value"])
    return out.strip() if code == 0 else ""


def set_timezone(zone):
    if not ZONE_RE.match(zone or ""):
        raise ValueError("Time zones look like Asia/Kolkata or Europe/London.")
    _, zones, _ = _run(["timedatectl", "list-timezones"])
    if zone not in zones.split():
        raise ValueError(f"Unknown time zone {zone}.")
    code, _, err = _run(["sudo", "-n", "timedatectl", "set-timezone", zone])
    if code != 0:
        raise RuntimeError(err or "Couldn't change the time zone.")
    return f"Time zone is now {zone}."


def set_default_browser(browser):
    ids = {"brave": "brave-browser.desktop", "chromium": "chromium.desktop", "firefox": "firefox.desktop"}
    if browser not in ids or browser not in {b["id"] for b in appindex.browsers()}:
        raise ValueError("Installed browsers: " + ", ".join(b["id"] for b in appindex.browsers()))
    desktop_id = ids[browser]
    if browser == "chromium" and not appindex.get("chromium"):
        desktop_id = "chromium-browser.desktop"
    _run(["xdg-settings", "set", "default-web-browser", desktop_id])
    _run(["xdg-mime", "default", desktop_id, "x-scheme-handler/http", "x-scheme-handler/https", "text/html"])
    return f"{browser.capitalize()} is now the default browser."


# -- settings apps and overview ---------------------------------------------

def settings_apps():
    return [appindex.public(a) for a in appindex.all_apps()
            if {"Settings", "HardwareSettings", "DesktopSettings"} & set(a["categories"])]


def overview():
    out = {"timezone": timezone()}
    try:
        out["default_browser"] = appindex.default_browser()
    except OSError:
        out["default_browser"] = None
    for key, fn in (("audio_outputs", audio_outputs), ("displays", displays), ("wifi", wifi_networks)):
        try:
            out[key] = fn()
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            out[key] = None
            out.setdefault("problems", []).append(str(exc))
    out["settings_apps"] = settings_apps()
    return out
