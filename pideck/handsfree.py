"""Hands-free system commands JARVIS understands on its own, with no AI model:
power, Bluetooth, Wi-Fi, sound output, screen, browser keys, music and quick
status questions ("what time is it", "how hot is the Pi").

Actions that are hard to undo or can cut the Pi off (shut down, restart, log
out, Wi-Fi off, joining another network, closing an app) are never done
straight away: JARVIS asks "…? Say yes or no." and does it only after a
spoken yes within CONFIRM_SECONDS. Spoken questions from the phone can't
start these; they are done at the Pi itself.
"""

import datetime as dt
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

from . import appindex, control, desktop, monitor, syssettings

CONFIRM_SECONDS = 30
POWER_DELAY = 4          # seconds, so the spoken reply finishes before the Pi goes down
YES = re.compile(r"(?:yes|yeah|yep|yup|sure|confirm(?:ed)?|do it|go ahead|affirmative|ok(?:ay)?|"
                 r"approve[d]?|authori[sz]e[d]?|allow(?: it)?)(?: (?:please|do it|go ahead|confirm))?")
NO = re.compile(r"(?:no|nope|nah|cancel(?: (?:it|that))?|don'?t|do not|never ?mind|deny|denied|abort|negative)"
                r"(?: (?:thanks|thank you|please))?")
THE_PI = r"(?: (?:the |my )?(?:pi|raspberry pi|system|computer|device|machine))?"
PLAY_WORDS = {"", "music", "the music", "it", "video", "the video", "something", "some music"}

_lock = threading.Lock()
_pending = {}            # {"label", "run", "at"} while a yes/no question is open
_screen_off = [False]


# -- yes / no confirmations ------------------------------------------------

def is_yes(t):
    return bool(YES.fullmatch(t))


def is_no(t):
    return bool(NO.fullmatch(t))


def expecting():
    """True while JARVIS waits for a spoken yes or no."""
    with _lock:
        return bool(_pending) and time.monotonic() - _pending["at"] < CONFIRM_SECONDS


def cancel():
    with _lock:
        had = bool(_pending)
        _pending.clear()
    return had


def _ask(label, run, origin):
    if origin == "phone":
        return f"For safety, {label.lower()} has to be asked at the Pi itself."
    with _lock:
        _pending.clear()
        _pending.update(label=label, run=run, at=time.monotonic())
    return f"{label}? Say yes or no."


def _answer(t):
    if not (is_yes(t) or is_no(t)):
        return None
    with _lock:
        item = dict(_pending)
        _pending.clear()
    if not item or time.monotonic() - item["at"] >= CONFIRM_SECONDS:
        return None
    if is_no(t):
        return "Cancelled."
    return item["run"]()


def _later(fn, delay=POWER_DELAY):
    timer = threading.Timer(delay, fn)
    timer.daemon = True
    timer.start()


def _power(action, said):
    def run():
        _later(lambda: desktop.power(action))
        return said
    return run


# -- sound -----------------------------------------------------------------

def _hdmi_cards_with_screen():
    """ALSA HDMI cards that a screen with speakers is plugged into (it reports a name)."""
    cards = []
    for eld in Path("/proc/asound").glob("card*/eld#*"):
        try:
            text = eld.read_text()
        except OSError:
            continue
        m = re.search(r"monitor_name\s+(\S.*)", text)
        if m:
            cards.append(eld.parent.name.removeprefix("card"))
    return cards


def heal_audio(restart=True):
    """If sound only goes to "Dummy Output" (the screen's audio wasn't ready when the Pi
    started), switch the HDMI card with a screen on it to stereo output."""
    try:
        sinks = syssettings.audio_outputs()
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return None
    if any(s["name"] != "Dummy Output" for s in sinks) or not shutil.which("pactl"):
        return None
    wanted = set(_hdmi_cards_with_screen())
    if not wanted:
        return "No speaker found: plug in headphones, a USB speaker or a Bluetooth speaker."

    def try_profiles():
        out = subprocess.run(["pactl", "list", "cards"], capture_output=True, text=True, timeout=10).stdout
        done = False
        for block in out.split("\nCard #")[0:]:
            name = re.search(r"Name: (alsa_card\.\S+)", block)
            card = re.search(r'api\.alsa\.card = "(\d+)"', block)
            if name and card and card.group(1) in wanted and "output:hdmi-stereo:" in block:
                done |= subprocess.run(["pactl", "set-card-profile", name.group(1), "output:hdmi-stereo"],
                                       capture_output=True, timeout=10).returncode == 0
        return done

    if not try_profiles() and restart and shutil.which("systemctl"):
        # The sound server only offers HDMI output after it looks at the card again.
        subprocess.run(["systemctl", "--user", "restart", "wireplumber"], capture_output=True, timeout=20)
        time.sleep(3)
        try_profiles()
    time.sleep(1)
    try:
        sinks = syssettings.audio_outputs()
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return None
    good = next((s for s in sinks if s["name"] != "Dummy Output"), None)
    return f"Sound fixed: it plays through {good['name']}." if good else \
        "I couldn't find a working speaker. Check the screen's volume, or connect a speaker."


