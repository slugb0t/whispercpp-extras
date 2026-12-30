# SPDX-License-Identifier: MIT
"""
dictate_recorder_web: the Recorder's web windows (Windows), a page in a pywebview window.

The local page provides the library, playback, transcripts, sound check, live view and settings.
Requests cross the existing stdin/stdout pipes as JSON. No network listener is needed.

The window runs in a process of its own. pywebview needs its process's main thread, and the tray
icon already has the app's. So the tray only starts the window's process, or asks it to come to the
front: the hotkey, the pill and the tray never wait for the window, a crash in it cannot stop
dictation, and its memory (Python, .NET and the WebView2 processes) is given back when it closes.

  WebWindow   what the tray calls: open() starts the window or brings it to the front, close()
              closes it when the app quits
  main()      the window's process: python dictate_recorder_web.py recordings.html --storage DIR

The window's process reads commands on stdin, one per line ("show"; end of input closes it), and
writes "shown" on stdout once the page is on screen, which the app logs with the time it took.
"""
from __future__ import annotations

import importlib.util
import base64
import json
import logging
import subprocess
import sys
import threading
import time
from pathlib import Path

log = logging.getLogger("dictate")

PAGES = Path(__file__).resolve().parent / "recorder_ui"
TITLE = "Recordings - Whisper dictation"
SIZE, MIN_SIZE = (1120, 720), (720, 480)     # logical pixels: pywebview scales them to the screen
CLOSE_WAIT = 2.0                             # seconds the window gets to close when the app quits


def available() -> str | None:
    """None when the web windows can open here, else why not. Imports nothing Windows-only."""
    if sys.platform != "win32":
        return "the Recorder's windows work on Windows only for now"
    if importlib.util.find_spec("webview") is None:
        return "the Recorder's windows need pywebview: run the installer again"
    return None


def allow_front():
    """The tray was just clicked, so the app may hand the front to the window. Any process, because
    in a venv python.exe starts the real interpreter as a second process, and that one owns the window."""
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.AllowSetForegroundWindow(-1)     # ASFW_ANY, until the next input


class WebWindow:
    """One page in a window of its own process. open() returns at once; a second open() while the
    window is up brings it to the front instead of opening another."""

    def __init__(self, page: str, storage: Path, icon: Path | None = None, python: str | None = None,
                 popen=subprocess.Popen, handler=None, on_closed=None):
        self.page = page
        self.storage = Path(storage)     # WebView2's profile folder
        self.icon = icon                 # an .ico for the title bar and taskbar
        from dictate_identity import launcher
        self.python = python or launcher('Recorder')
        self.popen = popen
        self.child = None
        self.lock = threading.Lock()
        self.send_lock = threading.Lock()
        self.handler = handler
        self.on_closed = on_closed

    def open(self, view=None):
        with self.lock:
            child = self.child
            allow_front()
            if child is not None and child.poll() is None:
                self.send(child, json.dumps({'show': view}) if view else "show")
                return
            args = [self.python, str(Path(__file__).resolve()), self.page, "--storage", str(self.storage)]
            if self.icon:
                args += ["--icon", str(self.icon)]
            if view:
                args += ["--view", view]
            started = time.perf_counter()
            try:
                self.child = self.popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                        errors="replace", bufsize=1, cwd=str(PAGES.parent),
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError as e:
                log.error("could not open the %s window: %s", self.page, e)
                return
            threading.Thread(target=self.read, args=(self.child, started), daemon=True,
                             name="web-window").start()

    def send(self, child, command: str):
        try:
            with self.send_lock:
                child.stdin.write(command + "\n")
                child.stdin.flush()
        except (OSError, ValueError):   # it closed in the meantime
            pass

    def read(self, child, started: float):
        """The window's output: "shown" lines, else errors for the log."""
        for line in child.stdout:
            line = line.rstrip()
            if line == "shown":
                log.info("%s window shown in %.2f s", self.page, time.perf_counter() - started)
            elif line:
                if line.startswith('{'):
                    try:
                        request = json.loads(line)
                        if isinstance(request, dict) and 'request' in request:
                            threading.Thread(target=self.reply, args=(child, request), daemon=True,
                                             name='recorder-action').start()
                            continue
                    except ValueError:
                        pass
                log.info("%s window: %s", self.page, line)
        code = child.wait()
        if code:
            log.warning("%s window ended with code %s", self.page, code)
        if self.on_closed and self.child is child:
            self.on_closed()

    def reply(self, child, request):
        try:
            if self.handler is None:
                raise ValueError('The Recorder is not connected. Restart dictate-preview.')
            result = {'ok': True, 'value': self.handler(request.get('action'), request.get('data'))}
        except Exception as e:
            log.warning('Recorder action %s failed: %s', request.get('action'), e)
            result = {'ok': False, 'error': str(e)}
        self.send(child, json.dumps({'reply': request['request'], **result}, ensure_ascii=False))

    def close(self):
        """End of input closes the window; if it hangs, it is stopped."""
        with self.lock:
            child, self.child = self.child, None
        if child is None or child.poll() is not None:
            return
        try:
            child.stdin.close()
        except OSError:
            pass
        try:
            child.wait(CLOSE_WAIT)
        except subprocess.TimeoutExpired:
            child.kill()


