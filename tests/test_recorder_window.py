# SPDX-License-Identifier: MIT
"""The Recorder's windows: the sound check (levels, device picks, Start recording and what happens
when it fails) and the live window (time, transcript, Stop recording). Tk runs on its own thread as in
the app; the windows stay hidden. No audio devices needed."""
from __future__ import annotations

import sys
import threading

import pytest

import dictate_recorder_window as w
from dictate_recorder import RecorderError
from test_recorder import FakeBackend, talk

needs_tk = pytest.mark.skipif(sys.platform != "win32", reason="the Recorder's windows are Windows only")
# A test's own variables keep its windows' Python objects until the test ends, after the Tk thread has
# gone; Python then says the Tcl interpreter leaked. The app lets go of them on the Tk thread.
pytestmark = pytest.mark.filterwarnings("ignore:the Tcl interpreter is leaked:RuntimeWarning")


class ChoiceBackend(FakeBackend):
    def choices(self):
        return {"mics": ["Mic A", "USB mic"], "outputs": ["Speakers", "Headphones"], "mic": "Mic A",
                "output": "Speakers"}


@pytest.fixture
def ui():
    u = w.UI()
    yield u
    u.close()
    assert not u.thread.is_alive()


def on_ui(ui, fn):
    """Runs fn on the Tk thread and returns what it returns (or raises what it raises)."""
    done, out = threading.Event(), {}

    def job():
        try:
            out["value"] = fn()
        except BaseException as e:
            out["error"] = e
        finally:
            done.set()
    ui.call(job)
    assert done.wait(5), "the Tk thread did not run the job"
    if "error" in out:
        raise out["error"]
    return out.get("value")


# ---------- small parts, any platform ----------
def test_device_picker_entries():
    entries = w.device_choices(["Mic A", "USB mic"], "Mic A")
    assert entries == ["Windows default (Mic A)", "Mic A", "USB mic"]
    assert w.picked(entries[0], entries) == ""            # follows Windows' choice, even when it changes
    assert w.picked("USB mic", entries) == "USB mic"
    assert w.device_choices([], "") == ["Windows default"]


def status(**kw):
    return dict({"recording": True, "seconds": 65.0, "mic": None, "system": None, "problems": [], "error": None,
                 "offline": None, "waiting": 0, "missing": 0, "finished": False, "version": 0}, **kw)


def test_live_window_status_line():
    line = w.LiveWindow.status_line
    assert "a minute behind" in line(status())["text"]
    assert line(status(waiting=2))["text"] == "Transcribing (2 parts to go)"
    assert line(status(waiting=1))["text"] == "Transcribing (1 part to go)"
    assert line(status(problems=["the mic stopped"])) == {"text": "the mic stopped",
                                                                        "foreground": w.AMBER}
    assert line(status(offline="Server not reachable", waiting=3))["text"].startswith(
        "Server not reachable: still recording.")
    assert line(status(finished=True))["text"].startswith("Saved. The transcript")
    assert line(status(finished=True, recording=False, offline="Server not reachable", missing=2))["text"] == \
        "Saved. 2 parts could not be transcribed: the transcript says which, and their audio is in the folder."
    assert line(status(recording=False, offline="Server not reachable"))["text"].endswith("The audio is saved.")
    assert line(status(error="the disk is full", offline="x"))["foreground"] == w.RED


class FakeRecordings:
    def __init__(self, root, fail=None):
        self.root, self.fail = root, fail
        self.recording, self.session, self.last = False, None, None
        self.mic = self.speakers = ""
        self.started = []

    def start(self, mic=None, speakers=None, name="", prompt=""):
        if self.fail:
            raise RecorderError(self.fail)
        self.started.append((mic, speakers, name, prompt))
        self.recording = True

    def stop(self):
        self.recording = False


def test_start_from_a_command_says_why_it_could_not(tmp_path):
    errors = []
    c = w.Controls(FakeRecordings(tmp_path, fail="no microphone found"), print, on_error=errors.append)
    assert c.start_now() == "could not start: no microphone found"
    assert errors == ["no microphone found"]
    c = w.Controls(FakeRecordings(tmp_path), print)
    assert c.start_now() == "ok" and c.recordings.started == [(None, None, "", "")]


def test_without_windows_start_recording_starts_right_away(tmp_path, monkeypatch):
    def no_tk(icon=None):
        raise RuntimeError("no display")
    monkeypatch.setattr(w, "UI", no_tk)
    c = w.Controls(FakeRecordings(tmp_path), print)
    c.start()
    assert c.recordings.recording
    c.show()                                      # nothing to show it in: no error either
    c.close()


def test_recordings_folder_is_made_before_it_is_opened(tmp_path):
    opened = []
    c = w.Controls(FakeRecordings(tmp_path / "recordings"), opened.append)
    c.open_folder()
    assert opened == [tmp_path / "recordings"] and opened[0].is_dir()


# ---------- the windows (Tk) ----------
def sound_check(ui, backend, start, **kw):
    return on_ui(ui, lambda: w.SoundCheck(ui.root, backend, start, lambda: None, show=False, **kw))