def _sound_output(target):
    target = target.strip().removeprefix("the ").strip()
    alias = {"tv": "hdmi", "monitor": "hdmi", "screen": "hdmi", "speakers": "", "speaker": ""}
    word = alias.get(target, target)
    try:
        return syssettings.set_audio_output(word or "hdmi")
    except ValueError:
        # A paired Bluetooth speaker that isn't connected yet: connect it, sound follows.
        dev = _bt_device(target)
        if dev:
            return control.bluetooth("connect", dev["address"])
        raise


# -- Bluetooth -------------------------------------------------------------

def _bt_device(name):
    name = (name or "").strip().lower()
    if not name or not shutil.which("bluetoothctl"):
        return None
    try:
        devices = control.bluetooth("list")
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return None
    words = [w for w in re.split(r"\W+", name) if w and w not in {"my", "the", "speaker", "headphones", "earbuds"}]
    for d in devices:
        low = d["name"].lower()
        if name in low or low in name or (words and all(w in low for w in words)):
            return d
    return None


def _bt_status():
    devices = control.bluetooth("list")
    live = [d["name"] for d in devices if d["connected"]]
    if live:
        return "Connected over Bluetooth: " + ", ".join(live) + "."
    names = ", ".join(d["name"] for d in devices)
    return "Nothing is connected over Bluetooth." + (f" Paired: {names}." if names else "")


# -- screen ----------------------------------------------------------------

def _wlopm(on):
    exe = shutil.which("wlopm")
    if not exe:
        raise RuntimeError("Turning the screen off needs wlopm (sudo apt install wlopm).")
    proc = subprocess.run([exe, "--on" if on else "--off", "*"], capture_output=True, text=True, timeout=10)
    if proc.returncode:
        raise RuntimeError(proc.stderr.strip() or "The screen didn't respond.")
    _screen_off[0] = not on


def wake_screen():
    """Any voice command turns the screen back on if JARVIS turned it off."""
    if _screen_off[0]:
        try:
            _wlopm(True)
        except (RuntimeError, OSError, subprocess.SubprocessError):
            pass


def brightness(level=None, delta=None):
    if shutil.which("brightnessctl"):
        devs = subprocess.run(["brightnessctl", "-l", "-m", "-c", "backlight"],
                              capture_output=True, text=True, timeout=5).stdout.strip()
        if devs:
            value = f"{level}%" if level is not None else (f"{abs(delta)}%{'+' if delta > 0 else '-'}")
            proc = subprocess.run(["brightnessctl", "-c", "backlight", "set", value],
                                  capture_output=True, text=True, timeout=5)
            if proc.returncode:
                raise RuntimeError(proc.stderr.strip() or "Couldn't change the brightness.")
            m = re.search(r"\((\d+)%\)", proc.stdout)
            return f"Brightness {m.group(1) if m else level}%."
    if shutil.which("ddcutil"):
        if level is None:
            out = subprocess.run(["ddcutil", "getvcp", "10", "--brief"], capture_output=True, text=True,
                                 timeout=15).stdout.split()
            current = int(out[3]) if len(out) > 3 and out[3].isdigit() else 50
            level = current + delta
        level = max(0, min(100, int(level)))
        proc = subprocess.run(["ddcutil", "setvcp", "10", str(level)], capture_output=True, text=True, timeout=20)
        if proc.returncode == 0:
            return f"Brightness {level}%."
    raise RuntimeError("This screen doesn't let the Pi set its brightness. Use the screen's own buttons"
                       " (or install ddcutil if the screen supports DDC).")


# -- browser keys ------------------------------------------------------------

