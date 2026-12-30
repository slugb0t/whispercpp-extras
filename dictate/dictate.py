"""
dictate: hold a key, speak, let go. A whisper.cpp server (whisper-server) turns the audio into
text, which is typed into the window that had focus. It never presses Enter, so dictating into
a terminal (an SSH session, for example) never runs anything by itself.

Live words: while you talk, everything said so far is sent again about once a second and the
window is updated, Backspacing words that changed. When you stop, one full pass gives the final
text, and the window is corrected to it. The hotkey itself is hidden from other programs (so
typing while it is held is plain typing); pressed together with another key it is passed on as
a normal shortcut (Right Ctrl + C still copies).

Runs on Windows, macOS and Linux (X11 and Wayland). The system-specific parts are in
dictate_windows.py, dictate_macos.py and dictate_linux.py.

Server URL : WHISPER_URL, else the first line of ~/.config/whisper/url
API key    : WHISPER_API_KEY, else the first line of ~/.config/whisper/api_key (optional; sent as
             "Authorization: Bearer ...", for a server behind a reverse proxy that checks it)
Settings   : ~/.config/whisper/dictate.json (all optional), for example
             {"hotkey": "ctrl_r", "mic": "USB", "language": "en", "prompt": "Kubernetes, PostgreSQL",
              "beeps": true, "sound_volume": 0.5, "overlay": true, "live": true,
              "live_skip": ["winword.exe"], "slow_apps": {"notepad.exe": 25}}

Set up     : python dictate.py setup         (asks for the server address and key, then checks it;
                                             see dictate_setup.py)
Run        : python dictate.py               (tray icon; its menu has Quit, and on Windows the Recorder:
                                             Start recording, see dictate_recordings.py)
Control    : python dictate.py toggle        (also start, stop, cancel; for desktop shortcuts)
             python dictate.py record-start  (also record-stop: the Recorder, Windows)
Checks     : python dictate.py check         (is the server reachable, with the right key?)
             python dictate.py --list-mics
             python dictate.py --test some.wav
             python dictate.py --demo        (shows the on-screen pill's states once)
"""
from __future__ import annotations

import array
import getpass
import io
import json
import logging
import logging.handlers
import math
import os
import queue
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import wave
from pathlib import Path

import dictate_recordings
import dictate_setup
from dictate_overlay import AMBER, BLUE, GREY, RECORDER_SIZE, RED, Overlay, RecorderPill
from dictate_sounds import Sounds
from dictate_typing import WindowTyper

if sys.platform == "win32":
    import dictate_windows as platform_module
elif sys.platform == "darwin":
    import dictate_macos as platform_module
else:
    import dictate_linux as platform_module

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "whisper"
DEFAULTS = {
    "hotkey": None,          # key to hold; None = the system's default (Right Ctrl, or Right Option on a Mac)
    "mic": "",               # part of the microphone's name; empty = the system's default input
    "language": "en",        # or "auto", "es", ...
    "prompt": "",            # words to expect: names, jargon. Empty = the server's word list
    "beeps": True,           # soft chimes on start, stop and problems
    "sound_volume": 0.5,     # 0.1 quiet .. 1.0 loud (on top of the system volume)
    "overlay": True,         # pill at the bottom of the screen while recording / transcribing
    "tray": True,            # icon in the system tray / menu bar
    "live": True,            # words appear while you talk and get corrected as more speech comes in
    "live_skip": [],         # program names (like "winword.exe") where the text waits until you stop
    "slow_apps": None,       # ms per key for programs that lose keys typed at full speed; None = system default
    "min_seconds": 0.4,      # shorter presses are ignored (a tap, not dictation)
    "max_seconds": 300,
    "timeout_seconds": 120,
    "trailing_space": True,
}
RATE = 16000
SILENT_RMS = 30          # loudest 50 ms chunk below this = the mic sent silence (muted, off)
LIVE_FIRST = 1.0         # seconds of audio before the first live words
LIVE_EVERY = 1.0         # seconds between live updates (longer when a pass takes longer)
LIVE_TIMEOUT = 10
PAUSE_CHUNKS = 12        # 0.6 s quieter than a tenth of the loudest chunk = a pause: show the last word too
COMMANDS = ("start", "stop", "toggle", "cancel", "status")
RECORD_COMMANDS = ("record-start", "record-stop")
TIP_MAX = 127            # Windows cuts a tray tooltip at 127 characters (pystray refuses a longer one)
KEY_LABELS = {"ctrl_r": "Right Ctrl", "ctrl_l": "Left Ctrl", "alt_r": "Right Alt", "alt_gr": "AltGr",
              "shift_r": "Right Shift", "cmd_r": "Right Cmd", "scroll_lock": "Scroll Lock", "pause": "Pause",
              "menu": "Menu", "insert": "Insert", "fn": "Fn"}

