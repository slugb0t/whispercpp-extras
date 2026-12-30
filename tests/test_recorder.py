# SPDX-License-Identifier: MIT
"""The recorder with made-up devices and a made-up clock: channel layout, resampling,
keeping the channels in sync (pauses, stalls, clocks that run fast or slow), pieces on disk,
crash recovery, errors, and the --check report. No audio devices needed."""
from __future__ import annotations

import array
import math
import random
import sys
import time
import types
import wave

import pytest

import fakes
import dictate_recorder as m

RATE = m.RATE


# ---------- helpers ----------
class Clock:
    def __init__(self, now: float = 0.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


def tone(seconds: float, hz: float, amp: int = 10000, rate: int = RATE, channels: int = 1) -> array.array:
    out = array.array("h")
    for i in range(int(seconds * rate)):
        out.extend([int(amp * math.sin(2 * math.pi * hz * i / rate))] * channels)
    return out


def clicks(seconds: float, at: list[float]) -> array.array:
    """`seconds` of silence at 16 kHz with a 2 ms click starting at each of the times in `at`."""
    x = array.array("h", bytes(2 * int(seconds * RATE)))
    for t in at:
        n = int(t * RATE)
        x[n:n + 32] = array.array("h", [20000] * 32)
    return x


def found(channel) -> list[float]:
    """Where each click starts in a mixed channel, in seconds."""
    out, prev = [], 0
    for i, v in enumerate(channel):
        if v == 20000 and prev != 20000:
            out.append(i / RATE)
        prev = v
    return out


def chunks(label, signal, start=0.0, speed=1.0, latency=0.02, jitter=0.0, size=160, stalls=(), seed=0):
    """`signal` (16 kHz) as a device delivers it: sample n is made at start + n / (RATE * speed) s
    and its chunk arrives `latency` (plus up to `jitter`) after the chunk's last sample. A stall
    (at, seconds) holds back every chunk due in that window until it ends."""
    rnd = random.Random(seed)
    out, last = [], 0.0
    for i in range(0, len(signal), size):
        part = signal[i:i + size]
        t = start + (i + len(part)) / (RATE * speed) + latency + rnd.uniform(0, jitter)
        for at, seconds in stalls:
            if at <= t < at + seconds:
                t = at + seconds
        last = t = max(t, last)
        out.append((t, label, part))
    return out


def run(events, **kw):
    """Feeds the chunks to a Mixer in arrival order and mixes every 0.1 s, like the recorder."""
    mixer = m.Mixer(0.0, **kw)
    events = sorted(events, key=lambda e: e[0])
    out, i, now = array.array("h"), 0, 0.0
    while i < len(events):
        now = round(now + 0.1, 6)
        while i < len(events) and events[i][0] <= now:
            t, label, part = events[i]
            mixer.add(label, t, part)
            i += 1
        out.extend(mixer.mix(now))
    out.extend(mixer.finish())
    return mixer, out[0::2], out[1::2]


def stereo(left, right) -> array.array:
    out = array.array("h", bytes(4 * len(left)))
    out[0::2], out[1::2] = left, right
    return out


def talk(seconds: float, amp: int = 5000) -> array.array:
    """A wobbling tone, loud all the time (no pauses)."""
    return array.array("h", [int(amp * (0.7 + 0.3 * math.sin(i / 700)) * math.sin(i / 3))
                             for i in range(int(seconds * RATE))])


def silence(seconds: float) -> array.array:
    return array.array("h", bytes(2 * int(seconds * RATE)))


def read_frames(paths) -> array.array:
    out = array.array("h")
    for p in paths:
        with wave.open(str(p)) as w:
            assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (RATE, 2, 2)
            out.frombytes(w.readframes(w.getnframes()))
    return out


# ---------- one source to 16 kHz mono ----------
def test_16k_mono_passes_through_untouched():
    x = tone(0.5, 440)
    assert m.Converter(16000, 1)(x.tobytes()) == x


def test_48k_stereo_becomes_16k_mono_with_the_tone_kept():
    c = m.Converter(48000, 2)
    x = tone(1.0, 1000, rate=48000, channels=2)
    y = array.array("h")
    for i in range(0, len(x), 960):            # 10 ms callbacks
        y.extend(c(x[i:i + 960].tobytes()))
    assert len(y) == RATE
    body = y[400:]
    assert m.rms(body) == pytest.approx(10000 / math.sqrt(2), rel=0.02)
    crossings = sum(1 for a, b in zip(body, body[1:]) if a < 0 <= b)
    assert crossings == pytest.approx(1000 * len(body) / RATE, abs=2)


def test_sounds_above_8khz_do_not_fold_back():
    y = m.Converter(48000, 1)(tone(0.5, 12000, rate=48000).tobytes())
    assert m.rms(y[400:]) < 0.01 * 10000


def test_44k1_gives_the_same_result_whatever_the_chunk_size():
    x = tone(1.0, 700, rate=44100).tobytes()
    whole = m.Converter(44100, 1)(x)
    c = m.Converter(44100, 1)
    pieces = array.array("h")
    for i in range(0, len(x), 2 * 441 + 6):        # odd sizes, split frames included
        pieces.extend(c(x[i:i + 2 * 441 + 6]))
    assert pieces == whole
    assert len(whole) == pytest.approx(RATE, abs=1)


def test_with_surround_channels_only_front_left_and_right_count():
    frame = array.array("h", [600, 200, 9000, 9000, 9000, 9000, 9000, 9000])     # 7.1
    assert list(m.Converter(16000, 8)((frame * 10).tobytes())) == [400] * 10


def test_full_scale_does_not_overflow():
    x = array.array("h", ([32767] * 24 + [-32768] * 24) * 200)
    y = m.Converter(48000, 1)(x.tobytes())
    assert max(y) == 32767 and min(y) == -32768


def test_an_odd_rate_is_refused():
    with pytest.raises(m.RecorderError):
        m.Converter(16001, 1)


# ---------- keeping the channels in sync ----------
def test_mic_goes_left_and_computer_right():
    _, left, right = run(chunks("mic", array.array("h", [1000] * RATE * 2))
                         + chunks("system", array.array("h", [-2000] * RATE * 2)))
    assert set(left) == {0, 1000} and set(right) == {0, -2000}
    assert left.count(1000) == right.count(-2000) == 2 * RATE
    assert len(left) == len(right)


def test_a_source_that_starts_later_starts_later():
    _, left, right = run(chunks("mic", array.array("h", [1000] * RATE), start=0.3)
                         + chunks("system", array.array("h", [-2000] * RATE)))
    assert left.index(1000) / RATE == pytest.approx(0.32, abs=0.005)
    assert right.index(-2000) / RATE == pytest.approx(0.02, abs=0.005)


def test_a_pause_in_the_computer_sound_becomes_silence_in_the_right_place():
    first, second = clicks(1.0, [0.5]), clicks(1.0, [0.5])
    events = (chunks("mic", clicks(4.0, [0.5, 3.0]))
              + chunks("system", first) + chunks("system", second, start=2.5))
    mixer, left, right = run(events)
    assert found(left) == pytest.approx([0.52, 3.02], abs=0.002)
    assert found(right) == pytest.approx([0.52, 3.02], abs=0.002)
    assert not any(right[int(1.03 * RATE):int(2.51 * RATE)])
    system = mixer.by_label["system"]
    assert (system.gaps, system.dropped) == (1, 0)
    assert system.gap_samples / RATE == pytest.approx(1.5, abs=0.01)


def test_without_jitter_the_audio_comes_through_unchanged():
    signal = array.array("h", random.Random(3).choices(range(-3000, 3000), k=4 * RATE))
    mixer, left, _ = run(chunks("mic", signal))
    mic = mixer.by_label["mic"]
    assert (mic.silence, mic.dropped, mic.gaps, mic.fixes) == (0, 0, 0, 0)
    offset = mic.offsets[-1]
    assert offset in (319, 320)                     # the 20 ms delivery delay
    assert left[offset:] == signal and not any(left[:offset])


def test_jitter_and_a_short_stall_only_trim_a_few_samples():
    # The delay estimate keeps improving as quicker callbacks turn up, and each improvement drops
    # the samples that now overlap what was already mixed: well under a millisecond in all.
    signal = array.array("h", random.Random(3).choices(range(-3000, 3000), k=8 * RATE))
    mixer, left, _ = run(chunks("mic", signal, jitter=0.02, stalls=[(3.0, 0.3)]))
    mic = mixer.by_label["mic"]
    assert (mic.silence, mic.gaps, mic.fixes) == (0, 0, 0)
    assert mic.dropped < 0.002 * RATE
    offset = mic.offsets[-1]
    assert offset == pytest.approx(0.02 * RATE, abs=2)
    assert left[offset + 5 * RATE:offset + len(signal)] == signal[5 * RATE:]


def test_a_stall_longer_than_the_mixing_delay_loses_audio_but_not_sync():
    events = chunks("mic", clicks(9.0, [2.0, 6.0, 8.0]), stalls=[(3.0, 1.5)]) + chunks("system", clicks(9.0, [2.0, 6.0, 8.0]))
    mixer, left, right = run(events)
    assert found(left) == pytest.approx(found(right), abs=0.002)
    assert found(right) == pytest.approx([2.02, 6.02, 8.02], abs=0.002)
    assert mixer.by_label["mic"].dropped / RATE == pytest.approx(0.5, abs=0.15)


@pytest.mark.parametrize("speed", [1.01, 0.99])
def test_a_clock_that_runs_fast_or_slow_is_kept_in_line(speed):
    at = [1.0, 4.0, 7.0, 9.9]
    signal = clicks(10.0, at)
    mixer, left, _ = run(chunks("mic", signal, speed=speed, jitter=0.005))
    when = [t / speed + 0.02 for t in at]           # when each click was really made, plus the delay
    assert found(left) == pytest.approx(when, abs=m.TOLERANCE + 0.01)
    mic = mixer.by_label["mic"]
    assert (mic.fixes if speed < 1 else mic.drops) > 0
    assert mic.gaps == 0


def test_two_clocks_drifting_apart_stay_together():
    at = [5.0, 30.0, 55.0]
    events = (chunks("mic", clicks(60.0, at), speed=1.0003, jitter=0.01, seed=1)
              + chunks("system", clicks(60.0, at), speed=0.9997, jitter=0.01, seed=2))
    mixer, left, right = run(events)
    for a, b in zip(found(left), found(right)):
        assert abs(a - b) <= m.TOLERANCE
    assert len(found(left)) == len(found(right)) == 3
    assert mixer.by_label["mic"].drift_ppm() == pytest.approx(300, abs=40)
    assert mixer.by_label["system"].drift_ppm() == pytest.approx(-300, abs=40)


def test_drift_needs_enough_audio():
    mixer, _, _ = run(chunks("mic", silence(5.0)))
    assert mixer.by_label["mic"].drift_ppm() is None


# ---------- pieces on disk ----------
def test_pieces_are_cut_at_the_longest_when_there_is_no_pause(tmp_path):
    got = []
    w = m.PieceWriter(tmp_path, piece_seconds=1.0, on_piece=got.append)
    w.write(stereo(talk(2.5), talk(2.5)))
    w.finish()
    assert [(p.index, p.start, p.seconds) for p in got] == [(1, 0.0, 1.0), (2, 1.0, 1.0), (3, 2.0, 0.5)]
    assert [p.path.name for p in got] == ["piece-0001.wav", "piece-0002.wav", "piece-0003.wav"]
    assert len(read_frames(p.path for p in got)) == 2 * int(2.5 * RATE)
    assert not list(tmp_path.glob("*.part"))


def test_a_piece_ends_at_the_first_pause_after_the_minimum(tmp_path):
    w = m.PieceWriter(tmp_path, piece_seconds=2.0)          # minimum 1.5 s
    w.write(stereo(talk(0.5) + silence(0.5) + talk(0.6) + silence(0.4) + talk(1.0),
                   talk(0.5) + silence(0.5) + talk(0.6) + silence(0.4) + talk(1.0)))
    w.finish()
    assert [p.seconds for p in w.pieces] == [pytest.approx(1.9), pytest.approx(1.1)]


def test_a_pause_on_one_channel_only_is_not_a_pause(tmp_path):
    w = m.PieceWriter(tmp_path, piece_seconds=2.0)
    w.write(stereo(talk(1.6) + silence(0.4) + talk(1.0), talk(3.0)))
    w.finish()
    assert [p.seconds for p in w.pieces] == [2.0, 1.0]


def test_the_piece_being_written_is_a_valid_wav_file(tmp_path):
    w = m.PieceWriter(tmp_path, piece_seconds=60)
    w.write(stereo(talk(0.5), talk(0.5)))
    part = tmp_path / "piece-0001.wav.part"
    with wave.open(str(part)) as f:
        assert f.getnframes() == RATE // 2
    w.finish()
    assert not part.exists() and (tmp_path / "piece-0001.wav").exists()


def test_nothing_recorded_means_no_piece(tmp_path):
    w = m.PieceWriter(tmp_path)
    w.finish()
    assert w.pieces == [] and list(tmp_path.iterdir()) == []


def test_a_folder_with_pieces_is_not_reused(tmp_path):
    (tmp_path / "piece-0001.wav").write_bytes(b"")
    with pytest.raises(m.RecorderError, match="already has pieces"):
        m.PieceWriter(tmp_path)


def test_recover_finishes_a_piece_cut_short_by_a_crash(tmp_path):
    w = m.PieceWriter(tmp_path / "live", piece_seconds=1.0)
    w.write(stereo(talk(1.2), talk(1.2)))
    crashed = tmp_path / "crashed"                  # what the disk holds if the process dies now
    crashed.mkdir()
    for path in (tmp_path / "live").iterdir():
        (crashed / path.name).write_bytes(path.read_bytes())
    w.finish()
    part = crashed / "piece-0002.wav.part"
    with open(part, "ab") as f:                     # audio written, header not updated yet
        f.write(bytes(4 * 800) + b"\x01")           # and half a frame
    (crashed / "piece-0003.wav.part").write_bytes(b"RIFF")
    pieces = m.recover(crashed)
    assert [(p.index, p.start, p.seconds) for p in pieces] == [(1, 0.0, 1.0), (2, 1.0, pytest.approx(0.25))]
    assert sorted(p.name for p in crashed.iterdir()) == ["piece-0001.wav", "piece-0002.wav"]


# ---------- the recorder ----------
class FakeSource(m.Source):
    def __init__(self, label, rate=16000, channels=1):
        super().__init__(label, f"Fake {label}", rate, channels)
        self.alive, self.closed = True, False

    def active(self):
        return self.alive

    def close(self):
        self.closed = True


class FakeBackend:
    def __init__(self, fail=None):
        self.fail, self.sources, self.beeps, self.closed = fail, {}, [], False
        self.clock = None

    def _open(self, label):
        if self.fail == label:
            raise m.RecorderError(f"no {label} found")
        self.sources[label] = FakeSource(label)
        return self.sources[label]

    def open_mic(self, name, clock):
        self.clock = clock
        return self._open("mic")

    def open_system(self, name, clock):
        return self._open("system")

    def beep(self, name=""):
        self.beeps.append(name)
        return self.clock()

    def close(self):
        self.closed = True


def test_recorder_can_disable_one_source_without_missing_input_warnings(tmp_path):
    clock, backend = Clock(), FakeBackend()
    rec = m.Recorder(tmp_path/'voice', speakers=m.NO_SOURCE, backend=backend, clock=clock)
    rec.start()
    try:
        assert set(backend.sources) == {'mic'}
        rec._watch(125)
        assert not any(k.startswith('system') for k in rec.problems)
        assert rec.status()['system'] is None
    finally:
        rec.stop()


def test_recorder_rejects_disabling_both_sources_before_creating_files(tmp_path):
    folder=tmp_path/'empty'
    rec=m.Recorder(folder,mic=m.NO_SOURCE,speakers=m.NO_SOURCE,backend=FakeBackend())
    with pytest.raises(m.RecorderError,match='at least one'):
        rec.start()
    assert not folder.exists()


def test_meter_only_opens_selected_sources():
    backend=FakeBackend()
    meter=m.Meter(mic=m.NO_SOURCE,backend=backend)
    meter.start()
    try:
        assert set(backend.sources)=={'system'}
        assert meter.levels()['mic'] is None and not meter.errors
    finally:
        meter.close()


def deliver(source, signal, start=0.0, latency=0.02):
    for t, _, part in chunks(source.label, signal, start=start, latency=latency):
        source.push(t, part.tobytes())


def wait_for(condition, seconds=3.0):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


def test_recorder_records_mic_left_and_computer_right(tmp_path):
    clock, backend, got = Clock(), FakeBackend(), []
    rec = m.Recorder(tmp_path / "recording", backend=backend, clock=clock, on_piece=got.append)
    rec.start()
    st = rec.status()
    assert st["recording"] and st["mic"]["device"] == "Fake mic" and st["system"]["device"] == "Fake system"
    deliver(backend.sources["mic"], array.array("h", [1000] * 3 * RATE))
    deliver(backend.sources["system"], array.array("h", [-2000] * 3 * RATE))
    clock.now = 3.1
    summary = rec.stop()
    pieces = list(rec.pieces())
    assert pieces == got == summary["files"] and len(pieces) == 1
    frames = read_frames(p.path for p in pieces)
    assert set(frames[0::2]) == {0, 1000} and frames[0::2].count(1000) == 3 * RATE
    assert set(frames[1::2]) == {0, -2000} and frames[1::2].count(-2000) == 3 * RATE
    assert not summary["recording"] and summary["error"] is None
    assert summary["mic"]["received"] == 3.0 and summary["system"]["overflows"] == 0
    assert backend.sources["mic"].closed and backend.sources["system"].closed
    assert list(rec.pieces()) == []                 # ends at once after the stop


def test_recorder_counts_overflows(tmp_path):
    clock, backend = Clock(), FakeBackend()
    rec = m.Recorder(tmp_path / "m", backend=backend, clock=clock)
    rec.start()
    backend.sources["mic"].push(0.02, bytes(320), overflow=True)
    clock.now = 1.0
    assert rec.stop()["mic"]["overflows"] == 1


def test_recorder_flags_a_mic_that_was_unplugged(tmp_path):
    clock, backend = Clock(), FakeBackend()
    rec = m.Recorder(tmp_path / "m", backend=backend, clock=clock, tick=0.01)
    rec.start()
    deliver(backend.sources["mic"], silence(1.0))
    backend.sources["mic"].alive = False
    clock.now = 2.0
    wait_for(lambda: any("stopped" in p for p in rec.status()["problems"]))
    assert "the mic stopped after 2 s" in rec.stop()["problems"][0]


def test_recorder_flags_a_mic_that_sends_nothing(tmp_path):
    clock, backend = Clock(), FakeBackend()
    rec = m.Recorder(tmp_path / "m", backend=backend, clock=clock, tick=0.01)
    rec.start()
    clock.now = 4.0
    wait_for(lambda: rec.status()["problems"])
    assert rec.stop()["problems"] == ["the mic has sent nothing for 4 s"]


def test_a_disk_error_stops_the_recording_and_says_why(tmp_path):
    clock, backend = Clock(), FakeBackend()
    rec = m.Recorder(tmp_path / "m", backend=backend, clock=clock, tick=0.01)
    rec.start()

    def full(_):
        raise OSError(28, "No space left on device")
    rec.writer.write = full
    wait_for(lambda: rec.status()["error"])
    assert list(rec.pieces()) == []                 # the generator ends
    summary = rec.stop()
    assert "No space left on device" in summary["error"] and not summary["recording"]
    assert backend.sources["mic"].closed


def test_a_missing_device_stops_the_start_and_closes_what_was_opened(tmp_path):
    backend = FakeBackend(fail="system")
    rec = m.Recorder(tmp_path / "m", backend=backend, clock=Clock())
    with pytest.raises(m.RecorderError, match="no system found"):
        rec.start()
    assert backend.sources["mic"].closed and not rec.status()["recording"]
    assert list((tmp_path / "m").iterdir()) == []


def test_a_recorder_records_once(tmp_path):
    rec = m.Recorder(tmp_path / "m", backend=FakeBackend(), clock=Clock())
    with pytest.raises(m.RecorderError):
        rec.stop()
    rec.start()
    with pytest.raises(m.RecorderError):
        rec.start()
    rec.stop()


def test_status_gives_each_channels_live_level_and_quiet_time(tmp_path):
    clock, b = Clock(), FakeBackend()
    rec = m.Recorder(tmp_path / "rec", backend=b, clock=clock)
    rec.start()
    deliver(b.sources["mic"], talk(0.5))
    clock.now = 4.0
    wait_for(lambda: rec.live[0] > 1000)
    st = rec.status()
    assert st["mic"]["live"] > 1000 and st["mic"]["quiet"] == 0.0
    assert st["system"]["live"] == 0 and st["system"]["quiet"] == 4.0      # nothing heard since the start
    rec.stop()


# ---------- the sound check ----------
def test_meter_levels_per_channel_and_closes_what_it_opened():
    b = FakeBackend()
    meter = m.Meter("Headset", "", backend=b)
    meter.start()
    assert meter.errors == {} and meter.name("mic") == "Fake mic"
    b.sources["mic"].push(0.0, talk(0.2).tobytes())
    assert meter.levels()["mic"] > 1000 and meter.levels() == {"mic": 0.0, "system": 0.0}
    meter.close()
    assert b.sources["mic"].closed and b.sources["system"].closed and not b.closed   # not its backend


def test_meter_shows_one_device_when_the_other_will_not_open():
    meter = m.Meter(backend=FakeBackend(fail="system"))
    meter.start()
    assert meter.errors == {"system": "no system found"}
    assert meter.levels() == {"mic": 0.0, "system": None} and meter.name("system") == ""
    meter.close()


# ---------- Windows devices (a made-up PyAudioWPatch) ----------
DEVICES = [
    {"index": 1, "name": "Microphone (Headset)", "maxInputChannels": 2, "maxOutputChannels": 0,
     "defaultSampleRate": 48000.0, "isLoopbackDevice": False},
    {"index": 2, "name": "Voicemeeter Out B1 (VB-Audio Voicemeeter VAIO)", "maxInputChannels": 2,
     "maxOutputChannels": 0, "defaultSampleRate": 44100.0, "isLoopbackDevice": False},
    {"index": 3, "name": "Headphones (Headset)", "maxInputChannels": 0, "maxOutputChannels": 2,
     "defaultSampleRate": 48000.0, "isLoopbackDevice": False},
    {"index": 4, "name": "Voicemeeter Input (VB-Audio Voicemeeter VAIO)", "maxInputChannels": 0,
     "maxOutputChannels": 8, "defaultSampleRate": 48000.0, "isLoopbackDevice": False},
    {"index": 5, "name": "Headphones (Headset) [Loopback]", "maxInputChannels": 2, "maxOutputChannels": 0,
     "defaultSampleRate": 48000.0, "isLoopbackDevice": True},
    {"index": 6, "name": "Voicemeeter Input (VB-Audio Voicemeeter VAIO) [Loopback]", "maxInputChannels": 8,
     "maxOutputChannels": 0, "defaultSampleRate": 48000.0, "isLoopbackDevice": True},
    {"index": 7, "name": "Speakers (No Loopback)", "maxInputChannels": 0, "maxOutputChannels": 2,
     "defaultSampleRate": 48000.0, "isLoopbackDevice": False},
]


class FakeStream:
    def __init__(self, kw):
        self.kw, self.closed = kw, False

    def is_active(self):
        return not self.closed

    def stop_stream(self):
        pass

    def close(self):
        self.closed = True


class FakePyAudio:
    def __init__(self, devices=DEVICES, default_in=1, default_out=3, bad_rates=(), wasapi=True):
        self.devices, self.default_in, self.default_out = devices, default_in, default_out
        self.bad_rates, self.wasapi = bad_rates, wasapi
        self.opened, self.terminated = [], False

    def get_host_api_info_by_type(self, kind):
        if not self.wasapi:
            raise OSError("no such host API")
        return {"index": 2, "defaultInputDevice": self.default_in, "defaultOutputDevice": self.default_out}

    def get_device_info_generator_by_host_api(self, *, host_api_index=None, host_api_type=None):
        return iter(self.devices)

    def get_wasapi_loopback_analogue_by_dict(self, info):
        for d in self.devices:
            if d["isLoopbackDevice"] and info["name"] in d["name"]:
                return d
        raise LookupError("no analogue")

    def open(self, **kw):
        if kw.get("rate") in self.bad_rates:
            raise OSError(-9997, "Invalid sample rate")
        stream = FakeStream(kw)
        self.opened.append(stream)
        return stream

    def terminate(self):
        self.terminated = True


def backend(**kw):
    pa = FakePyAudio(**kw)
    module = types.SimpleNamespace(PyAudio=lambda: pa, paWASAPI=13, paInt16=8, paInputOverflow=2, paContinue=0)
    return m.WasapiBackend(module), pa


def test_default_mic_and_its_callback():
    b, pa = backend()
    src = b.open_mic("", time.perf_counter)
    assert (src.name, src.rate, src.channels, src.notes) == ("Microphone (Headset)", 48000, 2, [])
    kw = pa.opened[0].kw
    assert (kw["input_device_index"], kw["channels"], kw["frames_per_buffer"], kw["input"]) == (1, 2, 480, True)
    assert kw["stream_callback"](b"\0" * 8, 2, {}, 2) == (None, 0)
    assert src.inbox[0][1:] == (b"\0" * 8, True)
    assert src.active()
    src.close()
    assert not src.active()


def test_mic_by_part_of_its_name():
    b, _ = backend()
    assert b.open_mic("out b1", time.perf_counter).rate == 44100


def test_a_full_name_wins_over_a_longer_one_that_contains_it():
    devices = [dict(DEVICES[0], index=8, name="Microphone (Headset) 2")] + DEVICES
    b, _ = backend(devices=devices)
    assert b.open_mic("microphone (headset)", time.perf_counter).name == "Microphone (Headset)"


def test_a_mic_that_is_not_there_falls_back_to_the_default(caplog):
    b, _ = backend()
    src = b.open_mic("usb mic", time.perf_counter)
    assert src.name == "Microphone (Headset)"
    assert src.notes == ["microphone 'usb mic' not found, recorded the default one"]
    assert "not found" in caplog.text


def test_computer_sound_comes_from_the_outputs_loopback():
    b, pa = backend()
    assert b.open_system("", time.perf_counter).name == "Headphones (Headset)"
    assert pa.opened[0].kw["input_device_index"] == 5
    src = b.open_system("voicemeeter input", time.perf_counter)
    assert (src.channels, pa.opened[1].kw["input_device_index"]) == (8, 6)


def test_an_output_without_loopback_is_an_error():
    b, _ = backend()
    with pytest.raises(m.RecorderError, match="no loopback"):
        b.open_system("No Loopback", time.perf_counter)


def test_no_mic_at_all_is_an_error():
    b, _ = backend(devices=[d for d in DEVICES if not d["maxInputChannels"] or d["isLoopbackDevice"]], default_in=-1)
    with pytest.raises(m.RecorderError, match="no microphone found"):
        b.open_mic("", time.perf_counter)


def test_another_rate_is_tried_when_the_default_will_not_open():
    b, _ = backend(bad_rates={44100})
    src = b.open_mic("B1", time.perf_counter)
    assert src.rate == 48000 and "recorded at 48000 Hz" in src.notes[0]
    b, _ = backend(bad_rates={44100, 48000})
    with pytest.raises(m.RecorderError, match="could not open 'Voicemeeter Out B1"):
        b.open_mic("B1", time.perf_counter)


def test_no_wasapi_is_an_error():
    with pytest.raises(m.RecorderError, match="WASAPI"):
        backend(wasapi=False)


def test_listing_marks_the_defaults():
    b, _ = backend()
    text = b.listing()
    assert "* Microphone (Headset)  (48000 Hz, 2 ch)" in text
    assert "* Headphones (Headset)" in text and "[Loopback]" not in text


def test_without_the_library_or_off_windows_it_says_what_to_do(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "pyaudiowpatch", None)
    with pytest.raises(m.RecorderError, match="PyAudioWPatch is not installed"):
        m.WasapiBackend()
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(m.RecorderError, match="Windows only"):
        m.WasapiBackend()


@pytest.mark.skipif(sys.platform != "win32", reason="PyAudioWPatch is for Windows")
def test_the_pinned_pyaudiowpatch_has_what_the_recorder_uses():
    lib = pytest.importorskip("pyaudiowpatch")
    for name in ("paWASAPI", "paInt16", "paInputOverflow", "paContinue"):
        assert hasattr(lib, name), name
    for name in ("get_host_api_info_by_type", "get_device_info_generator_by_host_api",
                 "get_wasapi_loopback_analogue_by_dict", "open", "terminate"):
        assert hasattr(lib.PyAudio, name), name


# ---------- the check ----------
def beep_at(seconds: float, at: float, amp: int) -> array.array:
    x = array.array("h", [random.Random(5).randint(-30, 30) for _ in range(int(seconds * RATE))])
    n = int(at * RATE)
    x[n:n + int(0.15 * RATE)] = tone(0.15, 1000, amp)
    return x


def test_beep_lag_measures_how_far_the_mic_is_behind():
    lag = m.beep_lag(beep_at(1.0, 0.24, 3000), beep_at(1.0, 0.2, 8000))
    assert lag == pytest.approx(0.04, abs=0.003)
    assert m.beep_lag(beep_at(1.0, 0.2, 0), beep_at(1.0, 0.2, 8000)) is None


def summary(**changes):
    def channel(**kw):
        base = {"device": "Dev", "rate": 48000, "channels": 2, "level": 0, "received": 60.0,
                "average": 800.0, "peak": 9000.0, "sound": 0.5, "gaps": 0, "gap_seconds": 0.0,
                "silence": 0.0, "fixes": 0, "fixed": 0.0, "ppm": 10.0, "overflows": 0}
        base.update(kw)
        return base
    s = {"recording": False, "folder": "check", "seconds": 60.0, "pieces": 1, "files": [],
         "mic": channel(), "system": channel(ppm=-20.0, gaps=2, gap_seconds=3.0), "problems": [], "error": None}
    for key, value in changes.items():
        if key in ("mic", "system"):
            s[key].update(value)
        else:
            s[key] = value
    return s


def test_report_good():
    text, good = m.report(summary(), lags=[0.012, 0.014])
    assert good and "GOOD" in text and "108 ms per hour" in text
    assert "12 ms and 14 ms after the computer" in text


@pytest.mark.parametrize("changes, words", [
    ({"mic": {"sound": 0.0, "peak": 20.0}}, "mic channel has almost no sound"),
    ({"system": {"sound": 0.01}}, "computer channel has almost no sound"),
    ({"mic": {"ppm": -90000.0}}, "delivers about 43680 Hz, not 48000 Hz"),
    ({"system": {"overflows": 3}}, "lost audio 3 times"),
    ({"mic": {"gaps": 2, "gap_seconds": 1.5}}, "the mic stopped sending audio 2 times"),
    ({"problems": ["the mic stopped after 20 s (unplugged?)"]}, "the mic stopped after 20 s"),
    ({"error": "recording stopped: disk full"}, "disk full"),
])
def test_report_check(changes, words):
    text, good = m.report(summary(**changes))
    assert not good and "CHECK" in text and words in text


def test_report_check_when_the_beeps_drift_apart():
    text, good = m.report(summary(), lags=[0.010, 0.060])
    assert not good and "+50 ms apart" in text
    text, good = m.report(summary(), lags=[None, 0.01])
    assert good and "did not hear one" in text


def test_check_end_to_end(tmp_path, capsys):
    clock, backend = Clock(), FakeBackend()
    voice = array.array("h", fakes.speech_like(20.0, 20.0))

    def sleep(seconds):
        for label, signal in (("mic", voice), ("system", talk(20.0, 3000))):
            source = backend.sources[label]
            a, b = int(clock.now * RATE), int((clock.now + seconds) * RATE)
            deliver(source, signal[a:b], start=clock.now)
        clock.now += seconds
    code = m.run_check(backend, 12, beeps=True, folder=tmp_path / "check", clock=clock, sleep=sleep)
    out = capsys.readouterr().out
    assert code == 0, out
    assert "GOOD" in out and "Fake mic" in out and "did not hear one" in out
    assert len(backend.beeps) == 2
    assert list((tmp_path / "check").glob("piece-*.wav"))


def test_check_needs_a_few_seconds(capsys):
    assert m.run_check(FakeBackend(), 3) == 2


def test_main_lists_devices(monkeypatch, capsys):
    b, pa = backend()
    monkeypatch.setattr(m, "WasapiBackend", lambda: b)
    assert m.main(["--list"]) == 0
    assert "Microphone (Headset)" in capsys.readouterr().out and pa.terminated


def test_main_off_windows_says_so(monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "linux")
    assert m.main(["--list"]) == 2
    assert "Windows only" in capsys.readouterr().err


def test_device_choices_for_the_sound_check():
    b, _ = backend()
    assert b.choices() == {"mics": ["Microphone (Headset)", "Voicemeeter Out B1 (VB-Audio Voicemeeter VAIO)"],
                           "outputs": ["Headphones (Headset)", "Voicemeeter Input (VB-Audio Voicemeeter VAIO)",
                                       "Speakers (No Loopback)"],
                           "mic": "Microphone (Headset)", "output": "Headphones (Headset)"}
    b, _ = backend(default_in=-1, default_out=4)
    assert (b.choices()["mic"], b.choices()["output"]) == ("Microphone (Headset)",
                                                           "Voicemeeter Input (VB-Audio Voicemeeter VAIO)")
