# SPDX-License-Identifier: MIT
"""The Recorder's web window: the tray starts it in a process of its own and gets control back at
once, a second click brings it to the front, Quit closes it, and its page loads nothing from the
network. A stand-in takes the place of the window's process, so no window opens."""
from __future__ import annotations

import io
from html.parser import HTMLParser
import json
import logging
import queue
import re
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import dictate_recorder_web as web


@pytest.mark.parametrize('web_window', [True, False])
def test_tray_activation_opens_recordings_without_stopping_capture(monkeypatch, web_window):
    import dictate

    def item(text, action, **kwargs):
        return SimpleNamespace(text=text, action=action, default=kwargs.get('default', False))

    class Menu(tuple):
        SEPARATOR = None

        def __new__(cls, *items):
            return super().__new__(cls, items)

    monkeypatch.setitem(sys.modules, 'pystray', SimpleNamespace(
        MenuItem=item, Menu=Menu, Icon=lambda name, image, title, menu: SimpleNamespace(menu=menu)))
    monkeypatch.setattr(dictate, 'ICONS', {'idle': None})
    app = SimpleNamespace(recordings=SimpleNamespace(recording=True, session=object()),
                          recorder=Mock(), recordings_window=Mock() if web_window else None,
                          preview='', p=Mock(), quit=Mock())
    tray = dictate.make_tray(app, 'hold', 'Test microphone')
    defaults = [entry for entry in tray.menu if entry is not None and entry.default]
    assert len(defaults) == 1 and defaults[0].text == 'Recordings'
    defaults[0].action()
    defaults[0].action()  # A double-click follows the same open/bring-to-front path.
    if web_window:
        assert app.recordings_window.open.call_count == 2
        app.recordings_window.open.assert_called_with('library')
    else:
        assert app.recorder.open_folder.call_count == 2
    app.recorder.stop.assert_not_called()


class Input(io.StringIO):
    def __init__(self, child):
        super().__init__()
        self.child = child

    def close(self):
        self.child.input_closed = True
        if not self.child.hang:
            self.child.exit(0)


class FakeChild:
    """The window's process: output lines go through a queue, exit() ends it."""

    def __init__(self, args, **kw):
        self.args, self.kw = args, kw
        self.pid = 4242
        self.lines: queue.SimpleQueue = queue.SimpleQueue()
        self.stdout = iter(self.lines.get, None)
        self.stdin = Input(self)
        self.returncode = None
        self.done = threading.Event()
        self.hang = self.killed = self.input_closed = False

    def say(self, line: str):
        self.lines.put(line + "\n")

    def exit(self, code: int):
        if self.returncode is None:
            self.returncode = code
            self.lines.put(None)
            self.done.set()

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if not self.done.wait(timeout):
            raise subprocess.TimeoutExpired(self.args, timeout)
        return self.returncode

    def kill(self):
        self.killed = True
        self.exit(1)


@pytest.fixture
def started():
    children = []

    def popen(args, **kw):
        children.append(FakeChild(args, **kw))
        return children[-1]
    popen.children = children
    return popen


@pytest.fixture(autouse=True)
def no_foreground_calls(monkeypatch):
    monkeypatch.setattr(web, "allow_front", lambda: None)


def window(tmp_path, popen, icon=None):
    return web.WebWindow("recordings.html", tmp_path / "webview", icon, python="python", popen=popen)


