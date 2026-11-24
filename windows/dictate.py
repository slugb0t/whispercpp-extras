"""
dictate: hold a key, speak, let go. A whisper.cpp server (whisper-server) turns the audio into
text, which is typed into the window that had focus. It never presses Enter, so dictating into
a terminal (an SSH session, for example) never runs anything by itself.

Live words: while the key is held, everything said so far is sent again about once a second
and the window is updated, Backspacing words that changed. On release one full pass gives the
final text, and the window is corrected to it. The hotkey itself is hidden from other programs
(so typing while it is held is plain typing); pressed together with another key it is passed on
as a normal shortcut (Right Ctrl + C still copies).

Server URL : WHISPER_URL, else the first line of ~/.config/whisper/url
Settings   : ~/.config/whisper/dictate.json (all optional), for example
             {"hotkey": "ctrl_r", "mic": "NVIDIA Broadcast", "language": "en",
              "prompt": "Kubernetes, PostgreSQL, Grafana", "beeps": true, "sound_volume": 0.5, "overlay": true,
              "live": true, "live_skip": ["winword.exe"], "slow_apps": {"notepad.exe": 25}}
Log        : %LOCALAPPDATA%\\whisper-dictate\\dictate.log

Run        : pythonw dictate.py          (tray icon; right-click it to quit)
Checks     : python dictate.py --list-mics
             python dictate.py --test some.wav
             python dictate.py --demo     (shows the on-screen pill's states once)
"""
from __future__ import annotations

import array
import ctypes
import io
import json
import logging
import logging.handlers
import math
import os
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import wave
from pathlib import Path

