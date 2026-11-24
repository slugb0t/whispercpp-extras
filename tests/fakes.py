"""Stand-ins used by the tests: a microphone that plays a recording, and made-up speech."""
from __future__ import annotations

import array
import math
import random
import sys
import threading
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dictate"))


def speech_like(seconds: float = 5.6, talking: float = 5.0, rate: int = 16000) -> bytes:
    """int16 audio: a loud, wobbling tone while "talking", then silence (a pause)."""
    rnd = random.Random(1)
    out = array.array("h")
    for i in range(int(seconds * rate)):
        t = i / rate
        amp = 6000 * (0.6 + 0.4 * math.sin(t * 9)) if t < talking else 0.0
        out.append(int(amp * math.sin(2 * math.pi * 220 * t) + rnd.uniform(-1, 1) * amp * 0.2))
    return out.tobytes()


def read_wav(path: Path) -> bytes:
    with wave.open(str(path)) as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (16000, 1, 2):
            raise SystemExit(f"{path}: need 16 kHz mono 16-bit")
        return w.readframes(w.getnframes())


class FileStream:
    """Feeds `pcm` to the app's audio callback in real time, 50 ms at a time, like a mic."""

    def __init__(self, callback, pcm: bytes):
        self.cb, self.pcm, self.running = callback, pcm, False

    def start(self):
        self.running = True
        threading.Thread(target=self._play, daemon=True).start()

    def _play(self):
        step, t0, i = 1600, time.monotonic(), 0
        while self.running:
            chunk = self.pcm[i:i + step] or b"\0" * step
            self.cb(chunk, len(chunk) // 2, None, None)
            i += step
            time.sleep(max(0.0, t0 + (i / step) * 0.05 - time.monotonic()))

    def stop(self):
        self.running = False

    def close(self):
        pass


def file_mic(dictation_class, pcm: bytes):
    """A Dictation subclass whose microphone plays `pcm`."""
    class FileMic(dictation_class):
        def _open_stream(self):
            return FileStream(self._on_audio, pcm)
    return FileMic


def wait_done(d, seconds: float = 30.0):
    """Wait until a dictation is fully finished: recording stopped and the final text handled."""
    end = time.monotonic() + seconds
    while (d.finals or d.stream or not d.typer.closed) and time.monotonic() < end:
        time.sleep(0.05)


class FakeKeys:
    """A window that keeps the typed text in memory. `focus` is what foreground() reports."""

    can_type = True

    def __init__(self, focus="editor", app="editor"):
        self.focus, self.app = focus, app
        self.text = ""
        self.mods = False
        self.calls: list[tuple[int, str]] = []
        self.after_key = None          # called after every edit, e.g. to move the focus away

    def foreground(self):
        return self.focus

    def app_name(self, target) -> str:
        return self.app

    def modifiers_down(self) -> bool:
        return self.mods

    def send_edit(self, back: int, text: str):
        self.calls.append((back, text))
        if back:
            self.text = self.text[:-back]
        self.text += text
        if self.after_key:
            self.after_key(self)


class FakePlatform:
    """Just enough of a platform module's Platform for the Dictation class, without a desktop."""

    name = "fake"
    default_hotkey = "f13"
    default_slow_apps: dict = {}
    paste_keys = "Ctrl+V"
    font_files: list[str] = []

    def __init__(self, app_dir: Path, keys=None):
        self.app_dir = app_dir
        self.keys = keys or FakeKeys()
        self.copied: list[str] = []
        self.clipboard_works = True

    def display(self):
        return None

    def clipboard(self, text: str) -> bool:
        if self.clipboard_works:
            self.copied.append(text)
        return self.clipboard_works

    def input_devices(self, sd):
        return []
