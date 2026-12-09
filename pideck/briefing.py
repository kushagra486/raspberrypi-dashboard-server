"""The morning briefing: weather, timers, GitHub, the Pi's health, any alerts."""

import datetime
import shutil

from . import control, github, monitor, reminders


def compose():
    hour = datetime.datetime.now().hour
    greeting = "Good morning" if hour < 12 else "Good afternoon" if hour < 17 else "Good evening"
    parts = [f"{greeting}. It's {datetime.datetime.now():%A, %-d %B}."]
    try:
        w = control.weather()
        today = (w.get("forecast") or [{}])[0]
        line = f"{w['summary']} and {w['temp_c']} degrees in {w['place']}"
        if today.get("max_c") is not None:
            line += f", up to {today['max_c']} today"
        if today.get("rain_chance", 0) >= 50:
            line += f", with a {today['rain_chance']}% chance of rain"
        parts.append(line + ".")
    except (OSError, ValueError, KeyError):
        pass
    items = reminders.upcoming()
    if items:
        nxt = items[0]
        parts.append(f"{len(items)} reminder{'s' if len(items) != 1 else ''} set; next: {nxt['label']} "
                     f"in {reminders.describe_wait(nxt['in_seconds'])}.")
    try:
        gh = github.overview()
        if gh.get("signed_in"):
            n = len(gh.get("notifications") or [])
            reviews = len((gh.get("pull_requests") or {}).get("review_requested") or [])
            if n or reviews:
                parts.append(f"GitHub: {n} notification{'s' if n != 1 else ''}"
                             + (f", {reviews} pull request{'s' if reviews != 1 else ''} waiting for your review"
                                if reviews else "") + ".")
    except Exception:  # GitHub is optional; never let it spoil the briefing
        pass
    usage = shutil.disk_usage("/")
    temp = monitor.temperature()
    health = f"The Pi is fine: disk {usage.used * 100 // usage.total}% full"
    if temp is not None:
        health += f", {temp:.0f} degrees"
    parts.append(health + ".")
    alerts = [a["text"] for a in list(monitor.recent)[:2]]
    if alerts:
        parts.append("Recent alerts: " + " ".join(alerts))
    return " ".join(parts)
