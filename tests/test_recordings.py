# SPDX-License-Identifier: MIT
"""The Recorder in the app with made-up devices and a made-up server: pieces sent per channel as
"You" and "Others", in order, never while dictation needs the server; a server that drops out
(the recording goes on, the transcript marks the gap and catches up); Stop, Quit, a recording
that stops by itself; the transcript file; the Recorder's pill. No audio devices needed."""
from __future__ import annotations

import sys
import threading
import time
import urllib.error
from datetime import datetime

import pytest

import dictate_recordings as r
from dictate_overlay import AMBER, GAP, GREEN, RECORDER_SIZE, RED
from dictate_recorder import RATE, Piece, RecorderError
from test_recorder import Clock, FakeBackend, deliver, silence, talk, wait_for

DOWN = urllib.error.URLError(ConnectionRefusedError(10061, "refused"))


class Server:
    """A made-up transcribe(wav, prompt): says how long each request's audio was, or fails while down."""

    def __init__(self):
        self.calls: list[tuple[float, str]] = []
        self.down = False
        self.lock = threading.Lock()

    def __call__(self, wav: bytes, prompt: str) -> str:
        seconds = (len(wav) - 44) / 2 / RATE
        with self.lock:
            self.calls.append((seconds, prompt))
            if self.down:
                raise DOWN
            return f"heard {seconds:.1f} s"


def describe(e):
    return "Server not reachable", "could not reach the server"


def recording(tmp_path, server=None, **kw):
    clock, backend = Clock(), FakeBackend()
    s = r.Session(tmp_path / "rec", server or Server(), "Weekly sync", describe, backend=backend,
                  clock=clock, retry=(0.05,), **kw)
    return s, clock, backend


def play(s, clock, backend, mic, system, until):
    """Delivers both channels from the recording's start and moves the clock to `until`."""
    deliver(backend.sources["mic"], mic)
    deliver(backend.sources["system"], system)
    clock.now = until


def finished(s, seconds=5.0):
    assert s.finished.wait(seconds), "the transcript did not finish"


# ---------- small parts ----------
def test_folder_names_sort_by_date_and_keep_out_what_windows_refuses():
    when = datetime(2026, 12, 21, 14, 5)
    assert r.folder_name('Team: sync / "Q4"?', when) == "2026-12-21 14-05 Team sync Q4"
    assert r.folder_name("  ", when) == "2026-12-21 14-05"
    assert r.folder_name("notes...", when) == "2026-12-21 14-05 notes"
    assert len(r.folder_name("x" * 200, when)) == len("2026-12-21 14-05 ") + 60


def test_a_second_recording_in_the_same_minute_gets_its_own_folder(tmp_path):
    when = datetime(2026, 12, 21, 14, 5)
    (tmp_path / "2026-12-21 14-05 Sync").mkdir()
    assert r.new_folder(tmp_path, "Sync", when).name == "2026-12-21 14-05 Sync (2)"


def test_sound_start_finds_speech_and_ignores_a_click():
    assert r.sound_start(silence(3)) is None
    assert r.sound_start(silence(1) + talk(0.2) + silence(1)) is None      # too little to send
    assert r.sound_start(silence(1.2) + talk(1.0)) == pytest.approx(1.2, abs=0.05)