log = logging.getLogger("dictate")


# ---------- settings ----------
def first_line(path: Path) -> str:
    if path.exists():
        lines = path.read_text(encoding="utf-8").splitlines()
        return lines[0].strip() if lines else ""
    return ""


def load_settings(p) -> dict:
    cfg = dict(DEFAULTS)
    f = CONFIG_DIR / "dictate.json"
    if f.exists():
        cfg.update(json.loads(f.read_text(encoding="utf-8")))
    cfg["hotkey"] = cfg["hotkey"] or p.default_hotkey
    if cfg["slow_apps"] is None:
        cfg["slow_apps"] = p.default_slow_apps
    url, cfg["api_key"] = server_settings(cfg.get("api_key", ""))
    if not url:
        raise SystemExit(f"Set WHISPER_URL or put the server URL in {CONFIG_DIR / 'url'}")
    cfg["url"] = url
    if cfg["api_key"] and not plain_http_is_local(url):
        log.warning("the API key is sent unencrypted over http://: use the proxy's https:// address")
    return cfg


def server_settings(key_fallback: str = "") -> tuple[str, str]:
    """The server address (empty: none saved) and API key: the environment, else the saved files."""
    url = os.environ.get("WHISPER_URL", "").strip() or first_line(CONFIG_DIR / "url")
    key = os.environ.get("WHISPER_API_KEY", "").strip() or first_line(CONFIG_DIR / "api_key") or key_fallback
    return url, key


def saved_server_stamp() -> tuple:
    """Changes when "dictate.py setup" (or anything else) saves a new address or key."""
    stamp = []
    for f in (CONFIG_DIR / "url", CONFIG_DIR / "api_key"):
        try:
            st = f.stat()
            stamp.append((st.st_mtime_ns, st.st_size))
        except OSError:
            stamp.append(None)
    return tuple(stamp)


def plain_http_is_local(url: str) -> bool:
    """True for https:// or for http:// to this computer, where an API key cannot be overheard."""
    u = urllib.parse.urlsplit(url)
    return u.scheme != "http" or u.hostname in ("localhost", "127.0.0.1", "::1")


# ---------- audio ----------
def find_mic(p, sd, name: str):
    """Index of the first input device whose name contains `name`; None = the default input."""
    if not name:
        return None
    for i, dev in p.input_devices(sd):
        if name.lower() in dev.lower():
            return i
    log.warning("mic %r not found, using the default input", name)
    return None


