"""Hands-free system commands: spoken confirmations, power, Bluetooth, Wi-Fi, screen, keys, status."""

import re
import subprocess

import pytest

from pideck import agent, appindex, control, desktop, events, handsfree, quick, syssettings, voice


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    handsfree.cancel()
    handsfree._screen_off[0] = False
    monkeypatch.setattr(handsfree, "_later", lambda fn, delay=0: fn())
    yield
    handsfree.cancel()


def test_wake_words_are_stripped():
    for said in ("hey friday, pause", "Friday pause", "ok nova pause", "hey jarvis pause please"):
        assert quick.clean(said) == "pause"


def test_shutdown_needs_a_spoken_yes(monkeypatch):
    done = []
    monkeypatch.setattr(desktop, "power", lambda action: done.append(action))
    assert quick.handle("hey friday shut down the pi") == "Shut down the Pi? Say yes or no."
    assert handsfree.expecting() and not done
    assert quick.handle("yes") == "Shutting down. Goodbye."
    assert done == ["poweroff"] and not handsfree.expecting()


def test_no_cancels_and_a_late_yes_does_nothing(monkeypatch):
    done = []
    monkeypatch.setattr(desktop, "power", lambda action: done.append(action))
    quick.handle("reboot")
    assert quick.handle("no") == "Cancelled."
    quick.handle("restart the pi")
    handsfree._pending["at"] -= handsfree.CONFIRM_SECONDS + 1
    assert not handsfree.expecting()
    assert handsfree.dispatch("yes") is None and not done


def test_power_from_the_phone_is_refused(monkeypatch):
    monkeypatch.setattr(desktop, "power", lambda action: pytest.fail("must not run"))
    reply = quick.handle("shut down", origin="phone")
    assert "at the pi itself" in reply.lower() and not handsfree.expecting()


def test_plain_turn_off_is_not_a_shutdown():
    assert handsfree.dispatch("turn off") is None
    assert not handsfree.expecting()


def test_abort_cancels_a_waiting_question(monkeypatch):
    monkeypatch.setattr(agent.tools, "abort_commands", lambda: 0)
    monkeypatch.setattr(agent.speech, "stop", lambda: None)
    quick.handle("log out")
    assert handsfree.expecting()
    agent.abort_all()
    assert not handsfree.expecting()


def test_session_reports_expect_reply(monkeypatch):
    session = agent.Session()
    result = session.send("shut down the computer", voice=True)
    assert result["backend"] == "instant" and result["expect_reply"] is True and result["voice"] is True
    assert "Say yes or no" in agent.spoken_text(result)


def test_spoken_yes_answers_an_approval_card(monkeypatch):
    session = agent.Session()
    session.pending = [{"id": "c1", "name": "run_command", "summary": "sudo apt update", "reason": "", "args": {}}]
    got = []
    monkeypatch.setattr(agent.Session, "resolve", lambda self, d: got.append(d) or {"ok": True})
    session.send("yes please", voice=True)
    session.send("no", voice=True)
    assert got == [{"c1": True}, {"c1": False}]


def test_spoken_text_includes_the_approval_question():
    result = {"events": [{"type": "assistant", "text": "I'll update the packages."}],
              "pending": [{"id": "1", "name": "run_command", "summary": "sudo apt update", "reason": ""}]}
    text = agent.spoken_text(result)
    assert text.startswith("I'll update the packages.") and "sudo apt update" in text and "yes or no" in text


def test_bluetooth_power_and_connect(monkeypatch):
    calls = []
    monkeypatch.setattr(syssettings, "radio", lambda kind, on: calls.append((kind, on)) or f"{kind} {on}")
    monkeypatch.setattr(handsfree.shutil, "which", lambda tool: "/usr/bin/" + tool)

    def bt(action="list", address=None):
        if action == "list":
            return [{"address": "29:A6:43:D2:42:59", "name": "KDM-88 DiscoBar", "connected": False}]
        calls.append((action, address))
        return f"{action}ed"
    monkeypatch.setattr(control, "bluetooth", bt)
    quick.handle("turn bluetooth off")
    quick.handle("enable bluetooth")
    assert calls[:2] == [("bluetooth", False), ("bluetooth", True)]
    assert "DiscoBar" in quick.handle("connect to my discobar speaker")
    assert calls[-1] == ("connect", "29:A6:43:D2:42:59")
    assert "Nothing is connected" in quick.handle("bluetooth devices")
    # Not a paired device: not a Bluetooth command (falls through to the chat).
    assert handsfree.dispatch("connect to the internet") is None


