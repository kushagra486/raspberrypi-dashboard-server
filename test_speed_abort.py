"""Speed-aware routing, short spoken answers and the abort key."""

import importlib.util
import pathlib
import sys
import threading
import time

import pytest

from pideck import agent, config, providers, router, server, speed, tools

HOST = f"127.0.0.1:{server.PORT}"
ROOT = pathlib.Path(__file__).parent


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(providers, "ENV_FILE", tmp_path / "env")
    for p in providers.PROVIDERS.values():
        monkeypatch.delenv(p["key"], raising=False)
    providers._cooldown.clear()
    router.clear()
    monkeypatch.setattr(agent.speech, "stop", lambda: None)


class Stub:
    def __init__(self, name, steps, delay=0):
        self.name, self.steps, self.messages, self.delay, self.brief = name, list(steps), [], delay, None
        self.seen_brief = []
        self.texts = []

    def add_user_text(self, t):
        self.texts.append(t)

    def step(self):
        self.seen_brief.append(self.brief)
        time.sleep(self.delay)
        return self.steps.pop(0)

    def add_tool_results(self, r):
        pass


# -- speed ------------------------------------------------------------------------

def test_speed_average_failures_and_unknowns():
    assert speed.estimate("groq") == speed.CLOUD_DEFAULT_MS
    assert speed.estimate("local") == speed.DEFAULT_MS["local"]
    speed.record("groq", 1000)
    speed.record("groq", 2000)
    assert speed.estimate("groq") == 1300            # 1000 * 0.7 + 2000 * 0.3
    speed.failed("groq")
    assert speed.estimate("groq") == 1950            # one failure in a row: half as slow again
    speed.record("groq", 1300)
    assert speed.snapshot()["groq"]["fails"] == 0


def test_voice_ranks_the_whole_chain_by_measured_speed():
    chain = ["gemini", "groq", "nvidia", "claude", "local"]
    est = {"gemini": 900, "groq": 3000, "nvidia": 1500, "claude": 4000, "local": 700}.get
    assert router.order(chain, "voice", est) == ["local", "gemini", "nvidia", "groq", "claude"]
    # quick: cloud providers fastest first, Claude and local keep their slots
    assert router.order(chain, "quick", est) == ["gemini", "nvidia", "groq", "claude", "local"]
    # other tasks: topic order, but a slow provider drops behind
    slow = {"nvidia": 15_000}.get
    assert router.order(chain, "code", lambda c: slow(c, 2000)) == ["groq", "gemini", "nvidia", "claude", "local"]
    assert router.order(chain, "code") == ["nvidia", "groq", "gemini", "claude", "local"]


def test_spoken_question_is_brief_timed_and_routed_fast(monkeypatch):
    made = {}

    def make(self, name):
        made[name] = Stub(name, [("Paris.", [], False)])
        return made[name]
    monkeypatch.setattr(agent.Session, "_make", make)
    for k in ("GEMINI_API_KEY", "GROQ_API_KEY"):
        monkeypatch.setenv(k, "k" * 20)
    speed.record("gemini", 4000)
    speed.record("groq", 600)
    out = agent.Session().send("what is the capital of france and why", voice=True)
    assert out["task"] == "voice" and out["backend"] == "groq" and out["voice"] is True
    assert made["groq"].seen_brief == [True]
    assert speed.snapshot()["groq"]["n"] == 2


def test_spoken_hint_goes_to_the_model_not_the_history(monkeypatch):
    stub = Stub("local", [("Hi.", [], False), ("Hi again.", [], False)])
    monkeypatch.setattr(agent.Session, "_candidates", lambda self: ["local"])
    monkeypatch.setattr(agent.Session, "_make", lambda self, name: stub)
    s = agent.Session()
    s.send("hello there", voice=True)
    s.send("and again", voice=True)
    assert stub.texts == ["and again" + agent.SPOKEN_HINT]
    assert ("user", "and again") in s.transcript


def test_stop_phrases():
    for t in ("abort", "Friday, stop", "hey jarvis never mind", "cancel that", "stop talking!", "shut up"):
        assert agent.is_stop_command(t), t
    for t in ("stop the music", "how do I stop a docker container", "cancel my timer", "stopwatch"):
        assert not agent.is_stop_command(t), t


