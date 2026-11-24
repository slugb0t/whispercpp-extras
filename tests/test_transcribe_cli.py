"""cli/transcribe (bash + curl) against the stand-in server."""
import os
import shutil
import subprocess
import sys

import pytest

import dictate
import fakes
import mock_whisper

BASH = shutil.which("bash")
if sys.platform == "win32" and BASH and "git" not in BASH.lower():
    BASH = None                    # C:\Windows\System32\bash.exe is WSL, not Git Bash
pytestmark = pytest.mark.skipif(not (BASH and shutil.which("curl")), reason="needs bash and curl")
SCRIPT = str(fakes.ROOT / "cli" / "transcribe")


def run(args, tmp_path, stdin=None, **env):
    full = {k: v for k, v in os.environ.items() if k not in ("WHISPER_URL", "WHISPER_API_KEY")}
    full.update(XDG_CONFIG_HOME=str(tmp_path / "config"), **env)
    return subprocess.run([BASH, SCRIPT, *args], stdin=stdin, capture_output=True, text=True, env=full,
                          timeout=60)


@pytest.fixture
def clip(tmp_path):
    f = tmp_path / "memo.wav"
    f.write_bytes(dictate.to_wav(b"\0\0" * 40000))       # 2.5 s
    return f


def test_prints_the_text(server, clip, tmp_path):
    r = run([str(clip)], tmp_path, WHISPER_URL=server)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == mock_whisper.transcript(2.5)


def test_saves_next_to_the_file(server, clip, tmp_path):
    r = run(["-s", "-f", "srt", str(clip)], tmp_path, WHISPER_URL=server)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "memo.wav.srt").read_text().strip() == mock_whisper.transcript(2.5)


def test_reads_stdin(server, clip, tmp_path):
    with open(clip, "rb") as f:
        r = run(["-"], tmp_path, stdin=f, WHISPER_URL=server)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == mock_whisper.transcript(2.5)


def test_api_key_from_the_config_file(server, clip, tmp_path, requests, monkeypatch):
    monkeypatch.setenv("MOCK_API_KEY", "s3cret")
    conf = tmp_path / "config" / "whisper"
    conf.mkdir(parents=True)
    (conf / "url").write_text(server + "\n")
    assert run([str(clip)], tmp_path).returncode == 1           # no key yet: refused
    (conf / "api_key").write_text("s3cret\n")
    r = run([str(clip)], tmp_path)
    assert r.returncode == 0, r.stderr
    assert requests[-1]["auth"] == "Bearer s3cret"


def test_warns_when_the_key_would_go_over_plain_http(clip, tmp_path):
    remote = "http://whisper.invalid:9/v1/audio/transcriptions"     # never resolves
    assert "unencrypted" not in run([str(clip)], tmp_path, WHISPER_URL=remote).stderr
    r = run([str(clip)], tmp_path, WHISPER_URL=remote, WHISPER_API_KEY="k")
    assert r.returncode == 1 and "unencrypted" in r.stderr
    r = run([str(clip)], tmp_path, WHISPER_URL="http://127.0.0.1:9/v1/audio/transcriptions", WHISPER_API_KEY="k")
    assert "unencrypted" not in r.stderr


def test_missing_file_and_no_server(tmp_path):
    r = run([str(tmp_path / "nope.wav")], tmp_path, WHISPER_URL="http://127.0.0.1:9/")
    assert r.returncode == 1 and "no such file" in r.stderr
    r = run(["x.wav"], tmp_path)
    assert r.returncode == 2 and "WHISPER_URL" in r.stderr
