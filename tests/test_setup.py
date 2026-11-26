"""The "setup" and "check" commands: addresses, questions, the saved key and its permissions, and
what the check says for each kind of failure."""
import json
import os
import ssl
import subprocess
import sys
import urllib.error

import pytest

import dictate
import dictate_setup as ds
from fakes import ROOT

KEY = "goodkey-0123456789abcdef0123456789"
STATUS = json.dumps({
    "Self": {"HostName": "laptop", "DNSName": "laptop.tail-test.ts.net."},
    "Peer": {"k1": {"HostName": "whisper", "DNSName": "whisper.tail-test.ts.net."},
             "k2": {"HostName": "Big-PC", "DNSName": "big-pc.tail-test.ts.net."}},
})


def lookup(name):
    return ds.tailscale_name(name, status=lambda: STATUS)


@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(dictate, "CONFIG_DIR", tmp_path / "whisper")
    monkeypatch.delenv("WHISPER_URL", raising=False)
    monkeypatch.delenv("WHISPER_API_KEY", raising=False)
    monkeypatch.delenv("MOCK_API_KEY", raising=False)
    return tmp_path / "whisper"


def answers(*items):
    """A stand-in for input() or getpass() that gives these answers in turn."""
    it = iter(items)
    return lambda prompt="": next(it)


def run_setup(argv, **kw):
    kw.setdefault("interactive", False)
    kw.setdefault("lookup", lookup)
    kw.setdefault("local", lambda: False)
    return ds.setup(argv, dictate, **kw)


# ---------- addresses ----------
@pytest.mark.parametrize("typed, url, expanded", [
    ("localhost", "http://localhost:8080/v1/audio/transcriptions", None),
    ("127.0.0.1:18080", "http://127.0.0.1:18080/v1/audio/transcriptions", None),
    ("192.168.1.20:8080", "http://192.168.1.20:8080/v1/audio/transcriptions", None),
    ("192.168.1.20", "https://192.168.1.20/v1/audio/transcriptions", None),
    ("  name.tailnet.ts.net  ", "https://name.tailnet.ts.net/v1/audio/transcriptions", None),
    ("whisper", "https://whisper.tail-test.ts.net/v1/audio/transcriptions", "whisper.tail-test.ts.net"),
    ("big-pc", "https://big-pc.tail-test.ts.net/v1/audio/transcriptions", "big-pc.tail-test.ts.net"),
    ("whisper:8080", "http://whisper.tail-test.ts.net:8080/v1/audio/transcriptions", "whisper.tail-test.ts.net"),
    ("nosuch", "https://nosuch/v1/audio/transcriptions", None),
    ("https://host.example/", "https://host.example/v1/audio/transcriptions", None),
    ("https://host.example/custom/path", "https://host.example/custom/path", None),
    ("http://whisper:9000/v1/audio/transcriptions", "http://whisper:9000/v1/audio/transcriptions", None),
])
def test_server_url(typed, url, expanded):
    assert ds.server_url(typed, lookup) == (url, expanded)


def test_tailscale_name():
    assert lookup("WHISPER") == "whisper.tail-test.ts.net"
    assert lookup("Big-PC") == "big-pc.tail-test.ts.net"       # by machine name too
    assert lookup("laptop") == "laptop.tail-test.ts.net"        # this computer
    assert lookup("nosuch") is None
    assert ds.tailscale_name("whisper", status=lambda: None) is None      # no Tailscale
    assert ds.tailscale_name("whisper", status=lambda: "not json") is None


# ---------- setup ----------
def test_setup_with_options(config_dir, server, tmp_path, capsys):
    key_file = tmp_path / "key.txt"
    key_file.write_text("\ufeff" + KEY + "\r\n", encoding="utf-8")    # a BOM and CRLF, as Notepad may save it
    assert run_setup(["--url", server, "--api-key-file", str(key_file)]) == 0
    assert (config_dir / "url").read_text() == server + "\n"
    assert (config_dir / "api_key").read_text() == KEY + "\n"
    out = capsys.readouterr()
    assert f"({len(KEY)} characters, only you can read it)" in out.out and "OK: the server answered" in out.out
    assert KEY not in out.out + out.err


def test_setup_questions_and_help(config_dir, server, capsys):
    ask = answers("", "?", server)                 # Enter with nothing saved, help, then the address
    secret = answers("?", "")                      # help, then no key
    assert run_setup([], interactive=True, ask=ask, ask_secret=secret) == 0
    out = capsys.readouterr()
    assert out.out.count("Where to find the server address") == 2     # first run, then "?"
    assert "an address is needed" in out.err
    assert out.out.count("Where to find the API key") == 1            # http://: only on "?"
    assert "==> No API key" in out.out
    assert (config_dir / "url").read_text() == server + "\n"


