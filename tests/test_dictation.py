"""
A whole dictation without a desktop: a fake microphone plays made-up speech in real time, the
stand-in server answers like whisper-server, and a fake window keeps what gets typed. Each test
takes a few seconds, because the audio plays at real speed.
"""
import time

import pytest

import dictate
import fakes
import mock_whisper
from fakes import FakeKeys, FakePlatform

KEY = "goodkey-0123456789abcdef0123456789"
SHORT = fakes.speech_like(seconds=1.5, talking=1.2)


class Pill(dictate.NoOverlay):
    """Keeps the messages the on-screen pill would show."""
    def __init__(self):
        self.messages = []

    def message(self, text, *a, **k):
        self.messages.append(text)


@pytest.fixture
def make(tmp_path, server, monkeypatch):
    monkeypatch.setattr(dictate, "CONFIG_DIR", tmp_path / "whisper")   # never this computer's settings
    for name in ("WHISPER_URL", "WHISPER_API_KEY", "MOCK_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(dictate, "LIVE_FIRST", 0.5)
    monkeypatch.setattr(dictate, "LIVE_EVERY", 0.5)

    def make(pcm=None, keys=None, **settings):
        cfg = dict(dictate.DEFAULTS, hotkey="f13", slow_apps={}, url=server, api_key="",
                   beeps=False, overlay=False, tray=False)
        cfg.update(settings)
        p = FakePlatform(tmp_path, keys or FakeKeys())
        pcm = pcm if pcm is not None else fakes.speech_like(seconds=3.0, talking=2.6)
        return fakes.file_mic(dictate.Dictation, pcm)(cfg, p), p, len(pcm) / 32000
    return make


def dictate_for(d, seconds):
    d.start(by_hotkey=False)
    time.sleep(seconds)
    d.stop()
    fakes.wait_done(d)


def test_live_words_then_the_final_text(make, requests):
    d, p, seconds = make()
    dictate_for(d, seconds)
    want = mock_whisper.transcript(seconds) + " "
    assert d.last_text == want and p.keys.text == want
    assert d.typer.updates > 2, "words should appear while talking"
    assert d.typer.fixes >= 1, "the early capital should have been fixed"
    assert len(requests) >= 3 and not p.copied
    assert d.status() == "idle"


def test_live_off_types_once_at_the_end(make, requests):
    d, p, seconds = make(live=False)
    dictate_for(d, seconds)
    assert p.keys.calls == [(0, mock_whisper.transcript(seconds) + " ")]
    assert len(requests) == 1


def test_focus_moved_puts_the_text_on_the_clipboard(make):
    keys = FakeKeys()
    d, p, seconds = make(keys=keys)
    d.start(by_hotkey=False)
    time.sleep(1.3)
    keys.focus = "chat"                       # the user clicked another window while talking
    time.sleep(seconds - 1.3)
    d.stop()
    fakes.wait_done(d)
    assert d.typer.moved
    assert p.copied == [mock_whisper.transcript(seconds)]


def test_cannot_type_here_uses_the_clipboard(make):
    keys = FakeKeys()
    keys.can_type = False                     # Wayland without wtype or ydotool
    d, p, seconds = make(keys=keys)
    dictate_for(d, seconds)
    assert keys.calls == []
    assert p.copied == [mock_whisper.transcript(seconds)]


def test_live_skip_apps_get_the_text_at_the_end(make):
    d, p, seconds = make(keys=FakeKeys(app="winword.exe"), live_skip=["WINWORD.EXE"])
    dictate_for(d, seconds)
    assert len(p.keys.calls) == 1


def test_silent_mic_is_not_sent(make, requests):
    d, p, _ = make(pcm=b"\0\0" * 16000)
    dictate_for(d, 1.0)
    assert requests == [] and p.keys.calls == []


def test_too_short_is_ignored(make, requests):
    d, p, _ = make()
    dictate_for(d, 0.2)
    assert requests == [] and p.keys.calls == []


def test_cancel_types_nothing_more(make):
    d, p, _ = make(live=False)
    d.start(by_hotkey=False)
    time.sleep(1.5)
    d.stop(cancel=True)
    fakes.wait_done(d)
    assert p.keys.calls == [] and d.last_text == ""


def test_server_down_types_nothing(make, monkeypatch):
    d, p, seconds = make(live=False, url="http://127.0.0.1:9/v1/audio/transcriptions", timeout_seconds=3)
    d.overlay = Pill()
    dictate_for(d, 1.0)
    assert p.keys.calls == [] and not p.copied
    assert d.overlay.messages == ["Server not reachable"]


@pytest.mark.parametrize("api_key, says", [("wrong-key", "API key refused"), ("", "API key needed")])
def test_key_problems_are_named(make, monkeypatch, api_key, says):
    monkeypatch.setenv("MOCK_API_KEY", KEY)
    d, p, seconds = make(pcm=SHORT, live=False, api_key=api_key)
    d.overlay = Pill()
    dictate_for(d, seconds)
    assert d.overlay.messages == [says] and p.keys.calls == []


@pytest.mark.parametrize("api_key, says", [("", "API key needed"), (KEY, "Server not reachable")])
def test_a_dropped_upload_asks_the_health_check(make, monkeypatch, api_key, says):
    """A proxy may close the connection while an upload without the right key is still arriving, so
    the 401 never arrives (seen on Windows). The health check, without an upload, tells if it was the key."""
    def reset(*a, **k):
        raise ConnectionResetError(10054, "An existing connection was forcibly closed by the remote host")
    monkeypatch.setattr(dictate, "transcribe", reset)
    monkeypatch.setenv("MOCK_API_KEY", KEY)
    d, p, seconds = make(pcm=SHORT, live=False, api_key=api_key)
    d.overlay = Pill()
    dictate_for(d, seconds)
    assert d.overlay.messages == [says]


def test_a_key_saved_while_running_is_used(make, monkeypatch, tmp_path):
    """A key saved by "dictate.py setup" while the app runs: the next dictation sends it, no restart."""
    monkeypatch.setenv("MOCK_API_KEY", KEY)
    d, p, seconds = make(live=False)          # the full sample: the typed text depends on its length
    d.overlay = Pill()
    dictate_for(d, seconds)
    assert d.overlay.messages == ["API key needed"]
    (tmp_path / "whisper").mkdir()
    (tmp_path / "whisper" / "api_key").write_text(KEY + "\n")
    dictate_for(d, seconds)
    assert p.keys.text == mock_whisper.transcript(seconds) + " "
    assert d.overlay.messages == ["API key needed"]


def test_toggle_from_a_command(make):
    d, p, seconds = make(live=False)
    import threading
    threading.Thread(target=d.control, daemon=True).start()
    d.events.put("toggle")
    time.sleep(0.3)
    assert d.status() == "recording"
    time.sleep(seconds - 0.3)
    d.events.put("toggle")
    time.sleep(0.2)
    fakes.wait_done(d)
    assert p.keys.text == mock_whisper.transcript(seconds) + " "
