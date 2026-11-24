"""Shared pytest setup: dictate/ on the import path, a stand-in server, and a stand-in for
sounddevice so the tests need no audio devices (or PortAudio) at all."""
from __future__ import annotations

import sys
import types

import pytest

import fakes  # noqa: F401  (puts dictate/ on the path)
import mock_whisper


@pytest.fixture(autouse=True)
def no_audio_library(monkeypatch):
    sd = types.SimpleNamespace(PortAudioError=OSError, query_devices=lambda *a, **k: [],
                               default=types.SimpleNamespace(device=(None, None)))
    monkeypatch.setitem(sys.modules, "sounddevice", sd)


@pytest.fixture(scope="session")
def server():
    """tests/mock_whisper.py on a free local port. Yields its transcription URL."""
    srv, url = mock_whisper.serve(0)
    yield url
    srv.shutdown()


@pytest.fixture
def requests():
    """The requests the stand-in server got during one test."""
    mock_whisper.Handler.requests.clear()
    return mock_whisper.Handler.requests