def test_setup_key_help_first_time_for_https(config_dir, monkeypatch, capsys):
    monkeypatch.setattr(ds, "check", lambda d: 0)
    run_setup([], interactive=True, ask=answers("whisper"), ask_secret=answers(KEY))
    out = capsys.readouterr().out
    assert "Tailscale machine whisper is whisper.tail-test.ts.net" in out
    assert out.count("Where to find the API key") == 1
    assert (config_dir / "api_key").read_text() == KEY + "\n"


def test_setup_keeps_saved_values(config_dir, server, capsys):
    config_dir.mkdir()
    (config_dir / "url").write_text(server + "\n")
    ds.save_private(config_dir / "api_key", KEY + "\n")
    asked = []
    ask = lambda prompt: asked.append(prompt) or ""
    assert run_setup([], interactive=True, ask=ask, ask_secret=answers("")) == 0
    assert f"[Enter keeps {server}]" in asked[0]
    out = capsys.readouterr().out
    assert "Where to find" not in out                       # no help when things are saved
    assert "Keeping the saved API key" in out
    assert (config_dir / "api_key").read_text() == KEY + "\n"


def test_keep_saved_asks_nothing_on_a_rerun(config_dir, server, monkeypatch, capsys):
    """What the installers pass: a re-run (an update) only checks the server."""
    monkeypatch.setenv("MOCK_API_KEY", KEY)
    save(config_dir, server, KEY)
    def no_questions(prompt=""):
        raise AssertionError(f"asked: {prompt}")
    assert run_setup(["--keep-saved"], interactive=True, ask=no_questions, ask_secret=no_questions) == 0
    out = capsys.readouterr().out
    assert "Keeping the saved address and key" in out and "OK: the server answered" in out
    assert (config_dir / "url").read_text() == server + "\n"
    assert (config_dir / "api_key").read_text() == KEY + "\n"


def test_keep_saved_still_asks_on_a_first_install(config_dir, server):
    assert run_setup(["--keep-saved"], interactive=True, ask=answers(server), ask_secret=answers("")) == 0
    assert (config_dir / "url").read_text() == server + "\n"


def test_keep_saved_gives_way_to_a_new_address(config_dir, server, capsys):
    save(config_dir, "http://127.0.0.1:9/v1/audio/transcriptions")
    assert run_setup(["--keep-saved", "--url", server]) == 0
    assert (config_dir / "url").read_text() == server + "\n"
    assert "Keeping the saved address" not in capsys.readouterr().out


def test_setup_finds_a_local_server(config_dir, monkeypatch):
    monkeypatch.setattr(ds, "check", lambda d: 0)
    asked = []
    ask = lambda prompt: asked.append(prompt) or ""
    run_setup([], interactive=True, ask=ask, ask_secret=answers(""), local=lambda: True)
    assert "[Enter uses the server found on this computer]" in asked[0]
    assert (config_dir / "url").read_text() == ds.LOCAL_URL + "\n"


def test_setup_without_a_terminal(config_dir, capsys):
    assert run_setup([]) == 2                                          # nothing saved, nothing given
    assert "give one with --url" in capsys.readouterr().err
    assert run_setup(["--url", "localhost", "--api-key-file", "nope.txt"]) == 2
    assert "API key file not found" in capsys.readouterr().err


def test_no_api_key_removes_the_saved_one(config_dir, server):
    ds.save_private(config_dir / "api_key", KEY + "\n")
    assert run_setup(["--url", server, "--no-api-key"]) == 0
    assert not (config_dir / "api_key").exists()


def test_main_stops_cleanly(monkeypatch, capsys):
    def interrupted(*a, **k):
        raise KeyboardInterrupt
    monkeypatch.setattr(ds, "setup", interrupted)
    assert ds.main(["setup"], dictate) == 2
    assert "stopped" in capsys.readouterr().err
    assert ds.main(["check", "extra"], dictate) == 2


# ---------- the key file ----------
def test_key_file_only_for_you(tmp_path):
    f = tmp_path / "sub" / "api_key"
    f.parent.mkdir()
    f.write_text("old\n")
    if sys.platform != "win32":
        os.chmod(f, 0o644)                                 # an older file that others could read
    ds.save_private(f, KEY + "\n")
    assert f.read_text() == KEY + "\n"
    if sys.platform == "win32":
        out = subprocess.run(["icacls", str(f)], capture_output=True, text=True, errors="replace").stdout
        entries = [line for line in out.splitlines() if ":(" in line]
        assert len(entries) == 1, out                      # one entry: you
        assert "(F)" in entries[0] and "(I)" not in entries[0], out
    else:
        assert f.stat().st_mode & 0o777 == 0o600


