import json

import pytest

from pideck import agent, apps, config, server, tools

HOST = f"127.0.0.1:{server.PORT}"


@pytest.fixture(autouse=True)
def temp_config(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "settings.json")


@pytest.fixture
def client():
    server.app.config["TESTING"] = True
    return server.app.test_client()


def post(client, path, data=None, token=server.TOKEN, host=HOST):
    headers = {"X-PiDeck-Token": token} if token else {}
    return client.post(path, json=data or {}, headers=headers, base_url=f"http://{host}")


# -- config --------------------------------------------------------------

def test_settings_merge_and_ignore_unknown_keys():
    saved = config.save_settings({"appearance": {"accent": "#112233"}, "evil": 1})
    assert saved["appearance"]["accent"] == "#112233"
    assert saved["appearance"]["theme"] == "dark"  # default kept
    assert "evil" not in config.load_settings()


# -- catalog -------------------------------------------------------------

def test_catalog_ids_unique_and_modes_known():
    catalog = apps.load_catalog()
    ids = [a["id"] for a in catalog]
    assert len(ids) == len(set(ids))
    assert {a["mode"] for a in catalog} <= set(config.DEFAULTS["modes"])
    for a in catalog:
        assert "builtin" in a or "desktop" in a or a["command"], a["id"]
        assert "{browser}" not in json.dumps(a)


def test_launch_unknown_and_missing_app(monkeypatch):
    assert apps.launch("nope")[0] is False
    monkeypatch.setattr(apps.shutil, "which", lambda _: None)
    ok, msg = apps.launch("kodi")
    assert not ok and "apt install kodi" in msg


# -- tools ---------------------------------------------------------------

def test_approval_rules():
    assert tools.needs_approval("run_command", {"command": "ls"})
    assert tools.needs_approval("run_maintenance", {"apply": True})
    assert not tools.needs_approval("run_maintenance", {"apply": False})
    assert not tools.needs_approval("get_system_stats", {})


def test_tool_input_validation():
    with pytest.raises(ValueError):
        tools.execute("restart_service", {"name": "x; rm -rf /"})
    with pytest.raises(ValueError):
        tools.execute("gpio_write", {"pin": 40, "on": True})
    with pytest.raises(ValueError):
        tools.execute("not_a_tool", {})


# -- agent loop ----------------------------------------------------------

@pytest.fixture(autouse=True)
def claude_then_local(monkeypatch):
    """Agent tests run as if Claude is set up, with the local model behind it."""
    monkeypatch.setattr(agent.Session, "_candidates", lambda self: ["claude", "local"])

class FakeBackend:
    name = "claude"

    def __init__(self, steps):
        self.steps = list(steps)
        self.results = []

    def add_user_text(self, text):
        pass

    def step(self):
        return self.steps.pop(0)

    def add_tool_results(self, results):
        self.results.append(results)


def test_agent_runs_safe_tools_and_pauses_for_approval(monkeypatch):
    ran = []
    monkeypatch.setattr(tools, "execute", lambda name, args: ran.append(name) or "ok")
    backend = FakeBackend([
        ("Checking.", [("a", "get_system_stats", {}), ("b", "run_command", {"command": "df -h", "reason": "disk"})], False),
        ("Done.", [], False),
    ])
    session = agent.Session()
    session.backend = backend
    out = session.send("how is my disk?")
    assert ran == ["get_system_stats"]
    assert [p["id"] for p in out["pending"]] == ["b"]
    assert out["pending"][0]["summary"] == "df -h"

    out = session.resolve({"b": False})
    assert ran == ["get_system_stats"]  # declined command never ran
    ids = [cid for cid, _, _ in backend.results[0]]
    assert ids == ["a", "b"]  # results returned in the model's order
    assert backend.results[0][1][1] == "The user declined this action."
    assert out["events"][-1] == {"type": "assistant", "text": "Done."}
    assert out["pending"] == []


class FakeLocal(FakeBackend):
    name = "local"

    def __init__(self, settings, transcript):
        super().__init__([("Hi from local.", [], False)])


def test_agent_falls_back_to_local(monkeypatch):
    class Broken(FakeBackend):
        def step(self):
            raise agent.NoCredentials("no key")

    session = agent.Session()
    session.backend = Broken([])
    monkeypatch.setattr(agent, "OllamaBackend", FakeLocal)
    out = session.send("hello")
    texts = [e["text"] for e in out["events"]]
    assert any("local model" in t for t in texts)
    assert "Hi from local." in texts


# -- server --------------------------------------------------------------

def test_launcher_page_has_token(client):
    res = client.get("/", base_url=f"http://{HOST}")
    assert res.status_code == 200
    assert server.TOKEN.encode() in res.data


def test_rejects_foreign_host(client):
    assert client.get("/", base_url="http://evil.example:8765").status_code == 403


def test_post_requires_token(client):
    assert post(client, "/api/settings", {}, token=None).status_code == 403
    assert post(client, "/api/settings", {}, token="wrong").status_code == 403


def test_settings_post_is_sanitized(client):
    res = post(client, "/api/settings", {
        "appearance": {"accent": "red; }", "theme": "light", "tile_size": "huge"},
        "ai": {"ollama_url": "http://evil.example", "backend": "local"},
        "gpio_devices": [{"name": "Lamp", "pin": 17}, {"name": "Bad", "pin": 99}],
    })
    data = res.get_json()
    assert data["appearance"]["accent"] == config.DEFAULTS["appearance"]["accent"]
    assert data["appearance"]["theme"] == "light"
    assert data["appearance"]["tile_size"] == "medium"
    assert data["ai"]["ollama_url"] == "http://127.0.0.1:11434"
    assert data["ai"]["backend"] == "local"
    assert [d["pin"] for d in data["gpio_devices"]] == [17]


def test_gpio_only_for_configured_pins(client):
    res = post(client, "/api/gpio/5", {"on": True})
    assert res.status_code == 400


def test_install_only_catalog_packages(client):
    res = post(client, "/api/apps/youtube/install")
    assert res.status_code == 400


def test_env_file_loading(tmp_path, monkeypatch):
    monkeypatch.delenv("PIDECK_TEST_KEY", raising=False)
    env = tmp_path / "env"
    env.write_text("# comment\nexport PIDECK_TEST_KEY='abc'\n")
    server.load_env_file(env)
    import os
    assert os.environ.pop("PIDECK_TEST_KEY") == "abc"


def test_assistant_name_in_prompt_and_sanitized(client):
    data = post(client, "/api/settings", {"appearance": {"assistant_name": "FRIDAY", "user_name": "Kush"}}).get_json()
    assert data["appearance"]["assistant_name"] == "FRIDAY"
    prompt = agent.system_prompt()
    assert "You are FRIDAY" in prompt and "Kush" in prompt
    data = post(client, "/api/settings", {"appearance": {"assistant_name": "<script>"}}).get_json()
    assert data["appearance"]["assistant_name"] == "FRIDAY"


def test_speak_without_engine(client, monkeypatch):
    monkeypatch.setattr(server.shutil, "which", lambda _: None)
    assert post(client, "/api/speak", {"text": "hello"}).status_code == 400
