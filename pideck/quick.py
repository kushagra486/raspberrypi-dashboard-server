"""Instant commands: plain requests like "open firefox", "pause", "volume up",
"set a timer for 10 minutes" or "search youtube for lo-fi" run straight away,
without waiting for an AI model. Anything that isn't a clear, simple command
returns None and goes to the assistant as usual.

On a Pi the local model takes several seconds per reply, so this makes the
everyday things feel immediate, and it works with no model at all.
"""

import re
import shutil
import subprocess

from . import apps, appindex, briefing, control, desktop, handsfree, memory, monitor, reminders

MAX_LEN = 90
WORD_NUMBERS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "forty-five": 45, "sixty": 60,
    "half an": 0.5, "a half": 0.5,
}
UNITS = {"s": 1, "sec": 1, "second": 1, "m": 60, "min": 60, "minute": 60, "h": 3600, "hr": 3600, "hour": 3600}
DURATION = r"(?P<n>\d+(?:\.\d+)?|half an|" + "|".join(sorted(WORD_NUMBERS, key=len, reverse=True)) + \
           r")\s*(?P<u>seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)\b"
ENGINE_WORDS = {"youtube": "youtube", "google": "google", "wikipedia": "wikipedia", "wiki": "wikipedia",
                "maps": "maps", "google maps": "maps", "duckduckgo": "duckduckgo", "images": "images",
                "news": "news", "github": "github", "amazon": "amazon", "reddit": "reddit"}
BROWSER_WORDS = {"chromium": "chromium", "chrome": "chromium", "brave": "brave", "firefox": "firefox"}
POLITE = re.compile(r"^(?:(?:hey |ok |okay )?(?:jarvis|friday|nova)[, ]+)?(?:please |can you |could you |would you )?(.*?)[.!?]*(?: please)?$")


def _seconds(n, unit):
    value = WORD_NUMBERS.get(n)
    if value is None:
        value = float(n)
    unit = unit.rstrip("s") if len(unit) > 1 else unit
    return int(value * UNITS.get(unit, UNITS.get(unit[:3], UNITS.get(unit[0], 60))))


def _clean(text):
    t = re.sub(r"\s+", " ", (text or "").strip().lower())
    m = POLITE.match(t)
    return (m.group(1) if m else t).strip()


def _volume_step(delta):
    if shutil.which("wpctl"):
        sign = "+" if delta > 0 else "-"
        subprocess.run(["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", f"{abs(delta)}%{sign}"],
                       check=False, timeout=5)
        return desktop.volume()
    current = re.search(r"(\d+)%", desktop.volume() or "")
    level = int(current.group(1)) if current else 50
    return desktop.volume(max(0, min(100, level + delta)))


def _open(target, browser=None):
    """Open an app by name, or a website."""
    target = target.strip().strip('"').removeprefix("the ").removesuffix(" app").strip()
    if not target:
        return None
    if re.match(r"^(https?://)?[\w-]+(\.[\w-]+)+(/\S*)?$", target):
        return appindex.open_url(target, browser)
    if target in BROWSER_WORDS and not browser:
        return appindex.open_url("https://www.google.com", BROWSER_WORDS[target]) \
            if BROWSER_WORDS[target] in {b["id"] for b in appindex.browsers()} else None
    # The launcher's own catalog first (YouTube, Netflix, Kodi…), then everything installed.
    for entry in apps.load_catalog():
        if entry["name"].lower() == target and entry["installed"] and not entry.get("builtin"):
            ok, msg = apps.launch(entry["id"])
            return msg
    hit = appindex.best_match(target)
    if hit and (target in hit["name"].lower() or hit["name"].lower() in target or target == hit["id"].lower()):
        ok, msg = appindex.launch(hit["id"])
        return msg
    return None


clean = _clean


