import json
import os
import stat
import urllib.error
import urllib.request

import pytest

from pideck import config, phone, server, tools

HOST = f"127.0.0.1:{server.PORT}"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(phone, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(phone, "KEY_FILE", tmp_path / "phone-key")
    monkeypatch.setattr(phone, "STATE_FILE", str(tmp_path / "phone-state.json"))
    monkeypatch.setattr(phone, "_pushed", {})
    monkeypatch.setattr(phone, "pi_status", lambda: {"temp_c": 50})
    yield
    phone.bridge.stop()


def test_normalize_keeps_known_fields_as_short_text():
    device, out = phone.normalize({
        "device": "ZenFone", "battery": "81%", "charging": "true",
        "status": {"Wi-Fi": "Home", "Music": "x" * 999, "nested": {"a": 1}},
        "apps": ["Spotify", {"name": "NØVA", "detail": "Pixel Pet", "minutes": "12"}, {"bad": 1}],
        "notifications": [{"app": "WhatsApp", "title": "Mum", "text": "Dinner?"}],
        "evil": "<script>",
    })
    assert device == "ZenFone"
    assert out["battery"] == 81 and out["charging"] is True
    assert len(out["status"]["Music"]) == 200
    assert out["status"]["nested"] == ""
    assert [a["name"] for a in out["apps"]] == ["Spotify", "NØVA"]
    assert out["apps"][1]["minutes"] == 12
    assert "evil" not in out
    with pytest.raises(ValueError):
        phone.normalize({"device": "x"})
    with pytest.raises(ValueError):
        phone.normalize([1, 2])


def test_receive_merges_updates_and_limits_devices():
    phone.receive({"device": "A", "battery": 50})
    phone.receive({"device": "A", "message": "hi"})
    a = phone.pushed()[0]
    assert a["battery"] == 50 and a["message"] == "hi"
    for i in range(10):
        phone.receive({"device": f"D{i}", "battery": i})
    assert len(phone.pushed()) == phone.MAX_DEVICES
    phone.forget("D9")
    assert "D9" not in {p["device"] for p in phone.pushed()}


def test_allowed_clients_are_home_network_only():
    assert phone._allowed_client("192.168.1.20")
    assert phone._allowed_client("10.0.0.5")
    assert phone._allowed_client("::ffff:192.168.1.20")
    assert not phone._allowed_client("8.8.8.8")
    assert not phone._allowed_client("127.0.0.1")
    assert not phone._allowed_client("nonsense")


def test_guard_locks_out_after_wrong_keys():
    g = phone._Guard(per_minute=100, max_failures=3, lockout=60)
    for _ in range(3):
        assert g.allow("1.1.1.1", now=1000)
        g.failed("1.1.1.1", now=1000)
    assert not g.allow("1.1.1.1", now=1010)
    assert g.allow("1.1.1.1", now=1061)
    burst = phone._Guard(per_minute=2)
    assert burst.allow("x", now=5) and burst.allow("x", now=5)
    assert not burst.allow("x", now=5)


def test_key_file_is_private_and_rotates():
    key = phone.bridge_key()
    assert len(key) >= 24
    assert stat.S_IMODE(os.stat(phone.KEY_FILE).st_mode) == 0o600
    assert phone.bridge_key() == key
    assert phone.bridge.rekey() != key


def _send(port, path, body=None, key=None, method="POST"):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_bridge_end_to_end(monkeypatch):
    monkeypatch.setattr(phone, "_allowed_client", lambda addr: True)  # the test talks over loopback
    state = phone.bridge.start(port=0, host="127.0.0.1")
    port = state["port"]
    key = phone.bridge_key()

    assert _send(port, "/phone/push", {"battery": 5})[0] == 401
    assert _send(port, "/phone/push", {"battery": 5}, key="wrong" * 6)[0] == 401
    assert _send(port, "/elsewhere", {"battery": 5}, key=key)[0] == 404
    assert _send(port, "/phone/push", {"nothing": 1}, key=key)[0] == 400
    assert _send(port, "/phone/hello", key=key, method="GET")[0] == 200

    code, reply = _send(port, "/phone/push", {"device": "ZenFone", "battery": 77, "status": {"Pet": "happy"}}, key=key)
    assert code == 200 and reply["pi"] == {"temp_c": 50}
    assert phone.pushed()[0]["status"] == {"Pet": "happy"}

    code, _ = _send(port, "/phone/push", {"message": "x" * (phone.MAX_BODY + 10)}, key=key)
    assert code == 413

    new = phone.bridge.rekey()
    assert _send(port, "/phone/push", {"battery": 1}, key=key)[0] == 401
    assert _send(port, "/phone/push", {"battery": 1}, key=new)[0] == 200


def test_bridge_rejects_loopback_by_default():
    port = phone.bridge.start(port=0, host="127.0.0.1")["port"]
    assert _send(port, "/phone/push", {"battery": 5}, key=phone.bridge_key())[0] == 403


def test_kde_devices_parsed_from_cli(monkeypatch):
    listing = "- Pixel 8: abc_123 (paired and reachable)\n- Tab: def456 (paired)\n- New: ghi789 (reachable)\n- Bad: ../x (reachable)\n"

    def fake_run(cmd, timeout=8):
        return listing if cmd[:2] == ["kdeconnect-cli", "-l"] else ""

    def fake_busctl(*args):
        if args[0] == "get-property":
            return {"charge": 64, "isCharging": True, "appName": "Gmail", "title": "Hi", "text": "Hello"}[args[-1]]
        if args[-1] == "activeNotifications":
            return [["1", "../evil"]]
        return None

    monkeypatch.setattr(phone, "kde_available", lambda: True)
    monkeypatch.setattr(phone, "_run", fake_run)
    monkeypatch.setattr(phone, "_busctl", fake_busctl)
    devs = {d["id"]: d for d in phone.kde_devices()["devices"]}
    assert set(devs) == {"abc_123", "def456", "ghi789"}
    assert devs["abc_123"]["battery"] == 64 and devs["abc_123"]["charging"]
    assert devs["abc_123"]["notifications"] == [{"app": "Gmail", "title": "Hi", "text": "Hello"}]
    assert not devs["def456"]["reachable"] and "battery" not in devs["def456"]
    assert not devs["ghi789"]["paired"]
    assert "abc_123" in phone.summary_text()


def test_kde_action_validates(monkeypatch):
    monkeypatch.setattr(phone, "kde_available", lambda: True)
    with pytest.raises(ValueError):
        phone.kde_action("abc; rm -rf /", "ping")
    with pytest.raises(ValueError):
        phone.kde_action("abc", "unpair")
    with pytest.raises(ValueError):
        phone.kde_action("abc", "share", "file:///etc/passwd")


def test_server_routes_need_token_and_toggle_bridge(monkeypatch):
    server.app.config["TESTING"] = True
    c = server.app.test_client()
    monkeypatch.setattr(phone, "kde_available", lambda: False)
    assert c.get("/api/phone", base_url=f"http://{HOST}").json["kde"]["installed"] is False
    assert c.post("/api/phone/bridge/key", json={}, base_url=f"http://{HOST}").status_code == 403
    started = {}
    monkeypatch.setattr(phone.bridge, "start", lambda port: started.setdefault("port", port) and phone.bridge.status())
    r = c.post("/api/phone/bridge", json={"enabled": True},
               headers={"X-PiDeck-Token": server.TOKEN}, base_url=f"http://{HOST}")
    assert r.status_code == 200 and started["port"] == 8766
    assert config.load_settings()["phone"]["bridge"] is True
    key = c.post("/api/phone/bridge/key", json={}, headers={"X-PiDeck-Token": server.TOKEN},
                 base_url=f"http://{HOST}").json["key"]
    assert key == phone.bridge_key()


def test_phone_tools_need_no_approval_and_are_listed():
    assert {"phone_status", "phone_action"} <= tools.TOOL_NAMES
    assert not tools.needs_approval("phone_status", {})


def test_classic_desktop_steps_launcher_aside(tmp_path, monkeypatch):
    from pideck import apps
    spawned = []
    monkeypatch.setattr(apps, "CLASSIC_FLAG", tmp_path / "classic")
    monkeypatch.setattr(apps, "_spawn", lambda cmd: spawned.append(cmd))
    monkeypatch.setattr(apps, "_running", lambda name: name == "wf-panel-pi")
    monkeypatch.setattr(apps.shutil, "which", lambda name: name in ("pcmanfm-pi", "wf-panel-pi", "sh"))
    ok, msg = apps.launch("desktop")
    assert ok and (tmp_path / "classic").exists()
    assert ["pcmanfm-pi"] in spawned and ["wf-panel-pi"] not in spawned
    assert spawned[-1][0] == "sh" and "pkill" in spawned[-1][2]
