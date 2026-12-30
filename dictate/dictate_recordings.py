# SPDX-License-Identifier: MIT
"""
The Recorder inside the app (Windows): one recording at a time, started from the tray menu.
dictate_recorder.py records; this module sends each finished piece to the whisper server and keeps
the transcript next to the audio, in the app's data folder:

  recordings/2026-12-21 14-05 Weekly sync/
      piece-0001.wav, piece-0002.wav, ...   stereo pieces of up to a minute: mic left, computer right
      transcript.md                         "You" from the mic, "Others" from the computer's sound

The whisper server answers one request at a time, and dictation must not wait behind a recording.
So one thread sends the pieces, in order, one request at a time, and only while no dictation is
being recorded or finished. Each channel of a piece is its own request; a channel without sound is
not sent. If the server cannot be reached the recording goes on: the transcript marks that part as
missing, and it is tried again (after 5 s, then up to a minute apart) until it works. After Stop a
missing part gets two more tries; what is still missing then stays marked, the audio is kept.
"""
from __future__ import annotations

import array
import importlib.util
import io
import logging
import os
import queue
import re
import sys
import threading
import time
import wave
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from dictate_overlay import AMBER, GAP, GREEN, RECORDER_SIZE, RED, clock as stamp
from dictate_recorder import BLOCK, PIECE_SECONDS, RATE, SOUND_RMS, Piece, Recorder, RecorderError, rms

log = logging.getLogger("dictate")

WHO = ("You", "Others")            # left channel (the mic), right channel (the computer's sound)
SPEECH_SECONDS = 0.5               # a channel with less sound than this in a piece is not sent
RETRY = (5, 10, 20, 40, 60)        # seconds between tries while the server cannot be reached
TRIES_AFTER_STOP = 2               # after Stop, this many more tries before a missing part stays missing
NO_SYSTEM_SECONDS = 120            # this long without computer sound: the pill asks to check the device
TRANSCRIPT = "transcript.md"


def available() -> str | None:
    """None when the Recorder can run here, else why not. Imports nothing Windows-only."""
    if sys.platform != "win32":
        return "the Recorder works on Windows only for now"
    if importlib.util.find_spec("pyaudiowpatch") is None:
        return "the Recorder needs PyAudioWPatch: run the installer again"
    return None


