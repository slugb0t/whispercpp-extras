"""`dictate.py toggle` and friends: the control channel to the running app."""
import os
import shutil
import socket
import sys
import tempfile
import uuid
from multiprocessing.connection import Client
from pathlib import Path

import pytest

import dictate
from fakes import FakePlatform


@pytest.fixture
def platform(tmp_path, monkeypatch):
    """A platform whose control address is private to this test."""
    if sys.platform == "win32":
        address = (rf"\\.\pipe\whisper-dictate-test-{uuid.uuid4().hex}", "AF_PIPE")
    else:
        short = Path(tempfile.mkdtemp(prefix="wd-", dir="/tmp"))      # socket paths must stay short
        address = (str(short / "control.sock"), "AF_UNIX")
    monkeypatch.setattr(dictate, "control_address", lambda p: address)
    yield FakePlatform(tmp_path)
    if sys.platform != "win32":
        shutil.rmtree(short, ignore_errors=True)


def serve(p):
    got = []
    state = {"now": "idle"}
    server = dictate.ControlServer(p, got.append, lambda: state["now"])
    return server, got, state


def test_commands_reach_the_app(platform):
    server, got, state = serve(platform)
    try:
        assert dictate.send_command(platform, "toggle") == "ok"
        assert dictate.send_command(platform, "status") == "idle"
        state["now"] = "recording"
        assert dictate.send_command(platform, "status") == "recording"
        assert dictate.send_command(platform, "cancel") == "ok"
        assert dictate.send_command(platform, "reboot") == "unknown command 'reboot'"
        assert got == ["toggle", "cancel"]
    finally:
        server.close()


def test_recorder_commands_go_to_the_recorder(platform):
    asked = []

    def record(cmd):
        asked.append(cmd)
        return "ok" if cmd == "record-start" else "not recording"
    server = dictate.ControlServer(platform, lambda cmd: None, lambda: "idle", record)
    try:
        assert dictate.send_command(platform, "record-start") == "ok"
        assert dictate.send_command(platform, "record-stop") == "not recording"
        assert asked == ["record-start", "record-stop"]
    finally:
        server.close()


def test_recorder_commands_without_a_recorder(platform):
    server, got, _ = serve(platform)
    try:
        assert dictate.send_command(platform, "record-start") == "this app has no Recorder"
        assert got == []
    finally:
        server.close()


def test_the_key_is_private(platform):
    dictate.control_key(platform)
    key = platform.app_dir / "control.key"
    assert len(key.read_bytes()) == 32
    if sys.platform != "win32":
        assert (key.stat().st_mode & 0o777) == 0o600


def test_wrong_key_is_refused_and_the_app_keeps_serving(platform):
    from multiprocessing import AuthenticationError
    server, got, _ = serve(platform)
    try:
        address, family = dictate.control_address(platform)
        with pytest.raises((AuthenticationError, EOFError, ConnectionError)):
            with Client(address, family, authkey=b"x" * 32) as c:
                c.send_bytes(b"toggle")
                c.recv_bytes()
        assert dictate.send_command(platform, "start") == "ok"
        assert got == ["start"]
    finally:
        server.close()


def test_not_running_is_a_clear_error(platform):
    with pytest.raises(SystemExit, match="not running"):
        dictate.send_command(platform, "toggle")


@pytest.mark.skipif(sys.platform == "win32", reason="Unix sockets only")
def test_socket_is_private_and_a_stale_one_is_replaced(platform):
    address, _ = dictate.control_address(platform)
    stale = socket.socket(socket.AF_UNIX)
    stale.bind(address)                     # left behind by a crash: the file exists, nobody listens
    stale.close()
    server, got, _ = serve(platform)
    try:
        assert (os.stat(address).st_mode & 0o777) == 0o600
        assert dictate.send_command(platform, "stop") == "ok"
    finally:
        server.close()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows uses a mutex for this")
def test_second_app_is_told_one_is_running(platform):
    server, _, _ = serve(platform)
    try:
        with pytest.raises(RuntimeError, match="already running"):
            serve(platform)
    finally:
        server.close()
