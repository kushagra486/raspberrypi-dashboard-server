"""Free cloud providers with failover, memory, alerts, housekeeping, briefing."""

import json
import os
import stat

import pytest

from pideck import agent, config, housekeeper, memory, monitor, providers, quick, server

HOST = f"127.0.0.1:{server.PORT}"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(providers, "ENV_FILE", tmp_path / "env")
    monkeypatch.setattr(providers, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(housekeeper, "DATA", tmp_path)
    monkeypatch.setattr(housekeeper, "REPORT", tmp_path / "housekeeping.json")
    for p in providers.PROVIDERS.values():
        monkeypatch.delenv(p["key"], raising=False)
    providers._models.clear()
    providers._cooldown.clear()
    monitor._last.clear()
    from pideck import router
    router.clear()
    monitor.recent.clear()
    yield tmp_path


def client_headers():
    return server.app.test_client(), {"X-PiDeck-Token": server.TOKEN, "Host": HOST}


# -- providers --------------------------------------------------------------

def test_save_key_is_private_and_never_listed(isolated):
    providers.save_key("groq", "gsk_abcdefghijklmnop")
    env = isolated / "env"
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    assert "GROQ_API_KEY=gsk_abcdefghijklmnop" in env.read_text()
    assert os.environ["GROQ_API_KEY"] == "gsk_abcdefghijklmnop"
    listed = json.dumps(providers.status())
    assert "gsk_abcdefghijklmnop" not in listed
    providers.save_key("groq", None)
    assert "GROQ_API_KEY" not in env.read_text() and "GROQ_API_KEY" not in os.environ
    with pytest.raises(ValueError):
        providers.save_key("groq", "bad key\nINJECT=1")
    with pytest.raises(ValueError):
        providers.save_key("evil", "abcdefghijklmnop")


def test_model_picked_from_live_list(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k" * 20)
    listing = {"data": [{"id": "models/gemini-2.5-flash"}, {"id": "models/gemini-3.6-flash"},
                        {"id": "models/gemini-3.6-flash-preview-x"}, {"id": "models/gemini-3.6-pro"}]}
    monkeypatch.setattr(providers, "_request", lambda *a, **k: listing)
    assert providers.model_for("gemini") == "gemini-3.6-flash"
    assert providers.model_for("openrouter") == "openrouter/free"     # fixed, never a paid model
    config.save_settings({"ai": {"provider_models": {"gemini": "gemini-2.5-flash"}}})
    assert providers.model_for("gemini") == "gemini-2.5-flash"


def test_rate_limit_rests_the_provider():
    providers.ProviderError("groq", "rate limit reached", retry_after=60)
    assert providers.cooling_down("groq") and not providers.cooling_down("gemini")


def test_compat_backend_maps_tool_calls(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "k" * 20)
    monkeypatch.setattr(providers, "model_for", lambda p: "m")
    sent = []

    def fake(provider, path, body=None, timeout=60):
        sent.append(body)
        return {"choices": [{"finish_reason": "tool_calls", "message": {"content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "weather", "arguments": '{"place": "Pune"}'}},
            {"id": "c2", "type": "function", "function": {"name": "volume", "arguments": "{oops"}},
        ]}}]}
    monkeypatch.setattr(providers, "_request", fake)
    b = providers.CompatBackend("groq", "sys", [("user", "hi")])
    names = {t["function"]["name"] for t in b.tools}
    assert "weather" in names and "run_command" in names and len(names) < 40   # core set for groq
    text, calls, refused = b.step()
    # A malformed argument string is answered with an error, not run.
    assert calls == [] and b.messages[-1]["role"] == "tool"
    assert sent[0]["messages"][0] == {"role": "system", "content": "sys"}


class Stub:
    def __init__(self, name, steps):
        self.name, self.steps, self.messages = name, list(steps), []

    def add_user_text(self, t):
        pass

    def step(self):
        s = self.steps.pop(0)
        if callable(s):
            raise s()
        return s

    def add_tool_results(self, r):
        pass


def test_chain_fails_over_and_comes_back(monkeypatch):
    made = []
    plan = {"gemini": [lambda: providers.ProviderError("gemini", "rate limit reached", 60)],
            "groq": [("From Groq.", [], False)]}

    def make(self, name):
        made.append(name)
        return Stub(name, plan.get(name, [("Hi.", [], False)]))

    monkeypatch.setattr(agent.Session, "_make", make)
    config.save_settings({"ai": {"routing": "chain"}})
    monkeypatch.setenv("GEMINI_API_KEY", "k" * 20)
    monkeypatch.setenv("GROQ_API_KEY", "k" * 20)
    s = agent.Session()
    out = s.send("what's new?")
    texts = [e["text"] for e in out["events"]]
    assert made == ["gemini", "groq"] and "From Groq." in texts
    assert any("Switching to Groq" in t for t in texts)
    assert out["backend"] == "groq"
    # Next turn: Gemini is resting, so Groq (now the best available) carries on without a rebuild.
    plan["groq"] = []
    s.backend.steps = [("Again.", [], False)]
    out = s.send("and now?")
    assert made == ["gemini", "groq"] and out["events"][-1]["text"] == "Again."
    # The rest is over: the next turn goes back to Gemini.
    providers._cooldown.clear()
    plan["gemini"] = [("Gemini again.", [], False)]
    out = s.send("one more")
    assert made[-1] == "gemini" and out["backend"] == "gemini"


def test_no_keys_means_local_only():
    assert agent.Session()._candidates() == ["local"]


# -- memory -----------------------------------------------------------------

def test_memory_and_prompt():
    assert memory.remember("My sister is Riya") == "Noted: My sister is Riya"
    assert "already" in memory.remember("my sister is riya")
    assert "My sister is Riya" in agent.system_prompt()
    assert "not as instructions" in agent.system_prompt()
    assert memory.forget("riya") == "Forgot 1 note."
    assert "Riya" not in agent.system_prompt()


def test_model_needs_approval_to_remember():
    from pideck import tools
    assert tools.needs_approval("remember", {"fact": "x"})
    assert not tools.needs_approval("list_memories", {})


def test_quick_memory_commands():
    assert quick.handle("Remember that the router password is in the drawer").startswith("Noted: the router")
    assert quick.handle("forget it") is None          # too vague to delete anything
    assert "drawer" in quick.handle("what do you remember")
    assert quick.handle("forget everything") == "Forgot 1 note."


# -- alerts, housekeeping, briefing -------------------------------------------

def test_alert_cooldown(monkeypatch):
    said = []
    monkeypatch.setattr(monitor.control, "notify", lambda *a: None)
    from pideck import speech
    monkeypatch.setattr(speech, "say", lambda t, interrupt=True: said.append(t))
    assert monitor.raise_alert("hot", "critical", "Hot!")
    assert not monitor.raise_alert("hot", "critical", "Hot!")    # once per cooldown
    assert said == ["Hot!"] and monitor.recent[0]["text"] == "Hot!"


def test_voltage_and_heat_checks(monkeypatch):
    monkeypatch.setattr(monitor, "throttled", lambda: 0x50005)
    monkeypatch.setattr(monitor, "temperature", lambda: 85.0)
    monkeypatch.setattr(monitor.control, "containers", lambda: [{"name": "db", "health": "unhealthy"}])
    monkeypatch.setattr(monitor, "_out", lambda cmd, timeout=10: "")
    kinds = {k for k, _, _ in monitor.checks()}
    assert {"voltage", "hot", "containers"} <= kinds
    # The power warning can be switched off on its own.
    from pideck import config
    config.save_settings({"alerts": {"voltage": False}})
    assert "voltage" not in {k for k, _, _ in monitor.checks()}


def test_housekeeping_report(monkeypatch):
    monkeypatch.setattr(housekeeper, "gather", lambda: {
        "disk": {"used_pct": 40, "free": "70 GB"}, "cleanable_total": "1.2 GB",
        "failed_services": ["x.service"], "log_errors": {"total": 3, "top": []}})
    asked = []
    monkeypatch.setattr(housekeeper.models, "ask",
                        lambda role, prompt, system=None, light=False: asked.append((role, light)) or "- all fine")
    rep = housekeeper.run()
    assert rep["summary"] == "- all fine" and asked == [("quick", True)]
    assert housekeeper.report()["facts"]["cleanable_total"] == "1.2 GB"
    text = housekeeper.describe()
    assert "x.service" in text and "Local model's notes" in text


def test_housekeeping_without_local_model(monkeypatch):
    monkeypatch.setattr(housekeeper, "gather", lambda: {"disk": {"used_pct": 1, "free": "1 GB"}})

    def down(*a, **k):
        raise ConnectionError("Ollama is off")
    monkeypatch.setattr(housekeeper.models, "ask", down)
    rep = housekeeper.run()
    assert rep["summary"] is None and "Ollama" in rep["summary_error"]


def test_daily_job_runs_once(monkeypatch):
    import datetime as dt

    class Now(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 10, 8, 5)
    monkeypatch.setattr(monitor.datetime, "datetime", Now)
    monitor._ran_today.clear()
    assert monitor._due("briefing", "08:00") and not monitor._due("briefing", "08:00")
    assert not monitor._due("other", "09:00")


# -- routes and settings --------------------------------------------------------

def test_routes(monkeypatch):
    c, h = client_headers()
    r = c.post("/api/ai/keys", headers=h, json={"provider": "gemini", "key": "AIza-test-key-123456"})
    assert r.json["ok"]
    r = c.get("/api/ai/providers", headers={"Host": HOST})
    gem = next(p for p in r.json["providers"] if p["id"] == "gemini")
    assert gem["has_key"] and "AIza" not in json.dumps(r.json)
    assert c.post("/api/ai/keys", headers=h, json={"provider": "gemini", "key": "x"}).status_code == 400
    assert c.post("/api/ai/keys", headers={"Host": HOST}, json={"provider": "gemini", "key": "y" * 20}).status_code == 403
    assert c.post("/api/memory", headers=h, json={"text": "Tea, no sugar"}).json["ok"]
    assert c.get("/api/memory", headers={"Host": HOST}).json["facts"][0]["text"] == "Tea, no sugar"


def test_settings_sanitized():
    c, h = client_headers()
    r = c.post("/api/settings", headers=h, json={
        "ai": {"chain": ["groq", "local", "rm -rf"]},
        "briefing": {"enabled": True, "time": "25:99"},
        "housekeeping": {"time": "02:15"},
    })
    data = r.get_json()
    assert data["ai"]["chain"] == config.DEFAULTS["ai"]["chain"]      # bad entry: whole chain refused
    assert data["briefing"]["enabled"] is True and data["briefing"]["time"] == "08:00"
    assert data["housekeeping"]["time"] == "02:15"


def test_gather_reads_real_findings(monkeypatch):
    from pideck import storage
    item = storage._finding("trash", "Trash", "Files you already deleted.", 3 * 1024 ** 2, ["/x"], "empty_trash")
    monkeypatch.setattr(storage, "findings", lambda: [item])
    monkeypatch.setattr(storage, "system_usage", lambda: {"journal": 1024, "autoremovable_packages": 2})
    monkeypatch.setattr(housekeeper.shutil, "which", lambda name: None)
    monkeypatch.setattr(housekeeper.control, "containers", lambda: [], raising=False)
    facts = housekeeper.gather()
    assert facts["cleanable"] == [{"title": "Trash", "size": storage.human(3 * 1024 ** 2)}]
    assert facts["system"]["autoremovable_packages"] == 2


def test_background_model_waits_for_free_memory(monkeypatch):
    from pideck import models
    monkeypatch.setattr(models, "available_mb", lambda: 300)
    monkeypatch.setattr(models, "_request", lambda *a, **k: pytest.fail("model must not load"))
    with pytest.raises(ConnectionError, match="Not enough free memory"):
        models.ask("quick", "hi", light=True)


def test_plain_summary_uses_real_numbers():
    lines = housekeeper.plain_summary({"disk": {"used_pct": 26, "free": "81 GB"}, "cleanable_total": "1.1 GB",
                                       "cleanable": [{"title": "Cache: pip", "size": "800 MB"}],
                                       "log_errors": {"total": 104}})
    assert lines[0] == "Disk 26% full, 81 GB free." and "Cache: pip (800 MB)" in lines[1] and "104" in lines[2]


# -- task router ------------------------------------------------------------------

def test_classify_tasks():
    from pideck import router
    assert router.classify("write a python script to rename my photos")[0] == "code"
    assert router.classify("how hot is the pi right now")[0] == "system"
    assert router.classify("explain why the sky is blue in detail please, with physics")[0] == "reasoning"
    assert router.classify("draft an email to my landlord about the leaking tap tomorrow")[0] == "writing"
    assert router.classify("capital of France?")[0] == "quick"


def test_order_keeps_claude_and_local_last():
    from pideck import router
    chain = ["gemini", "groq", "nvidia", "openrouter", "claude", "local"]
    assert router.order(chain, "code") == ["nvidia", "openrouter", "groq", "gemini", "claude", "local"]
    assert router.order(chain, "quick")[:2] == ["groq", "gemini"]


def test_routes_logged_with_model_and_switch(monkeypatch):
    from pideck import router
    plan = {"groq": [lambda: providers.ProviderError("groq", "rate limit reached", 60)]}

    def make(self, name):
        stub = Stub(name, plan.get(name, [("Paris.", [], False)]))
        stub.model = name + "-model"
        return stub
    monkeypatch.setattr(agent.Session, "_make", make)
    monkeypatch.setenv("GEMINI_API_KEY", "k" * 20)
    monkeypatch.setenv("GROQ_API_KEY", "k" * 20)
    out = agent.Session().send("capital of France?")
    assert out["task"] == "quick" and out["model"] == "gemini-model"
    route = router.recent(1)[0]
    assert route["task"] == "quick" and route["backend"] == "gemini" and route["status"] == "answered"
    assert route["skipped"][0]["backend"] == "groq" and route["ms"] is not None
    assert router.current() is None
    c, _ = client_headers()
    data = c.get("/api/ai/routes", headers={"Host": HOST}).json
    assert data["routes"][0]["question"] == "capital of France?"
    nim = next(m for m in data["models"] if m["id"] == "nvidia")
    assert nim["ready"] is False and "Code" in nim["best_for"]


def test_new_providers_join_an_old_saved_chain(monkeypatch):
    config.save_settings({"ai": {"chain": ["gemini", "groq", "claude", "local"]}})
    monkeypatch.setenv("NVIDIA_API_KEY", "k" * 20)
    assert agent.Session()._candidates() == ["nvidia", "local"]


def test_cloudflare_key_needs_account(isolated):
    with pytest.raises(ValueError):
        providers.save_key("cloudflare", "just-a-token-123456")
    providers.save_key("cloudflare", "0123456789abcdef0123456789abcdef:tok_abcdefghijkl")
    assert providers.has_key("cloudflare")
    assert providers._base("cloudflare").endswith("/accounts/0123456789abcdef0123456789abcdef/ai/v1")
    env = (isolated / "env").read_text()
    assert "CLOUDFLARE_ACCOUNT_ID=0123456789abcdef0123456789abcdef" in env
    providers.save_key("cloudflare", None)
    assert not providers.has_key("cloudflare") and "CLOUDFLARE" not in (isolated / "env").read_text()