@needs_tk
def test_sound_check_levels_and_devices(ui):
    backend = ChoiceBackend()
    sc = sound_check(ui, backend, lambda *a: None, speakers="Headphones")
    assert sc.mics == ["Windows default (Mic A)", "Mic A", "USB mic"]
    assert on_ui(ui, lambda: (sc.choice("mic"), sc.choice("system"))) == ("", "Headphones")
    backend.sources["mic"].push(0.0, talk(0.2).tobytes())
    on_ui(ui, sc._poll)
    mic_bar, system_note = sc.rows["mic"][1], sc.rows["system"][2]
    assert mic_bar.shown > 0.5
    assert on_ui(ui, lambda: system_note.cget("text")) == "quiet right now"
    old = backend.sources["mic"]

    def pick():
        sc.rows["mic"][0].set("USB mic")
        sc.restart()
    on_ui(ui, pick)                                # another device: the old one is let go
    assert old.closed and sc.meter.mic == "USB mic"
    on_ui(ui, sc.close)
    assert backend.sources["mic"].closed and backend.sources["system"].closed


@needs_tk
def test_sound_check_names_a_device_that_will_not_open(ui):
    backend = ChoiceBackend(fail="system")
    sc = sound_check(ui, backend, lambda *a: None)
    on_ui(ui, sc._poll)
    assert on_ui(ui, lambda: sc.rows["system"][2].cget("text")) == "cannot open it"
    assert on_ui(ui, lambda: sc.error.cget("text")) == "no system found"
    on_ui(ui, sc.close)


@needs_tk
def test_start_recording_from_the_sound_check(ui):
    backend, started, closed = ChoiceBackend(), [], []

    def start(name, mic, speakers, topics):
        assert backend.sources["mic"].closed, "the sound check still holds the mic"
        started.append((name, mic, speakers, topics))
    sc = sound_check(ui, backend, start, topics="Dana, Lisbon", on_close=lambda: closed.append(1))

    def go():
        sc.name.insert(0, "Weekly sync")
        sc.start()
    on_ui(ui, go)
    assert started == [("Weekly sync", "", "", "Dana, Lisbon")] and sc.closed and closed == [1]


@needs_tk
def test_a_start_that_fails_keeps_the_sound_check_open(ui):
    def start(*a):
        raise RecorderError("no microphone found")
    sc = sound_check(ui, ChoiceBackend(), start)
    on_ui(ui, sc.start)
    assert not sc.closed and sc.meter is not None
    assert on_ui(ui, lambda: sc.error.cget("text")) == "Could not start: no microphone found"
    on_ui(ui, sc.close)


class FakeSession:
    title = "Weekly sync"

    def __init__(self, folder):
        self.folder, self.stopping = folder, False
        self.st = status(mic={"live": 3000}, system={"live": 0})
        self.lines = [("0:00", "You", "Hello all.", "done"), ("0:05", "Others", "", "waiting")]

    def status(self):
        return dict(self.st)

    def snapshot(self):
        return list(self.lines)


@needs_tk
def test_live_window_shows_the_transcript_and_stops(ui, tmp_path):
    s, stops, opened = FakeSession(tmp_path), [], []
    live = on_ui(ui, lambda: w.LiveWindow(ui.root, s, lambda: stops.append(1), opened.append, "Right Ctrl",
                                          show=False))
    text = lambda: on_ui(ui, lambda: live.text.get("1.0", "end"))     # noqa: E731
    assert on_ui(ui, lambda: live.clock.cget("text")) == "Recording 1:05"
    assert "0:00  You  Hello all." in text() and "0:05  Others  (waiting for the server)" in text()
    assert live.bars["mic"].shown > 0.5
    s.lines[1] = ("0:05", "Others", "Server not reachable", "missing")
    s.st["version"] = 1
    on_ui(ui, live._poll)
    assert "(not transcribed: Server not reachable)" in text()
    on_ui(ui, live.stop)
    assert stops == [1] and on_ui(ui, lambda: str(live.button.cget("state"))) == "disabled"
    s.stopping = True
    s.st.update(seconds=70.0, finished=True)
    on_ui(ui, live._poll)
    assert on_ui(ui, lambda: (live.clock.cget("text"), live.button.cget("text"))) == ("Stopped at 1:10",
                                                                                      "Open folder")
    on_ui(ui, live.stop)
    assert opened == [tmp_path] and stops == [1]
    on_ui(ui, live.close)


@needs_tk
def test_quit_closes_the_windows_and_tk(tmp_path):
    c = w.Controls(FakeRecordings(tmp_path), print)
    ui = c._ui()
    s = FakeSession(tmp_path)
    on_ui(ui, lambda: c._open_live(s))
    assert c.live is not None and not c.live.closed
    on_ui(ui, lambda: c._open_live(s))           # Show recording again: the same window comes up
    live = c.live
    c.close()
    assert live.closed and c.live is None and not ui.thread.is_alive()