def to_wav(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def rms(samples) -> float:
    return math.sqrt(sum(s * s for s in samples) / max(len(samples), 1))


class Resampler:
    """int16 mono from the mic's own rate to 16 kHz (linear), for mics that cannot record at 16 kHz."""

    def __init__(self, rate: float):
        self.step = rate / RATE
        self.pos = 0.0            # position of the next output sample, in input samples
        self.last = 0             # last input sample of the previous chunk

    def __call__(self, chunk: bytes) -> bytes:
        x = array.array("h", chunk)
        out = array.array("h")
        n = len(x)
        while self.pos < n:
            i = int(self.pos)
            frac = self.pos - i
            a = self.last if i == 0 else x[i - 1]
            out.append(int(a + (x[i] - a) * frac))
            self.pos += self.step
        self.pos -= n
        if n:
            self.last = x[-1]
        return out.tobytes()


# ---------- server ----------
def transcribe(cfg: dict, wav: bytes, timeout: float | None = None) -> str:
    boundary = uuid.uuid4().hex
    fields = {"response_format": "text", "language": cfg["language"]}
    if cfg["prompt"]:
        fields["prompt"] = cfg["prompt"]
    body = io.BytesIO()
    for k, v in fields.items():
        body.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    body.write(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="dictation.wav"\r\n'
               f"Content-Type: audio/wav\r\n\r\n".encode())
    body.write(wav)
    body.write(f"\r\n--{boundary}--\r\n".encode())
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    if cfg.get("api_key"):
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    req = urllib.request.Request(cfg["url"], data=body.getvalue(), method="POST", headers=headers)
    with urllib.request.urlopen(req, timeout=timeout or cfg["timeout_seconds"]) as r:
        return r.read().decode("utf-8", "replace")


# Control characters (Escape, Ctrl+letters) and text-direction overrides could make a terminal or
# editor do something besides showing text, so they are never typed, whatever the server sends
UNTYPABLE = re.compile("[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def clean(text: str) -> str:
    text = re.sub(r"\[[A-Z_ ]+\]", " ", text)   # [BLANK_AUDIO], [MUSIC] ...
    text = UNTYPABLE.sub(" ", text)
    return " ".join(text.split())               # one line: no Enter ever reaches the target window


def live_text(text: str, levels: list[float], peak: float) -> str:
    """What to show while talking: everything but the newest word, which is often cut off
    mid-word. After a pause (0.6 s quieter than a tenth of the loudest chunk) the whole text."""
    paused = len(levels) >= PAUSE_CHUNKS and max(levels[-PAUSE_CHUNKS:]) < 0.1 * peak
    return text if paused else text.rpartition(" ")[0]


# ---------- control: "dictate.py toggle" talks to the running app ----------
def tray_title(why: str, preview: str | None = None) -> str:
    """The tray icon's tooltip. `preview` (WHISPER_DICTATE_PREVIEW, set when running a branch to try it)
    is shown in brackets, shortened so the whole tooltip fits Windows' limit."""
    if not preview:
        return f"Whisper dictation: {why}"
    room = TIP_MAX - len(f"Whisper dictation []: {why}")
    if room < 2:
        return f"Whisper dictation: {why}"[:TIP_MAX]
    if len(preview) > room:
        preview = preview[:room - 1] + "…"
    return f"Whisper dictation [{preview}]: {why}"


def control_address(p) -> tuple[str, str]:
    if sys.platform == "win32":
        return rf"\\.\pipe\whisper-dictate-{getpass.getuser()}", "AF_PIPE"
    run_dir = Path(os.environ.get("XDG_RUNTIME_DIR") or p.app_dir)
    return str(run_dir / "whisper-dictate.sock"), "AF_UNIX"


def control_key(p) -> bytes:
    """A random secret only this user can read: other users on the machine cannot send commands."""
    path = p.app_dir / "control.key"
    if not path.exists():
        p.app_dir.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(secrets.token_bytes(32))
    return path.read_bytes()


def send_command(p, cmd: str) -> str:
    from multiprocessing.connection import Client
    address, family = control_address(p)
    try:
        with Client(address, family, authkey=control_key(p)) as c:
            c.send_bytes(cmd.encode())
            return c.recv_bytes(4096).decode("utf-8", "replace")
    except (FileNotFoundError, ConnectionRefusedError):
        raise SystemExit("dictation is not running (start it with: python dictate.py)")


class ControlServer:
    """Commands from `dictate.py toggle` and the like. emit(cmd) gets COMMANDS; record(cmd) gets
    RECORD_COMMANDS and returns the reply (None: this app has no Recorder)."""

    def __init__(self, p, emit, status, record=None):
        from multiprocessing.connection import Listener
        self.emit, self.status, self.record = emit, status, record
        address, family = control_address(p)
        if family == "AF_UNIX" and os.path.exists(address):
            try:
                send_command(p, "status")
                raise RuntimeError("already running")
            except SystemExit:
                os.unlink(address)            # left over from a crash
        self.listener = Listener(address, family, authkey=control_key(p))
        if family == "AF_UNIX":
            os.chmod(address, 0o600)
        threading.Thread(target=self._serve, daemon=True, name="control").start()

    def _serve(self):
        while True:
            try:
                with self.listener.accept() as c:      # checks the key before anything is read
                    cmd = c.recv_bytes(64).decode("utf-8", "replace")   # plain text, never unpickled
                    if cmd == "status":
                        reply = self.status()
                    elif cmd in RECORD_COMMANDS:
                        reply = self.record(cmd) if self.record else "this app has no Recorder"
                    elif cmd in COMMANDS:
                        self.emit(cmd)
                        reply = "ok"
                    else:
                        reply = f"unknown command {cmd!r}"
                    c.send_bytes(reply.encode())
            except OSError:
                if getattr(self.listener, "_listener", None) is None:
                    return
            except Exception as e:        # a bad client (wrong key, closed early): keep serving
                log.info("control: %s", e)

    def close(self):
        try:
            self.listener.close()
        except OSError:
            pass


class NoOverlay:
    """Stand-in when "overlay": false, or when this desktop cannot show the pill."""
    def recording(self): pass
    def level(self, rms): pass
    def working(self): pass
    def message(self, *a, **k): pass
    def hide(self): pass


# ---------- app ----------
class Dictation:
    def __init__(self, cfg: dict, p):
        import sounddevice as sd

        self.cfg, self.p, self.sd, self.keys = cfg, p, sd, p.keys
        self.mic = find_mic(p, sd, cfg["mic"])
        self.sound = Sounds(p.app_dir / "sounds", cfg["beeps"], cfg["sound_volume"])
        self.live_skip = {name.lower() for name in cfg["live_skip"]}
        self.slow_apps = {name.lower(): ms for name, ms in cfg["slow_apps"].items()}
        self.lock = threading.Lock()         # recording state
        self.type_lock = threading.Lock()    # one edit to a window at a time, in order
        self.stream = None
        self.resample = None
        self.chunks: list[bytes] = []
        self.levels: list[float] = []
        self.started = 0.0
        self.session = 0                     # +1 per dictation; live updates of an old one stop
        self.typer = WindowTyper(self.keys, None)
        self.finals = 0                      # final passes still running
        self.last_text = ""
        self.events: queue.SimpleQueue[str] = queue.SimpleQueue()
        self.peak_rms = 0.0
        self.icon = None
        self.hotkey = None
        self.control_server = None
        self.told = set()                    # one-time log notes
        self.saved = saved_server_stamp()    # the address and key files as last read
        self.tray = ("idle", "")             # the tray icon's state, kept for the Recorder's mark
        self.preview = os.environ.get("WHISPER_DICTATE_PREVIEW", "").strip()
        self.recordings = None               # the Recorder (Windows), set up in run()
        self.recorder = None                 # its windows and tray actions
        self.recordings_window = None        # the Recordings page in a web window (a preview for now)
        display = p.display() if cfg["overlay"] else None
        self.overlay = Overlay(display, p.font_files) if display else NoOverlay()

    def note_once(self, key: str, msg: str, *args):
        if key not in self.told:
            self.told.add(key)
            log.info(msg, *args)

    # tray state
    def state(self, name: str, why: str = ""):
        self.tray = (name, why)
        if self.icon:
            recording = self.recordings is not None and self.recordings.recording
            self.icon.icon = ICONS[name + "+rec" if recording else name]
            why = why or name
            self.icon.title = tray_title(f"{why}, recording" if recording else why, self.preview)

    def reread_server(self):
        """A new address or key saved while the app runs (by "dictate.py setup", say) is used from
        the next dictation on, without a restart."""
        stamp = saved_server_stamp()
        if stamp == self.saved:
            return
        self.saved = stamp
        url, key = server_settings()
        if url:
            self.cfg["url"] = url
        self.cfg["api_key"] = key
        log.info("the saved server address or API key changed: using it from now on")

    def status(self) -> str:
        return "recording" if self.stream else "working" if self.finals else "idle"

    # recording
    def _open_stream(self):
        kw = dict(channels=1, dtype="int16", device=self.mic, callback=self._on_audio)
        try:
            self.resample = None
            return self.sd.RawInputStream(samplerate=RATE, blocksize=RATE // 20, **kw)
        except self.sd.PortAudioError:
            rate = self.sd.query_devices(self.mic if self.mic is not None else self.sd.default.device[0])[
                "default_samplerate"]
            self.note_once("resample", "mic cannot record at 16 kHz, recording at %d Hz and converting", rate)
            self.resample = Resampler(rate)
            return self.sd.RawInputStream(samplerate=rate, blocksize=int(rate) // 20, **kw)

    def start(self, by_hotkey: bool = True):
        with self.lock:
            if self.stream:
                return
            self.reread_server()
            self.session += 1
            self.chunks, self.levels, self.started, self.peak_rms = [], [], time.monotonic(), 0.0
            target = self.keys.foreground()
            app = self.keys.app_name(target) if target is not None else ""
            self.typer = WindowTyper(self.keys, target, self.slow_apps.get(app, 0) / 1000)
            live = self.cfg["live"] and app not in self.live_skip and self.keys.can_type
            if live and target is None:
                live = False
                self.note_once("focus", "this desktop does not say which window has focus: "
                                        "live words are off, the text is typed when you stop")
            if live and by_hotkey and self.hotkey is not None and self.hotkey.blocks_live:
                live = False
                self.note_once("modkey", "on X11, text cannot be typed while a Ctrl/Alt/Shift/Super hotkey "
                                         "is held: live words are off. Pick a key such as menu, pause or "
                                         "scroll_lock for live words")
            self.overlay.recording()
            self.stream = self._open_stream()
            self.stream.start()
            session, typer = self.session, self.typer
        self.sound("start")
        self.state("recording")
        timer = threading.Timer(self.cfg["max_seconds"], self._too_long, [session])
        timer.daemon = True
        timer.start()
        if live:
            threading.Thread(target=self._live, args=(session, typer), daemon=True).start()

    def _on_audio(self, data, frames, t, status):
        chunk = bytes(data)
        if self.resample:
            chunk = self.resample(chunk)
        self.chunks.append(chunk)
        level = rms(array.array("h", chunk))
        self.levels.append(level)
        self.peak_rms = max(self.peak_rms, level)
        self.overlay.level(level)

    def _too_long(self, session):
        if self.stream and self.session == session:
            log.info("max_seconds reached, stopping")
            self.stop()

    def _live(self, session: int, typer: WindowTyper):
        """While recording: transcribe everything said so far again, about once a second, and
        bring the window up to date."""
        due = self.started + LIVE_FIRST
        while True:
            time.sleep(max(0.0, due - time.monotonic()))
            with self.lock:
                if self.session != session or not self.stream:
                    return
                pcm, levels, peak = b"".join(self.chunks), self.levels[:], self.peak_rms
            if peak < SILENT_RMS:        # nothing heard yet: whisper tends to invent words for silence
                due = time.monotonic() + LIVE_EVERY
                continue
            t0 = time.monotonic()
            try:
                text = clean(transcribe(self.cfg, to_wav(pcm), LIVE_TIMEOUT))
            except (urllib.error.URLError, OSError) as e:
                log.warning("live update failed, the final pass still runs: %s", e)
                return
            due = max(t0 + LIVE_EVERY, time.monotonic() + 0.2)
            shown = live_text(text, levels, peak)
            with self.type_lock:
                if typer.closed:
                    return
                if self.finals:          # the previous dictation is still being typed
                    continue
                if shown or typer.typed:
                    if typer.show(shown) == "moved":
                        log.info("focus left the window, live words stopped")
                        return

    def stop(self, cancel: bool = False):
        with self.lock:
            if not self.stream:
                return
            self.stream.stop()
            self.stream.close()
            self.stream = None
            held = time.monotonic() - self.started
            pcm, typer = b"".join(self.chunks), self.typer
            give_up = cancel or held < self.cfg["min_seconds"] or self.peak_rms < SILENT_RMS
            if not give_up:
                self.finals += 1
        if give_up:
            with self.type_lock:
                typer.closed = True      # words already typed stay; nothing more is typed
            if not cancel and held >= self.cfg["min_seconds"]:
                log.info("mic sent silence (peak rms %.1f), not sent to the server", self.peak_rms)
                self.overlay.message("Mic is silent: check mute", AMBER, 3.0)
                self.sound("empty")
            else:
                self.overlay.hide()
            self.state("idle")
            return
        self.sound("stop")
        self.overlay.working()
        self.state("working")
        threading.Thread(target=self._finish, args=(pcm, held, typer), daemon=True).start()

    def _finish(self, pcm: bytes, held: float, typer: WindowTyper):
        try:
            self._final(pcm, held, typer)
        finally:
            with self.lock:
                self.finals -= 1

    def _final(self, pcm: bytes, held: float, typer: WindowTyper):
        t0 = time.monotonic()
        try:
            text = clean(transcribe(self.cfg, to_wav(pcm)))
        except (urllib.error.URLError, OSError) as e:
            with self.type_lock:
                typer.closed = True
            log.error("server error: %s", e)
            pill, advice = dictate_setup.diagnose(e, self.cfg)   # names a key problem as such, like check
            log.error("%s", advice)
            self.overlay.message(pill, RED, 3.0)
            self.sound("error")
            self.state("error", pill)
            return
        if text and self.cfg["trailing_space"]:
            text += " "
        self.last_text = text
        with self.type_lock:
            typer.closed = True
            if self.keys.can_type:
                # the final pass saw the whole recording: correct the live words to it
                status = typer.show(text, final=True, wait_modifiers=3.0)
            else:
                status = "notype"
        log.info("%.1f s audio -> %d chars in %.2f s (live: %d edits, %d fixes, %d chars erased)", held,
                 len(text), time.monotonic() - t0, typer.updates, typer.fixes, typer.erased)
        if status == "ok":
            if text:
                self.overlay.hide()
            else:
                self.overlay.message("Nothing heard", GREY, 1.5)
                self.sound("empty")
        elif text:   # focus moved, a shortcut key is held, or nothing can type here: use the clipboard
            why = {"moved": "focus changed", "busy": "Ctrl/Alt/Cmd held", "notype": "no way to type here"}[status]
            if self.p.clipboard(text.strip()):
                log.info("%s, text put on the clipboard instead", why)
                self.overlay.message(f"Copied: paste with {self.p.paste_keys}", BLUE, 2.5)
                self.sound("clipboard")
            else:
                log.error("%s, and there is no clipboard tool either (see the README)", why)
                self.overlay.message("Could not type or copy", RED, 3.0)
                self.sound("error")
        self.state("idle")

    def control(self):
        while True:
            ev = self.events.get()
            try:
                if ev == "down":
                    self.start(by_hotkey=True)
                elif ev == "start":
                    self.start(by_hotkey=False)
                elif ev in ("up", "stop"):
                    self.stop()
                elif ev == "toggle":
                    if self.stream:
                        self.stop()
                    else:
                        self.start(by_hotkey=False)
                elif ev == "cancel":
                    self.stop(cancel=True)
            except Exception:
                log.exception("audio error")
                self.stream = None
                self.overlay.message("Microphone error", RED, 3.0)
                self.sound("error")
                self.state("error")

    def quit(self, icon=None):
        if self.hotkey:
            self.hotkey.stop()
        if self.control_server:
            self.control_server.close()
        if self.recordings:
            self.recordings.close()      # the audio is finished cleanly, the transcript says what was not sent
        if self.recorder:
            self.recorder.close()
        if self.recordings_window:
            self.recordings_window.close()
        if getattr(self, 'recorder_api', None):
            self.recorder_api.close()
        self.p.quit(icon)

    # ---------- the Recorder (Windows) ----------
    def setup_recorder(self):
        """The Recorder's part of the app, where it can run (see dictate_recordings.py)."""
        why = dictate_recordings.available()
        if why:
            if sys.platform == "win32":
                log.info("no Recorder: %s", why)
            return
        from dictate_recorder_window import Controls
        below = getattr(self.overlay, "display", None)
        self.recordings = dictate_recordings.Recordings(
            self.p.app_dir / "recordings", self.record_transcribe, lambda e: dictate_setup.diagnose(e, self.cfg),
            self.busy, make_pill=(lambda: RecorderPill(self.p.display(RECORDER_SIZE), self.p.font_files))
            if below is not None else None, below=below, on_change=self.recording_changed)
        hotkey = KEY_LABELS.get(self.cfg["hotkey"], self.cfg["hotkey"]) if self.hotkey else ""
        self.recorder = Controls(self.recordings, self.p.open_path, hotkey, icon=ICONS.get("idle"),
                                 on_error=self.record_error)
        self.setup_recordings_window()

    def setup_recordings_window(self):
        """The Recordings page in a pywebview window, which runs in a process of its own."""
        import dictate_recorder_web
        why = dictate_recorder_web.available()
        if why:
            log.info("no Recordings window: %s", why)
            return
        from dictate_identity import ICON
        icon = ICON if ICON.is_file() else None
        from dictate_recorder_api import RecorderAPI
        self.recorder_api = RecorderAPI(self.p.app_dir / 'recordings', self.recordings, getattr(self.p, 'open_path', None))
        self.recordings_window = dictate_recorder_web.WebWindow(
            "recordings.html", self.p.app_dir / "webview", icon,
            handler=self.recorder_api.dispatch, on_closed=self.recorder_api.window_closed)

    def busy(self) -> bool:
        """Dictation needs the server: the Recorder's pieces wait."""
        return self.stream is not None or self.finals > 0

    def record_transcribe(self, wav: bytes, topics: str) -> str:
        self.reread_server()
        prompt = ", ".join(x for x in (topics, self.cfg["prompt"]) if x)
        return clean(transcribe(dict(self.cfg, prompt=prompt), wav))

    def record_error(self, message: str):
        self.overlay.message("Could not start recording: see the log", RED, 4.0)
        self.sound("error")

    def record_command(self, cmd: str) -> str:
        if self.recordings is None:
            return f"no Recorder: {dictate_recordings.available() or 'not set up yet'}"
        if cmd == "record-start":
            return "already recording" if self.recordings.recording else self.recorder.start_now()
        return "ok" if self.recordings.stop() else "not recording"

    def recording_changed(self):
        self.state(*self.tray)
        if self.icon:
            self.icon.update_menu()

    def run(self):
        try:
            self.control_server = ControlServer(self.p, self.events.put, self.status, self.record_command)
        except RuntimeError:
            log.info("dictation is already running")
            return
        except OSError as e:
            log.warning("commands such as 'dictate.py toggle' will not work: %s", e)
        threading.Thread(target=self.control, daemon=True).start()
        how = f"hold {KEY_LABELS.get(self.cfg['hotkey'], self.cfg['hotkey'])}"
        try:
            self.hotkey = self.p.hotkey(self.cfg["hotkey"], self.events.put)
        except (ValueError, RuntimeError) as e:
            log.error("hotkey %r: %s", self.cfg["hotkey"], e)
        if self.hotkey:
            self.hotkey.start()
        else:
            how = "run: dictate.py toggle"
            if self.p.hotkey_hint:
                log.info(self.p.hotkey_hint)
        try:
            mic_name = self.sd.query_devices(self.mic if self.mic is not None else self.sd.default.device[0])["name"]
        except Exception:
            mic_name = "none found"
            log.error("no microphone found (python dictate.py --list-mics)")
        if not ICONS:
            ICONS.update(make_icons())
        self.setup_recorder()
        if self.cfg["tray"]:
            no_tray = getattr(self.p, "no_tray_reason", None)
            if no_tray:
                log.info("no tray icon: %s", no_tray)
            else:
                self.icon = make_tray(self, how, mic_name)
        self.state("idle")
        log.info("ready: %s, %s, mic %s, live %s, typing %s, server %s", self.p.name, how, mic_name,
                 "on" if self.cfg["live"] else "off", "yes" if self.keys.can_type else "no (clipboard)",
                 self.cfg["url"])
        self.p.main_loop(self.icon)


# ---------- tray icon ----------
def make_icons():
    """One icon per state; "<state>+rec" adds the Recorder's red mark while a recording runs."""
    from PIL import Image, ImageDraw
    from dictate_identity import LOGO
    colors = {"idle": "#6b7280", "recording": "#dc2626", "working": "#d97706", "error": "#7c3aed"}
    icons = {}
    brand = Image.open(LOGO).convert('RGBA').resize((64, 64), Image.Resampling.LANCZOS)
    for name, c in colors.items():
        img = brand.copy()
        if name != 'idle':
            ImageDraw.Draw(img).ellipse((39, 39, 63, 63), fill=c, outline='white', width=3)
        icons[name] = img
        rec = img.copy()
        ImageDraw.Draw(rec).ellipse((42, 0, 63, 21), fill="#ef4444", outline="white", width=3)
        icons[name + "+rec"] = rec
    return icons


ICONS: dict = {}


def make_tray(app: Dictation, how: str, mic_name: str):
    try:
        import pystray
    except Exception as e:        # no tray on this desktop: dictation still works
        log.info("no tray icon (%s)", e)
        return None
    if not ICONS:
        ICONS.update(make_icons())
    items = [
        pystray.MenuItem(how[0].upper() + how[1:] + " to dictate", None, enabled=False),
        pystray.MenuItem(f"Mic: {mic_name}", None, enabled=False),
    ]
    rec, controls = app.recordings, app.recorder
    if rec is not None:          # the Recorder: Windows only for now
        items += [
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(lambda item: "Stop recording" if rec.recording else "Start recording",
                             lambda: controls.stop() if rec.recording else app.recordings_window.open('check')
                             if app.recordings_window else controls.start()),
            pystray.MenuItem("Show recording", lambda: app.recordings_window.open('live')
                             if app.recordings_window else controls.show(), visible=lambda item: rec.session is not None),
            pystray.MenuItem("Recordings", lambda: app.recordings_window.open('library')
                             if app.recordings_window else controls.open_folder(), default=True),
        ]
        if app.recordings_window is not None:
            items.append(pystray.MenuItem("Recorder settings", lambda: app.recordings_window.open('settings')))
        items.append(pystray.Menu.SEPARATOR)
    items += [
        pystray.MenuItem("Open log", lambda: app.p.open_path(app.p.app_dir / "dictate.log")),
        pystray.MenuItem("Quit", lambda icon: app.quit(icon)),
    ]
    title = tray_title("idle", app.preview) if app.preview else "Whisper dictation"
    return pystray.Icon("whisper-dictate", ICONS["idle"], title, pystray.Menu(*items))


# ---------- checks ----------
def demo(cfg: dict, p):
    """Show each state of the on-screen pill once, with made-up mic levels."""
    snd = Sounds(p.app_dir / "sounds", True, cfg["sound_volume"])
    display = p.display()
    if display is None:
        raise SystemExit("this desktop cannot show the pill (see the README)")
    o = Overlay(display, p.font_files)

    def steps():
        snd("start")
        o.recording()
        t0 = time.monotonic()
        while time.monotonic() - t0 < 3.5:
            t = time.monotonic() - t0
            loud = 0.5 + 0.5 * math.sin(t * 7) * math.sin(t * 1.7)
            o.level(30 + 6000 * max(0.0, loud) ** 2)
            time.sleep(0.05)
        snd("stop")
        o.working()
        time.sleep(1.8)
        for text, color, sound in (("Nothing heard", GREY, "empty"), ("Mic is silent: check mute", AMBER, "empty"),
                                   (f"Copied: paste with {p.paste_keys}", BLUE, "clipboard"),
                                   ("Server not reachable", RED, "error")):
            snd(sound)
            o.message(text, color, 1.4)
            time.sleep(1.7)
        time.sleep(0.4)

    p.run_ui(steps)


def main():
    args = sys.argv[1:]
    if args and args[0] in ("setup", "check"):     # before Platform(): these work without a desktop
        raise SystemExit(dictate_setup.main(args, sys.modules[__name__]))
    p = platform_module.Platform()
    p.setup()
    p.app_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.handlers.RotatingFileHandler(p.app_dir / "dictate.log", maxBytes=1_000_000,
                                                                       backupCount=1, encoding="utf-8")]
                        + ([logging.StreamHandler()] if sys.stderr else []))

    if args and (args[0] in COMMANDS or args[0] in RECORD_COMMANDS):
        print(send_command(p, args[0]))
        return
    if "--list-mics" in args:
        import sounddevice as sd
        default = sd.default.device[0]
        for i, name in p.input_devices(sd):
            print(f"{i:3}  {name}{'   (default)' if i == default else ''}")
        return
    cfg = load_settings(p)
    if "--test" in args:
        f = Path(args[args.index("--test") + 1])
        t0 = time.monotonic()
        print(repr(clean(transcribe(cfg, f.read_bytes()))), f"({time.monotonic() - t0:.2f} s)")
        return
    if "--demo" in args:
        demo(cfg, p)
        return
    if args:
        raise SystemExit(__doc__)

    from dictate_identity import relaunch, set_app_id
    if relaunch():
        return
    set_app_id()
    instance = p.single_instance()
    if instance is None:
        return
    Dictation(cfg, p).run()
    del instance


if __name__ == "__main__":
    main()
