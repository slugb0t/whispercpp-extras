"""The beeps: made once as WAV files, quiet enough, no click at the end."""
import wave

import dictate_sounds as s


def test_every_sound_renders():
    for name, notes in s.SOUNDS.items():
        pcm = s.render(notes, 0.5)
        assert len(pcm) > s.RATE * 0.1, name
        peak = max(abs(x) for x in pcm)
        assert 0.15 * 32767 < peak <= 0.18 * 32767, name      # 0.35 x volume
        assert pcm[-1] == 0, name


def test_files_are_written(tmp_path):
    sounds = s.Sounds(tmp_path / "sounds", on=True, volume=0.5)
    assert sorted(p.name for p in (tmp_path / "sounds").iterdir()) == sorted(f"{n}.wav" for n in s.SOUNDS)
    with wave.open(str(sounds.files["start"])) as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (44100, 1, 2)


def test_off_means_nothing(tmp_path):
    sounds = s.Sounds(tmp_path / "sounds", on=False)
    sounds("start")
    assert not (tmp_path / "sounds").exists()
