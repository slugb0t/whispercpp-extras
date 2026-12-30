# SPDX-License-Identifier: MIT
"""
Recorder (Windows), the first part of the Recorder feature. Records the microphone and the computer's
sound (what a call app or stream plays) into one stereo stream, mic on the left and the computer on the right,
kept in sync, and writes it to disk as it goes, in pieces of up to a minute. The app's tray starts it
("Start recording"); dictate_recordings.py sends each finished piece to the whisper server while the
recording goes on. Meter is the sound check before a recording: levels only, nothing written.

  python dictate_recorder.py --list
      The microphones and outputs it can record. * marks Windows' defaults.
  python dictate_recorder.py --check SECONDS [--mic NAME] [--speakers NAME] [--beeps] [--folder DIR]
      Records SECONDS (60 on a real call is a good test), then shows each channel's level, how far
      each device's clock drifts from this PC's, what was corrected, and GOOD or CHECK.
      --mic, --speakers: part of a device name as --list shows it (default: Windows' default).
      --beeps: plays a short beep through the output at the start and at the end, and measures how
      far the mic channel lags the computer channel each time. The mic has to hear the beeps
      (speakers, or an ear cup held to the mic), so do not use it on a live call.
      The recording stays in the app's data folder (the path is printed) so you can listen to it.

Staying in sync: each device has its own clock, and the computer's sound sends nothing at all while
nothing plays. So the recorder places audio by when it arrived, not by counting samples: a pause gets
silence, and a clock that runs fast or slow is corrected in steps of at most 30 ms. Mixing runs a
second behind, so a short hiccup in delivery changes nothing.

Exit status of --check: 0 GOOD, 1 CHECK (the report says what to look at), 2 could not record.
"""
from __future__ import annotations

import argparse
import array
import functools
import logging
import math
import operator
import os
import queue
import struct
import sys
import threading
import time
import wave
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

log = logging.getLogger("dictate")

RATE = 16000                 # the pieces: 16 kHz, 16-bit, stereo, the rate whisper works at
NO_SOURCE = '__none__'        # explicit opt-out, distinct from Windows' default (empty string)
LABELS = ("mic", "system")   # left channel, right channel
NAMES = {"mic": "mic", "system": "computer's sound"}
PIECE_SECONDS = 60           # longest piece
MIN_PIECE_SECONDS = 45       # from here on, a piece ends at the next pause
QUIET_SECONDS = 0.3          # a pause: this long with both channels quiet
QUIET_FLOOR = 60             # a 50 ms block below this RMS is always quiet
SOUND_RMS = 100              # a 50 ms block above this RMS has sound (about -50 dBFS)
BLOCK = RATE // 20           # 50 ms, the unit for levels and pauses
TOLERANCE = 0.03             # seconds a source may drift before it is corrected
DECIDE = 0.5                 # seconds a late chunk waits to show whether a new run started
DELAY = 1.0                  # mixing runs this far behind real time
GAP_SECONDS = 0.1            # a jump forward longer than this is a gap, a shorter one a clock fix
TICK = 0.1                   # how often the recorder mixes and writes
CALLBACK_SECONDS = 0.01      # audio per callback
NO_MIC_SECONDS = 3           # the mic sending nothing this long is a problem


class RecorderError(Exception):
    """Something the person can fix: a missing device or library, a folder already in use."""


@dataclass(frozen=True)
class Piece:
    """A finished piece: a 16 kHz stereo WAV file, mic left, computer right."""
    index: int        # 1, 2, ... in recording order
    path: Path
    start: float      # seconds from the start of the recording
    seconds: float


def rms(samples) -> float:
    return math.sqrt(sum(map(operator.mul, samples, samples)) / max(len(samples), 1))


def dbfs(level: float) -> float:
    """An RMS level as dB below full scale (-90 for silence)."""
    return 20 * math.log10(max(level, 1.0) / 32768)


def recordings_dir() -> Path:
    """Where recordings go: recordings/ in the app's data folder (dictate_windows.Platform.app_dir)."""
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "whisper-dictate" / "recordings"


# ---------- one source to 16 kHz mono ----------
def _bessel_i0(x: float) -> float:
    total = term = 1.0
    k = 1
    while term > 1e-12 * total:
        term *= (x / (2 * k)) ** 2
        total += term
        k += 1
    return total


@functools.lru_cache(maxsize=8)
def _filter(up: int, down: int, taps: int, cutoff: float, beta: float) -> tuple:
    """Windowed-sinc low-pass split into `up` phases of `taps` integer weights (sum 32768 each),
    each reversed so that it lines up with a forward slice of the input."""
    n = taps * up
    fc = cutoff * 0.5 / max(up, down)          # as a share of the rate after upsampling
    center = (n - 1) / 2
    norm = _bessel_i0(beta)
    h = []
    for j in range(n):
        t = j - center
        x = 2 * fc * t
        sinc = math.sin(math.pi * x) / (math.pi * x) if x else 1.0
        window = _bessel_i0(beta * math.sqrt(max(0.0, 1 - (2 * t / (n - 1)) ** 2))) / norm
        h.append(sinc * window)
    phases = []
    for p in range(up):
        weights = [h[p + k * up] for k in range(taps)]
        total = sum(weights)
        phases.append(tuple(round(w * 32768 / total) for w in reversed(weights)))
    return tuple(phases)