def folder_name(name: str, when: datetime) -> str:
    """2026-12-21 14-05 Weekly sync: the date sorts, and the name has nothing Windows refuses."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", name)
    name = " ".join(name.split()).strip(". ")[:60].rstrip(". ")
    return f"{when:%Y-%m-%d %H-%M}" + (f" {name}" if name else "")


def new_folder(root: Path, name: str, when: datetime) -> Path:
    base = folder_name(name, when)
    path, n = root / base, 2
    while path.exists():
        path, n = root / f"{base} ({n})", n + 1
    return path


# ---------- the audio of one piece ----------
def channel(path: Path, c: int) -> array.array:
    """One channel (0 left, 1 right) of a stereo piece, as 16 kHz samples."""
    with wave.open(str(path), "rb") as w:
        data = array.array("h", w.readframes(w.getnframes()))
    if sys.byteorder == "big":
        data.byteswap()
    return data[c::2]


def sound_start(samples, enough: float = SPEECH_SECONDS) -> float | None:
    """Seconds into `samples` where sound starts, or None when there is less than `enough` of it."""
    first, loud = None, 0
    for i in range(0, len(samples) - BLOCK + 1, BLOCK):
        if rms(samples[i:i + BLOCK]) >= SOUND_RMS:
            loud += 1
            if first is None:
                first = i / RATE
    return first if loud * BLOCK >= enough * RATE else None


def mono_wav(samples) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        data = array.array("h", samples)
        if sys.byteorder == "big":
            data.byteswap()
        w.writeframes(data.tobytes())
    return buf.getvalue()


# ---------- the transcript ----------
@dataclass
class Line:
    """One channel of one piece in the transcript."""
    piece: Piece
    channel: int | None        # 0 You, 1 Others; None: the piece as a whole (never looked at)
    start: float               # seconds from the start of the recording, where its sound starts
    text: str = ""
    state: str = "waiting"     # waiting, done or missing
    note: str = ""             # why it is missing

    @property
    def who(self) -> str:
        return WHO[self.channel] if self.channel is not None else ""


def transcript_text(title: str, started: datetime, devices: tuple[str, str], lines: list[Line],
                    seconds: float | None = None) -> str:
    """The transcript as Markdown. `seconds`: the length, once the recording has stopped."""
    length = f", {stamp(seconds)} long" if seconds is not None else ", still recording"
    out = [f"# {title}", "",
           f"Recorded {started:%Y-%m-%d %H:%M}{length}. You: {devices[0] or 'no mic'}. "
           f"Others: {devices[1] or 'no computer sound'}. The audio is in this folder (piece-0001.wav and on).", ""]
    for line in lines:
        if line.state == "done" and not line.text:
            continue
        who = f" {line.who}" if line.who else ""
        if line.state == "done":
            body = line.text
        elif line.state == "waiting":
            body = "_(not transcribed yet)_"
        else:
            body = f"_(no transcript: {line.note}. The audio is in {line.piece.path.name})_"
        out += [f"**{stamp(line.start)}{who}:** {body}", ""]
    return "\n".join(out)


# ---------- one recording ----------
class Session:
    """One recording: the Recorder writing pieces into `folder`, and a thread sending them to the server.

    transcribe(wav, prompt) returns the text of a mono WAV (raising when the server cannot be reached);
    describe(error) returns a short reason for the transcript and the pill, and advice for the log;
    busy() is True while dictation needs the server. on_end(session) is called when the recording
    stopped by itself (a disk error, say), on_finished(session) when the transcript is complete."""

    def __init__(self, folder, transcribe: Callable[[bytes, str], str], title: str = "Recording",
                 describe: Callable[[Exception], tuple[str, str]] | None = None,
                 busy: Callable[[], bool] | None = None, mic: str = "", speakers: str = "", prompt: str = "",
                 backend=None, piece_seconds: float = PIECE_SECONDS, retry=RETRY,
                 on_end: Callable[["Session"], None] | None = None,
                 on_finished: Callable[["Session"], None] | None = None, send_lock=None,
                 clock: Callable[[], float] = time.perf_counter):
        self.folder = Path(folder)
        self.title, self.prompt = title, prompt
        self.transcribe = transcribe
        self.describe = describe or (lambda e: (str(e), str(e)))
        self.busy = busy or (lambda: False)
        self.retry = retry
        self.on_end, self.on_finished = on_end, on_finished
        self.recorder = Recorder(self.folder, mic, speakers, piece_seconds, on_piece=self._piece, backend=backend,
                                 clock=clock)
        self.inbox: queue.Queue = queue.Queue()      # finished pieces, then None
        self.lines: list[Line] = []                  # in time order
        self.todo: list[Line] = []                   # still to send, in order
        self.lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.send_lock = send_lock or threading.Lock()    # shared: one request at a time from all recordings
        self.more = True              # more pieces may come
        self.stopping = False         # Stop was pressed, or the recording ended by itself
        self.closed = False           # the app quits: nothing more is sent
        self.finished = threading.Event()
        self.offline: str | None = None              # why the server cannot be reached, while it cannot
        self.error: str | None = None                # why the recording stopped by itself
        self.started = datetime.now()
        self.devices = ("", "")
        self.seconds: float | None = None
        self.version = 0              # +1 whenever the transcript changes
        self.summary: dict | None = None
        self.stop_lock = threading.Lock()
        self.sender: threading.Thread | None = None

    @property
    def path(self) -> Path:
        return self.folder / TRANSCRIPT

    def start(self) -> None:
        """Opens the devices and starts. RecorderError if it cannot record."""
        self.recorder.start()
        st = self.recorder.status()
        self.started = datetime.now()
        self.devices = (st["mic"]["device"] if st["mic"] else "", st["system"]["device"] if st["system"] else "")
        log.info("recording to %s (mic %s, computer %s)", self.folder, *self.devices)
        for note in st["problems"]:
            log.warning("recording: %s", note)
        self._write()
        self.sender = threading.Thread(target=self._send, daemon=True, name="recorder-transcript")
        self.sender.start()
        threading.Thread(target=self._watch, daemon=True, name="recorder-watch").start()

    def stop(self) -> dict:
        """Stops recording and writes the last piece. The transcript is finished in the background."""
        with self.stop_lock:
            if self.summary is None:
                self.stopping = True
                self.summary = self.recorder.stop()
                self.seconds = self.summary["seconds"]
                self.error = self.error or self.summary["error"]
                self.inbox.put(None)
                n = len(self.summary["files"])
                log.info("recording stopped: %.0f s in %d piece%s", self.seconds, n, "" if n == 1 else "s")
        self._write()
        return self.summary

    def close(self, why: str = "the app was closed before it was sent") -> None:
        """For Quit: stops recording if it still runs, marks what was not sent, writes the transcript."""
        if not self.stopping:
            self.stop()
        self.closed = True
        if self.sender is not None and self.sender is not threading.current_thread():
            self.sender.join(1.0)        # let it put down what it holds (a request in flight is dropped)
        with self.lock:
            while True:
                try:
                    piece = self.inbox.get_nowait()
                except queue.Empty:
                    break
                if piece is not None:
                    self.lines.append(Line(piece, None, piece.start))
            for line in self.lines:
                if line.state != "done":
                    line.state, line.note = "missing", why
            self.todo.clear()
        self._write()
        self.finished.set()

    # ---------- for the windows and the pill ----------
    def elapsed(self) -> float:
        if self.seconds is not None:
            return self.seconds
        return max(0.0, self.recorder.clock() - self.recorder.t0)

    def status(self) -> dict:
        st = self.recorder.status()
        with self.lock:
            waiting = sum(line.state != "done" for line in self.lines) + self.inbox.qsize()
            missing = sum(line.state == "missing" for line in self.lines)
        return {"recording": st["recording"], "seconds": self.elapsed(), "mic": st["mic"], "system": st["system"],
                "problems": st["problems"], "error": self.error, "offline": self.offline, "waiting": waiting,
                "missing": missing, "finished": self.finished.is_set(), "version": self.version}

    def snapshot(self) -> list[tuple[str, str, str, str]]:
        """The transcript so far: (time, who, text, state) per line, without empty ones."""
        with self.lock:
            return [(stamp(x.start), x.who, x.text if x.state == "done" else x.note, x.state)
                    for x in self.lines if x.state != "done" or x.text]

    def pill(self):
        """What the Recorder's pill shows: (text, color, level, seconds), or None when done."""
        if self.finished.is_set():
            return None
        if self.stopping:
            left = self.status()["waiting"]
            return (f"Finishing the transcript ({left} left)" if left > 1 else "Finishing the transcript",
                    AMBER, 0.0, None)
        st = self.recorder.status()
        problems = self.recorder.problems
        seconds = self.elapsed()
        if self.offline:
            return ("Server offline, still recording", RED, 0.0, seconds)
        if "mic-stopped" in problems or "mic-nothing" in problems:
            return ("Mic stopped: check the device", AMBER, 0.0, seconds)
        if "system-stopped" in problems:
            return ("Computer sound stopped: check the device", AMBER, 0.0, seconds)
        if st["system"] and st["system"]["quiet"] >= NO_SYSTEM_SECONDS:
            return ("No computer sound: check the device", AMBER, 0.0, seconds)
        level = max((st[k] or {}).get("live", 0) for k in ("mic", "system"))
        return ("Recording", RED, level, seconds)

    # ---------- the recorder's thread ----------
    def _piece(self, piece: Piece) -> None:
        self.inbox.put(piece)

    # ---------- the sending thread ----------
    def _send(self) -> None:
        failures = after_stop = 0
        while not self.closed:
            if self.more:
                self._take(wait=not self.todo)
            if not self.todo:
                if not self.more:
                    break
                continue
            line = self.todo[0]
            while self.busy() and not self.closed:        # dictation first: the server does one thing at a time
                time.sleep(0.2)
            if self.closed:
                return
            try:
                wav = mono_wav(channel(line.piece.path, line.channel))
            except (OSError, EOFError, wave.Error) as e:
                log.error("recording: cannot read %s: %s", line.piece.path, e)
                with self.lock:
                    line.state, line.note = "missing", f"could not read the piece ({e})"
                    self.todo.pop(0)
                self._write()
                continue
            try:
                with self.send_lock:
                    text = self.transcribe(wav, self.prompt)
            except Exception as e:
                short, advice = self.describe(e)
                if self.offline is None:
                    log.warning("recording: %s at %s, the recording goes on: %s", short, stamp(line.start), e)
                    log.warning("%s", advice)
                failures += 1
                with self.lock:
                    self.offline = short
                    line.state, line.note = "missing", short
                self._write()
                if self.stopping:
                    after_stop += 1
                    if after_stop > TRIES_AFTER_STOP:
                        self._give_up(short)
                        break
                self._pause(self.retry[0] if self.stopping else self.retry[min(failures, len(self.retry)) - 1])
                continue
            if self.closed:
                return
            if self.offline:
                log.info("recording: the server answers again, the transcript catches up")
            failures = after_stop = 0
            with self.lock:
                self.offline = None
                line.text, line.state, line.note = text, "done", ""
                self.todo.pop(0)
            self._write()
        if not self.closed:
            self._write()
            self.finished.set()
            log.info("transcript saved: %s", self.path)
            if self.on_finished:
                self.on_finished(self)

    def _take(self, wait: bool) -> None:
        """Looks at finished pieces: which channels have sound, from when."""
        try:
            piece = self.inbox.get(timeout=0.5) if wait else self.inbox.get_nowait()
        except queue.Empty:
            return
        while True:
            if piece is None:
                self.more = False
                return
            self._add(piece)
            try:
                piece = self.inbox.get_nowait()
            except queue.Empty:
                return

    def _add(self, piece: Piece) -> None:
        new = []
        try:
            for c in (0, 1):
                start = sound_start(channel(piece.path, c))
                if start is not None:
                    new.append(Line(piece, c, piece.start + start))
        except (OSError, EOFError, wave.Error) as e:
            log.error("recording: cannot read %s: %s", piece.path, e)
            new = [Line(piece, None, piece.start, state="missing", note=f"could not read the piece ({e})")]
        new.sort(key=lambda x: x.start)
        with self.lock:
            if self.closed:             # Quit came first: nothing more is sent
                for line in new:
                    line.state, line.note = "missing", "the app was closed before it was sent"
            self.lines.extend(new)
            self.lines.sort(key=lambda x: x.start)
            self.todo.extend(x for x in new if x.state == "waiting")
        if new:
            self._write()

    def _pause(self, seconds: float) -> None:
        """Waits before the next try; pieces that finish meanwhile show up as waiting."""
        end = time.monotonic() + seconds
        while not self.closed and time.monotonic() < end:
            if self.more:
                self._take(wait=False)
            time.sleep(0.2)

    def _give_up(self, why: str) -> None:
        while self.more and not self.closed:       # the last pieces, which Stop is still writing
            self._take(wait=True)
        log.error("recording: %s, %d parts of the transcript are missing (the audio is kept)", why, len(self.todo))
        with self.lock:
            for line in self.todo:
                line.state, line.note = "missing", why
            self.todo.clear()

    # ---------- the watching thread ----------
    def _watch(self) -> None:
        """Notices a recording that stopped by itself (a full disk, say)."""
        while not self.stopping:
            time.sleep(0.5)
            if not self.stopping and not self.recorder.recording:
                self.error = self.recorder.error or "the recording stopped"
                log.error("recording: %s", self.error)
                self.stop()
                if self.on_end:
                    self.on_end(self)
                return

    # ---------- the file ----------
    def _write(self) -> None:
        with self.lock:
            text = transcript_text(self.title, self.started, self.devices, self.lines, self.seconds)
            self.version += 1
        with self.write_lock:
            tmp = self.path.with_name(TRANSCRIPT + ".tmp")
            try:
                tmp.write_text(text, encoding="utf-8")
                try:
                    os.replace(tmp, self.path)
                except PermissionError:          # open in an editor that locks it: write in place
                    self.path.write_text(text, encoding="utf-8")
                    tmp.unlink(missing_ok=True)
            except OSError as e:
                log.error("recording: cannot write %s: %s", self.path, e)


