"""AI usage limits, the Connectivity panel, GitHub Actions/history/settings and the search bar."""

import datetime as dt
import io
import json

import pytest

from pideck import config, connectivity, github, providers, server, usage

HOST = f"http://127.0.0.1:{server.PORT}"
TOKEN = {"X-PiDeck-Token": server.TOKEN}


@pytest.fixture(autouse=True)
def temp_config(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(usage, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(usage, "USAGE_FILE", tmp_path / "usage.json")
    usage._live.clear()
    usage._limited.clear()
    monkeypatch.setattr(usage, "_openrouter_free", lambda: None)


@pytest.fixture
def client():
    server.app.config["TESTING"] = True
    return server.app.test_client()


# -- AI usage ------------------------------------------------------------------

def rows(**status):
    sts = [{"id": k, "name": k.title(), "has_key": v} for k, v in status.items()]
    return {r["id"]: r for r in usage.summary(sts)["providers"]}


def test_counts_requests_and_tokens_against_the_published_limit():
    for _ in range(3):
        usage.record("gemini", tokens=100)
    r = rows(gemini=True)["gemini"]
    assert (r["requests"], r["tokens"], r["limit"], r["left"]) == (3, 300, 250, 247)
    assert r["percent"] == 1 and r["source"] == "published" and r["reset_in"] > 0


def test_providers_without_a_key_or_use_are_left_out_and_no_cap_has_no_percent():
    out = rows(gemini=False, mistral=True)
    assert "gemini" not in out
    assert out["mistral"]["limit"] is None and out["mistral"]["percent"] is None


def test_groq_headers_give_the_live_daily_figures():
    usage.record("groq", 50, {"x-ratelimit-limit-requests": "14400", "x-ratelimit-remaining-requests": "14390",
                              "x-ratelimit-reset-requests": "2m30s"})
    r = rows(groq=True)["groq"]
    assert (r["limit"], r["left"], r["source"], r["reset_in"]) == (14400, 14390, "live", 150)


def test_your_own_limit_overrides_the_published_one(client):
    client.post("/api/settings", json={"ai": {"daily_limits": {"mistral": 500, "bogus": 3, "groq": True}}},
                headers=TOKEN, base_url=HOST)
    assert config.load_settings()["ai"]["daily_limits"] == {"mistral": 500}
    usage.record("mistral")
    r = rows(mistral=True)["mistral"]
    assert (r["limit"], r["left"], r["source"]) == (500, 499, "yours")


def test_rate_limits_are_flagged_and_not_counted_as_answers():
    usage.record("openrouter", limited=True)
    r = rows(openrouter=True)["openrouter"]
    assert r["rate_limited"] and r["requests"] == 0


def test_only_a_week_is_kept_and_no_text_is_stored(tmp_path):
    old = {f"2026-01-{d:02d}": {"groq": {"requests": 1, "tokens": 1, "limited": 0}} for d in range(1, 12)}
    (tmp_path / "usage.json").write_text(json.dumps(old))
    usage.record("groq", 10)
    data = json.loads((tmp_path / "usage.json").read_text())
    assert len(data) == usage.KEEP_DAYS
    assert set(next(iter(data.values()))["groq"]) == {"requests", "tokens", "limited"}


def test_gemini_resets_at_pacific_midnight():
    now = dt.datetime(2026, 12, 10, 7, 30, tzinfo=dt.timezone.utc)   # 23:30 in Los Angeles
    assert usage.seconds_to_reset("gemini", now) == 1800
    assert usage._day("gemini", now) == "2026-12-09"
    assert usage.seconds_to_reset("local", now) is None


def test_provider_calls_are_counted(monkeypatch):
    class Resp(io.BytesIO):
        headers = {"x-ratelimit-limit-requests": "1000", "x-ratelimit-remaining-requests": "999"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    monkeypatch.setenv("GROQ_API_KEY", "k" * 20)
    monkeypatch.setattr(providers.urllib.request, "urlopen",
                        lambda req, timeout: Resp(json.dumps({"usage": {"total_tokens": 42}, "choices": []}).encode()))
    providers._request("groq", "/chat/completions", {"model": "x"})
    r = rows(groq=True)["groq"]
    assert (r["requests"], r["tokens"], r["left"]) == (1, 42, 999)


def test_usage_endpoint(client):
    usage.record("local", 5)
    data = client.get("/api/ai/usage", base_url=HOST).get_json()
    assert any(p["id"] == "local" and p["requests"] == 1 for p in data["providers"])


# -- Connectivity ------------------------------------------------------------------

def test_parsers():
    devs = connectivity.parse_devices("eth0:ethernet:connected:Wired connection 1\nwlan0:wifi:connected:Home\\:5G\n"
                                      "veth1:ethernet:unmanaged:\nlo:loopback:connected (externally):lo")
    assert [(d["device"], d["connection"]) for d in devs] == [("eth0", "Wired connection 1"), ("wlan0", "Home:5G")]
    assert connectivity.parse_show("Controller AA\n\tName: pi\n\tPowered: yes\n\tDiscovering: no") == \
        {"powered": True, "discovering": False, "name": "pi"}
    found = connectivity.parse_device_lines("Device AA:BB:CC:DD:EE:01 JBL Flip\nDevice AA:BB:CC:DD:EE:02 AA-BB-CC-DD-EE-02")
    assert found == [{"address": "AA:BB:CC:DD:EE:01", "name": "JBL Flip"}]


def test_wifi_join_hides_the_password_in_errors(monkeypatch):
    monkeypatch.setattr(connectivity.shutil, "which", lambda t: "/usr/bin/" + t)
    monkeypatch.setattr(connectivity.syssettings, "wifi_networks", lambda: {"saved": [], "in_range": []})
    seen = {}

    def run(args, timeout=15):
        seen["args"] = args
        return 4, "", "Error: failed for hunter2secret"
    monkeypatch.setattr(connectivity, "_run", run)
    with pytest.raises(RuntimeError) as err:
        connectivity.wifi_join("Cafe", "hunter2secret")
    assert "hunter2secret" not in str(err.value)
    with pytest.raises(ValueError):
        connectivity.wifi_join("Cafe", "short")
    with pytest.raises(ValueError):
        connectivity.wifi_join("x" * 40)


def test_bluetooth_actions_need_a_real_address():
    with pytest.raises(ValueError):
        connectivity.bt_action("pair", "AA:BB; rm -rf /")
    with pytest.raises(ValueError):
        connectivity.bt_action("explode", "AA:BB:CC:DD:EE:01")


def test_connect_routes_need_the_token_and_valid_input(client):
    assert client.post("/api/connect/sound", json={"volume": 50}, base_url=HOST).status_code == 403
    assert client.post("/api/connect/sound", json={"volume": True}, headers=TOKEN, base_url=HOST).status_code == 400
    assert client.post("/api/connect/screen", json={"brightness": 500}, headers=TOKEN, base_url=HOST).status_code == 400
    assert client.post("/api/connect/wifi", json={"action": "nuke"}, headers=TOKEN, base_url=HOST).status_code == 400


# -- GitHub ---------------------------------------------------------------------

def test_actions_and_history(monkeypatch):
    def api(path, ttl=0):
        if "actions/runs" in path:
            return {"workflow_runs": [{"id": 7, "name": "CI", "display_title": "Fix", "head_branch": "main", "event": "push",
                                       "status": "completed", "conclusion": "failure", "run_number": 12,
                                       "created_at": "2026-12-10T10:00:00Z", "html_url": "https://github.com/a/b/actions/runs/7"}]}
        return [{"sha": "abcdef1234", "html_url": "u", "author": {"login": "kush"},
                 "commit": {"message": "Add thing\n\nbody", "author": {"name": "K", "date": "2026-12-10T09:00:00Z"}}}]
    monkeypatch.setattr(github, "_api", api)
    runs = github.actions(["a/b"])
    assert runs[0]["conclusion"] == "failure" and runs[0]["number"] == 12
    commits = github.history("a/b")
    assert commits[0] == {"repo": "a/b", "sha": "abcdef1", "author": "kush", "message": "Add thing",
                          "when": "2026-12-10T09:00:00Z", "url": "u"}
    with pytest.raises(ValueError):
        github.history("../../etc")


def test_run_actions_are_validated(monkeypatch):
    calls = []
    monkeypatch.setattr(github, "_write", lambda args: calls.append(args))
    assert "again" in github.run_action("a/b", 7, "rerun")
    assert calls[-1][-1] == "repos/a/b/actions/runs/7/rerun"
    for bad in (("a/b", "7", "rerun"), ("a b", 7, "rerun"), ("a/b", 7, "delete")):
        with pytest.raises(ValueError):
            github.run_action(*bad)


def test_auth_status_and_git_identity(monkeypatch):
    out = github.parse_auth_status("github.com\n  ✓ Logged in to github.com account kush (/home/u/.config/gh/hosts.yml)\n"
                                   "  - Git operations protocol: https\n  - Token scopes: 'gist', 'read:org', 'repo'\n")
    assert out == {"signed_in": True, "login": "kush", "protocol": "https", "scopes": "gist, read:org, repo",
                   "stored": "a private file (only you can read it)"}
    with pytest.raises(ValueError):
        github.set_git_identity("K", "not-an-email")
    with pytest.raises(ValueError):
        github.set_git_identity("", "a@b.c")


def test_github_and_search_settings_are_validated(client):
    post = lambda data: client.post("/api/settings", json=data, headers=TOKEN, base_url=HOST).get_json()
    assert post({"github": {"repos": ["a/b", "a/b", "bad repo"], "widget": False}})["github"] == {"repos": [], "widget": False}
    assert post({"github": {"repos": ["a/b", "a/b"]}})["github"]["repos"] == ["a/b"]
    assert post({"search": {"engine": "bing"}})["search"]["engine"] == "bing"
    assert post({"search": {"engine": "evil"}})["search"]["engine"] == "bing"


def test_widget_can_be_hidden(client, monkeypatch):
    config.save_settings({"github": {"widget": False}})
    assert client.get("/api/github/widget", base_url=HOST).get_json()["hidden"]


def test_github_write_routes_need_the_token(client):
    for path in ("/api/github/run", "/api/github/signout", "/api/github/notifications/read"):
        assert client.post(path, json={}, base_url=HOST).status_code == 403


def test_page_has_the_new_parts(client):
    html = client.get("/", base_url=HOST).get_data(as_text=True)
    for part in ('id="websearch"', 'id="panel-connect"', 'id="usage"', 'id="gh-widget"', "/static/hub.js", 'id="qs"'):
        assert part in html
    assert html.index("/static/launcher.js") < html.index("/static/hub.js")




def test_a_network_with_several_access_points_counts_as_connected(monkeypatch):
    from pideck import syssettings
    monkeypatch.setattr(syssettings.shutil, "which", lambda t: "/usr/bin/" + t)
    outputs = {"connection": "Home:802-11-wireless\n", "list": "no:Home:40:WPA2\nyes:Home:80:WPA2\nno:Cafe:30:\n",
               "radio": "enabled\n"}
    monkeypatch.setattr(syssettings, "_run", lambda args, timeout=15: (0, next(v for k, v in outputs.items() if k in args), ""))
    nets = syssettings.wifi_networks()["in_range"]
    assert nets[0] == {"ssid": "Home", "active": True, "signal": 80, "secure": True, "saved": True}
    assert len(nets) == 2


# -- Cloudflare ----------------------------------------------------------------

from pideck import cloudflare  # noqa: E402

ACCT = "0123456789abcdef0123456789abcdef"


def test_whoami_parses_accounts_and_rejects_a_logged_out_answer():
    me = cloudflare.parse_whoami(json.dumps({"loggedIn": True, "authType": "OAuth Token", "email": "a@b.c",
                                             "accounts": [{"name": "Mine", "id": ACCT}, {"name": "bad", "id": "x"}]}))
    assert me == {"email": "a@b.c", "auth": "OAuth Token", "accounts": [{"id": ACCT, "name": "Mine"}]}
    with pytest.raises(cloudflare.NotSignedIn):
        cloudflare.parse_whoami('{"loggedIn":false}')


def test_token_parse_takes_only_the_token_field():
    assert cloudflare.parse_token('banner\n{"type": "oauth", "token": "' + "t" * 40 + '"}') == "t" * 40
    assert cloudflare.parse_token('{"type": "oauth"}') is None
    assert cloudflare.parse_token("Not logged in") is None


def test_workers_ai_uses_the_wrangler_sign_in_when_no_key_is_saved(monkeypatch):
    monkeypatch.delenv("CLOUDFLARE_API_TOKEN", raising=False)
    monkeypatch.delenv("CLOUDFLARE_ACCOUNT_ID", raising=False)
    assert not providers.has_key("cloudflare")
    config.save_settings({"cloudflare": {"account_id": ACCT, "signed_in": True}})
    monkeypatch.setattr(cloudflare, "wrangler_path", lambda: "/usr/bin/wrangler")
    monkeypatch.setattr(cloudflare, "token", lambda: "oauth-token-" + "x" * 20)
    assert providers.has_key("cloudflare")
    assert ACCT in providers._base("cloudflare")
    assert providers._key("cloudflare").startswith("oauth-token-")
    row = next(p for p in providers.status() if p["id"] == "cloudflare")
    assert row["via"] == "Cloudflare sign-in"
    config.save_settings({"cloudflare": {"signed_in": False}})
    assert not providers.has_key("cloudflare")


def test_cloudflare_overview_never_sends_the_token(client, monkeypatch):
    monkeypatch.setattr(cloudflare, "wrangler_path", lambda: "/usr/bin/wrangler")
    monkeypatch.setattr(cloudflare, "whoami", lambda: {"email": "a@b.c", "auth": "", "accounts": [{"id": ACCT, "name": "Mine"}]})
    monkeypatch.setattr(cloudflare, "token", lambda: "SECRET-TOKEN-VALUE-123456")
    calls = []

    def fake_api(path, ttl=60):
        calls.append(path)
        if path.endswith("/subdomain"):
            return {"subdomain": "kush"}
        return [{"id": "other", "modified_on": "2026-12-01T00:00:00Z"},
                {"id": cloudflare.NOVA_WORKER, "modified_on": "2026-11-01T00:00:00Z"},
                {"id": "Bad Name!"}]
    monkeypatch.setattr(cloudflare, "_api", fake_api)
    monkeypatch.setattr(cloudflare, "_health", lambda url: {"ok": True, "detail": "ok"})
    cloudflare.forget_cache()
    d = client.get("/api/cloudflare", headers={"Host": f"127.0.0.1:{server.PORT}"}).get_json()
    assert d["signed_in"] and d["account"] == ACCT
    names = [w["name"] for w in d["workers"]["items"]]
    assert names == [cloudflare.NOVA_WORKER, "other"]           # NØVA first, bad names dropped
    assert d["workers"]["items"][0]["url"] == f"https://{cloudflare.NOVA_WORKER}.kush.workers.dev"
    assert "SECRET-TOKEN" not in json.dumps(d)
    assert config.load_settings()["cloudflare"]["signed_in"] is True


def test_cloudflare_writes_need_the_token_and_a_real_account(client, monkeypatch):
    h = {"Host": f"127.0.0.1:{server.PORT}"}
    for path in ("/api/cloudflare/signin", "/api/cloudflare/signout", "/api/cloudflare/account"):
        assert client.post(path, headers=h, json={}).status_code in (401, 403)
    monkeypatch.setattr(cloudflare, "whoami", lambda: {"email": "", "auth": "", "accounts": [{"id": ACCT, "name": "Mine"}]})
    r = client.post("/api/cloudflare/account", headers={**h, **TOKEN}, json={"account": "f" * 32})
    assert r.status_code == 400
    r = client.post("/api/cloudflare/account", headers={**h, **TOKEN}, json={"account": ACCT})
    assert r.status_code == 200 and config.load_settings()["cloudflare"]["account_id"] == ACCT


def test_the_page_settings_cannot_set_the_cloudflare_section():
    assert "cloudflare" not in server._clean_settings({"cloudflare": {"account_id": ACCT, "signed_in": True}})
