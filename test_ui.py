"""The JARVIS OS launcher page: icons, menu, cheat sheet and the motion setting."""

import re
from pathlib import Path

import pytest

from pideck import config, server

HOST = f"http://127.0.0.1:{server.PORT}"
STATIC = Path(server.__file__).parent / "static"


@pytest.fixture(autouse=True)
def temp_config(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "settings.json")


@pytest.fixture
def client():
    server.app.config["TESTING"] = True
    return server.app.test_client()


def test_page_has_menu_cheat_sheet_and_icons(client):
    html = client.get("/", base_url=HOST).get_data(as_text=True)
    assert 'id="rail"' in html and 'id="panel-cheatsheet"' in html
    assert html.index("/static/icons.js") < html.index("/static/launcher.js")
    assert client.get("/static/icons.js", base_url=HOST).status_code == 200


def test_every_icon_used_exists():
    icons = set(re.findall(r"^  ([a-z]+): '", (STATIC / "icons.js").read_text(), re.M))
    html = (STATIC / "launcher.html").read_text()
    js = (STATIC / "launcher.js").read_text() + (STATIC / "hub.js").read_text()
    used = set(re.findall(r'data-icon="([a-z]+)"', html))
    used |= set(re.findall(r'\bicon\("([a-z]+)"', js))
    used |= set(re.findall(r'toggleTile\("([a-z]+)"', js))
    used |= set(re.findall(r'icon: "([a-z]+)"', js))
    used |= set(re.findall(r'\["([a-z]+)", "[A-Z]', js))            # QUICK chips
    used |= set(re.findall(r'\["([a-z]+)"(?:, "#[0-9a-f]{6}")?\]', (STATIC / "icons.js").read_text()))
    assert used and used <= icons, used - icons


def test_motion_setting_is_validated(client):
    post = lambda look: client.post("/api/settings", json={"appearance": look},
                                    headers={"X-PiDeck-Token": server.TOKEN}, base_url=HOST).get_json()
    assert post({"motion": "lite"})["appearance"]["motion"] == "lite"
    assert post({"motion": "wild"})["appearance"]["motion"] == "lite"
    assert config.DEFAULTS["appearance"]["motion"] == "full"


def test_scripts_do_not_redeclare_each_others_names():
    """The page's scripts share one global scope: a repeated top-level name stops the later script."""
    seen = {}
    for name in ("icons.js", "launcher.js", "hub.js"):
        text = (STATIC / name).read_text()
        for found in re.findall(r"^(?:async )?(?:function|const|let|class) ([A-Za-z_$][\w$]*)", text, re.M):
            assert found not in seen, f"{found} is declared in both {seen[found]} and {name}"
            seen[found] = name