# ---------- the window's process ----------
def sharp():
    """Per-monitor DPI awareness (v2), as the app has, so text is drawn for each screen's scaling.
    Must come before pywebview loads: it asks for the older system-wide awareness, which then fails."""
    import ctypes
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except (AttributeError, OSError):
        pass


def bring_to_front(hwnd: int):
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.ShowWindow(hwnd, 9 if user32.IsIconic(hwnd) else 5)    # SW_RESTORE, SW_SHOW
    user32.SetForegroundWindow(hwnd)


_procs: list = []      # the window procedure below, kept alive while the window is


def follow_scaling(hwnd: int):
    """Moved to a screen with other scaling, the window takes the size Windows suggests, so the page
    keeps its layout. WinForms on .NET Framework would keep the old size in pixels, and a page made
    for 1040 pixels would get squeezed into 693 at 150%. Runs on the window's thread."""
    import ctypes
    from ctypes import wintypes
    user32, comctl32 = ctypes.windll.user32, ctypes.windll.comctl32
    lresult = ctypes.c_ssize_t
    proc_type = ctypes.WINFUNCTYPE(lresult, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                   ctypes.c_size_t, ctypes.c_size_t)
    comctl32.SetWindowSubclass.argtypes = [wintypes.HWND, proc_type, ctypes.c_size_t, ctypes.c_size_t]
    comctl32.DefSubclassProc.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    comctl32.DefSubclassProc.restype = lresult
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]

    def proc(hwnd, msg, wparam, lparam, _id, _data):
        if msg == 0x02E0:                                    # WM_DPICHANGED, lparam: the new rectangle
            r = wintypes.RECT.from_address(lparam)
            user32.SetWindowPos(hwnd, None, r.left, r.top, r.right - r.left, r.bottom - r.top,
                                0x0014)                      # SWP_NOZORDER | SWP_NOACTIVATE
        return comctl32.DefSubclassProc(hwnd, msg, wparam, lparam)

    _procs.append(proc_type(proc))
    comctl32.SetWindowSubclass(hwnd, _procs[-1], 1, 0)


class Bridge:
    """What the page may call (window.pywebview.api)."""

    def __init__(self):
        self._window = None
        self._pending = {}
        self._lock = threading.Lock()
        self._output_lock = threading.Lock()
        self._number = 0

    def _write(self, text):
        with self._output_lock:
            print(text, flush=True)

    def shown(self):
        self._write('shown')

    def call(self, action, data=None):
        if action in ('copy', 'export'):
            result = self.call('detail', {'id': (data or {}).get('id')})
            if not result.get('ok'):
                return result
            text = result['value']['text']
            if action == 'copy':
                from System import Action
                from System.Windows.Forms import Clipboard
                self._window.native.Invoke(Action(lambda: Clipboard.SetText(text)))
                return {'ok': True, 'value': {'copied': True}}
            import re
            import webview
            name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', ' ', result['value']['title']).strip('. ')[:80] or 'Recording'
            destination = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=name + '.md',
                                                         file_types=('Markdown (*.md)', 'Plain text (*.txt)'))
            if not destination:
                return {'ok': True, 'value': {'cancelled': True}}
            path = Path(destination[0] if isinstance(destination, (list, tuple)) else destination)
            if path.suffix.lower() == '.txt':
                text = re.sub(r'\*\*([^\n]+?)\*\*', r'\1', text)
                text = re.sub(r'^# ', '', text, flags=re.M)
            path.write_text(text, encoding='utf-8')
            return {'ok': True, 'value': {'saved': True}}
        with self._lock:
            self._number += 1
            number = self._number
            pending = {'event': threading.Event(), 'result': None}
            self._pending[number] = pending
        self._write(json.dumps({'request': number, 'action': action, 'data': data or {}}, ensure_ascii=False))
        try:
            if not pending['event'].wait(60):
                return {'ok': False, 'error': 'The app did not answer. Close this window and open it again.'}
            return pending['result']
        finally:
            with self._lock:
                self._pending.pop(number, None)

    def _accept(self, message):
        with self._lock:
            pending = self._pending.get(message.get('reply'))
            if pending:
                pending['result'] = message
                pending['event'].set()


