import http.client
import io
import os

import pytest

from pideck import config, phone, phonemic


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(phone, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(phone, "KEY_FILE", tmp_path / "phone-key")
    monkeypatch.setattr(phone, "STATE_FILE", str(tmp_path / "phone-state.json"))
    monkeypatch.setattr(phone, "_allowed_client", lambda addr: True)
    monkeypatch.setattr(phonemic, "_restart_voice", lambda: None)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    yield
    phone.bridge.stop()


class FakePactl:
    def __init__(self, default="alsa_input.usb-mic"):
        self.default, self.calls, self.loaded = default, [], False

    def __call__(self, *args, **_):
        self.calls.append(args)
        if args[:3] == ("list", "short", "sources"):
            return "1\tpideck_phone_mic\tmodule-pipe-source.c\ts16le 1ch 16000Hz\tIDLE" if self.loaded else ""
        if args[0] == "load-module":
            self.loaded = True
            os.mkfifo(phonemic.fifo_path())
            return "42"
        if args[0] == "get-default-source":
            return self.default
        if args[0] == "set-default-source":
            self.default = args[1]
        return ""


def test_read_chunked_hands_over_each_chunk():
    got = []
    body = b"4\r\nabcd\r\n2;ext=1\r\nef\r\n0\r\n\r\n"
    assert phonemic.read_chunked(io.BytesIO(body), got.append) == 6
    assert got == [b"abcd", b"ef"]
    with pytest.raises(ValueError):
        phonemic.read_chunked(io.BytesIO(b"zz\r\n"), got.append)
    with pytest.raises(ValueError):
        phonemic.read_chunked(io.BytesIO(b"FFFFFF\r\n"), got.append)


def test_real_sources_only_get_their_place_back():
    assert phonemic.is_real_source("alsa_input.usb-mic")
    assert not phonemic.is_real_source("auto_null.monitor")
    assert not phonemic.is_real_source("alsa_output.hdmi.monitor")
    assert not phonemic.is_real_source(phonemic.SOURCE)
    assert not phonemic.is_real_source("")


def _stream(port, key, chunks, device="ZenFone"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.putrequest("POST", "/phone/mic")
    conn.putheader("Authorization", f"Bearer {key}")
    conn.putheader("Transfer-Encoding", "chunked")
    conn.putheader("X-PiDeck-Device", device)
    conn.endheaders()
    try:
        for c in chunks:
            conn.send(b"%x\r\n%s\r\n" % (len(c), c))
        conn.send(b"0\r\n\r\n")
    except (BrokenPipeError, ConnectionResetError):
        pass                    # refused before the body was read
    r = conn.getresponse()
    return r.status, r.read()


def test_phone_mic_is_off_until_allowed_then_becomes_the_default(monkeypatch):
    fake = FakePactl()
    mic = phonemic.PhoneMic(pactl=fake)
    monkeypatch.setattr(phonemic, "mic", mic)
    port = phone.bridge.start(port=0, host="127.0.0.1")["port"]
    key = phone.bridge_key()

    status, _ = _stream(port, key, [b"\0\0" * 10])
    assert status == 403
    assert _stream(port, "wrong" * 6, [b"\0\0"])[0] == 401

    config.save_settings({"phone": {"mic": True}})
    # Something must read the pipe, as PipeWire does on the Pi.
    import threading
    heard = bytearray()

    def reader():
        while not os.path.exists(phonemic.fifo_path()):
            pass
        with open(phonemic.fifo_path(), "rb") as f:
            while chunk := f.read(4096):
                heard.extend(chunk)
    t = threading.Thread(target=reader, daemon=True)
    t.start()
    seen_default = []
    orig_write = mic.write
    monkeypatch.setattr(mic, "write", lambda sid, d: seen_default.append(fake.default) or orig_write(sid, d))

    status, body = _stream(port, key, [b"\x10\x00" * 640, b"\x20\x00" * 640])
    t.join(timeout=5)
    assert status == 200 and b'"ok": true' in body
    assert seen_default and set(seen_default) == {phonemic.SOURCE}
    assert len(heard) == 2560
    assert fake.default == "alsa_input.usb-mic"           # the real mic got its place back
    assert mic.status()["streaming"] is False and mic.bytes == 2560


def test_friday_wakes_the_pi_but_jarvis_and_nova_do_not():
    from pideck.voice import wake_heard
    assert wake_heard("hey friday", "hey friday", final=False)
    assert wake_heard("ok hey friday what's the time", "hey friday", final=True)
    assert wake_heard("friday", "hey friday", final=True)
    assert not wake_heard("friday", "hey friday", final=False)      # wait for the whole utterance
    assert not wake_heard("hey jarvis", "hey friday", final=True)
    assert not wake_heard("hey nova", "hey friday", final=True)
    assert not wake_heard("", "hey friday", final=True)
    assert config.DEFAULTS["voice"]["wake_phrase"] == "hey friday"
