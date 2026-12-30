# SPDX-License-Identifier: MIT
"""Shared app assets and locally built Windows process hosts. No downloaded runtime."""
from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

ASSETS = Path(__file__).resolve().parent / 'assets'
ICON = ASSETS / 'whisper-dictation.ico'
LOGO = ASSETS / 'whisper-dictation.png'
APP_ID = 'WhisperExtras.Dictation'
log = logging.getLogger('dictate')


def set_app_id():
    if sys.platform == 'win32':
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)


def launcher(role='Dictation'):
    """Build a small, named host inside this venv, keeping the interpreter and packages intact."""
    if sys.platform != 'win32' or sys.prefix == sys.base_prefix:
        return sys.executable
    if role not in ('Dictation', 'Recorder'):
        raise ValueError('Unknown Whisper process role.')
    source = Path(__file__).resolve().parent / 'windows' / 'WhisperLauncher.cs'
    target = Path(sys.prefix) / 'Scripts' / f'Whisper{role}.exe'
    stamp = target.with_suffix('.sha256')
    fingerprint = hashlib.sha256(source.read_bytes() + ICON.read_bytes() + role.encode()).hexdigest()
    if target.is_file() and stamp.is_file() and stamp.read_text() == fingerprint:
        return str(target)
    framework = 'Framework64' if struct.calcsize('P') == 8 else 'Framework'
    compiler = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Microsoft.NET' / framework / 'v4.0.30319' / 'csc.exe'
    if not compiler.is_file():
        log.warning('Named Windows hosts unavailable: .NET Framework compiler not found')
        return sys.executable
    try:
        with tempfile.TemporaryDirectory(prefix='whisper-host-') as temporary:
            temporary = Path(temporary)
            info = temporary / 'Identity.cs'
            info.write_text('using System.Reflection;\n'
                            f'[assembly: AssemblyTitle("Whisper {role}")]\n'
                            f'[assembly: AssemblyDescription("Whisper {role}")]\n'
                            '[assembly: AssemblyProduct("Whisper Dictation")]\n', encoding='utf-8')
            output = temporary / target.name
            result = subprocess.run([str(compiler), '/nologo', '/target:winexe',
                                     '/platform:x64' if struct.calcsize('P') == 8 else '/platform:x86',
                                     f'/win32icon:{ICON}', f'/out:{output}', str(source), str(info)],
                                    capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW)
            if result.returncode:
                raise OSError(result.stdout.strip() or result.stderr.strip())
            target.write_bytes(output.read_bytes())
            stamp.write_text(fingerprint)
        return str(target)
    except OSError as error:
        log.warning('Could not prepare named Windows host: %s', error)
        return sys.executable


def relaunch():
    if sys.platform != 'win32' or Path(sys.executable).stem == 'WhisperDictation':
        return False
    executable = launcher()
    if executable == sys.executable:
        return False
    subprocess.Popen([executable, str(Path(__file__).with_name('dictate.py'))],
                     cwd=str(Path(__file__).parent), creationflags=subprocess.CREATE_NO_WINDOW)
    return True


if __name__ == '__main__':
    print(launcher())
    print(launcher('Recorder'))
