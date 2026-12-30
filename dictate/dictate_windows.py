"""
dictate_windows: the Windows parts of dictation.

  Keys     types and corrects text with SendInput: Unicode key presses (any keyboard layout,
           never Enter), one SendInput call per edit, which Windows inserts as one block
  Hotkey   low-level keyboard hook (pynput) that hides the hotkey from other programs
  Display  the on-screen pill: a layered window (per-pixel alpha) that never takes focus and
           lets clicks pass through, with its own thread and message loop; it goes back on
           top of all other windows each time it appears
"""
from __future__ import annotations

import ctypes
import itertools
import logging
import os
import subprocess
import threading
from ctypes import wintypes as wt
from pathlib import Path

from dictate_overlay import MARGIN, SIZE, bgra_premultiplied

log = logging.getLogger("dictate")

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
try:
    shcore = ctypes.WinDLL("shcore")
except OSError:
    shcore = None

ULONG_PTR = ctypes.c_size_t
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


# ---------- structures ----------
class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):     # only here so the union has the right size
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE),
                ("hIcon", wt.HICON), ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH),
                ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]


def _sig(fn, res, *args):
    fn.restype, fn.argtypes = res, args


_sig(user32.SendInput, wt.UINT, wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
_sig(user32.GetForegroundWindow, wt.HWND)
_sig(user32.GetWindowThreadProcessId, wt.DWORD, wt.HWND, ctypes.POINTER(wt.DWORD))
_sig(user32.GetAsyncKeyState, ctypes.c_short, ctypes.c_int)
_sig(user32.MapVirtualKeyW, wt.UINT, wt.UINT, wt.UINT)
_sig(user32.DefWindowProcW, LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_sig(user32.RegisterClassExW, wt.ATOM, ctypes.POINTER(WNDCLASSEXW))
_sig(user32.CreateWindowExW, wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
     ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID)
_sig(user32.GetMessageW, wt.BOOL, ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
_sig(user32.TranslateMessage, wt.BOOL, ctypes.POINTER(wt.MSG))
_sig(user32.DispatchMessageW, LRESULT, ctypes.POINTER(wt.MSG))
_sig(user32.PostMessageW, wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_sig(user32.SetTimer, ctypes.c_size_t, wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p)
_sig(user32.KillTimer, wt.BOOL, wt.HWND, ctypes.c_size_t)
_sig(user32.ShowWindow, wt.BOOL, wt.HWND, ctypes.c_int)
_sig(user32.SetWindowPos, wt.BOOL, wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT)
_sig(user32.UpdateLayeredWindow, wt.BOOL, wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT), ctypes.POINTER(wt.SIZE),
     wt.HDC, ctypes.POINTER(wt.POINT), wt.COLORREF, ctypes.POINTER(BLENDFUNCTION), wt.DWORD)
_sig(user32.GetDC, wt.HDC, wt.HWND)
_sig(user32.ReleaseDC, ctypes.c_int, wt.HWND, wt.HDC)
_sig(user32.MonitorFromWindow, wt.HMONITOR, wt.HWND, wt.DWORD)
_sig(user32.GetMonitorInfoW, wt.BOOL, wt.HMONITOR, ctypes.POINTER(MONITORINFO))
_sig(gdi32.CreateCompatibleDC, wt.HDC, wt.HDC)
_sig(gdi32.CreateDIBSection, wt.HBITMAP, wt.HDC, ctypes.POINTER(BITMAPINFOHEADER), wt.UINT,
     ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD)
_sig(gdi32.SelectObject, wt.HGDIOBJ, wt.HDC, wt.HGDIOBJ)
_sig(gdi32.DeleteObject, wt.BOOL, wt.HGDIOBJ)
_sig(gdi32.DeleteDC, wt.BOOL, wt.HDC)
_sig(kernel32.GetModuleHandleW, wt.HMODULE, wt.LPCWSTR)
_sig(kernel32.OpenProcess, wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
_sig(kernel32.QueryFullProcessImageNameW, wt.BOOL, wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD))
_sig(kernel32.CloseHandle, wt.BOOL, wt.HANDLE)
_sig(kernel32.CreateMutexW, wt.HANDLE, ctypes.c_void_p, wt.BOOL, wt.LPCWSTR)
if shcore:
    _sig(shcore.GetDpiForMonitor, ctypes.c_long, wt.HMONITOR, ctypes.c_int, ctypes.POINTER(wt.UINT),
         ctypes.POINTER(wt.UINT))

INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x0001, 0x0002, 0x0004
VK_BACK = 0x08
HELD_MODIFIERS = (0x11, 0x12, 0x5B, 0x5C)     # Ctrl, Alt, left / right Windows key
WM_KEYDOWN, WM_SYSKEYDOWN = 0x100, 0x104
LLKHF_EXTENDED, LLKHF_LOWER_IL_INJECTED, LLKHF_INJECTED = 0x01, 0x02, 0x10

WS_POPUP = 0x80000000
WS_EX = 0x00080000 | 0x00000020 | 0x00000008 | 0x00000080 | 0x08000000  # layered, click-through, topmost, no taskbar, no focus
WM_APP, WM_TIMER, WM_MOUSEACTIVATE, MA_NOACTIVATE = 0x8000, 0x0113, 0x0021, 3
SW_HIDE = 0
HWND_TOPMOST = wt.HWND(-1)
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x0001, 0x0002, 0x0010, 0x0040
ULW_ALPHA, AC_SRC_ALPHA = 2, 1


# ---------- typing ----------
def key(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    event = INPUT(type=INPUT_KEYBOARD)
    event.u.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return event


def send(events: list[INPUT]) -> int:
    if not events:
        return 0
    return user32.SendInput(len(events), (INPUT * len(events))(*events), ctypes.sizeof(INPUT))


def edit_events(backspaces: int, text: str) -> list[INPUT]:
    scan = user32.MapVirtualKeyW(VK_BACK, 0)
    events = []
    for _ in range(backspaces):
        events += [key(VK_BACK, scan), key(VK_BACK, scan, KEYEVENTF_KEYUP)]
    raw = text.encode("utf-16-le")
    for j in range(0, len(raw), 2):
        unit = int.from_bytes(raw[j:j + 2], "little")
        events += [key(0, unit, KEYEVENTF_UNICODE), key(0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)]
    return events


class Keys:
    can_type = True

    def foreground(self) -> int:
        return user32.GetForegroundWindow() or 0

    def app_name(self, hwnd) -> str:
        """Program file name of a window, lower case ("windowsterminal.exe"), or "" if unknown."""
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        handle = kernel32.OpenProcess(0x1000, False, pid.value)     # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(32768)
            size = wt.DWORD(len(buf))
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value).lower()
            return ""
        finally:
            kernel32.CloseHandle(handle)

    def modifiers_down(self) -> bool:
        """Ctrl, Alt or Windows key physically held: typed letters would turn into shortcuts.
        The hotkey itself is swallowed by the hook, so Windows does not count it as held."""
        return any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in HELD_MODIFIERS)

    def send_edit(self, back: int, text: str):
        send(edit_events(back, text))


# ---------- hotkey ----------
class Hotkey:
    """Runs inside Windows' low-level keyboard hook, so it only flips flags and queues events:
    Windows drops a hook that is slow. The hotkey is swallowed (other programs never see it),
    so letters typed while it is held do not turn into Ctrl+letter shortcuts."""

    blocks_live = False

    def __init__(self, name: str, emit):
        from pynput import keyboard
        k = getattr(keyboard.Key, name, None)
        if k is None:
            raise ValueError(f"unknown hotkey {name!r}")
        self.vk = k.value.vk
        self.emit = emit
        self.held = self.combo = False
        self.scan = self.ext = 0
        self.listener = keyboard.Listener(win32_event_filter=self._hook)

    def start(self):
        self.listener.start()

    def stop(self):
        self.listener.stop()

    def _hook(self, msg, data):
        if data.flags & (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED):
            return True                   # typed by this program (or another tool): leave alone
        down = msg in (WM_KEYDOWN, WM_SYSKEYDOWN)
        if data.vkCode == self.vk:
            if down and not self.held:
                self.held, self.combo = True, False
                self.scan, self.ext = data.scanCode, data.flags & LLKHF_EXTENDED
                self.emit("down")
            elif not down and self.held:
                self.held = False
                if not self.combo:
                    self.emit("up")
            if self.combo:
                return True               # in use as a normal key (Right Ctrl + C): let it through
            self.listener.suppress_event()
        elif down and self.held and not self.combo:
            # another key while holding: a shortcut, not dictation. Cancel the dictation and send
            # the hotkey and this key on, so the window still gets the shortcut.
            self.combo = True
            self.emit("cancel")
            send([key(self.vk, self.scan, KEYEVENTF_EXTENDEDKEY if self.ext else 0),
                  key(data.vkCode, data.scanCode, KEYEVENTF_EXTENDEDKEY if data.flags & LLKHF_EXTENDED else 0)])
            self.listener.suppress_event()
        return True


# ---------- on-screen pill ----------
class Display:
    _count = itertools.count()

    def __init__(self, size: tuple[int, int] = SIZE):
        self.size = size
        self.lift = 0                # logical pixels higher than usual (or a function giving them):
                                     # room for the Recorder's pill below this one
        self.tick = None
        self.hwnd = None
        self.timer_on = False
        self.visible = False
        self.pos = (0, 0)
        # Each pill its own window class: a class keeps the window procedure of the first one registered
        n = next(Display._count)
        self.cls = "WhisperDictateOverlay" + (str(n) if n else "")
        self.ready = threading.Event()
        threading.Thread(target=self._thread, daemon=True, name="overlay").start()
        self.ready.wait(5)

    def start(self, tick):
        self.tick = tick

    def wake(self):
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_APP, 0, 0)

    def _thread(self):
        hinst = kernel32.GetModuleHandleW(None)
        self._proc = WNDPROC(self._wndproc)            # keep a reference, or Python frees it
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.lpszClassName = self.cls
        user32.RegisterClassExW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(WS_EX, self.cls, "Whisper dictation", WS_POPUP,
                                           0, 0, 1, 1, None, None, hinst, None)
        self.ready.set()
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _wndproc(self, hwnd, msg, wp, lp):
        if msg in (WM_APP, WM_TIMER):
            if msg == WM_APP and not self.timer_on:
                user32.SetTimer(hwnd, 1, 33, None)
                self.timer_on = True
            if self.tick and not self.tick() and self.timer_on:
                user32.KillTimer(hwnd, 1)
                self.timer_on = False
            return 0
        if msg == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE
        return user32.DefWindowProcW(hwnd, msg, wp, lp)

    def place(self) -> float:
        """Bottom centre of the monitor that holds the focused window."""
        hmon = user32.MonitorFromWindow(user32.GetForegroundWindow(), 1)
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        user32.GetMonitorInfoW(hmon, ctypes.byref(mi))
        scale = 1.0
        if shcore:
            dx, dy = wt.UINT(), wt.UINT()
            if shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy)) == 0:
                scale = dx.value / 96
        w, h = int(self.size[0] * scale), int(self.size[1] * scale)
        lift = self.lift() if callable(self.lift) else self.lift
        work = mi.rcWork
        self.pos = (work.left + (work.right - work.left - w) // 2, work.bottom - h - int((MARGIN + lift) * scale))
        return scale

    def show(self, img, alpha: float):
        data, (w, h) = bgra_premultiplied(img), img.size
        screen = user32.GetDC(None)
        mem = gdi32.CreateCompatibleDC(screen)
        bmi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        bmp = gdi32.CreateDIBSection(mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        try:
            ctypes.memmove(bits, data, len(data))
            old = gdi32.SelectObject(mem, bmp)
            blend = BLENDFUNCTION(0, 0, int(alpha * 255), AC_SRC_ALPHA)
            user32.UpdateLayeredWindow(self.hwnd, screen, ctypes.byref(wt.POINT(*self.pos)), ctypes.byref(wt.SIZE(w, h)),
                                       mem, ctypes.byref(wt.POINT(0, 0)), 0, ctypes.byref(blend), ULW_ALPHA)
            gdi32.SelectObject(mem, old)
        finally:
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mem)
            user32.ReleaseDC(None, screen)
        if not self.visible:
            # Show it at the top of the always-on-top windows, not where it was: Windows can move a
            # hidden window down the stack, behind normal windows, and a plain ShowWindow leaves it there.
            user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW)
            self.visible = True

    def hide(self):
        user32.ShowWindow(self.hwnd, SW_HIDE)
        self.visible = False


