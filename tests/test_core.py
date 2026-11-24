"""Settings, audio helpers and the request to the server."""
import array
import io
import json
import math
import urllib.error
import wave

import pytest

import dictate
import mock_whisper
from fakes import FakePlatform


# ---------- settings ----------
@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(dictate, "CONFIG_DIR", tmp_path)
    monkeypatch.delenv("WHISPER_URL", raising=False)
    monkeypatch.delenv("WHISPER_API_KEY", raising=False)
    return tmp_path


def test_settings_from_files(config_dir, tmp_path):
    (config_dir / "url").write_text("http://whisper.lan:8080/v1/audio/transcriptions\n")
    (config_dir / "api_key").write_text("abc123\r\n")
    (config_dir / "dictate.json").write_text(json.dumps({"language": "de", "live": False}))
    cfg = dictate.load_settings(FakePlatform(tmp_path))
    assert cfg["url"] == "http://whisper.lan:8080/v1/audio/transcriptions"
    assert cfg["api_key"] == "abc123"
    assert (cfg["language"], cfg["live"], cfg["beeps"]) == ("de", False, True)
    assert cfg["hotkey"] == "f13"                  # the platform's default


def test_environment_wins(config_dir, tmp_path, monkeypatch):
    (config_dir / "url").write_text("http://file/\n")
    monkeypatch.setenv("WHISPER_URL", "http://env/")
    monkeypatch.setenv("WHISPER_API_KEY", "from-env")
    cfg = dictate.load_settings(FakePlatform(tmp_path))
    assert (cfg["url"], cfg["api_key"]) == ("http://env/", "from-env")


@pytest.mark.parametrize("url, local", [
    ("https://whisper.example.com/v1/audio/transcriptions", True),
    ("http://127.0.0.1:8080/v1/audio/transcriptions", True),
    ("http://localhost:8080/v1/audio/transcriptions", True),
    ("http://[::1]:8080/v1/audio/transcriptions", True),
    ("http://whisper.lan:8080/v1/audio/transcriptions", False),
    ("http://localhost.evil.example/v1/audio/transcriptions", False),
])
def test_plain_http_is_only_fine_on_this_computer(url, local):
    assert dictate.plain_http_is_local(url) is local


def test_api_key_over_plain_http_is_warned_about(config_dir, tmp_path, caplog):
    (config_dir / "url").write_text("http://whisper.lan:8080/v1/audio/transcriptions\n")
    dictate.load_settings(FakePlatform(tmp_path))
    assert "unencrypted" not in caplog.text                 # no key: nothing to overhear
    (config_dir / "api_key").write_text("abc123\n")
    dictate.load_settings(FakePlatform(tmp_path))
    assert "unencrypted" in caplog.text


def test_no_url_is_a_clear_error(config_dir, tmp_path):
    with pytest.raises(SystemExit, match="WHISPER_URL"):
        dictate.load_settings(FakePlatform(tmp_path))


# ---------- text ----------
def test_clean_drops_markers_and_line_breaks():
    assert dictate.clean("[BLANK_AUDIO]\n Hello\n\nworld  [MUSIC]") == "Hello world"


def test_clean_never_types_control_characters():
    hostile = "ls\x1b[2J\x03 -la\x7f\u202erm\x9b \u2066x\u2069 caf\u00e9 \u65e5\u672c"
    assert dictate.clean(hostile) == "ls [2J -la rm x caf\u00e9 \u65e5\u672c"


def test_live_text_holds_back_the_newest_word():
    loud = [1000.0] * 20
    assert dictate.live_text("Send the quarte", loud, 1000) == "Send the"


def test_live_text_after_a_pause_shows_everything():
    paused = [1000.0] * 20 + [50.0] * dictate.PAUSE_CHUNKS
    assert dictate.live_text("Send the report", paused, 1000) == "Send the report"


# ---------- audio ----------
def test_to_wav_is_16khz_mono():
    pcm = array.array("h", [0, 1000, -1000] * 100).tobytes()
    with wave.open(io.BytesIO(dictate.to_wav(pcm))) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (16000, 1, 2)
        assert w.readframes(w.getnframes()) == pcm


def test_rms():
    assert dictate.rms(array.array("h", [3, -3, 3, -3])) == 3
    assert dictate.rms(array.array("h")) == 0


@pytest.mark.parametrize("rate", [48000, 44100, 22050])
def test_resampler_keeps_length_and_pitch(rate):
    """One second of a 440 Hz tone, in uneven chunks, comes out as one second at 16 kHz."""
    tone = array.array("h", (int(8000 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(rate)))
    r = dictate.Resampler(rate)
    out = array.array("h")
    i = 0
    for size in [333, 1024, 4800, 77] * 1000:
        if i >= len(tone):
            break
        out.frombytes(r(tone[i:i + size].tobytes()))
        i += size
    assert abs(len(out) - 16000) <= 1
    crossings = sum(1 for a, b in zip(out, out[1:]) if a < 0 <= b)
    assert 438 <= crossings <= 441


# ---------- server ----------
def two_seconds() -> bytes:
    return dictate.to_wav(b"\0\0" * 32000)


def test_transcribe_sends_a_wav_form(server, requests):
    cfg = {"url": server, "language": "en", "prompt": "Lisbon", "timeout_seconds": 5, "api_key": ""}
    assert dictate.transcribe(cfg, two_seconds()).strip() == mock_whisper.transcript(2.0)
    assert requests[0]["auth"] == ""


def test_transcribe_sends_the_api_key(server, requests, monkeypatch):
    monkeypatch.setenv("MOCK_API_KEY", "s3cret")
    cfg = {"url": server, "language": "en", "prompt": "", "timeout_seconds": 5, "api_key": "s3cret"}
    dictate.transcribe(cfg, two_seconds())
    assert requests[0]["auth"] == "Bearer s3cret"
    cfg["api_key"] = "wrong"
    with pytest.raises(urllib.error.HTTPError) as e:
        dictate.transcribe(cfg, two_seconds())
    assert e.value.code == 401