# -- abort ------------------------------------------------------------------------

def test_abort_cuts_a_slow_answer_short(monkeypatch):
    slow = Stub("local", [("Too late.", [], False)], delay=3)
    monkeypatch.setattr(agent.Session, "_candidates", lambda self: ["local"])
    monkeypatch.setattr(agent.Session, "_make", lambda self, name: slow)
    s = agent.get_session()
    box = {}
    t = threading.Thread(target=lambda: box.update(out=s.send("tell me a long story")))
    t.start()
    time.sleep(0.3)
    started = time.monotonic()
    result = agent.abort_all()
    t.join(timeout=2)
    assert not t.is_alive() and time.monotonic() - started < 2
    assert result["turns"] == 1
    assert box["out"]["aborted"] is True and box["out"]["events"][-1]["text"] == "Stopped."
    assert s.backend is None and router.recent(1)[0]["status"] == "stopped"


def test_abort_clears_waiting_approvals(monkeypatch):
    stub = Stub("local", [("", [("c1", "run_command", {"command": "ls", "reason": "look"})], False)])
    monkeypatch.setattr(agent.Session, "_candidates", lambda self: ["local"])
    monkeypatch.setattr(agent.Session, "_make", lambda self, name: stub)
    s = agent.get_session()
    assert s.send("list files")["pending"]
    assert agent.abort_all()["turns"] >= 1
    assert s.pending == [] and s.backend is None


def test_abort_stops_running_commands():
    box = {}
    t = threading.Thread(target=lambda: box.update(out=tools._run("sleep 30; echo never", timeout=60, shell=True)))
    t.start()
    for _ in range(50):
        if tools._running:
            break
        time.sleep(0.05)
    assert tools.abort_commands() == 1
    t.join(timeout=5)
    assert box["out"] == "Stopped with the abort key."


def test_abort_api_and_stop_phrase_need_no_idle_session():
    c = server.app.test_client()
    h = {"X-PiDeck-Token": server.TOKEN, "Host": HOST}
    assert c.post("/api/abort", headers={"Host": HOST}).status_code == 403
    assert c.post("/api/abort", headers=h).json["ok"] is True
    r = c.post("/api/agent/chat", json={"text": "Friday, stop"}, headers=h).json
    assert r["aborted"] is True and r["events"][0]["text"] == "Nothing to stop."


def test_abort_key_added_to_labwc_once():
    spec = importlib.util.spec_from_file_location("pideck_keys", ROOT / "scripts" / "pideck-keys.py")
    keys = importlib.util.module_from_spec(spec)
    sys.modules["pideck_keys"] = keys
    spec.loader.exec_module(keys)
    bare = '<?xml version="1.0"?>\n<openbox_config xmlns="http://openbox.org/3.4/rc">\n  <libinput/>\n</openbox_config>\n'
    once = keys.add_abort_keys(bare, "/home/pi/pideck/scripts/pideck-abort.sh")
    assert "<default />" in once and once.count("pideck-abort.sh") == 2 and 'key="W-Escape"' in once
    assert keys.add_abort_keys(once, "/x/pideck-abort.sh") == once
    own = bare.replace("<libinput/>", "<keyboard><keybind key='W-t'/></keyboard>")
    mine = keys.add_abort_keys(own, "/s/pideck-abort.sh")
    assert "<default />" not in mine and "W-t" in mine and "C-A-Escape" in mine


def test_nvidia_picks_a_live_model(monkeypatch):
    listing = {"data": [{"id": "moonshotai/kimi-k3.1-pro"}, {"id": "mistralai/mistral-large-4-1t-a52b"},
                        {"id": "nvidia/nemotron-3-ultra-550b-a55b"}, {"id": "nvidia/nemotron-3.5-super-vl-120b-a12b"}]}
    monkeypatch.setattr(providers, "_request", lambda *a, **k: listing)
    providers._models.pop("nvidia", None)
    assert providers.model_for("nvidia") == "nvidia/nemotron-3.5-super-vl-120b-a12b"
    providers._models.pop("nvidia", None)