class Converter:
    """One device's int16 audio (any rate, any number of channels) to 16 kHz mono int16: averages
    the first two channels, then resamples with a windowed-sinc filter (polyphase, integer weights).
    Keeps its state between chunks, so the result does not depend on how the audio was split.
    Only the first two count because a 5.1 or 7.1 output (Voicemeeter's input can be one) plays a
    call on front left and right, and averaging in the silent surround channels would make it quieter."""

    ZEROS = 8        # filter zero crossings on each side, counted at the lower of the two rates
    CUTOFF = 0.85    # of the lower rate's highest frequency
    BETA = 5.0       # Kaiser window: what would fold back is about 55 dB quieter

    def __init__(self, rate: float, channels: int):
        rate = int(round(rate))
        if rate <= 0 or channels <= 0:
            raise RecorderError(f"cannot record {rate} Hz with {channels} channels")
        self.rate, self.channels = rate, channels
        self.frame_bytes = 2 * channels
        self.tail = b""
        g = math.gcd(rate, RATE)
        self.up, self.down = RATE // g, rate // g
        if self.up > 1000:
            raise RecorderError(f"cannot convert {rate} Hz to {RATE} Hz")
        self.phases = None
        if self.up != self.down:
            self.taps = 2 * self.ZEROS * math.ceil(max(1.0, self.down / self.up))
            self.phases = _filter(self.up, self.down, self.taps, self.CUTOFF, self.BETA)
            self.buf = array.array("h", bytes(2 * (self.taps - 1)))   # silence before the start
            self.base = -(self.taps - 1)      # input index of buf[0]
            self.num = 0                      # next output index times self.down

    def __call__(self, data: bytes) -> array.array:
        data = self.tail + bytes(data)
        whole = len(data) - len(data) % self.frame_bytes
        self.tail = data[whole:]
        x = array.array("h")
        x.frombytes(data[:whole])
        c = self.channels
        if c > 1:
            x = array.array("h", [(a + b) >> 1 for a, b in zip(x[0::c], x[1::c])])
        return self._resample(x) if self.phases else x

    def _resample(self, x: array.array) -> array.array:
        buf, phases, taps, up, down = self.buf, self.phases, self.taps, self.up, self.down
        buf.extend(x)
        base, num = self.base, self.num
        end = base + len(buf)
        mul = operator.mul
        out = []
        append = out.append
        while True:
            i = num // up                    # newest input this output needs
            if i >= end:
                break
            j = i - base - taps + 1
            append((sum(map(mul, phases[num % up], buf[j:j + taps])) + 16384) >> 15)
            num += down
        keep = num // up - taps + 1 - base     # inputs no later output needs
        if keep > 0:
            del buf[:keep]
            self.base = base + keep
        self.num = num
        return array.array("h", [32767 if v > 32767 else -32768 if v < -32768 else v for v in out])