def test_available_only_on_windows_with_the_library(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert "Windows only" in r.available()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(r.importlib.util, "find_spec", lambda name: None)
    assert "PyAudioWPatch" in r.available()
    monkeypatch.setattr(r.importlib.util, "find_spec", lambda name: object())
    assert r.available() is None


def test_transcript_file_layout(tmp_path):
    piece = Piece(3, tmp_path / "piece-0003.wav", 120.0, 60.0)
    lines = [r.Line(piece, 0, 125.0, "Hello all.", "done"), r.Line(piece, 1, 127.5, "", "done"),
             r.Line(piece, 1, 130.0, state="missing", note="Server not reachable"),
             r.Line(piece, 0, 3725.0, state="waiting")]
    text = r.transcript_text("Weekly sync", datetime(2026, 12, 21, 14, 5), ("Headset", "Speakers"), lines, 3800)
    assert text.splitlines() == [
        "# Weekly sync", "",
        "Recorded 2026-12-21 14:05, 1:03:20 long. You: Headset. Others: Speakers. "
        "The audio is in this folder (piece-0001.wav and on).", "",
        "**2:05 You:** Hello all.", "",
        "**2:10 Others:** _(no transcript: Server not reachable. The audio is in piece-0003.wav)_", "",
        "**1:02:05 You:** _(not transcribed yet)_"]
    assert text.endswith(")_\n")


# ---------- one recording ----------
def test_each_channel_with_sound_is_sent_as_you_or_others_in_time_order(tmp_path):
    server, done = Server(), []
    s, clock, backend = recording(tmp_path, server, prompt="Dana, Lisbon", on_finished=done.append)
    s.start()
    assert s.path.exists() and "still recording" in s.path.read_text(encoding="utf-8")
    # the others talk first, then you; the computer is quiet in the second half
    play(s, clock, backend, silence(1.0) + talk(1.5), talk(0.8) + silence(1.7), 2.6)
    s.stop()
    finished(s)
    assert done == [s]
    assert [prompt for _, prompt in server.calls] == ["Dana, Lisbon"] * 2
    assert [(when, who, state) for when, who, _, state in s.snapshot()] == [("0:00", "Others", "done"),
                                                                            ("0:01", "You", "done")]
    text = s.path.read_text(encoding="utf-8")
    assert "**0:00 Others:** heard 2.5 s" in text and "**0:01 You:** heard 2.5 s" in text
    assert "0:02 long. You: Fake mic. Others: Fake system." in text
    assert s.pill() is None


def test_a_silent_recording_sends_nothing(tmp_path):
    server = Server()
    s, clock, backend = recording(tmp_path, server)
    s.start()
    play(s, clock, backend, silence(2.0), silence(2.0), 2.1)
    s.stop()
    finished(s)
    assert server.calls == [] and s.snapshot() == []


def test_pieces_wait_while_dictation_needs_the_server(tmp_path):
    server, busy = Server(), threading.Event()
    busy.set()
    s, clock, backend = recording(tmp_path, server, busy=busy.is_set)
    s.start()
    play(s, clock, backend, talk(1.0), silence(1.0), 1.1)
    s.stop()
    time.sleep(0.5)
    assert server.calls == [] and s.pill()[0] == "Finishing the transcript"
    busy.clear()
    finished(s)
    assert len(server.calls) == 1


def test_a_server_that_drops_out_leaves_a_gap_that_fills_in_when_it_is_back(tmp_path, caplog):
    server = Server()
    server.down = True
    s, clock, backend = recording(tmp_path, server, piece_seconds=1.0)
    s.start()
    play(s, clock, backend, talk(3.0), silence(3.0), 2.5)
    wait_for(lambda: s.offline)
    assert s.recorder.recording, "the recording goes on"
    assert s.pill()[:2] == ("Server offline, still recording", RED)
    wait_for(lambda: "no transcript: Server not reachable" in s.path.read_text(encoding="utf-8"))
    assert caplog.text.count("the recording goes on") == 1      # said once, not per try
    server.down = False
    wait_for(lambda: s.offline is None and s.snapshot() and s.snapshot()[0][3] == "done")
    assert s.pill()[0] == "Recording"
    s.stop()
    finished(s)
    assert all(state == "done" for *_, state in s.snapshot()) and len(s.snapshot()) == 3
    assert "no transcript" not in s.path.read_text(encoding="utf-8")


def test_after_stop_a_server_that_stays_down_gets_two_more_tries(tmp_path, caplog):
    server = Server()
    server.down = True
    s, clock, backend = recording(tmp_path, server)
    s.start()
    play(s, clock, backend, talk(1.0), silence(1.0), 1.1)
    s.stop()
    finished(s)
    assert len(server.calls) == 1 + r.TRIES_AFTER_STOP
    assert s.snapshot() == [("0:00", "You", "Server not reachable", "missing")]
    assert "The audio is in piece-0001.wav" in s.path.read_text(encoding="utf-8")
    assert (s.folder / "piece-0001.wav").exists() and s.status()["missing"] == 1
    assert "parts of the transcript are missing" in caplog.text


def test_quit_while_recording_finishes_the_audio_and_marks_what_was_not_sent(tmp_path):
    server, busy = Server(), threading.Event()
    busy.set()                                     # dictation holds the server: nothing goes out
    s, clock, backend = recording(tmp_path, server, busy=busy.is_set)
    s.start()
    play(s, clock, backend, talk(1.0), talk(1.0), 1.1)
    s.close()
    assert s.finished.is_set() and not s.recorder.recording
    assert backend.sources["mic"].closed and (s.folder / "piece-0001.wav").exists()
    assert not list(s.folder.glob("*.part"))
    text = s.path.read_text(encoding="utf-8")
    assert "the app was closed before it was sent" in text and "0:01 long" in text
    busy.clear()
    time.sleep(0.5)
    assert server.calls == []                      # nothing is sent after Quit


def test_a_recording_that_stops_by_itself_says_why(tmp_path):
    ended = []
    s, clock, backend = recording(tmp_path, on_end=ended.append)
    s.start()

    def full(_):
        raise OSError(28, "No space left on device")
    s.recorder.writer.write = full
    wait_for(lambda: ended, 5)
    assert s.stopping and "No space left on device" in s.error
    finished(s)


def test_the_pill_says_what_needs_a_look(tmp_path):
    s, clock, backend = recording(tmp_path)
    s.start()
    real = s.recorder.status
    st = {"mic": {"live": 2500, "quiet": 0.0}, "system": {"live": 300, "quiet": 0.0}}
    s.recorder.status = lambda: dict(real(), **st)
    s.recorder.problems.clear()
    clock.now = 12.5
    assert s.pill() == ("Recording", RED, 2500, 12.5)          # the louder channel moves the bars
    st["system"]["quiet"] = r.NO_SYSTEM_SECONDS
    assert s.pill()[:2] == ("No computer sound: check the device", AMBER)
    s.recorder.problems["system-stopped"] = "the computer's sound stopped"
    assert s.pill()[:2] == ("Computer sound stopped: check the device", AMBER)
    s.recorder.problems["mic-nothing"] = "the mic has sent nothing for 4 s"
    assert s.pill()[:2] == ("Mic stopped: check the device", AMBER)
    s.offline = "Server not reachable"
    assert s.pill() == ("Server offline, still recording", RED, 0.0, 12.5)
    s.recorder.status = real
    s.stop()
    finished(s)
    assert s.pill() is None


def test_the_recorder_reports_each_channels_level_and_how_long_it_was_quiet(tmp_path):
    s, clock, backend = recording(tmp_path)
    s.start()
    deliver(backend.sources["mic"], talk(0.5))
    clock.now = 3.0
    wait_for(lambda: s.recorder.live[0] > 1000)      # the tick that took the mic's audio
    st = s.recorder.status()
    assert st["system"]["live"] == 0 and st["system"]["quiet"] == 3.0
    assert st["mic"]["quiet"] == 0.0 or s.recorder.heard[0] == 3.0
    s.stop()


# ---------- the Recorder in the app ----------
class FakePill:
    def __init__(self):
        self.visible, self.followed, self.messages = False, [], []

    def follow(self, source):
        self.followed.append(source)

    def message(self, text, color, seconds):
        self.messages.append((text, color))


class Below:
    lift = 0


def recorder(tmp_path, server=None, backend=None, **kw):
    pill, below, changes = FakePill(), Below(), []
    rec = r.Recordings(tmp_path / "recordings", server or Server(), describe, make_pill=lambda: pill, below=below,
                       on_change=lambda: changes.append(rec.recording), backend=backend or FakeBackend(),
                       clock=Clock(), retry=(0.05,), **kw)
    return rec, pill, below, changes


def test_start_stop_and_the_saved_message(tmp_path):
    rec, pill, below, changes = recorder(tmp_path)
    s = rec.start(name="Weekly sync")
    assert rec.recording and s.folder.parent == tmp_path / "recordings" and s.folder.name.endswith(" Weekly sync")
    assert pill.followed == [s.pill] and changes == [True]
    with pytest.raises(RecorderError, match="already"):
        rec.start()
    assert below.lift() == 0
    pill.visible = True
    assert below.lift() == RECORDER_SIZE[1] + GAP        # the dictation pill goes above the Recorder's
    rec.stop()
    finished(s)
    wait_for(lambda: len(changes) == 3)
    assert pill.messages == [("Saved in Recordings", GREEN)] and changes == [True, False, False]
    assert rec.session is None and rec.last is s


def test_the_saved_message_says_when_parts_have_no_transcript(tmp_path):
    server = Server()
    server.down = True
    rec, pill, below, changes = recorder(tmp_path, server)
    s = rec.start()
    deliver(rec.backend.sources["mic"], talk(1.0))
    rec.clock.now = 1.1
    rec.stop()
    finished(s)
    wait_for(lambda: pill.messages)
    assert pill.messages == [("Saved, parts not transcribed", AMBER)]


def test_a_device_that_will_not_open_leaves_no_folder(tmp_path):
    rec, pill, below, changes = recorder(tmp_path, backend=FakeBackend(fail="system"))
    with pytest.raises(RecorderError, match="no system found"):
        rec.start(name="Sync")
    assert not rec.recording and list((tmp_path / "recordings").iterdir()) == [] and changes == []


class NamedBackend(FakeBackend):
    def __init__(self):
        super().__init__()
        self.names = []

    def open_mic(self, name, clock):
        self.names.append(name)
        return super().open_mic(name, clock)


def test_the_devices_picked_last_are_used_again(tmp_path):
    backend = NamedBackend()
    rec, *_ = recorder(tmp_path, backend=backend)
    rec.start(mic="USB", speakers="Headphones")
    rec.stop()
    finished(rec.last)
    rec.start()
    assert backend.names == ["USB", "USB"] and rec.last.recorder.speakers == "Headphones"
    rec.close()


def test_quit_closes_a_recording_that_is_still_finishing(tmp_path):
    rec, *_ = recorder(tmp_path, busy=lambda: True)      # dictation holds the server the whole time
    s = rec.start()
    deliver(rec.backend.sources["mic"], talk(1.0))
    rec.clock.now = 1.1
    rec.stop()
    assert not rec.recording and rec.session is s     # stopped, still finishing its transcript
    rec.close()
    assert s.finished.is_set() and "the app was closed" in s.path.read_text(encoding="utf-8")


# ---------- the app: tray, commands, server ----------
@pytest.fixture
def app(tmp_path, server, monkeypatch):
    import dictate
    from fakes import FakePlatform
    monkeypatch.setattr(dictate, "CONFIG_DIR", tmp_path / "whisper")   # never this computer's settings
    for name in ("WHISPER_URL", "WHISPER_API_KEY", "MOCK_API_KEY", "WHISPER_DICTATE_PREVIEW"):
        monkeypatch.delenv(name, raising=False)

    def make(**settings):
        cfg = dict(dictate.DEFAULTS, hotkey="f13", slow_apps={}, url=server, api_key="", beeps=False,
                   overlay=False, tray=False)
        cfg.update(settings)
        return dictate.Dictation(cfg, FakePlatform(tmp_path))
    return make


def test_tray_title_without_a_preview_is_as_before():
    import dictate
    assert dictate.tray_title("idle") == "Whisper dictation: idle"
    assert dictate.tray_title("idle", "") == "Whisper dictation: idle"


def test_tray_title_names_the_branch_being_tried_and_fits_windows():
    import dictate
    assert dictate.tray_title("idle", "feat/recorder 5f99253 +changes") == \
        "Whisper dictation [feat/recorder 5f99253 +changes]: idle"
    long = dictate.tray_title("server not reachable, recording", "feat/" + "x" * 200)
    assert len(long) == dictate.TIP_MAX and "…]: server not reachable, recording" in long
    assert len(dictate.tray_title("y" * 200, "feat/recorder")) <= dictate.TIP_MAX


def test_tray_icons_have_a_recording_mark():
    import dictate
    icons = dictate.make_icons()
    for name in ("idle", "recording", "working", "error"):
        assert icons[name].size == icons[name + "+rec"].size
        assert icons[name].getpixel((52, 10)) != icons[name + "+rec"].getpixel((52, 10))


class FakeIcon:
    def __init__(self):
        self.icon = self.title = None
        self.menus = 0

    def update_menu(self):
        self.menus += 1


class FakeRecordings:
    def __init__(self):
        self.recording = False


def test_the_tray_shows_a_recording_while_dictation_goes_on(app, monkeypatch):
    import dictate
    monkeypatch.setenv("WHISPER_DICTATE_PREVIEW", "feat/recorder 5f99253 +changes")
    d = app()
    d.icon, d.recordings = FakeIcon(), FakeRecordings()
    monkeypatch.setattr(dictate, "ICONS", dictate.make_icons())
    d.state("idle")
    assert d.icon.icon is dictate.ICONS["idle"]
    assert d.icon.title == "Whisper dictation [feat/recorder 5f99253 +changes]: idle"
    d.recordings.recording = True
    d.recording_changed()
    assert d.icon.icon is dictate.ICONS["idle+rec"] and d.icon.menus == 1
    assert d.icon.title.endswith(": idle, recording")
    d.state("working")
    assert d.icon.icon is dictate.ICONS["working+rec"]


def test_recorder_commands_without_the_recorder(app):
    d = app()
    assert d.record_command("record-start").startswith("no Recorder: ")


@pytest.mark.skipif(sys.platform == "win32", reason="the Recorder is Windows only")
def test_no_recorder_off_windows(app):
    d = app()
    d.setup_recorder()
    assert d.recordings is None and d.recorder is None


def test_no_recorder_without_its_library(app, monkeypatch):
    monkeypatch.setattr(r, "available", lambda: "the Recorder needs PyAudioWPatch: run the installer again")
    d = app()
    d.setup_recorder()
    assert d.recordings is None
    assert "PyAudioWPatch" in d.record_command("record-stop")


def test_pieces_wait_for_dictation(app):
    d = app()
    assert not d.busy()
    d.finals = 1                     # a dictation's final pass is still out
    assert d.busy()


def test_names_and_topics_go_in_the_prompt(app, monkeypatch):
    import dictate
    sent = []
    monkeypatch.setattr(dictate, "transcribe", lambda cfg, wav, timeout=None: sent.append(cfg["prompt"]) or " Hi\x1b ")
    d = app(prompt="Kubernetes")
    assert d.record_transcribe(b"wav", "Dana, Lisbon") == "Hi"
    assert d.record_transcribe(b"wav", "") == "Hi"
    assert sent == ["Dana, Lisbon, Kubernetes", "Kubernetes"]


def test_a_recording_through_the_apps_server_client(app, tmp_path, requests):
    """The whole chain once: made-up devices, the Recorder, the app's transcribe, the stand-in server."""
    d = app()
    clock, backend = Clock(), FakeBackend()
    s = r.Session(tmp_path / "e2e", d.record_transcribe, "Call", backend=backend, clock=clock, busy=d.busy)
    s.start()
    play(s, clock, backend, talk(2.0), silence(1.0) + talk(1.0), 2.1)
    s.stop()
    finished(s)
    assert len(requests) == 2
    lines = s.snapshot()
    assert [(who, state) for _, who, _, state in lines] == [("You", "done"), ("Others", "done")]
    assert all(text for _, _, text, _ in lines)
    assert lines[0][2] in s.path.read_text(encoding="utf-8")