def handle(text, origin="pi"):
    """Return a reply if `text` is a simple command we can do right now, else None.
    origin is "pi" or "phone" (spoken at the phone: it can't start a shutdown)."""
    t = _clean(text)
    if not t or len(t) > MAX_LEN:
        return None
    handsfree.wake_screen()
    try:
        return handsfree.dispatch(t, origin) or _dispatch(t, text)
    except (control.Missing, ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        return f"Couldn't do that: {exc}"


def _dispatch(t, raw=""):
    # media
    if t in {"pause", "pause music", "pause the music", "pause it", "pause video", "stop the music", "stop music"}:
        return control.media("pause")
    if t in {"play", "resume", "play music", "resume music", "unpause", "continue playing", "play it"}:
        return control.media("play")
    if t in {"next", "skip", "next song", "next track", "skip song", "skip this", "skip track", "next video"}:
        return control.media("next")
    if t in {"previous", "previous song", "previous track", "go back a song", "last song"}:
        return control.media("previous")
    if re.fullmatch(r"(what'?s|what is) (playing|this song)( now)?", t):
        return control.media("status")

    # volume
    if t in {"mute", "mute sound", "mute the sound", "mute audio"}:
        return desktop.volume(mute=True)
    if t in {"unmute", "unmute sound", "sound on"}:
        return desktop.volume(mute=False)
    if re.fullmatch(r"(turn (it|the volume) up|volume up|louder|increase (the )?volume)", t):
        return _volume_step(10)
    if re.fullmatch(r"(turn (it|the volume) down|volume down|quieter|lower (the )?volume|decrease (the )?volume)", t):
        return _volume_step(-10)
    m = re.fullmatch(r"(?:set )?(?:the )?volume (?:to )?(\d{1,3})(?: ?%| percent)?", t)
    if m:
        return desktop.volume(int(m.group(1)))

    # memory, briefing, alerts
    m = re.fullmatch(r"remember (?:that )?(?P<fact>.{3,})", t)
    if m and not re.match(r"(?:to |me )", m.group("fact")):
        fact = m.group("fact")
        at = raw.lower().find(fact)   # keep the user's own capitals
        return memory.remember(raw[at:at + len(fact)] if at >= 0 else fact)
    m = re.fullmatch(r"forget (?:that |about )(?P<what>.{3,})|forget (?P<all>everything)", t)
    if m:
        return memory.forget(m.group("what") or m.group("all"))
    if re.fullmatch(r"what do you (?:remember|know about me)|(?:show |list )?(?:my )?(?:memories|notes)", t):
        facts = memory.facts()
        return ("Here's what I remember: " + "; ".join(f["text"] for f in facts) + ".") if facts \
            else "Nothing yet. Say \"remember that\" and a fact."
    if re.fullmatch(r"(?:good )?morning(?: jarvis)?|(?:give me (?:the |my )?|daily |morning )?briefing"
                    r"|what'?s (?:up|new) today", t):
        return briefing.compose()
    if re.fullmatch(r"(?:any )?(?:alerts|warnings)|(?:is )?(?:everything|the pi) (?:ok|okay|alright|fine)\??"
                    r"|any problems\??", t):
        items = list(monitor.recent)[:3]
        if items:
            return "Recent alerts: " + " ".join(a["text"] for a in items)
        problems = monitor.checks()
        return " ".join(p[2] for p in problems) if problems else "All systems normal."

    # timers and reminders
    m = re.fullmatch(r"(?:set |start )?(?:a |an )?" + DURATION + r" timer", t) or \
        re.fullmatch(r"(?:set |start )?(?:a )?timer (?:for )?" + DURATION, t)
    if m:
        secs = _seconds(m.group("n"), m.group("u"))
        reminders.add(secs, "Timer")
        return f"Timer set for {reminders.describe_wait(secs)}."
    m = re.fullmatch(r"remind me (?:to |about )?(?P<what>.+?) in " + DURATION, t) or \
        re.fullmatch(r"(?:in " + DURATION + r",? )remind me (?:to |about )?(?P<what>.+)", t) or \
        re.fullmatch(r"remind me in " + DURATION + r" (?:to |about )?(?P<what>.+)", t)
    if m:
        secs = _seconds(m.group("n"), m.group("u"))
        reminders.add(secs, m.group("what"))
        return f"I'll remind you to {m.group('what')} in {reminders.describe_wait(secs)}."
    if re.fullmatch(r"(list |show |what are )?(my )?(timers|reminders)", t):
        items = reminders.upcoming()
        return "; ".join(f"{i['label']} in {reminders.describe_wait(i['in_seconds'])}" for i in items) \
            or "No timers or reminders."
    if re.fullmatch(r"(cancel|stop|clear) (the |my |all )?(timers?|reminders?)", t):
        items = reminders.upcoming()
        for i in items:
            reminders.cancel(i["id"])
        return f"Cancelled {len(items)}." if items else "There weren't any."

    # screenshots
    if re.fullmatch(r"(take a |take |grab a )?screen ?shot", t):
        return f"Saved a screenshot to {control.screenshot()}"

    # weather
    m = re.fullmatch(r"(?:what'?s the |how'?s the )?weather(?: like)?(?: in (?P<place>[\w ,.-]{2,40}))?(?: today)?", t)
    if m:
        w = control.weather(m.group("place") or "")
        nxt = w["forecast"][1] if len(w["forecast"]) > 1 else None
        return (f"{w['place']}: {w['summary']}, {w['temp_c']}°C (feels {w['feels_like_c']}°C)."
                + (f" Tomorrow {nxt['min_c']}–{nxt['max_c']}°C, {nxt['summary'].lower()}." if nxt else ""))

    # web search
    m = re.fullmatch(r"(?:search|look up|find)(?: for)? (?P<q>.+?) on (?P<e>youtube|google|wikipedia|wiki|maps|google maps|"
                     r"amazon|reddit|github|duckduckgo)", t) or \
        re.fullmatch(r"(?:search )?(?P<e>youtube|google|wikipedia|wiki|amazon|reddit|github|duckduckgo)(?: search)?"
                     r"(?: for)? (?P<q>.+)", t)
    if m:
        engine = ENGINE_WORDS[m.group("e")]
        return appindex.web_search(m.group("q"), engine)
    m = re.fullmatch(r"(?:search the web for|search for|search|look up) (?P<q>.+)", t)
    if m:
        return appindex.web_search(m.group("q"), "google")
    m = re.fullmatch(r"(?:show me |find )?(?:directions to|where is|map of) (?P<q>.+)", t)
    if m:
        return appindex.web_search(m.group("q"), "maps")

    # windows
    m = re.fullmatch(r"(?:switch to|focus|go to|bring up|show) (?P<w>[\w .-]{2,40}?)(?: window)?", t)
    if m and not re.search(r"\.\w{2,}$", m.group("w")):
        try:
            return control.window_action("focus", m.group("w"))
        except (ValueError, control.Missing):
            if t.startswith(("switch", "focus")):
                raise
            # "go to firefox" with no Firefox window: fall through and open it.
    m = re.fullmatch(r"(?:minimi[sz]e|hide) (?P<w>[\w .-]{2,40}?)(?: window)?", t)
    if m:
        return control.window_action("minimize", m.group("w"))
    m = re.fullmatch(r"(?:make )?(?P<w>[\w .-]{2,40}?) (?:full ?screen)", t) or re.fullmatch(
        r"(?:full ?screen|maximi[sz]e) (?P<w>[\w .-]{2,40}?)(?: window)?", t)
    if m:
        return control.window_action("fullscreen" if "full" in t else "maximize", m.group("w"))

    # open an app or a website
    m = re.fullmatch(r"(?:open|launch|start|run|go to|visit) (?P<x>.+?)(?: (?:in|with|on) (?P<b>chromium|chrome|brave|firefox))?", t)
    if m:
        return _open(m.group("x"), BROWSER_WORDS.get(m.group("b") or ""))
    return None