KEYS = {
    "new tab": ("ctrl", "t"), "open a new tab": ("ctrl", "t"), "close tab": ("ctrl", "w"),
    "close this tab": ("ctrl", "w"), "close the tab": ("ctrl", "w"), "reopen tab": ("ctrl+shift", "t"),
    "reopen the tab": ("ctrl+shift", "t"), "next tab": ("ctrl", "Tab"), "previous tab": ("ctrl+shift", "Tab"),
    "go back": ("alt", "Left"), "back": ("alt", "Left"), "go forward": ("alt", "Right"), "forward": ("alt", "Right"),
    "reload": (None, "F5"), "refresh": (None, "F5"), "reload the page": (None, "F5"), "refresh the page": (None, "F5"),
    "scroll down": (None, "Next"), "page down": (None, "Next"), "scroll up": (None, "Prior"), "page up": (None, "Prior"),
    "go to the top": (None, "Home"), "scroll to the top": (None, "Home"), "go to the bottom": (None, "End"),
    "scroll to the bottom": (None, "End"), "zoom in": ("ctrl", "plus"), "zoom out": ("ctrl", "minus"),
    "reset zoom": ("ctrl", "0"), "full screen": (None, "F11"), "fullscreen": (None, "F11"),
    "exit full screen": (None, "F11"), "exit fullscreen": (None, "F11"),
}


def press(mods, key):
    exe = shutil.which("wtype")
    if not exe or not os.environ.get("WAYLAND_DISPLAY"):
        raise RuntimeError("Key presses need wtype in the desktop session (sudo apt install wtype).")
    args = [exe]
    for m in (mods or "").split("+") if mods else []:
        args += ["-M", m]
    args += ["-k", key]
    for m in reversed((mods or "").split("+")) if mods else []:
        args += ["-m", m]
    subprocess.run(args, check=True, timeout=5)
    return "Done."


# -- status questions --------------------------------------------------------

def ip_address():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return None


def _uptime():
    try:
        secs = int(float(Path("/proc/uptime").read_text().split()[0]))
    except (OSError, ValueError, IndexError):
        return None
    d, rem = divmod(secs, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    parts = ([f"{d} day{'s' * (d != 1)}"] if d else []) + ([f"{h} hour{'s' * (h != 1)}"] if h else []) \
        + ([f"{m} minute{'s' * (m != 1)}"] if m and not d else [])
    return " ".join(parts) or "less than a minute"


def system_status():
    bits = []
    temp = monitor.temperature()
    if temp is not None:
        bits.append(f"{temp:.0f}°C")
    try:
        load = os.getloadavg()[0] / (os.cpu_count() or 1) * 100
        bits.append(f"CPU {min(100, load):.0f}%")
    except OSError:
        pass
    try:
        info = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines() if ":" in line)
        total = int(info["MemTotal"].split()[0])
        avail = int(info["MemAvailable"].split()[0])
        bits.append(f"memory {100 - avail * 100 // total}% used")
    except (OSError, KeyError, ValueError, ZeroDivisionError):
        pass
    try:
        disk = shutil.disk_usage("/")
        bits.append(f"storage {disk.used * 100 // disk.total}% full")
    except OSError:
        pass
    up = _uptime()
    if up:
        bits.append(f"up {up}")
    return "The Pi: " + ", ".join(bits) + "." if bits else "I couldn't read the Pi's status."


def _wifi_status():
    first = desktop.wifi().splitlines()[0]
    ip = ip_address()
    return first + (f". IP address {ip}." if ip and not first.startswith("Not") else "")


# -- the commands ------------------------------------------------------------