# ---------- the Recorder in the app ----------
class Recordings:
    """What the tray menu and the windows use: start and stop, one recording at a time.

    transcribe, describe and busy are passed on to each Session. make_pill() makes the Recorder's pill
    (a RecorderPill) when the first recording starts. below: the dictation pill's display, lifted
    while the Recorder's pill shows. on_change() is called when a recording starts, stops or
    finishes (for the tray menu)."""

    def __init__(self, root, transcribe, describe=None, busy=None, make_pill=None, below=None, on_change=None,
                 backend=None, piece_seconds: float = PIECE_SECONDS, retry=RETRY, clock=time.perf_counter):
        self.root = Path(root)
        self.transcribe, self.describe, self.busy = transcribe, describe, busy
        self.make_pill, self.below, self.pill = make_pill, below, None
        self.on_change = on_change
        self.backend, self.piece_seconds, self.retry, self.clock = backend, piece_seconds, retry, clock
        self.send_lock = threading.Lock()
        self.session: Session | None = None       # from start until its transcript is finished
        self.last: Session | None = None          # the latest one, finished or not
        self.unfinished: list[Session] = []       # transcripts still being written (an earlier one too)
        self.lock = threading.Lock()
        self.mic = self.speakers = ""             # picked in the sound check, for next time (this run only)

    @property
    def recording(self) -> bool:
        s = self.session
        return bool(s and not s.stopping)

    def start(self, mic: str | None = None, speakers: str | None = None, name: str = "",
              prompt: str = "") -> Session:
        """Starts a recording. RecorderError when it cannot (the message says why)."""
        with self.lock:
            if self.recording:
                raise RecorderError("a recording is already running")
            mic = self.mic if mic is None else mic
            speakers = self.speakers if speakers is None else speakers
            folder = new_folder(self.root, name, datetime.now())
            s = Session(folder, self.transcribe, name.strip() or "Recording", self.describe, self.busy, mic,
                        speakers, prompt.strip(), self.backend, self.piece_seconds, self.retry,
                        on_end=self._ended, on_finished=self._finished, send_lock=self.send_lock, clock=self.clock)
            try:
                s.start()
            except BaseException:
                try:
                    folder.rmdir()                # nothing was recorded: leave no empty folder
                except OSError:
                    pass
                raise
            self.mic, self.speakers = mic, speakers
            self.unfinished = [x for x in self.unfinished if not x.finished.is_set()] + [s]
            self.session = self.last = s
        pill = self._pill()
        if pill is not None:
            pill.follow(s.pill)
        self._changed()
        return s

    def stop(self) -> Session | None:
        s = self.session
        if s is None or s.stopping:
            return None
        s.stop()
        self._changed()
        return s

    def close(self) -> None:
        """For Quit: the audio is finished cleanly; what was not sent yet is marked as missing."""
        for s in list(self.unfinished):
            if not s.finished.is_set():
                s.close()

    def _pill(self):
        if self.pill is None and self.make_pill is not None:
            make, self.make_pill = self.make_pill, None
            try:
                self.pill = make()
            except Exception:
                log.exception("recording: no pill")
            if self.pill is not None and self.below is not None:
                pill = self.pill
                self.below.lift = lambda: RECORDER_SIZE[1] + GAP if pill.visible else 0
        return self.pill

    def _ended(self, s: Session) -> None:
        if self.pill is not None:
            self.pill.message("Recording stopped: see the log", RED, 5.0)
        self._changed()

    def _finished(self, s: Session) -> None:
        with self.lock:
            if s in self.unfinished:
                self.unfinished.remove(s)
            if self.session is not s:         # a newer recording runs: its pill stays
                return
            self.session = None
        if self.pill is not None and not s.error:
            if s.status()["missing"]:
                self.pill.message("Saved, parts not transcribed", AMBER, 4.0)
            else:
                self.pill.message("Saved in Recordings", GREEN, 3.0)
        self._changed()

    def _changed(self) -> None:
        if self.on_change:
            try:
                self.on_change()
            except Exception:
                log.exception("recording: updating the tray failed")