def commands(window, handle: dict, stdin=None, bridge=None):
    for line in stdin or sys.stdin:
        if line.strip() == "show" and handle.get("hwnd"):
            bring_to_front(handle["hwnd"])
        elif line.startswith('{'):
            try:
                message = json.loads(line)
                if 'reply' in message and bridge:
                    bridge._accept(message)
                elif 'show' in message:
                    if handle.get('hwnd'):
                        bring_to_front(handle['hwnd'])
                    if message['show'] in ('library', 'check', 'live', 'settings', 'deleted'):
                        handle['view'] = message['show']
                        if handle.get('ready'):
                            window.evaluate_js('window.recorderNavigate(' + json.dumps(message['show']) + ')')
            except (ValueError, AttributeError):
                log.warning('Invalid recorder window message')
    window.destroy()            # end of input: the app quit or went away


def page_html(page, view='library'):
    """Inline the local script so the page needs no file or network resource permissions."""
    html = page.read_text(encoding='utf-8')
    from dictate_identity import LOGO
    brand = 'data:image/png;base64,' + base64.b64encode(LOGO.read_bytes()).decode('ascii')
    return html.replace('app-icon-data', brand).replace('/* recorder-styles */', (PAGES / 'recorder.css').read_text(encoding='utf-8')).replace(
        '/* recorder-script */', (PAGES / 'recorder_review.js').read_text(encoding='utf-8') + '\n' + (PAGES / 'recorder.js').read_text(encoding='utf-8')).replace(
        'data-start="library"', 'data-start="' + view + '"')


def main(argv=None) -> int:
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    import argparse
    ap = argparse.ArgumentParser(description="One of the Recorder's windows (the app starts it).")
    ap.add_argument("page", help="a page in recorder_ui, such as recordings.html")
    ap.add_argument("--storage", required=True, help="WebView2's profile folder")
    ap.add_argument("--icon", help="an .ico for the title bar")
    ap.add_argument("--private", action="store_true", help="a new profile each time, deleted on close")
    ap.add_argument('--view', choices=('library', 'check', 'live', 'settings', 'deleted'), default='library')
    a = ap.parse_args(argv)
    page = (PAGES / a.page).resolve()
    if page.parent != PAGES or not page.is_file():
        print(f"no such page: {a.page}", flush=True)
        return 2
    sharp()
    from dictate_identity import set_app_id
    set_app_id()
    import webview
    bridge = Bridge()
    window = webview.create_window(TITLE, html=page_html(page, a.view), width=SIZE[0], height=SIZE[1],
                                   min_size=MIN_SIZE, background_color="#FFFFFF", js_api=bridge)
    bridge._window = window
    handle: dict = {}

    def on_shown():
        from System import Action
        form = window.native
        handle["hwnd"] = hwnd = int(form.Handle.ToInt64())
        form.Invoke(Action(lambda: follow_scaling(hwnd)))

    def on_loaded():
        handle['ready'] = True
        if handle.get('view'):
            window.evaluate_js('window.recorderNavigate(' + json.dumps(handle['view']) + ')')

    window.events.shown += on_shown
    window.events.loaded += on_loaded
    threading.Thread(target=commands, args=(window, handle, None, bridge), daemon=True, name="commands").start()
    webview.start(private_mode=a.private, storage_path=a.storage,
                  icon=a.icon if a.icon and Path(a.icon).is_file() else None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
