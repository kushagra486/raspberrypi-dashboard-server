import pytest


@pytest.fixture(autouse=True)
def fresh_ai_speeds(tmp_path, monkeypatch):
    """Measured AI speeds are process-wide: start every test with none, saved in its tmp dir."""
    from pideck import speed
    monkeypatch.setattr(speed, "_stats", {})
    monkeypatch.setattr(speed, "_file", lambda: tmp_path / "ai-speed.json")
