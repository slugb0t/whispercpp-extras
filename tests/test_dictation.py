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


@pytest.fixture
def make(tmp_path, server, monkeypatch):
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
    dictate_for(d, 1.0)
    assert p.keys.calls == [] and not p.copied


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
