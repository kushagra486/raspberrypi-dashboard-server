"""The Connectivity panel: Wi-Fi, Bluetooth, sound, screen and network at a glance.

Everything here is a button the person presses on the Pi's own screen, so it acts at
once (the launcher asks "are you sure?" before anything that can cut the network).
JARVIS's tools keep their own approval rules; this module is not exposed to the model.

A Wi-Fi password typed in the panel goes straight to NetworkManager and is never
stored by PiDeck, logged, or shown to the assistant.
"""

import re
import shutil
import socket
import subprocess

from . import control, desktop, handsfree, syssettings

MAC_RE = re.compile(r"^(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")
SCAN_SECONDS = 8


def _run(args, timeout=15):
    proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    return proc.returncode, proc.stdout, proc.stderr.strip()


def _need(tool, package):
    path = shutil.which(tool)
    if not path:
        raise RuntimeError(f"{tool} isn't installed (sudo apt install {package}).")
    return path


def _ssid_ok(ssid):
    return isinstance(ssid, str) and 0 < len(ssid.encode()) <= 32 and "\n" not in ssid and "\x00" not in ssid


# -- network -------------------------------------------------------------------

def parse_devices(text):
    """`nmcli -t -f DEVICE,TYPE,STATE,CONNECTION device` -> the wired and Wi-Fi links only."""
    out = []
    for line in text.splitlines():
        parts = re.split(r"(?<!\\):", line)
        if len(parts) >= 4 and parts[1] in ("ethernet", "wifi") and parts[2] != "unmanaged":
            out.append({"device": parts[0], "type": parts[1], "connected": parts[2].startswith("connected"),
                        "connection": parts[3].replace("\\:", ":")[:64]})
    return out


def network():
    info = {"hostname": socket.gethostname(), "ip": handsfree.ip_address(), "links": [], "gateway": None}
    if shutil.which("nmcli"):
        _, out, _ = _run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device"])
        info["links"] = parse_devices(out)
    code, out, _ = _run(["ip", "route", "show", "default"]) if shutil.which("ip") else (1, "", "")
    m = code == 0 and re.search(r"default via (\S+)", out)
    if m:
        info["gateway"] = m.group(1)
    return info


# -- Wi-Fi -------------------------------------------------------------------

def wifi(rescan=False):
    nmcli = _need("nmcli", "network-manager")
    if rescan:
        _run([nmcli, "device", "wifi", "rescan"], timeout=20)
    data = syssettings.wifi_networks()
    active = next((n for n in data["in_range"] if n["active"]), None)
    data["connected"] = active["ssid"] if active else None
    data["signal"] = active["signal"] if active else None
    return data


def wifi_join(ssid, password=None):
    """Join a network. Saved ones need no password; a new one takes the password typed in the panel."""
    if not _ssid_ok(ssid):
        raise ValueError("Pick a network from the list.")
    nmcli = _need("nmcli", "network-manager")
    if ssid in syssettings.wifi_networks()["saved"] and not password:
        return syssettings.wifi_connect(ssid)
    args = [nmcli, "device", "wifi", "connect", ssid]
    if password:
        if not isinstance(password, str) or not 8 <= len(password) <= 63 or "\n" in password:
            raise ValueError("Wi-Fi passwords are 8 to 63 characters.")
        args += ["password", password]
    code, out, err = _run(args, timeout=60)
    if code != 0:
        msg = (err or out).strip()
        if password:
            msg = msg.replace(password, "•••")
        if "Secrets were required" in msg or "802-1x" in msg or "psk" in msg.lower():
            msg = "That password didn't work."
        raise RuntimeError(msg[-200:] or f"Couldn't join {ssid}.")
    return f"Connected to {ssid}."


def wifi_forget(ssid):
    if not _ssid_ok(ssid):
        raise ValueError("Pick a saved network.")
    if ssid not in syssettings.wifi_networks()["saved"]:
        raise ValueError(f"{ssid} isn't a saved network.")
    code, _, err = _run([_need("nmcli", "network-manager"), "connection", "delete", "id", ssid])
    if code != 0:
        raise RuntimeError(err or f"Couldn't forget {ssid}.")
    return f"Forgot {ssid}."


# -- Bluetooth -------------------------------------------------------------------