# ---------- placing audio on the timeline ----------
class Track:
    """Places one source's 16 kHz audio on the recording's timeline (position 0 = recording start).

    A chunk cannot arrive before its last sample was made, so (arrival position - samples so far)
    is an upper bound for where sample 0 of an unbroken run belongs. The run's offset is the lowest
    such value seen, from the chunk that came with the least delay, and sample k goes to offset + k.
    A chunk that arrives more than TOLERANCE later than that is held for up to DECIDE seconds: if a
    chunk on time follows, delivery only stalled and everything goes on as before; if none does, the
    source paused (the computer's sound sends nothing during silence) or its clock runs slow, and a
    new run starts where the held chunks say. Mixing fills the gap with silence. A fast clock lowers
    the offset, and the samples that would then overlap what is already mixed are dropped."""

    def __init__(self, label: str, t0: float, tolerance: float = TOLERANCE, decide: float = DECIDE):
        self.label, self.t0, self.decide = label, t0, decide
        self.tolerance = int(tolerance * RATE)
        self.k = 0                      # samples received so far
        self.offsets: list[int] = []    # one per run; only the last can still move
        self.held: list[tuple] = []     # (arrival, first sample, samples, implied offset)
        self.segments: deque = deque()  # [first sample, samples, run], not mixed yet
        self.buckets: list[list] = []   # per run: [second, lowest implied offset in it]
        self.started = False
        self.last_arrival: float | None = None
        self.received = self.silence = self.dropped = self.drops = 0
        self.gaps = self.gap_samples = self.fixes = self.fixed = 0

    def add(self, arrival: float, samples) -> None:
        if not len(samples):
            return
        first = self.k
        self.k += len(samples)
        self.received += len(samples)
        self.last_arrival = arrival
        implied = math.floor((arrival - self.t0) * RATE) - self.k
        chunk = (arrival, first, samples, implied)
        if not self.offsets:
            self.offsets.append(implied)
            self.buckets.append([])
            self._place(chunk)
        elif self.held:
            self.held.append(chunk)
            if implied <= self.offsets[-1] + self.tolerance:
                self._settle(new_run=False)
        elif implied > self.offsets[-1] + self.tolerance:
            self.held.append(chunk)
        else:
            self._place(chunk)

    def tick(self, now: float) -> None:
        if self.held and now - self.held[0][0] >= self.decide:
            self._settle(new_run=True)

    def finish(self) -> None:
        if self.held:
            self._settle(new_run=True)

    def _settle(self, new_run: bool) -> None:
        held, self.held = self.held, []
        if new_run:
            start = min(c[3] for c in held)
            jump = start - self.offsets[-1]
            if jump >= GAP_SECONDS * RATE:
                self.gaps += 1
                self.gap_samples += jump
            else:
                self.fixes += 1
                self.fixed += jump
            self.offsets.append(start)
            self.buckets.append([])
        for chunk in held:
            self._place(chunk)

    def _place(self, chunk: tuple) -> None:
        arrival, first, samples, implied = chunk
        run = len(self.offsets) - 1
        if implied < self.offsets[run]:
            self.offsets[run] = implied
        buckets = self.buckets[run]
        second = int(arrival - self.t0)
        if buckets and buckets[-1][0] == second:
            buckets[-1][1] = min(buckets[-1][1], implied)
        else:
            buckets.append([second, implied])
        last = self.segments[-1] if self.segments else None
        if last and last[2] == run and last[0] + len(last[1]) == first:
            last[1].extend(samples)
        else:
            self.segments.append([first, array.array("h", samples), run])

    def end(self) -> int:
        """The position after the last placed sample."""
        if not self.segments:
            return 0
        first, samples, run = self.segments[-1]
        return self.offsets[run] + first + len(samples)

    def take(self, start: int, end: int) -> array.array:
        """Positions start..end (silence where nothing was placed), removed from the track."""
        out = array.array("h", bytes(2 * (end - start)))
        cursor = start
        segments = self.segments
        while segments:
            seg = segments[0]
            first, samples, run = seg
            pos = self.offsets[run] + first
            if pos >= end:
                break
            if pos < cursor:                 # overlaps what is already mixed: drop the overlap
                cut = min(cursor - pos, len(samples))
                self.dropped += cut
                self.drops += 1
                if cut == len(samples):
                    segments.popleft()
                    continue
                first, samples, pos = first + cut, samples[cut:], pos + cut
            if pos > cursor and self.started:
                self.silence += pos - cursor
            n = min(len(samples), end - pos)
            out[pos - start:pos - start + n] = samples[:n]
            cursor = pos + n
            self.started = True
            if n == len(samples):
                segments.popleft()
            else:
                seg[0], seg[1] = first + n, samples[n:]
                break
        if cursor < end and self.started:
            self.silence += end - cursor
        return out

    def drift_ppm(self) -> float | None:
        """How much faster (+) or slower (-) the device's clock runs than this PC's, in parts per
        million: the change in the lowest delay from the first to the last quarter of each run.
        None with less than 10 s of runs at least 8 s long."""
        total = seconds = 0.0
        for buckets in self.buckets:
            if len(buckets) < 8:
                continue
            q = max(3, len(buckets) // 4)
            first = min(b[1] for b in buckets[:q])
            last = min(b[1] for b in buckets[-q:])
            span = buckets[-q][0] - buckets[0][0]
            total -= (last - first) / RATE * 1e6
            seconds += span
        return total / seconds if seconds >= 10 else None


class Mixer:
    """The two tracks, mic left and computer right, mixed into one stereo stream `delay` behind."""

    def __init__(self, t0: float, delay: float = DELAY, tolerance: float = TOLERANCE, decide: float = DECIDE):
        self.t0, self.delay = t0, delay
        self.tracks = [Track(label, t0, tolerance, decide) for label in LABELS]
        self.by_label = {t.label: t for t in self.tracks}
        self.written = 0

    def add(self, label: str, arrival: float, samples) -> None:
        self.by_label[label].add(arrival, samples)

    def mix(self, now: float) -> array.array:
        for t in self.tracks:
            t.tick(now)
        return self._mix_to(math.floor((now - self.t0 - self.delay) * RATE))

    def finish(self) -> array.array:
        """Everything that is left, after a stop."""
        for t in self.tracks:
            t.finish()
        return self._mix_to(max([self.written] + [t.end() for t in self.tracks]))

    def _mix_to(self, target: int) -> array.array:
        n = target - self.written
        if n <= 0:
            return array.array("h")
        out = array.array("h", bytes(4 * n))
        out[0::2] = self.tracks[0].take(self.written, target)
        out[1::2] = self.tracks[1].take(self.written, target)
        self.written = target
        return out


# ---------- pieces on disk ----------
class Level:
    """One channel's loudness over the whole recording, from 50 ms blocks."""

    def __init__(self):
        self.power = 0.0
        self.blocks = self.loud = 0
        self.peak = 0.0

    def add(self, level: float) -> None:
        self.power += level * level
        self.blocks += 1
        self.loud += level >= SOUND_RMS
        self.peak = max(self.peak, level)

    def average(self) -> float:
        return math.sqrt(self.power / self.blocks) if self.blocks else 0.0

    def sound(self) -> float:
        """Share of the time with sound, 0 to 1."""
        return self.loud / self.blocks if self.blocks else 0.0


class PieceWriter:
    """Writes the stereo stream as piece-0001.wav, piece-0002.wav, ... in `folder`.

    A piece being written is piece-NNNN.wav.part: a valid WAV file after every write (the header is
    updated each time) and flushed to the system, so a crash loses at most the last tenth of a second;
    recover() finishes such a file. A piece ends at the first pause (both channels quiet for
    QUIET_SECONDS) after min_seconds, or at piece_seconds."""

    def __init__(self, folder, piece_seconds: float = PIECE_SECONDS, min_seconds: float | None = None,
                 on_piece: Callable[[Piece], None] | None = None):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        if any(self.folder.glob("piece-*")):
            raise RecorderError(f"{self.folder} already has pieces: record into a new folder "
                                    "(recover() finishes a recording that stopped in a crash)")
        if min_seconds is None:
            min_seconds = piece_seconds * MIN_PIECE_SECONDS / PIECE_SECONDS
        self.max_frames = max(BLOCK, int(piece_seconds * RATE))
        self.min_frames = int(min_seconds * RATE)
        self.quiet_blocks = round(QUIET_SECONDS * RATE / BLOCK)
        self.on_piece = on_piece
        self.pieces: list[Piece] = []
        self.levels = [Level(), Level()]
        self.last = (0.0, 0.0)          # the latest block's level, left and right
        self.rest = array.array("h")    # less than a block, waiting for more
        self.index = self.start = self.frames = 0
        self.file = self.wav = self.path = None
        self._new_piece()

    def _new_piece(self):
        self.frames = 0
        self.quiet = 0
        self.peak = [0.0, 0.0]
        self.floor = [math.inf, math.inf]

    def write(self, stereo: array.array) -> None:
        self.rest.extend(stereo)
        whole = len(self.rest) - len(self.rest) % (2 * BLOCK)
        if not whole:
            return
        data, self.rest = self.rest[:whole], self.rest[whole:]
        done = 0
        for b in range(0, whole, 2 * BLOCK):
            block = data[b:b + 2 * BLOCK]
            levels = (rms(block[0::2]), rms(block[1::2]))
            self.last = levels
            quiet = True
            for c, level in enumerate(levels):
                self.levels[c].add(level)
                self.peak[c] = max(self.peak[c], level)
                self.floor[c] = min(self.floor[c], level)
                quiet &= level < max(QUIET_FLOOR, 2 * self.floor[c], 0.1 * self.peak[c])
            self.quiet = self.quiet + 1 if quiet else 0
            self.frames += BLOCK
            if self.frames >= self.max_frames or (self.frames >= self.min_frames and self.quiet >= self.quiet_blocks):
                self._append(data[done:b + 2 * BLOCK])
                done = b + 2 * BLOCK
                self._close()
        if done < whole:
            self._append(data[done:])
        if self.file:
            self.file.flush()

    def finish(self) -> None:
        """Writes what is left and closes the last piece."""
        if self.rest:
            rest, self.rest = self.rest, array.array("h")
            self.frames += len(rest) // 2
            self._append(rest)
        self._close()

    def _append(self, data: array.array) -> None:
        if not data:
            return
        if self.wav is None:
            self.index += 1
            self.path = self.folder / f"piece-{self.index:04d}.wav.part"
            self.file = open(self.path, "wb")
            self.wav = wave.open(self.file, "wb")
            self.wav.setnchannels(2)
            self.wav.setsampwidth(2)
            self.wav.setframerate(RATE)
        self.wav.writeframes(data.tobytes())

    def _close(self) -> None:
        if self.wav is None:
            self._new_piece()
            return
        self.wav.close()
        self.file.flush()
        os.fsync(self.file.fileno())
        self.file.close()
        path = self.path.with_suffix("")             # piece-0001.wav.part -> piece-0001.wav
        os.replace(self.path, path)
        piece = Piece(self.index, path, self.start / RATE, self.frames / RATE)
        self.start += self.frames
        self.file = self.wav = self.path = None
        self._new_piece()
        self.pieces.append(piece)
        if self.on_piece:
            self.on_piece(piece)


def _repair(path: Path) -> bool:
    """Makes a piece cut short by a crash a valid WAV file again. False if it holds no audio."""
    with open(path, "r+b") as f:
        head = f.read(44)
        if len(head) < 44 or head[:4] != b"RIFF" or head[8:16] != b"WAVEfmt " or head[36:40] != b"data":
            return False
        (frame,) = struct.unpack_from("<H", head, 32)
        size = f.seek(0, os.SEEK_END)
        data = (size - 44) // max(frame, 1) * max(frame, 1)
        if data <= 0:
            return False
        f.truncate(44 + data)
        f.seek(4)
        f.write(struct.pack("<I", 36 + data))
        f.seek(40)
        f.write(struct.pack("<I", data))
    return True


def recover(folder) -> list[Piece]:
    """After a crash: finishes the piece that was being written (piece-NNNN.wav.part) with the audio
    that reached the disk, then returns every piece in the folder in order."""
    folder = Path(folder)
    for part in sorted(folder.glob("piece-*.wav.part")):
        if _repair(part):
            os.replace(part, part.with_suffix(""))
        else:
            part.unlink()
    pieces, start = [], 0
    for path in sorted(folder.glob("piece-*.wav")):
        try:
            index = int(path.stem.split("-", 1)[1])
            with wave.open(str(path), "rb") as w:
                frames = w.getnframes()
        except (ValueError, EOFError, wave.Error) as e:
            log.warning("skipping %s: %s", path.name, e)
            continue
        pieces.append(Piece(index, path, start / RATE, frames / RATE))
        start += frames
    return pieces


# ---------- the recorder ----------
class Source:
    """One open capture stream. The audio callback only calls push(); everything else happens on
    the recorder's thread."""

    def __init__(self, label: str, name: str, rate: float, channels: int, notes=()):
        self.label, self.name, self.rate, self.channels = label, name, rate, channels
        self.notes = list(notes)        # things to tell the person, such as a fallback device
        self.inbox: deque = deque()     # (arrival time, int16 bytes, overflow)

    def push(self, arrival: float, data: bytes, overflow: bool = False) -> None:
        self.inbox.append((arrival, data, overflow))

    def active(self) -> bool:
        return True

    def close(self) -> None:
        pass


class Recorder:
    """Records the mic (left) and the computer's sound (right) into pieces in `folder`.

    start() opens both devices and returns. Mixing and writing happen on the recorder's own thread,
    so dictation keeps working. stop() writes what is left and returns a summary. Finished pieces
    come from pieces(), a generator that ends when the recording stops, and from on_piece, which is
    called on the recorder's thread. status() is cheap enough to call often."""

    def __init__(self, folder, mic: str = "", speakers: str = "", piece_seconds: float = PIECE_SECONDS,
                 on_piece: Callable[[Piece], None] | None = None, backend=None,
                 clock: Callable[[], float] = time.perf_counter, tick: float = TICK):
        self.folder = Path(folder)
        self.mic, self.speakers = mic, speakers
        self.piece_seconds = piece_seconds
        self.on_piece = on_piece
        self.backend = backend
        self.clock, self.tick = clock, tick
        self.sources: list[Source] = []
        self.converters: list[Converter] = []
        self.mixer: Mixer | None = None
        self.writer: PieceWriter | None = None
        self.thread: threading.Thread | None = None
        self.halt = threading.Event()
        self.lock = threading.Lock()
        self.queue: queue.Queue = queue.Queue()
        self.recording = self.done = False
        self.own_backend = False
        self.t0 = 0.0
        self.error: str | None = None
        self.problems: dict[str, str] = {}
        self.overflows = [0, 0]
        self.live = [0.0, 0.0]          # each channel's level in the latest tick, before mixing
        self.heard = [0.0, 0.0]         # when each channel last had sound (clock time)

    def start(self) -> None:
        if self.thread is not None:
            raise RecorderError("a recorder records once: make a new one")
        if self.mic == self.speakers == NO_SOURCE:
            raise RecorderError("choose at least one audio source")
        self.writer = PieceWriter(self.folder, self.piece_seconds, on_piece=self._finished)
        if self.backend is None:
            self.backend, self.own_backend = WasapiBackend(), True
        self.t0 = self.clock()
        self.heard = [self.t0, self.t0]
        self.mixer = Mixer(self.t0)
        try:
            self.sources.append(Source("mic", "", RATE, 1) if self.mic == NO_SOURCE
                                else self.backend.open_mic(self.mic, self.clock))
            self.sources.append(Source("system", "", RATE, 1) if self.speakers == NO_SOURCE
                                else self.backend.open_system(self.speakers, self.clock))
            self.converters = [Converter(s.rate, s.channels) for s in self.sources]
        except BaseException:
            self._close_sources()
            if self.own_backend:
                self.backend.close()
            self.writer.finish()
            raise
        for s in self.sources:
            for i, note in enumerate(s.notes):
                self.problems[f"{s.label}-note-{i}"] = note
        self.recording = True
        self.thread = threading.Thread(target=self._run, name="recorder", daemon=True)
        self.thread.start()

    def stop(self) -> dict:
        """Stops recording, writes the rest and returns summary()."""
        if self.thread is None:
            raise RecorderError("not started")
        self.halt.set()
        self.thread.join()
        with self.lock:
            if not self.done:
                self._close_sources()
                try:
                    self._drain()
                    self.writer.write(self.mixer.finish())
                    self.writer.finish()
                except OSError as e:
                    self.error = f"could not write the recording: {e}"
                self._end()
        if self.own_backend:
            self.backend.close()
            self.own_backend = False
        return self.summary()

    def pieces(self) -> Iterator[Piece]:
        """Finished pieces as they are written, until the recording stops. Use from one thread."""
        while True:
            piece = self.queue.get()
            if piece is None:
                self.queue.put(None)        # a later call ends at once too
                return
            yield piece

    def status(self) -> dict:
        def source(i):
            if i >= len(self.sources):
                return None
            if (self.mic, self.speakers)[i] == NO_SOURCE:
                return None
            s = self.sources[i]
            return {"device": s.name, "rate": s.rate, "channels": s.channels,
                    "level": round(self.writer.last[i]) if self.writer else 0,
                    "live": round(self.live[i]), "quiet": round(max(0.0, self.clock() - self.heard[i]), 1)}
        return {"recording": self.recording, "folder": str(self.folder),
                "seconds": round(self.mixer.written / RATE, 1) if self.mixer else 0.0,
                "pieces": len(self.writer.pieces) if self.writer else 0,
                "mic": source(0), "system": source(1),
                "problems": list(self.problems.values()), "error": self.error}

    def summary(self) -> dict:
        """status() plus, per channel, levels and timing; and "files": the pieces."""
        s = self.status()
        s["files"] = list(self.writer.pieces) if self.writer else []
        for i, label in enumerate(LABELS):
            if s[label] is None or self.mixer is None:
                continue
            t, level = self.mixer.tracks[i], self.writer.levels[i]
            s[label].update(
                received=t.received / RATE, average=level.average(), peak=level.peak, sound=level.sound(),
                gaps=t.gaps, gap_seconds=t.gap_samples / RATE, silence=t.silence / RATE,
                fixes=t.fixes + t.drops, fixed=(t.fixed + t.dropped) / RATE,
                ppm=t.drift_ppm(), overflows=self.overflows[i])
        return s

    def _finished(self, piece: Piece) -> None:
        self.queue.put(piece)
        if self.on_piece:
            try:
                self.on_piece(piece)
            except Exception:
                log.exception("recording piece handler failed")

    def _run(self) -> None:
        while not self.halt.wait(self.tick):
            with self.lock:
                try:
                    self._drain()
                    self._watch(self.clock())
                    self.writer.write(self.mixer.mix(self.clock()))
                except Exception as e:       # a full disk, a folder that went away
                    log.exception("recording failed")
                    self.error = f"recording stopped: {e}"
                    self._close_sources()
                    try:
                        self.writer.finish()
                    except OSError:
                        pass
                    self._end()
                    return

    def _drain(self) -> None:
        for i, (source, convert) in enumerate(zip(self.sources, self.converters)):
            track = self.mixer.tracks[i]
            power, n = 0, 0
            while source.inbox:
                arrival, data, overflow = source.inbox.popleft()
                self.overflows[i] += bool(overflow)
                samples = convert(data)
                power += sum(map(operator.mul, samples, samples))
                n += len(samples)
                track.add(arrival, samples)
            self.live[i] = math.sqrt(power / n) if n else 0.0     # nothing came: quiet
            if self.live[i] >= SOUND_RMS:
                self.heard[i] = self.clock()

    def _watch(self, now: float) -> None:
        for source, track in zip(self.sources, self.mixer.tracks):
            if (self.mic if source.label == "mic" else self.speakers) == NO_SOURCE:
                continue
            name = NAMES[source.label]
            if not source.active():
                self.problems.setdefault(source.label + "-stopped",
                                         f"the {name} stopped after {now - self.t0:.0f} s (unplugged?): "
                                         "its channel is silent from there on")
            elif source.label == "mic":
                quiet_since = track.last_arrival if track.last_arrival is not None else self.t0
                if now - quiet_since > NO_MIC_SECONDS:
                    self.problems["mic-nothing"] = f"the mic has sent nothing for {now - quiet_since:.0f} s"
                else:
                    self.problems.pop("mic-nothing", None)

    def _close_sources(self) -> None:
        for s in self.sources:
            try:
                s.close()
            except Exception:
                log.exception("closing %s", s.name)

    def _end(self) -> None:
        self.recording = False
        self.done = True
        self.queue.put(None)


# ---------- Windows: WASAPI through PyAudioWPatch ----------
class WasapiSource(Source):
    stream = None

    def active(self) -> bool:
        try:
            return bool(self.stream and self.stream.is_active())
        except OSError:
            return False

    def close(self) -> None:
        stream, self.stream = self.stream, None
        if stream:
            try:
                stream.stop_stream()
            except OSError:
                pass
            stream.close()


class WasapiBackend:
    """Windows audio through PyAudioWPatch, a PyAudio with WASAPI loopback: the only way to record
    what an output plays (sounddevice cannot). Shared mode, so other apps keep their devices."""

    def __init__(self, module=None):
        if module is None:
            if sys.platform != "win32":
                raise RecorderError("the recorder works on Windows only for now "
                                        "(it records the computer's sound with WASAPI loopback)")
            try:
                import pyaudiowpatch as module
            except ImportError:
                raise RecorderError("PyAudioWPatch is not installed: run the installer again, or "
                                        "pip install -r dictate/requirements.txt") from None
        self.m = module
        self.pa = module.PyAudio()
        try:
            self.api = self.pa.get_host_api_info_by_type(module.paWASAPI)
        except OSError:
            self.pa.terminate()
            raise RecorderError("Windows audio (WASAPI) is not available: "
                                    "is the Windows Audio service running?") from None

    def close(self) -> None:
        self.pa.terminate()

    def _devices(self) -> list[dict]:
        return list(self.pa.get_device_info_generator_by_host_api(host_api_type=self.m.paWASAPI))

    def microphones(self) -> list[dict]:
        return [d for d in self._devices() if d["maxInputChannels"] > 0 and not d.get("isLoopbackDevice")]

    def outputs(self) -> list[dict]:
        return [d for d in self._devices() if d["maxOutputChannels"] > 0 and not d.get("isLoopbackDevice")]

    def _pick(self, devices: list[dict], name: str, default: int, what: str) -> tuple[dict, str | None]:
        """The device called `name`, else the first whose name contains it, else the default one
        (with a note)."""
        note = None
        if name:
            wanted = name.lower()
            for d in sorted(devices, key=lambda d: d["name"].lower() != wanted):
                if wanted in d["name"].lower():
                    return d, None
            note = f"{what} {name!r} not found, recorded the default one"
            log.warning(note)
        for d in devices:
            if d["index"] == default:
                return d, note
        if devices:
            return devices[0], note
        raise RecorderError(f"no {what} found")

    def choices(self) -> dict:
        """Device names for a picker: "mics" and "outputs", and Windows' defaults "mic" and "output"."""
        mics, outs = self.microphones(), self.outputs()

        def default(devices, index):
            return next((d["name"] for d in devices if d["index"] == index), devices[0]["name"] if devices else "")
        return {"mics": [d["name"] for d in mics], "outputs": [d["name"] for d in outs],
                "mic": default(mics, self.api.get("defaultInputDevice", -1)),
                "output": default(outs, self.api.get("defaultOutputDevice", -1))}

    def pick_output(self, name: str = "") -> tuple[dict, str | None]:
        return self._pick(self.outputs(), name, self.api.get("defaultOutputDevice", -1), "output")

    def open_mic(self, name: str, clock: Callable[[], float]) -> Source:
        dev, note = self._pick(self.microphones(), name, self.api.get("defaultInputDevice", -1), "microphone")
        return self._open("mic", dev, dev["name"], clock, note)

    def open_system(self, name: str, clock: Callable[[], float]) -> Source:
        out, note = self.pick_output(name)
        try:
            loopback = self.pa.get_wasapi_loopback_analogue_by_dict(out)
        except (LookupError, ValueError, KeyError):
            raise RecorderError(f"cannot record what {out['name']!r} plays: Windows offers no "
                                    "loopback for it") from None
        return self._open("system", loopback, out["name"], clock, note)

    def _open(self, label: str, dev: dict, name: str, clock, note) -> Source:
        m = self.m
        src = WasapiSource(label, name, 0, max(1, int(dev["maxInputChannels"])), [note] if note else [])

        def callback(data, frames, timing, status):
            src.push(clock(), data, bool(status & m.paInputOverflow))
            return None, m.paContinue

        default = int(round(dev["defaultSampleRate"]))
        error = None
        for rate in dict.fromkeys((default, 48000, 44100)):      # Windows' own format first
            try:
                src.stream = self.pa.open(format=m.paInt16, channels=src.channels, rate=rate, input=True,
                                          input_device_index=dev["index"],
                                          frames_per_buffer=max(1, int(rate * CALLBACK_SECONDS)),
                                          stream_callback=callback)
            except (OSError, ValueError) as e:
                error = e
                continue
            src.rate = rate
            if rate != default:
                src.notes.append(f"{name!r} would not record at {default} Hz, recorded at {rate} Hz")
            return src
        raise RecorderError(f"could not open {name!r}: {error}")

    def beep(self, name: str = "", seconds: float = 0.15, hz: int = 1000) -> float:
        """Plays a short beep on the output open_system(name) records; returns when it was handed
        to Windows (on the recorder's clock, time.perf_counter)."""
        out, _ = self.pick_output(name)
        rate, channels = int(round(out["defaultSampleRate"])), max(1, min(2, int(out["maxOutputChannels"])))
        n, fade = int(rate * seconds), int(rate * 0.005)
        frames = array.array("h")
        for i in range(n):
            v = int(8000 * min(1.0, i / fade, (n - 1 - i) / fade) * math.sin(2 * math.pi * hz * i / rate))
            frames.extend([v] * channels)
        stream = self.pa.open(format=self.m.paInt16, channels=channels, rate=rate, output=True,
                              output_device_index=out["index"])
        try:
            started = time.perf_counter()
            stream.write(frames.tobytes())
            time.sleep(0.1)                  # let it play out before closing
        finally:
            stream.stop_stream()
            stream.close()
        return started

    def listing(self) -> str:
        di, do = self.api.get("defaultInputDevice", -1), self.api.get("defaultOutputDevice", -1)

        def line(d, default, channels):
            return f"  {'*' if d['index'] == default else ' '} {d['name']}  ({d['defaultSampleRate']:.0f} Hz, {channels} ch)"
        lines = ["Microphones (--mic):"]
        lines += [line(d, di, d["maxInputChannels"]) for d in self.microphones()] or ["    none"]
        lines.append("Outputs; the computer's sound is recorded from one of these (--speakers):")
        lines += [line(d, do, d["maxOutputChannels"]) for d in self.outputs()] or ["    none"]
        lines.append("* = Windows' default")
        return "\n".join(lines)


# ---------- the sound check ----------
class Meter:
    """The sound check before a recording: how loud the mic and the computer's sound are right now.
    Opens the devices the way Recorder does and writes nothing. A device that will not open is named
    in errors, and the other one still shows."""

    def __init__(self, mic: str = "", speakers: str = "", backend=None):
        self.mic, self.speakers = mic, speakers
        self.backend, self.own_backend = backend, False
        self.sources: dict[str, Source] = {}
        self.errors: dict[str, str] = {}

    def start(self) -> None:
        """Opens both devices. RecorderError only when nothing can be opened at all (no WASAPI)."""
        if self.backend is None:
            self.backend, self.own_backend = WasapiBackend(), True
        for label, open_source, name in (("mic", self.backend.open_mic, self.mic),
                                         ("system", self.backend.open_system, self.speakers)):
            if name == NO_SOURCE:
                continue
            try:
                self.sources[label] = open_source(name, time.perf_counter)
            except RecorderError as e:
                self.errors[label] = str(e)

    def name(self, label: str) -> str:
        s = self.sources.get(label)
        return s.name if s else ""

    def levels(self) -> dict:
        """Per channel ("mic", "system"): the RMS level of what came since the last call, 0 when
        nothing came (the computer sends nothing while nothing plays), None when it is not open."""
        out: dict = {}
        for label in LABELS:
            s = self.sources.get(label)
            if s is None:
                out[label] = None
                continue
            power, n = 0, 0
            while s.inbox:
                _, data, _ = s.inbox.popleft()
                samples = array.array("h", data[:len(data) - len(data) % 2])
                power += sum(map(operator.mul, samples, samples))
                n += len(samples)
            out[label] = math.sqrt(power / n) if n else 0.0
        return out

    def close(self) -> None:
        for s in self.sources.values():
            try:
                s.close()
            except Exception:
                log.exception("closing %s", s.name)
        self.sources = {}
        if self.own_backend:
            self.backend.close()
            self.own_backend = False


# ---------- the check ----------
def read_window(pieces: list[Piece], start: float, seconds: float) -> tuple[array.array, array.array]:
    """Mic and computer samples from `start` for `seconds` (seconds from the recording's start)."""
    first, last = int(start * RATE), int((start + seconds) * RATE)
    frames = array.array("h")
    for p in pieces:
        a = round(p.start * RATE)
        b = a + round(p.seconds * RATE)
        lo, hi = max(a, first), min(b, last)
        if lo >= hi:
            continue
        with wave.open(str(p.path), "rb") as w:
            w.setpos(lo - a)
            frames.frombytes(w.readframes(hi - lo))
    return frames[0::2], frames[1::2]


def beep_lag(left, right, block: float = 0.002, search: float = 0.25) -> float | None:
    """How far the left channel (mic) lags the right one (computer), in seconds, from where the
    loudness of a beep lines up best. None if either side shows no clear beep."""
    b = max(1, int(RATE * block))

    def envelope(x):
        return [rms(x[i:i + b]) for i in range(0, len(x) - b + 1, b)]
    env = []
    for x in (left, right):
        e = envelope(x)
        if not e:
            return None
        middle = sorted(e)[len(e) // 2]
        if max(e) < max(SOUND_RMS, 4 * middle):
            return None                      # no beep that stands out
        mean = sum(e) / len(e)
        env.append([v - mean for v in e])
    el, er = env
    n, reach = len(er), int(search / block)

    def score(lag):
        lo, hi = max(0, -lag), min(n, n - lag)
        return sum(map(operator.mul, er[lo:hi], el[lo + lag:hi + lag])) if hi > lo else 0.0
    scores = {lag: score(lag) for lag in range(-reach, reach + 1)}
    best = max(scores, key=scores.get)
    shift = 0.0
    if -reach < best < reach:                # parabola through the peak and its neighbours
        a, c, z = scores[best - 1], scores[best], scores[best + 1]
        bend = a - 2 * c + z
        shift = 0.5 * (a - z) / bend if bend else 0.0
    return (best + shift) * block


def report(summary: dict, lags: list | None = None) -> tuple[str, bool]:
    """The --check report, and whether it is GOOD."""
    mic, system = summary.get("mic"), summary.get("system")
    out = [f"Recorded {summary['seconds']:.0f} s in {len(summary.get('files', []))} piece(s): {summary['folder']}",
           "Listen to them in any audio player (mic left, computer right); delete the folder when done.", ""]
    issues: list[str] = []
    notes: list[str] = []
    if summary.get("error"):
        issues.append(summary["error"])
    if mic and system:
        def row(title, fn):
            return f"{title:<18}{fn(mic):<34}{fn(system)}"

        def ppm(s):
            return "not enough audio" if s["ppm"] is None else f"{s['ppm']:+.0f} ppm"
        out += [row("", lambda s: "mic (left)" if s is mic else "computer (right)"),
                row("device", lambda s: s["device"]),
                row("format", lambda s: f"{s['rate']} Hz, {s['channels']} ch"),
                row("average level", lambda s: f"{dbfs(s['average']):.0f} dBFS"),
                row("loudest", lambda s: f"{dbfs(s['peak']):.0f} dBFS"),
                row("sound", lambda s: f"{s['sound']:.0%} of the time"),
                row("clock vs this PC", ppm),
                row("gaps (silence)", lambda s: f"{s['gaps']} ({s['gap_seconds']:.1f} s)"),
                row("clock fixes", lambda s: f"{s['fixes']} ({s['fixed'] * 1000:.0f} ms)"),
                row("lost (overflow)", lambda s: str(s["overflows"])), ""]
        for s in (mic, system):
            name = NAMES["mic" if s is mic else "system"]
            if s["sound"] < 0.02 or s["peak"] < SOUND_RMS:
                issues.append("the mic channel has almost no sound: wrong mic, or muted? Pick it with --mic "
                              "(see --list)" if s is mic else
                              "the computer channel has almost no sound: play something during the check, or "
                              "pick the output your call app plays to with --speakers (see --list)")
            if s["ppm"] is not None and abs(s["ppm"]) > 1000:
                issues.append(f"the {name} delivers about {s['rate'] * (1 + s['ppm'] / 1e6):.0f} Hz, not "
                              f"{s['rate']} Hz: it gets corrected, but often; set the device's format in "
                              "Windows' Sound settings or try another device")
            if s["overflows"]:
                issues.append(f"the {name} lost audio {s['overflows']} times: the PC was too busy")
        if mic["gaps"]:
            issues.append(f"the mic stopped sending audio {mic['gaps']} times ({mic['gap_seconds']:.1f} s): "
                          "a wireless headset dropping out?")
        if mic["ppm"] is not None and system["ppm"] is not None:
            apart = mic["ppm"] - system["ppm"]
            notes.append(f"Clocks: the two devices would drift {abs(apart) * 3.6:.0f} ms per hour apart; "
                         f"the recorder corrects that as it goes (at most {TOLERANCE * 1000:.0f} ms off).")
    issues += [p for p in summary.get("problems", []) if p not in issues]
    if lags:
        if None in lags:
            notes.append("Beeps: the mic did not hear one. Hold an ear cup to the mic (or use speakers) "
                         "and try --beeps again.")
        else:
            notes.append("Beeps: the mic hears them " + " and ".join(f"{lag * 1000:.0f} ms" for lag in lags)
                         + " after the computer" + (" (start and end)." if len(lags) > 1 else "."))
            if len(lags) > 1:
                change = lags[-1] - lags[0]
                if abs(change) > TOLERANCE + 0.01:
                    issues.append(f"the channels moved {change * 1000:+.0f} ms apart between the beeps")
    out += notes
    good = not issues and bool(mic and system)
    if good:
        out.append("GOOD: both channels have sound and stay in sync.")
    else:
        out.append("CHECK:")
        out += [f"  - {i}" for i in issues] or ["  - nothing was recorded"]
    out += ["", "How to read this:",
            "  - Both channels need sound: talk, and play something (a video, or a test call).",
            "  - clock vs this PC: each device's own clock. Tens of ppm is normal; the channels stay "
            f"within {TOLERANCE * 1000:.0f} ms",
            "    of each other whatever it is. Over 1000 ppm means a device does not deliver the rate it claims.",
            "  - gaps: times a channel sent nothing. Normal for the computer's sound while nothing plays; "
            "for the mic",
            "    it means it dropped out.",
            "  - clock fixes: small corrections (silence added or a few samples dropped) to keep the "
            "channels lined up."]
    return "\n".join(out), good


DEVICE_HELP = """\
Picking devices: use the mic and the output your call app uses (its audio settings show them).
  Headset: --mic and --speakers both name the headset; the defaults are often right already.
  Voicemeeter: apps play into "Voicemeeter Input", so record that (--speakers "Voicemeeter Input");
  for the mic, use what the call app uses, often "Voicemeeter Out B1" (--mic "Out B1"). Make sure
  that bus carries only the mic, or the computer's sound ends up on both channels.
"""


def run_check(backend, seconds: float, mic: str = "", speakers: str = "", beeps: bool = False,
              folder=None, clock: Callable[[], float] = time.perf_counter, sleep=time.sleep) -> int:
    if seconds < (10 if beeps else 5):
        print(f"Record at least {10 if beeps else 5} s.", file=sys.stderr)
        return 2
    folder = Path(folder) if folder else recordings_dir() / time.strftime("check-%Y%m%d-%H%M%S")
    rec = Recorder(folder, mic=mic, speakers=speakers, backend=backend, clock=clock)
    try:
        rec.start()
    except RecorderError as e:
        print(f"Could not record: {e}", file=sys.stderr)
        return 2
    st = rec.status()
    print(f"Recording {seconds:g} s. Mic (left): {st['mic']['device']}. Computer (right): {st['system']['device']}.")
    print("Talk, and play something with sound (a video, or a call). Ctrl+C stops early.")
    played: list[float] = []
    end = clock() + seconds
    try:
        if beeps:
            sleep(1.5)
            played.append(backend.beep(speakers))
        shown = clock()
        while (left := end - clock()) > 0:
            if beeps and len(played) == 1 and left <= 1.5:
                played.append(backend.beep(speakers))
            sleep(min(0.25, left))
            if clock() - shown >= 5:
                shown = clock()
                st = rec.status()
                print(f"  {st['seconds']:4.0f} s   mic {dbfs(st['mic']['level']):4.0f} dBFS   "
                      f"computer {dbfs(st['system']['level']):4.0f} dBFS")
    except KeyboardInterrupt:
        print("Stopped early.")
    summary = rec.stop()
    lags = [beep_lag(*read_window(summary["files"], t - rec.t0 - 0.2, 1.0)) for t in played] or None
    text, good = report(summary, lags)
    print()
    print(text)
    return 0 if good else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="dictate_recorder.py", formatter_class=argparse.RawDescriptionHelpFormatter,
                                 description="Record the mic and the computer's sound side by side, "
                                             "to test devices for the Recorder.", epilog=DEVICE_HELP)
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("--list", action="store_true", help="show the microphones and outputs")
    what.add_argument("--check", type=float, metavar="SECONDS", help="record this long, then report")
    ap.add_argument("--mic", default="", metavar="NAME", help="part of the mic's name (default: Windows' default)")
    ap.add_argument("--speakers", default="", metavar="NAME",
                    help="part of the name of the output to record (default: Windows' default)")
    ap.add_argument("--beeps", action="store_true", help="beep at the start and end to measure the lag (not on a call)")
    ap.add_argument("--folder", type=Path, help="where to put the recording (default: a new folder in "
                                                "recordings/ in the app's data folder)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        backend = WasapiBackend()
    except RecorderError as e:
        print(e, file=sys.stderr)
        return 2
    try:
        if args.list:
            print(backend.listing())
            return 0
        return run_check(backend, args.check, args.mic, args.speakers, args.beeps, args.folder)
    finally:
        backend.close()


if __name__ == "__main__":
    sys.exit(main())