from dictate_overlay import AMBER, BLUE, GREY, RED
from dictate_sounds import Sounds
from dictate_typing import KEYEVENTF_EXTENDEDKEY, WindowTyper, foreground, key, send, window_app

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "whisper"
LOG_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "whisper-dictate"
DEFAULTS = {
    "hotkey": "ctrl_r",      # a pynput Key name: ctrl_r, alt_r, shift_r, f13, scroll_lock, pause ...
    "mic": "",               # part of the microphone's name; empty = Windows default input
    "language": "en",        # or "auto", "es", ...
    "prompt": "",            # words to expect: names, jargon
    "beeps": True,           # soft chimes on start, stop and problems
    "sound_volume": 0.5,     # 0.1 quiet .. 1.0 loud (on top of the Windows volume)
    "overlay": True,         # pill at the bottom of the screen while recording / transcribing
    "live": True,            # words appear while you talk and get corrected as more speech comes in
    "live_skip": [],         # program names (like "winword.exe") where the text waits until you let go
    "slow_apps": {"notepad.exe": 25},   # ms per key for programs that lose keys typed at full speed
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

WM_KEYDOWN, WM_SYSKEYDOWN = 0x100, 0x104
LLKHF_EXTENDED, LLKHF_LOWER_IL_INJECTED, LLKHF_INJECTED = 0x01, 0x02, 0x10

log = logging.getLogger("dictate")


# ---------- settings ----------
def load_settings() -> dict:
    cfg = dict(DEFAULTS)
    f = CONFIG_DIR / "dictate.json"
    if f.exists():
        cfg.update(json.loads(f.read_text(encoding="utf-8")))
    url = os.environ.get("WHISPER_URL", "").strip()
    if not url and (CONFIG_DIR / "url").exists():
        url = (CONFIG_DIR / "url").read_text(encoding="utf-8").splitlines()[0].strip()
    if not url:
        raise SystemExit(f"Set WHISPER_URL or put the server URL in {CONFIG_DIR / 'url'}")
    cfg["url"] = url
    return cfg


# ---------- audio ----------
def find_mic(sd, name: str):
    """Index of the first MME input device whose name contains `name` (MME resamples to 16 kHz)."""
    if not name:
        return None
    mme = [i for i, h in enumerate(sd.query_hostapis()) if h["name"] == "MME"]
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0 and d["hostapi"] in mme and name.lower() in d["name"].lower():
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
    req = urllib.request.Request(cfg["url"], data=body.getvalue(), method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=timeout or cfg["timeout_seconds"]) as r:
        return r.read().decode("utf-8", "replace")


def clean(text: str) -> str:
    text = re.sub(r"\[[A-Z_ ]+\]", " ", text)   # [BLANK_AUDIO], [MUSIC] ...
    return " ".join(text.split())               # one line: no Enter ever reaches the target window


# ---------- output ----------
def to_clipboard(text: str) -> None:
    subprocess.run("clip", input=text.encode("utf-16"), check=True,
                   creationflags=subprocess.CREATE_NO_WINDOW)


class NoOverlay:
    """Stand-in when "overlay": false."""
    def recording(self): pass
    def level(self, rms): pass
    def working(self): pass
    def message(self, *a, **k): pass
    def hide(self): pass


# ---------- app ----------
class Dictation:
    def __init__(self, cfg: dict):
        import sounddevice as sd
        from pynput import keyboard

        self.cfg, self.sd, self.kb = cfg, sd, keyboard
        self.hotkey_vk = getattr(keyboard.Key, cfg["hotkey"]).value.vk
        self.hotkey_scan, self.hotkey_ext = 0, 0
        self.mic = find_mic(sd, cfg["mic"])
        self.sound = Sounds(LOG_DIR / "sounds", cfg["beeps"], cfg["sound_volume"])
        self.live_skip = {name.lower() for name in cfg["live_skip"]}
        self.slow_apps = {name.lower(): ms for name, ms in cfg["slow_apps"].items()}
        self.lock = threading.Lock()         # recording state
        self.type_lock = threading.Lock()    # one edit to a window at a time, in order
        self.stream = None
        self.chunks: list[bytes] = []
        self.levels: list[float] = []
        self.started = 0.0
        self.session = 0                     # +1 per dictation; live updates of an old one stop
        self.typer = WindowTyper(0)
        self.finals = 0                      # final passes still running
        self.last_text = ""
        self.held = False
        self.combo = False
        self.listener = None
        self.events: queue.SimpleQueue[str] = queue.SimpleQueue()
        self.peak_rms = 0.0
        self.icon = None
        if cfg["overlay"]:
            from dictate_overlay import Overlay
            self.overlay = Overlay()
        else:
            self.overlay = NoOverlay()

    # tray state
    def state(self, name: str):
        if self.icon:
            self.icon.icon = ICONS[name]
            self.icon.title = f"Whisper dictation: {name} (hold {self.cfg['hotkey']})"

    # recording
    def _open_stream(self):
        return self.sd.RawInputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=RATE // 20,
                                      device=self.mic, callback=self._on_audio)

    def start(self):
        with self.lock:
            if self.stream:
                return
            self.session += 1
            self.chunks, self.levels, self.started, self.peak_rms = [], [], time.monotonic(), 0.0
            target = foreground()
            app = window_app(target)
            self.typer = WindowTyper(target, self.slow_apps.get(app, 0) / 1000)
            live = self.cfg["live"] and app not in self.live_skip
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
        self.chunks.append(chunk)
        samples = array.array("h", chunk)
        rms = math.sqrt(sum(s * s for s in samples) / max(len(samples), 1))
        self.levels.append(rms)
        self.peak_rms = max(self.peak_rms, rms)
        self.overlay.level(rms)

    def _too_long(self, session):
        if self.stream and self.session == session:
            log.info("max_seconds reached, stopping")
            self.stop()

    def _live(self, session: int, typer: WindowTyper):
        """While the key is held: transcribe everything said so far again, about once a second,
        and bring the window up to date. The newest word is held back while you are mid-word
        (it is often cut off); it shows once you pause."""
        due = self.started + LIVE_FIRST
        while True:
            time.sleep(max(0.0, due - time.monotonic()))
            with self.lock:
                if self.session != session or not self.stream:
                    return
                pcm, levels, peak = b"".join(self.chunks), self.levels[:], self.peak_rms
            t0 = time.monotonic()
            try:
                text = clean(transcribe(self.cfg, to_wav(pcm), LIVE_TIMEOUT))
            except (urllib.error.URLError, OSError) as e:
                log.warning("live update failed, the final pass still runs: %s", e)
                return
            due = max(t0 + LIVE_EVERY, time.monotonic() + 0.2)
            paused = len(levels) >= PAUSE_CHUNKS and max(levels[-PAUSE_CHUNKS:]) < 0.1 * peak
            shown = text if paused else text.rpartition(" ")[0]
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
            self.overlay.message("Server not reachable", RED, 3.0)
            self.sound("error")
            self.state("error")
            return
        if text and self.cfg["trailing_space"]:
            text += " "
        self.last_text = text
        with self.type_lock:
            typer.closed = True
            # the final pass saw the whole recording: correct the live words to it
            status = typer.show(text, final=True, wait_modifiers=3.0)
        log.info("%.1f s audio -> %d chars in %.2f s (live: %d edits, %d fixes, %d chars erased)", held,
                 len(text), time.monotonic() - t0, typer.updates, typer.fixes, typer.erased)
        if status == "ok":
            if text:
                self.overlay.hide()
            else:
                self.overlay.message("Nothing heard", GREY, 1.5)
                self.sound("empty")
        elif text:   # focus moved (or a shortcut key is held): do not type into some other window
            to_clipboard(text.strip())
            log.info("%s, text put on the clipboard instead",
                     "focus changed" if status == "moved" else "Ctrl/Alt/Win held")
            self.overlay.message("Copied: paste with Ctrl+V", BLUE, 2.5)
            self.sound("clipboard")
        self.state("idle")

    # keyboard. Runs inside Windows' low-level keyboard hook, so it only flips flags and queues
    # events: Windows drops a hook that is slow. The hotkey is swallowed (other programs never see
    # it), so letters typed while it is held do not turn into Ctrl+letter shortcuts.
    def _hook(self, msg, data):
        if data.flags & (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED):
            return True                   # typed by this program (or another tool): leave alone
        down = msg in (WM_KEYDOWN, WM_SYSKEYDOWN)
        if data.vkCode == self.hotkey_vk:
            if down and not self.held:
                self.held, self.combo = True, False
                self.hotkey_scan, self.hotkey_ext = data.scanCode, data.flags & LLKHF_EXTENDED
                self.events.put("down")
            elif not down and self.held:
                self.held = False
                if not self.combo:
                    self.events.put("up")
            if self.combo:
                return True               # in use as a normal key (Right Ctrl + C): let it through
            self.listener.suppress_event()
        elif down and self.held and not self.combo:
            # another key while holding: a shortcut, not dictation. Cancel the dictation and send
            # the hotkey and this key on, so the window still gets the shortcut.
            self.combo = True
            self.events.put("cancel")
            send([key(self.hotkey_vk, self.hotkey_scan, KEYEVENTF_EXTENDEDKEY if self.hotkey_ext else 0),
                  key(data.vkCode, data.scanCode, KEYEVENTF_EXTENDEDKEY if data.flags & LLKHF_EXTENDED else 0)])
            self.listener.suppress_event()
        return True

    def control(self):
        while True:
            ev = self.events.get()
            try:
                if ev == "down":
                    self.start()
                elif ev == "up":
                    self.stop()
                elif ev == "cancel":
                    self.stop(cancel=True)
            except Exception:
                log.exception("audio error")
                self.stream = None
                self.overlay.message("Microphone error", RED, 3.0)
                self.sound("error")
                self.state("error")

    def run(self):
        import pystray

        threading.Thread(target=self.control, daemon=True).start()
        self.listener = self.kb.Listener(win32_event_filter=self._hook)
        self.listener.start()
        listener = self.listener
        mic_name = self.sd.query_devices(self.mic if self.mic is not None else self.sd.default.device[0])["name"]
        menu = pystray.Menu(
            pystray.MenuItem(f"Hold {self.cfg['hotkey']} to dictate", None, enabled=False),
            pystray.MenuItem(f"Mic: {mic_name}", None, enabled=False),
            pystray.MenuItem("Open log", lambda: os.startfile(LOG_DIR / "dictate.log")),
            pystray.MenuItem("Quit", lambda icon: (listener.stop(), icon.stop())),
        )
        self.icon = pystray.Icon("whisper-dictate", ICONS["idle"], "Whisper dictation", menu)
        self.state("idle")
        log.info("ready: hotkey %s, mic %s, live %s, server %s", self.cfg["hotkey"], mic_name,
                 "on" if self.cfg["live"] else "off", self.cfg["url"])
        self.icon.run()