def test_wifi_off_asks_first_and_on_does_not(monkeypatch):
    calls = []
    monkeypatch.setattr(syssettings, "radio", lambda kind, on: calls.append((kind, on)) or "ok")
    assert quick.handle("wifi on") == "ok" and calls == [("wifi", True)]
    assert "Say yes or no" in quick.handle("turn off the wifi")
    assert calls == [("wifi", True)]
    quick.handle("yes")
    assert calls[-1] == ("wifi", False)


def test_join_only_saved_networks(monkeypatch):
    monkeypatch.setattr(syssettings, "wifi_networks", lambda: {"saved": ["HomeNet"], "in_range": [], "wifi_on": True})
    joined = []
    monkeypatch.setattr(syssettings, "wifi_connect", lambda n: joined.append(n) or f"Connected to {n}.")
    assert "Add new ones" in quick.handle("connect to wifi cafe")
    assert "Switch Wi-Fi to HomeNet" in quick.handle("connect to wifi homenet")
    assert quick.handle("yes") == "Connected to HomeNet." and joined == ["HomeNet"]


def test_existing_instant_commands_still_win(monkeypatch):
    seen = []
    monkeypatch.setattr(control, "media", lambda a: seen.append(a) or a)
    monkeypatch.setattr(appindex, "web_search", lambda q, e="google", browser=None: seen.append((q, e)) or "opened")
    quick.handle("pause")
    quick.handle("play music")
    assert quick.handle("play lo-fi beats") == "Finding lo-fi beats on YouTube."
    assert seen == ["pause", "play", ("lo-fi beats", "youtube")]


def test_browser_keys(monkeypatch):
    pressed = []
    monkeypatch.setattr(handsfree, "press", lambda mods, key: pressed.append((mods, key)) or "Done.")
    for said in ("new tab", "scroll down", "go back", "zoom in"):
        quick.handle(said)
    assert pressed == [("ctrl", "t"), (None, "Next"), ("alt", "Left"), ("ctrl", "plus")]


def test_press_builds_wtype_args(monkeypatch):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setattr(handsfree.shutil, "which", lambda tool: "/usr/bin/wtype")
    ran = []
    monkeypatch.setattr(handsfree.subprocess, "run", lambda args, **kw: ran.append(args))
    handsfree.press("ctrl+shift", "t")
    assert ran == [["/usr/bin/wtype", "-M", "ctrl", "-M", "shift", "-k", "t", "-m", "shift", "-m", "ctrl"]]


def test_close_app_asks_first(monkeypatch):
    closed = []
    monkeypatch.setattr(control, "window_action", lambda a, m: closed.append((a, m)) or "Closed.")
    assert quick.handle("close firefox") == "Close firefox? Say yes or no."
    assert quick.handle("yes") == "Closed." and closed == [("close", "firefox")]


def test_screen_off_and_back_on_with_any_command(monkeypatch):
    ran = []
    monkeypatch.setattr(handsfree.shutil, "which", lambda tool: "/usr/bin/" + tool)
    monkeypatch.setattr(handsfree.subprocess, "run",
                        lambda args, **kw: ran.append(args[1]) or subprocess.CompletedProcess(args, 0, "", ""))
    assert quick.handle("turn off the screen").startswith("Screen off")
    assert ran == ["--off"] and handsfree._screen_off[0]
    monkeypatch.setattr(desktop, "volume", lambda *a, **k: "Volume 50%")
    quick.handle("what's the volume")
    assert ran == ["--off", "--on"] and not handsfree._screen_off[0]