# ---------- check ----------
def save(config_dir, url, key=None):
    config_dir.mkdir(exist_ok=True)
    (config_dir / "url").write_text(url + "\n")
    if key:
        ds.save_private(config_dir / "api_key", key + "\n")


def test_check_ok(config_dir, server, monkeypatch, capsys):
    monkeypatch.setenv("MOCK_API_KEY", KEY)
    save(config_dir, server, KEY)
    assert ds.check(dictate) == 0
    out = capsys.readouterr()
    assert f"API key: saved, {len(KEY)} characters" in out.out and "OK: the server answered" in out.out
    assert KEY not in out.out + out.err


@pytest.mark.parametrize("saved_key, says", [
    ("wrong-key", "the server refused the API key (401)"),
    (None, "the server needs an API key (401)"),
])
def test_check_key_problems(config_dir, server, monkeypatch, capsys, saved_key, says):
    monkeypatch.setenv("MOCK_API_KEY", KEY)
    save(config_dir, server, saved_key)
    assert ds.check(dictate) == 1
    assert says in capsys.readouterr().err


def test_check_unreachable(config_dir, capsys):
    save(config_dir, "http://127.0.0.1:9/v1/audio/transcriptions")
    assert ds.check(dictate) == 1
    assert "could not reach the server" in capsys.readouterr().err


@pytest.mark.parametrize("message, says", [
    ("certificate verify failed: Hostname mismatch, certificate is not valid for 'whisper'.",
     "certificate is for another name"),
    ("certificate verify failed: unable to get local issuer certificate", "does not trust the server's certificate"),
])
def test_check_certificates(config_dir, monkeypatch, capsys, message, says):
    def fails(*a, **k):
        raise urllib.error.URLError(ssl.SSLCertVerificationError(1, f"[SSL: CERTIFICATE_VERIFY_FAILED] {message}"))
    monkeypatch.setattr(ds, "probe_health", fails)
    save(config_dir, "https://whisper.tail-test.ts.net/v1/audio/transcriptions")
    assert ds.check(dictate) == 1
    assert says in capsys.readouterr().err


@pytest.mark.parametrize("saved_key, says", [
    (None, "the server needs an API key (401)"),
    (KEY, "could not reach the server"),
])
def test_check_key_decided_before_the_upload(config_dir, server, monkeypatch, capsys, saved_key, says):
    """A proxy may close the connection while an upload without the right key is still arriving, so
    the 401 never arrives. The health check, without an upload, gets it."""
    def reset(*a, **k):
        raise ConnectionResetError(10054, "An existing connection was forcibly closed by the remote host")
    monkeypatch.setattr(dictate, "transcribe", reset)
    monkeypatch.setenv("MOCK_API_KEY", KEY)
    save(config_dir, server, saved_key)
    assert ds.check(dictate) == 1
    assert says in capsys.readouterr().err


@pytest.mark.parametrize("url, health", [
    ("http://127.0.0.1:8080/v1/audio/transcriptions", "http://127.0.0.1:8080/v1/health"),
    ("https://host.example/whisper/v1/audio/transcriptions", "https://host.example/whisper/v1/health"),
    ("https://host.example/custom", "https://host.example/v1/health"),
])
def test_health_url(url, health):
    assert ds.health_url(url) == health


def test_check_nothing_saved_and_environment(config_dir, server, monkeypatch, capsys):
    assert ds.check(dictate) == 1
    assert "no server address saved" in capsys.readouterr().err
    monkeypatch.setenv("WHISPER_URL", server)
    assert ds.check(dictate) == 0
    assert "WHISPER_URL is set in your environment" in capsys.readouterr().err


def test_check_runs_without_a_desktop(server, tmp_path):
    """`python dictate.py check` answers before the app looks for a desktop (over SSH, say)."""
    (tmp_path / "whisper").mkdir()
    (tmp_path / "whisper" / "url").write_text(server + "\n")
    env = {k: v for k, v in os.environ.items()
           if k not in ("DISPLAY", "WAYLAND_DISPLAY", "WHISPER_URL", "WHISPER_API_KEY", "MOCK_API_KEY")}
    env["XDG_CONFIG_HOME"] = str(tmp_path)
    r = subprocess.run([sys.executable, str(ROOT / "dictate" / "dictate.py"), "check"], env=env,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "OK: the server answered" in r.stdout