def test_open_starts_the_window_in_its_own_process(tmp_path, started):
    ww = window(tmp_path, started, icon=tmp_path / "recorder.ico")
    ww.open()
    (child,) = started.children
    assert child.args[0] == "python" and child.args[1].endswith("dictate_recorder_web.py")
    assert child.args[2:] == ["recordings.html", "--storage", str(tmp_path / "webview"),
                              "--icon", str(tmp_path / "recorder.ico")]
    assert child.kw["stdin"] == subprocess.PIPE and child.kw["stdout"] == subprocess.PIPE
    assert child.kw["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)   # no console window
    child.exit(0)


def test_a_second_click_brings_the_window_to_the_front(tmp_path, started):
    ww = window(tmp_path, started)
    ww.open()
    ww.open()
    (child,) = started.children
    assert child.stdin.getvalue() == "show\n"
    child.exit(0)                   # the user closed it: the next click opens a new one
    ww.open()
    assert len(started.children) == 2
    started.children[1].exit(0)


def test_the_log_gets_the_time_to_show_and_any_errors(tmp_path, started, caplog):
    caplog.set_level(logging.INFO, logger="dictate")
    ww = window(tmp_path, started)
    ww.open()
    child = started.children[0]
    child.say("shown")
    child.say("Traceback (most recent call last):")
    child.exit(1)
    end = time.monotonic() + 5
    while "ended with code 1" not in caplog.text and time.monotonic() < end:
        time.sleep(0.02)
    assert re.search(r"recordings\.html window shown in \d+\.\d\d s", caplog.text)
    assert "recordings.html window: Traceback" in caplog.text


def test_a_window_that_cannot_start_is_logged(tmp_path, caplog):
    def popen(args, **kw):
        raise OSError("no such file")
    ww = window(tmp_path, popen)
    ww.open()
    assert ww.child is None and "could not open the recordings.html window" in caplog.text


def test_quit_closes_the_window(tmp_path, started):
    ww = window(tmp_path, started)
    ww.close()                      # nothing open: nothing to do
    ww.open()
    child = started.children[0]
    ww.close()
    assert child.input_closed and child.returncode == 0 and not child.killed


def test_a_window_that_hangs_is_stopped(tmp_path, started, monkeypatch):
    monkeypatch.setattr(web, "CLOSE_WAIT", 0.05)
    ww = window(tmp_path, started)
    ww.open()
    child = started.children[0]
    child.hang = True
    ww.close()
    assert child.input_closed and child.killed


def test_the_window_process_follows_its_commands(monkeypatch):
    fronts = []
    monkeypatch.setattr(web, "bring_to_front", fronts.append)

    class Window:
        destroyed = 0

        def destroy(self):
            self.destroyed += 1
    w = Window()
    handle: dict = {}
    web.commands(w, handle, stdin=["show\n"])           # not on screen yet: nothing to raise
    assert fronts == [] and w.destroyed == 1           # end of input: the app went away
    handle["hwnd"] = 1234
    web.commands(w, handle, stdin=["show\n", "something else\n", "show\n"])
    assert fronts == [1234, 1234] and w.destroyed == 2


@pytest.mark.parametrize("page", ["../dictate.py", "missing.html", "recordings.html/.."])
def test_the_window_process_opens_only_its_own_pages(page, tmp_path, capsys):
    assert web.main([page, "--storage", str(tmp_path)]) == 2
    assert "no such page" in capsys.readouterr().out


def test_where_the_window_can_open(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert "Windows only" in web.available()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(web.importlib.util, "find_spec", lambda name: None)
    assert "pywebview" in web.available()


def test_pages_load_nothing_from_the_network():
    class Resources(HTMLParser):
        def handle_starttag(self, tag, attrs):
            for key, value in attrs:
                if key in ('src', 'href', 'action') and value:
                    assert value.startswith(('#', 'blob:', 'data:')), (tag, key)
    pages = sorted(web.PAGES.glob("*.html"))
    assert pages
    for page in pages:
        html = web.page_html(page)
        assert "default-src 'none'" in html, page.name
        Resources().feed(html)
        assert not re.search(r'\b(fetch|XMLHttpRequest|WebSocket)\s*\(', html), page.name
        assert not re.search(r'@import|https?://', html), page.name


def test_the_app_sets_up_the_window_and_closes_it_on_quit(tmp_path, server, monkeypatch, started):
    import dictate
    from fakes import FakePlatform
    monkeypatch.setattr(dictate, "CONFIG_DIR", tmp_path / "whisper")
    monkeypatch.setattr(dictate, "ICONS", dictate.make_icons())
    monkeypatch.setattr(web, "available", lambda: None)
    cfg = dict(dictate.DEFAULTS, hotkey="f13", slow_apps={}, url=server, api_key="", beeps=False,
               overlay=False, tray=False)
    d = dictate.Dictation(cfg, FakePlatform(tmp_path))
    d.setup_recordings_window()
    ww = d.recordings_window
    from dictate_identity import ICON
    assert ICON.is_file() and ww.icon == ICON
    assert ww.storage == tmp_path / "webview"
    ww.popen = started
    ww.open()
    d.p.quit = lambda icon: None
    d.quit()
    assert started.children[0].input_closed


def test_no_window_without_pywebview(tmp_path, server, monkeypatch):
    import dictate
    from fakes import FakePlatform
    monkeypatch.setattr(dictate, "CONFIG_DIR", tmp_path / "whisper")
    monkeypatch.setattr(web, "available", lambda: "the Recorder's windows need pywebview: run the installer again")
    cfg = dict(dictate.DEFAULTS, hotkey="f13", slow_apps={}, url=server, api_key="", beeps=False,
               overlay=False, tray=False)
    d = dictate.Dictation(cfg, FakePlatform(tmp_path))
    d.setup_recordings_window()
    assert d.recordings_window is None


def test_bridge_matches_a_reply_to_its_waiting_request(capsys):
    bridge=web.Bridge()
    result=[]
    worker=threading.Thread(target=lambda:result.append(bridge.call('list',{'deleted':True})))
    worker.start()
    until=time.monotonic()+2
    while not bridge._pending and time.monotonic()<until:time.sleep(.001)
    bridge._accept({'reply':1,'ok':True,'value':{'recordings':[]}})
    worker.join(2)
    assert result==[{'reply':1,'ok':True,'value':{'recordings':[]}}]
    request=json.loads(capsys.readouterr().out)
    assert request['action']=='list' and request['data']=={'deleted':True}
    assert not bridge._pending


def test_parent_dispatches_requests_without_logging_transcript_payloads(tmp_path, started, caplog):
    ww=window(tmp_path,started)
    ww.handler=lambda action,data:{'title':'private words'}
    ww.open()
    child=started.children[0]
    child.say(json.dumps({'request':9,'action':'detail','data':{'id':'saved'}}))
    until=time.monotonic()+2
    while 'private words' not in child.stdin.getvalue() and time.monotonic()<until:time.sleep(.001)
    child.exit(0)
    reply=json.loads(child.stdin.getvalue())
    assert reply['reply']==9 and reply['value']['title']=='private words'
    assert 'private words' not in caplog.text


def test_local_script_is_inlined_without_network_permissions():
    html=web.page_html(web.PAGES/'recordings.html','check')
    assert 'data-start="check"' in html and 'window.recorderNavigate' in html
    assert '/* recorder-script */' not in html
    assert "media-src blob: data:" in html and "default-src 'none'" in html