def test_brightness_without_a_backlight_says_so(monkeypatch):
    monkeypatch.setattr(handsfree.shutil, "which", lambda tool: None)
    assert "screen's own buttons" in quick.handle("brightness 40")


def test_status_questions(monkeypatch):
    assert re.fullmatch(r"It's \d{1,2}:\d\d [ap]\.m\.", quick.handle("what time is it"))
    assert quick.handle("what's the date").startswith("Today is ")
    monkeypatch.setattr(handsfree.monitor, "temperature", lambda: 51.4)
    assert quick.handle("how hot is the pi") == "The Pi is at 51°C."
    assert quick.handle("system status").startswith("The Pi: 51°C")


def test_heal_audio_switches_hdmi_on(monkeypatch):
    ran = []
    monkeypatch.setattr(syssettings, "audio_outputs", lambda: [
        {"name": "Built-in Audio Digital Stereo (HDMI)" if ran else "Dummy Output", "default": True}])
    monkeypatch.setattr(handsfree, "_hdmi_cards_with_screen", lambda: ["1"])
    monkeypatch.setattr(handsfree.shutil, "which", lambda tool: "/usr/bin/" + tool)
    monkeypatch.setattr(handsfree.time, "sleep", lambda s: None)
    cards = ('Card #48\n\tName: alsa_card.platform-107c706400.hdmi\n\t\tapi.alsa.card = "1"\n'
             '\tProfiles:\n\t\toutput:hdmi-stereo: Digital Stereo (HDMI) Output (sinks: 1)\n')

    def run(args, **kw):
        ran.append(args)
        return subprocess.CompletedProcess(args, 0, cards if args[:2] == ["pactl", "list"] else "", "")
    monkeypatch.setattr(handsfree.subprocess, "run", run)
    assert handsfree.heal_audio() == "Sound fixed: it plays through Built-in Audio Digital Stereo (HDMI)."
    assert ["pactl", "set-card-profile", "alsa_card.platform-107c706400.hdmi", "output:hdmi-stereo"] in ran
    assert not any("wireplumber" in a for a in ran)


def test_heal_audio_leaves_working_sound_alone(monkeypatch):
    monkeypatch.setattr(syssettings, "audio_outputs", lambda: [{"name": "HDMI", "default": True}])
    monkeypatch.setattr(handsfree.subprocess, "run", lambda *a, **k: pytest.fail("must not touch sound"))
    assert handsfree.heal_audio() is None


def test_heard_with_no_screen_is_answered_headless(monkeypatch):
    got = []
    mgr = voice.VoiceManager(publish=lambda ev: None)
    mgr.headless = got.append

    class Src:
        def __iter__(self):
            return iter([b"x"] * 3)

        def close(self):
            pass

    class STT:
        def transcribe(self, pcm):
            return "what time is it"

    class EP:
        def reset(self):
            pass

        def feed(self, frame):
            return "done"

        def audio(self):
            return b""
    monkeypatch.setattr(voice, "Endpointer", EP)
    monkeypatch.setattr(events, "listeners", lambda: 0)
    mgr.force_listen.set()
    mgr._run(Src(), None, STT())
    import time
    for _ in range(50):
        if got:
            break
        time.sleep(0.01)
    assert got == ["what time is it"]


def test_follow_up_only_while_standing_by():
    mgr = voice.VoiceManager(publish=lambda ev: None)
    assert mgr.follow_up() is False


def test_volume_is_speakable():
    assert desktop.speakable_volume("Volume: 0.80\n") == "Volume 80%."
    assert desktop.speakable_volume("Volume: 0.35 [MUTED]") == "Volume 35%, muted."


def test_what_is_and_whats_both_work(monkeypatch):
    monkeypatch.setattr(desktop, "volume", lambda *a, **k: "Volume 80%.")
    assert quick.handle("what is the volume") == quick.handle("what's the volume") == "Volume 80%."
    assert quick.handle("what is my ip").startswith(("The Pi's address", "The Pi isn't"))
