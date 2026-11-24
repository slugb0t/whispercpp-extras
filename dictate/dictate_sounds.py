"""
dictate_sounds: soft chimes for dictation, made on the fly (no sound files to ship).

Each note is a sine tone with a short, soft mallet touch, a 5 ms fade-in and a gentle decay,
so there are no clicks. The sounds are also written as WAV files to the app's folder at
start-up (open one to hear it). They play without blocking: on Windows with the system's own
player, elsewhere through sounddevice (PortAudio), which the app already uses for the mic.
"""
from __future__ import annotations

import array
import logging
import math
import sys
import threading
import wave
from pathlib import Path

log = logging.getLogger("dictate")

RATE = 44100

# name: [(start ms, frequency Hz, decay ms), ...]
C5, E5, G5, A4, C6, E4, C4 = 523.25, 659.25, 783.99, 440.0, 1046.5, 329.63, 261.63
SOUNDS = {
    "start":     [(0, C5, 90), (85, G5, 140)],      # rising: listening
    "stop":      [(0, G5, 80), (80, C5, 150)],      # falling: got it
    "empty":     [(0, A4, 130)],                    # one low note: nothing heard / mic silent
    "clipboard": [(0, E5, 70), (110, E5, 110)],     # two same notes: look at the clipboard
    "error":     [(0, E4, 120), (130, C4, 220)],    # low falling: something is wrong
}


def render(notes, volume: float) -> array.array:
    length = max(start + decay * 6 for start, _, decay in notes) / 1000
    out = [0.0] * int(length * RATE)
    for start, freq, decay in notes:
        s0 = int(start / 1000 * RATE)
        for i in range(len(out) - s0):
            t = i / RATE
            env = min(1.0, t / 0.005) * math.exp(-t / (decay / 1000))
            if env < 1e-4 and t > 0.01:
                break
            mallet = 0.12 * math.sin(2 * math.pi * freq * 3.98 * t) * math.exp(-t / 0.015)
            out[s0 + i] += env * (math.sin(2 * math.pi * freq * t) + mallet)
    peak = max(abs(x) for x in out) or 1.0
    fade = int(0.02 * RATE)                       # last 20 ms to zero, no click at the end
    for i in range(fade):
        out[-1 - i] *= i / fade
    gain = 0.35 * volume / peak
    return array.array("h", (int(max(-1.0, min(1.0, x * gain)) * 32767) for x in out))


class Sounds:
    def __init__(self, folder: Path, on: bool = True, volume: float = 0.5):
        self.on = on
        self.files: dict[str, Path] = {}
        self.pcm: dict[str, bytes] = {}
        if not on:
            return
        folder.mkdir(parents=True, exist_ok=True)
        for name, notes in SOUNDS.items():
            pcm = render(notes, volume).tobytes()
            path = folder / f"{name}.wav"
            with wave.open(str(path), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(RATE)
                w.writeframes(pcm)
            self.files[name], self.pcm[name] = path, pcm

    def __call__(self, name: str):
        if not (self.on and name in self.files):
            return
        if sys.platform == "win32":
            import winsound
            winsound.PlaySound(str(self.files[name]),
                               winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        else:
            threading.Thread(target=self._play, args=(self.pcm[name],), daemon=True).start()

    @staticmethod
    def _play(pcm: bytes):
        try:
            import sounddevice as sd
            with sd.RawOutputStream(samplerate=RATE, channels=1, dtype="int16") as out:
                out.write(pcm)
        except Exception as e:       # no output device: dictation still works, just quietly
            log.warning("could not play a sound: %s", e)
