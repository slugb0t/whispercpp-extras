# SPDX-License-Identifier: MIT
"""Windows process identity and shared packaged app assets."""
import json
from pathlib import Path
import subprocess
import sys
import venv

import pytest
from PIL import Image

from dictate_identity import ICON, LOGO, launcher


def test_app_icon_includes_transparency_and_windows_sizes():
    with Image.open(LOGO) as logo:
        assert logo.mode == 'RGBA' and logo.getextrema()[3][0] == 0
    with Image.open(ICON) as icon:
        assert {(16,16),(32,32),(48,48),(256,256)} <= icon.ico.sizes()


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows process hosts')
@pytest.mark.parametrize('role', ['Dictation', 'Recorder'])
def test_named_host_uses_the_same_environment_without_a_python_redirector(role, tmp_path, monkeypatch):
    # Its own venv, so the test does not depend on how pytest itself was installed.
    venv.create(tmp_path / 'venv')
    monkeypatch.setattr(sys, 'prefix', str(tmp_path / 'venv'))
    executable = launcher(role)
    assert Path(executable).name == f'Whisper{role}.exe'
    result = subprocess.run([executable, '-c',
        'import json,sys;print(json.dumps({"executable":sys.executable,"prefix":sys.prefix}))'],
        capture_output=True, text=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
    assert result.returncode == 0, result.stderr
    identity = json.loads(result.stdout)
    assert Path(identity['executable']) == Path(executable)
    assert Path(identity['prefix']) == Path(sys.prefix)


def test_without_a_venv_the_app_runs_as_plain_python(monkeypatch):
    monkeypatch.setattr(sys, 'prefix', sys.base_prefix)
    assert launcher() == sys.executable