def parse_show(text):
    get = lambda key: re.search(rf"^\s*{key}:\s*(\S+)", text, re.M)  # noqa: E731
    return {"powered": bool(get("Powered")) and get("Powered").group(1) == "yes",
            "discovering": bool(get("Discovering")) and get("Discovering").group(1) == "yes",
            "name": get("Name").group(1) if get("Name") else None}


def parse_device_lines(text):
    out = []
    for line in text.splitlines():
        parts = line.strip().split(" ", 2)
        if len(parts) == 3 and parts[0] == "Device" and MAC_RE.match(parts[1]):
            name = parts[2][:80]
            # Unnamed devices show their address with dashes: not worth listing.
            if name.replace("-", ":").upper() != parts[1].upper():
                out.append({"address": parts[1], "name": name})
    return out


def bluetooth():
    if not shutil.which("bluetoothctl"):
        return {"available": False, "message": "Bluetooth tools aren't installed (sudo apt install bluez)."}
    code, out, _ = _run(["bluetoothctl", "show"], timeout=8)
    if code != 0 or "Controller" not in out:
        return {"available": False, "message": "No Bluetooth adapter found."}
    state = parse_show(out)
    state["available"] = True
    state["devices"] = control.bluetooth("list") if state["powered"] else []
    return state


def bt_scan(seconds=SCAN_SECONDS):
    """Look for nearby devices that aren't paired yet. The device must be in pairing mode."""
    exe = _need("bluetoothctl", "bluez")
    _run([exe, "power", "on"], timeout=8)
    _run([exe, "--timeout", str(int(seconds)), "scan", "on"], timeout=seconds + 10)
    _, out, _ = _run([exe, "devices"], timeout=8)
    paired = {d["address"] for d in control.bluetooth("list")}
    return [d for d in parse_device_lines(out) if d["address"] not in paired][:20]


def bt_action(action, address):
    if action not in ("pair", "connect", "disconnect", "forget"):
        raise ValueError("Use pair, connect, disconnect or forget.")
    if not MAC_RE.match(address or ""):
        raise ValueError("Pick a device from the list.")
    exe = _need("bluetoothctl", "bluez")
    if action in ("connect", "disconnect"):
        return control.bluetooth(action, address)
    if action == "forget":
        code, out, err = _run([exe, "remove", address], timeout=15)
        if code != 0 or "not available" in out:
            raise RuntimeError((err or out).strip()[-200:] or "Couldn't forget that device.")
        return "Forgot the device."
    # Pair: most speakers, headphones and keyboards pair without a code.
    code, out, err = _run([exe, "pair", address], timeout=40)
    if code != 0 and "AlreadyExists" not in out + err:
        raise RuntimeError("Pairing failed. Put the device in pairing mode and try again."
                           + (f" ({(err or out).strip()[-120:]})" if (err or out).strip() else ""))
    _run([exe, "trust", address], timeout=10)
    return control.bluetooth("connect", address)


# -- sound and screen ----------------------------------------------------------

def sound():
    out = {"outputs": [], "volume": None, "muted": None}
    try:
        out["outputs"] = syssettings.audio_outputs()
    except (RuntimeError, OSError, subprocess.SubprocessError):
        pass
    if shutil.which("wpctl"):
        _, text, _ = _run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], timeout=5)
        m = re.search(r"Volume:\s*([\d.]+)", text)
        if m:
            out["volume"] = round(float(m.group(1)) * 100)
            out["muted"] = "MUTED" in text
    return out


def set_volume(level=None, mute=None):
    if level is not None:
        level = max(0, min(100, int(level)))
    return desktop.volume(level, mute)


def screen():
    """Whether the Pi can set this screen's brightness (a backlight, or DDC on an HDMI screen)."""
    can = False
    if shutil.which("brightnessctl"):
        _, out, _ = _run(["brightnessctl", "-l", "-m", "-c", "backlight"], timeout=5)
        can = bool(out.strip())
    return {"brightness": can or bool(shutil.which("ddcutil")),
            "screen_off": bool(shutil.which("wlopm"))}


# -- everything at once -----------------------------------------------------------

def overview():
    out = {}
    for key, fn in (("network", network), ("wifi", wifi), ("bluetooth", bluetooth), ("sound", sound),
                    ("screen", screen)):
        try:
            out[key] = fn()
        except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as exc:
            out[key] = None
            out.setdefault("problems", []).append(f"{key}: {exc}")
    return out