def dispatch(t, origin="pi"):
    """Return a reply for a hands-free system command, or None. `t` is already lower-case and tidied."""
    reply = _answer(t)
    if reply is not None:
        return reply
    if is_yes(t) or is_no(t):
        return None     # a yes/no with nothing to answer: let the chat handle it

    # power
    if re.fullmatch(r"(?:shut ?down|turn off|power off|power down|switch off)" + THE_PI + r"(?: now)?", t) \
            and t not in {"turn off", "switch off"}:
        return _ask("Shut down the Pi", _power("poweroff", "Shutting down. Goodbye."), origin)
    if re.fullmatch(r"(?:reboot|restart)" + THE_PI + r"(?: now)?", t):
        return _ask("Restart the Pi", _power("reboot", "Restarting. Back in a minute."), origin)
    if re.fullmatch(r"(?:log ?out|sign out|log off)(?: of (?:the )?desktop)?", t):
        return _ask("Log out of the desktop", _power("logout", "Logging out."), origin)
    if re.fullmatch(r"cancel (?:the )?(?:shut ?down|restart|reboot)", t):
        return "Cancelled." if cancel() else "Nothing was waiting."

    # Bluetooth
    m = re.fullmatch(r"(?:turn |switch )?bluetooth (on|off)|(?:turn|switch) (on|off) (?:the )?bluetooth"
                     r"|(enable|disable) bluetooth", t)
    if m:
        word = m.group(1) or m.group(2) or m.group(3)
        return syssettings.radio("bluetooth", word in {"on", "enable"})
    if re.fullmatch(r"(?:bluetooth(?: status| devices)?|what(?: is|'?s) connected(?: (?:on|over) bluetooth)?"
                    r"|(?:list |show )?(?:my )?bluetooth devices|is (?:my |the )?(?:speaker|headphones) connected)", t):
        return _bt_status()
    m = re.fullmatch(r"(?:connect|pair)(?: to)? (?:my |the )?(?P<d>[\w .'-]{2,40}?)(?: (?:via|over|with) bluetooth)?", t)
    if m and not m.group("d").startswith(("wifi", "wi-fi", "the internet", "internet")):
        dev = _bt_device(m.group("d"))
        if dev:
            return f"Connecting {dev['name']}… " + control.bluetooth("connect", dev["address"])
    m = re.fullmatch(r"disconnect (?:my |the )?(?P<d>[\w .'-]{2,40}?)(?: bluetooth)?", t)
    if m:
        dev = _bt_device(m.group("d"))
        if dev:
            return control.bluetooth("disconnect", dev["address"])

    # Wi-Fi and network
    m = re.fullmatch(r"(?:turn |switch )?(?:the )?wi-?fi (on|off)|(?:turn|switch) (on|off) (?:the )?wi-?fi"
                     r"|(enable|disable) (?:the )?wi-?fi", t)
    if m:
        word = m.group(1) or m.group(2) or m.group(3)
        if word in {"on", "enable"}:
            return syssettings.radio("wifi", True)
        return _ask("Turn Wi-Fi off? The internet and the phone link will drop",
                    lambda: syssettings.radio("wifi", False), origin)
    if re.fullmatch(r"(?:wi-?fi(?: status)?|what wi-?fi am i on|which (?:wi-?fi|network) am i on|am i (?:connected|online)"
                    r"|(?:is the )?internet (?:status|working|connected)|(?:network|connection) status)", t):
        return _wifi_status()
    m = re.fullmatch(r"(?:connect to|join|switch to) (?:the )?(?:wi-?fi(?: network)?|network) (?P<n>.{1,40})", t)
    if m:
        name = m.group("n").strip()
        saved = syssettings.wifi_networks()["saved"]
        hit = next((s for s in saved if s.lower() == name), None) or \
            next((s for s in saved if name in s.lower()), None)
        if not hit:
            return "I only join networks the Pi already knows: " + (", ".join(saved) or "none") + \
                ". Add new ones from the Wi-Fi menu."
        return _ask(f"Switch Wi-Fi to {hit}", lambda: syssettings.wifi_connect(hit), origin)
    if re.fullmatch(r"what(?: is|'?s) (?:my|the pi'?s|the) ip(?: address)?|(?:my )?ip address", t):
        ip = ip_address()
        return f"The Pi's address is {ip}." if ip else "The Pi isn't on a network."

    # sound output
    m = re.fullmatch(r"(?:switch|change|move) (?:the )?(?:sound|audio|output|speaker)s? to (?P<x>[\w .'-]{2,40})"
                     r"|(?:play|use) (?:the )?(?:sound|audio) (?:through|on|from) (?P<y>[\w .'-]{2,40})", t)
    if m:
        return _sound_output(m.group("x") or m.group("y"))
    if re.fullmatch(r"(?:fix|check|test) (?:the )?(?:sound|audio|speakers?)|(?:there'?s )?no sound|sound (?:check|test)"
                    r"|(?:i )?can'?t hear (?:you|anything)", t):
        fixed = heal_audio()
        if fixed:
            return fixed
        out = syssettings.audio_outputs()
        default = next((s for s in out if s["default"]), None)
        return (f"Sound plays through {default['name']} at {default['volume']}%."
                + (" It's muted." if default.get("muted") else "")) if default else "No speaker found."
    if re.fullmatch(r"what(?: is|'?s) the volume|(?:current )?volume(?: level)?|how loud is it", t):
        return desktop.volume()
    if re.fullmatch(r"(?:max(?:imum)? volume|volume (?:max|maximum|full|100)|full volume)", t):
        return desktop.volume(100)
    if re.fullmatch(r"(?:half volume|volume (?:to )?half)", t):
        return desktop.volume(50)

    # screen
    if re.fullmatch(r"(?:turn|switch) off (?:the )?(?:screen|display|monitor)|(?:turn|switch) (?:the )?(?:screen|display|monitor) off"
                    r"|(?:screen|display) off|sleep (?:the )?(?:screen|display)", t):
        _wlopm(False)
        return "Screen off. Say \"screen on\" to wake it."
    if re.fullmatch(r"(?:turn|switch) on (?:the )?(?:screen|display|monitor)|(?:turn|switch) (?:the )?(?:screen|display|monitor) on"
                    r"|(?:screen|display) on"
                    r"|wake (?:up )?(?:the )?(?:screen|display)", t):
        _wlopm(True)
        return "Screen on."
    m = re.fullmatch(r"(?:set )?(?:the )?(?:screen |display )?brightness (?:to )?(\d{1,3})(?: ?%| percent)?", t)
    if m:
        return brightness(level=int(m.group(1)))
    if re.fullmatch(r"(?:brighter|(?:increase|raise|turn up) (?:the )?brightness|brightness up|make (?:it|the screen) brighter)", t):
        return brightness(delta=20)
    if re.fullmatch(r"(?:dimmer|dim (?:the )?(?:screen|display)|(?:decrease|lower|turn down) (?:the )?brightness"
                    r"|brightness down|make (?:it|the screen) darker)", t):
        return brightness(delta=-20)
    if re.fullmatch(r"(?:what(?: is|'?s) the |which )?(?:screen|display) (?:resolution|settings|info)|what resolution(?: is the screen)?", t):
        shown = syssettings.displays()
        return " ".join(f"{d['output']}: {d.get('current') or 'off'}" + (f", scale {d['scale']}" if d.get("scale") else "")
                        + "." for d in shown) or "No screen found."

    # browser keys
    if t in KEYS:
        return press(*KEYS[t])

    # closing an app (asks first: unsaved work can be lost)
    m = re.fullmatch(r"(?:close|quit|exit) (?:the )?(?P<w>[\w .-]{2,40}?)(?: app| window)?", t)
    if m and m.group("w") not in {"tab", "this tab", "the tab", "full screen", "fullscreen"}:
        name = m.group("w")
        return _ask(f"Close {name}", lambda: control.window_action("close", name), origin)

    # music: "play lo-fi beats", "skip ahead 30 seconds"
    m = re.fullmatch(r"play (?P<q>.{2,80}?)(?: on youtube)?", t)
    if m and m.group("q") not in PLAY_WORDS and not m.group("q").startswith(("next", "the next", "previous", "the previous")):
        appindex.web_search(m.group("q"), "youtube")
        return f"Finding {m.group('q')} on YouTube."
    m = re.fullmatch(r"(?:skip|jump|go|fast)(?: forward| ahead)? (\d{1,3}) (seconds?|minutes?)|forward (\d{1,3}) (seconds?|minutes?)", t)
    if m:
        n, unit = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        return control.seek(int(n) * (60 if unit.startswith("min") else 1))
    m = re.fullmatch(r"(?:rewind|go back|skip back|jump back) (\d{1,3}) (seconds?|minutes?)", t)
    if m:
        return control.seek(-int(m.group(1)) * (60 if m.group(2).startswith("min") else 1))

    # quick status questions
    if re.fullmatch(r"what(?: is|'?s) the time(?: now)?|what time is it(?: now)?|(?:the )?time", t):
        return "It's " + dt.datetime.now().strftime("%-I:%M %p").lower().replace("am", "a.m.").replace("pm", "p.m.")
    if re.fullmatch(r"what(?: is|'?s) (?:the |today'?s )?date(?: today)?|what day is (?:it|today)|(?:today'?s )?date", t):
        return "Today is " + dt.datetime.now().strftime("%A, %-d %B %Y") + "."
    if re.fullmatch(r"(?:what(?: is|'?s) the |the )?(?:cpu |pi )?temperature|how hot is (?:the pi|it)|is the pi (?:hot|too hot)", t):
        temp = monitor.temperature()
        return f"The Pi is at {temp:.0f}°C." if temp is not None else "I can't read the temperature."
    if re.fullmatch(r"(?:system|pi) status|status report|how(?:'?s| is) the pi(?: doing)?|uptime", t):
        return system_status()
    return None
