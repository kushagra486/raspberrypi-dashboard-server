import os
import struct
import time

import pytest

from pideck import desktop, models, storage, tools, voice


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setattr(storage, "HOME", h)
    monkeypatch.setattr(storage, "TRASH", h / ".local/share/Trash")
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(storage, "INDEX_DB", tmp_path / "data/index.db")
    monkeypatch.setattr(storage, "UNDO_FILE", tmp_path / "data/undo.json")
    monkeypatch.setattr(storage, "PROTECTED_PATHS", [h / ".config/pideck"])
    monkeypatch.setattr(storage, "_xdg", lambda name, fallback: h / fallback)
    return h


def write(path, data=b"x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_scan_projects_duplicates_and_cleanup(home):
    big = os.urandom(2 * 1024 * 1024)
    write(home / "Videos/a.mp4", big)
    write(home / "Backup/a-copy.mp4", big)
    write(home / "notes.txt", b"hello")
    proj = home / "code/app"
    write(proj / "package.json", b"{}")
    write(proj / "node_modules/lib/index.js", b"y" * (11 * 1024 * 1024))
    old = time.time() - 60 * 86400
    for f in proj.rglob("*"):
        os.utime(f, (old, old))
    (home / "empty").mkdir()
    os.symlink(home / "missing", home / "dead-link")
    write(home / ".ssh/id_ed25519", b"secret")

    storage.Scanner().scan(home)
    storage.Scanner().find_duplicates()
    s = storage.summary()
    assert s["scanned"]
    cats = {c["category"]: c for c in s["categories"]}
    assert cats["video"]["files"] == 2
    assert not any(".ssh" in f["path"] for f in s["largest"])
    assert s["projects"][0]["kind"] == "node"
    assert s["projects"][0]["artifacts_bytes"] >= 11 * 1024 * 1024

    found = {f["kind"]: f for f in storage.findings()}
    assert {"duplicates", "build_output", "empty_dirs", "broken_links"} <= set(found)
    freed, done, errors = storage.clean([found[k]["id"] for k in ("duplicates", "build_output", "empty_dirs", "broken_links")])
    assert not errors, errors
    assert not (proj / "node_modules").exists()
    assert not (home / "empty").exists() and not os.path.lexists(home / "dead-link")
    remaining = [p for p in (home / "Videos/a.mp4", home / "Backup/a-copy.mp4") if p.exists()]
    assert len(remaining) == 1                                  # one copy kept
    trashed = list((storage.TRASH / "files").iterdir())
    assert len(trashed) == 1 and (storage.TRASH / "info" / f"{trashed[0].name}.trashinfo").exists()


def test_protected_and_outside_paths_refused(home):
    write(home / ".ssh/id_rsa")
    with pytest.raises(ValueError):
        storage.check_path(home / ".ssh/id_rsa")
    with pytest.raises(ValueError):
        storage.check_path("/etc/passwd")
    with pytest.raises(ValueError):
        storage.peek(home / ".ssh/id_rsa")


def test_organize_and_undo(home):
    dl = home / "Downloads"
    write(dl / "movie.mkv")
    write(dl / "song.mp3")
    write(dl / "report.pdf")
    write(dl / "setup.deb")
    write(dl / "half.mkv.part")
    write(home / "Videos/movie.mkv", b"existing")
    plan = storage.organize_plan(dl, "library")
    dests = {os.path.basename(m["from"]): m["to"] for m in plan["moves"]}
    assert "half.mkv.part" not in dests
    assert dests["setup.deb"].endswith("Downloads/Installers/setup.deb")
    storage.apply_plan(plan["plan"])
    assert (home / "Videos/movie (1).mkv").exists()             # no overwrite
    assert (home / "Videos/movie.mkv").read_bytes() == b"existing"
    assert (home / "Music/song.mp3").exists()
    assert storage.undo_last() == 4
    assert (dl / "movie.mkv").exists() and (dl / "setup.deb").exists()
    with pytest.raises(ValueError):
        storage.apply_plan(plan["plan"])                       # plans are single use


# -- voice ---------------------------------------------------------------

def tone(level):
    return struct.pack(f"<{voice.FRAME_SAMPLES}h", *([level, -level] * (voice.FRAME_SAMPLES // 2)))


def test_endpointer():
    ep = voice.Endpointer(silence_ms=400, start_timeout_ms=800)
    assert [ep.feed(tone(20)) for _ in range(10)][-1] == "timeout"
    ep.reset()
    results = [ep.feed(tone(20)) for _ in range(3)] + [ep.feed(tone(5000)) for _ in range(10)]
    results += [ep.feed(tone(20)) for _ in range(5)]
    assert results[-1] == "done" and results.count("done") == 1
    assert len(ep.audio()) > 10 * voice.FRAME_BYTES


class FakeSource:
    def __init__(self, frames):
        self.frames, self.closed = frames, False

    def __iter__(self):
        return iter(self.frames)

    def close(self):
        self.closed = True


class FakeWake:
    def __init__(self, at):
        self.n, self.at = 0, at

    def detect(self, frame):
        self.n += 1
        return self.n == self.at

    def reset(self):
        pass


class FakeSTT:
    def transcribe(self, pcm):
        return "what's the temperature"


def run_manager(wake, frames):
    published = []
    m = voice.VoiceManager(publish=published.append)
    source = FakeSource(frames)
    m.factory = lambda w: (source, FakeWake(3) if w else None, FakeSTT())
    m.start(wake=wake)
    m.thread.join(5)
    return published, source


def test_voice_wake_word_flow():
    frames = [tone(20)] * 5 + [tone(5000)] * 8 + [tone(20)] * 15
    published, source = run_manager(True, frames)
    states = [e["state"] for e in published if e["type"] == "voice"]
    assert states[:3] == ["standby", "listening", "transcribing"]
    assert {"type": "heard", "text": "what's the temperature"} in published
    assert states[-1] == "off" and source.closed


def test_push_to_talk_without_speech():
    published, _ = run_manager(False, [tone(10)] * 100)
    assert any(e["type"] == "voice_error" for e in published)
    assert not any(e["type"] == "heard" for e in published)


def test_missing_engine_reported():
    published = []
    m = voice.VoiceManager(publish=published.append)

    def broken(wake):
        raise RuntimeError("Vosk isn't installed")
    m.factory = broken
    with pytest.raises(RuntimeError):
        m.start()
    assert m.status()["error"] == "Vosk isn't installed"


# -- tools, models, desktop ------------------------------------------------

def test_new_tool_approvals():
    for name in ("clean_up", "apply_organize", "kill_process", "power", "type_text", "disable_service"):
        assert tools.needs_approval(name, {})
    for name in ("cleanup_suggestions", "organize_folder", "storage_report", "volume", "list_processes"):
        assert not tools.needs_approval(name, {})


def test_model_recommendations_fit_memory():
    by_name = {m["name"]: m for m in models.CATALOG}
    for ram in (4, 8):
        for model in models.recommended(ram).values():
            assert by_name[model]["min_ram_gb"] <= ram
    with pytest.raises(ValueError):
        models.pull("bad name; rm -rf")


def test_kill_process_guards():
    with pytest.raises(ValueError):
        desktop.kill_process(1)
    with pytest.raises(ValueError):
        desktop.kill_process(os.getpid())
    with pytest.raises(ValueError):
        desktop.open_url("file:///etc/passwd")