# ---------- the platform ----------
class Platform:
    name = "windows"
    default_hotkey = "ctrl_r"
    default_slow_apps = {"notepad.exe": 25}
    paste_keys = "Ctrl+V"
    hotkey_hint = None
    font_files = ["seguisb.ttf", "segoeui.ttf", "arial.ttf"]

    def __init__(self):
        self.app_dir = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "whisper-dictate"
        self.keys = Keys()

    def setup(self):
        """Sharp drawing on scaled monitors; must happen before any window exists."""
        try:
            user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))   # per-monitor v2
        except (AttributeError, OSError):
            pass

    def single_instance(self):
        handle = kernel32.CreateMutexW(None, False, "Local\\whisper-dictate")
        if ctypes.get_last_error() == 183:      # ERROR_ALREADY_EXISTS
            return None
        return handle

    def hotkey(self, name: str, emit):
        return Hotkey(name, emit)

    def display(self, size: tuple[int, int] = SIZE):
        return Display(size)

    def clipboard(self, text: str) -> bool:
        subprocess.run("clip", input=text.encode("utf-16"), check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        return True

    def open_path(self, path: Path):
        os.startfile(path)

    def input_devices(self, sd) -> list[tuple[int, str]]:
        """Microphones through MME, which converts to 16 kHz for us."""
        mme = [i for i, h in enumerate(sd.query_hostapis()) if h["name"] == "MME"]
        return [(i, d["name"]) for i, d in enumerate(sd.query_devices())
                if d["max_input_channels"] > 0 and d["hostapi"] in mme]

    def main_loop(self, icon):
        if icon:
            icon.run()
        else:
            threading.Event().wait()

    def quit(self, icon):
        if icon:
            icon.stop()
        else:
            os._exit(0)

    def run_ui(self, fn):
        fn()          # the pill has its own thread and message loop here