def make_icons():
    from PIL import Image, ImageDraw
    colors = {"idle": "#6b7280", "recording": "#dc2626", "working": "#d97706", "error": "#7c3aed"}
    icons = {}
    for name, c in colors.items():
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse((4, 4, 60, 60), fill=c)
        d.rounded_rectangle((24, 12, 40, 40), radius=8, fill="white")   # microphone
        d.arc((17, 22, 47, 48), 0, 180, fill="white", width=4)
        d.line((32, 48, 32, 54), fill="white", width=4)
        icons[name] = img
    return icons


ICONS: dict = {}


def demo():
    """Show each state of the on-screen pill once, with made-up mic levels."""
    from dictate_overlay import Overlay
    cfg = load_settings()
    snd = Sounds(LOG_DIR / "sounds", True, cfg["sound_volume"])
    o = Overlay()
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
                               ("Copied: paste with Ctrl+V", BLUE, "clipboard"), ("Server not reachable", RED, "error")):
        snd(sound)
        o.message(text, color, 1.4)
        time.sleep(1.7)
    time.sleep(0.4)


def main():
    # Sharp drawing on scaled monitors; must happen before any window exists.
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))   # per-monitor v2
    except (AttributeError, OSError):
        pass
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.handlers.RotatingFileHandler(LOG_DIR / "dictate.log", maxBytes=1_000_000,
                                                                       backupCount=1, encoding="utf-8")]
                        + ([logging.StreamHandler()] if sys.stderr else []))
    cfg = load_settings()

    if "--list-mics" in sys.argv:
        import sounddevice as sd
        mme = [i for i, h in enumerate(sd.query_hostapis()) if h["name"] == "MME"]
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0 and d["hostapi"] in mme:
                print(f"{i:3}  {d['name']}{'   (default)' if i == sd.default.device[0] else ''}")
        return
    if "--test" in sys.argv:
        f = Path(sys.argv[sys.argv.index("--test") + 1])
        t0 = time.monotonic()
        print(repr(clean(transcribe(cfg, f.read_bytes()))), f"({time.monotonic() - t0:.2f} s)")
        return
    if "--demo" in sys.argv:
        demo()
        return

    mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\whisper-dictate")
    if ctypes.windll.kernel32.GetLastError() == 183:   # already running
        return
    ICONS.update(make_icons())
    Dictation(cfg).run()
    del mutex


if __name__ == "__main__":
    main()
