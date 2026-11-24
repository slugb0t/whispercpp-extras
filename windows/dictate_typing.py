"""
dictate_typing: puts text into the focused window by pressing keys for it (Windows SendInput).

An edit is some Backspaces followed by the new characters, sent as Unicode key presses (works
with any keyboard layout, never Enter). Each edit is a single SendInput call, and Windows
inserts one call's keys in a row, so keys you press yourself cannot land in the middle of it.
"""
from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
VK_BACK = 0x08
HELD_MODIFIERS = (0x11, 0x12, 0x5B, 0x5C)     # Ctrl, Alt, left / right Windows key
ULONG_PTR = ctypes.c_size_t


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):     # only here so the union has the right size
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT
user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
user32.MapVirtualKeyW.restype = wintypes.UINT
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL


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


def modifiers_down() -> bool:
    """Ctrl, Alt or Windows key physically held: typed letters would turn into shortcuts."""
    return any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in HELD_MODIFIERS)


def foreground() -> int:
    return user32.GetForegroundWindow() or 0


def window_app(hwnd: int) -> str:
    """Program file name of a window, lower case ("windowsterminal.exe"), or "" if unknown."""
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    handle = kernel32.OpenProcess(0x1000, False, pid.value)     # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        kernel32.CloseHandle(handle)


def common_prefix(a: str, b: str) -> int:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return i


class WindowTyper:
    """
    Keeps the text typed into one window in step with the latest transcript. Each update
    Backspaces only the characters that changed since the last one (never more than this
    dictation typed) and types the new ending.

    key_delay > 0 types one key at a time with that pause, for programs that lose keys typed
    at full speed (Windows 11 Notepad needs about 25 ms).
    """

    def __init__(self, hwnd: int, key_delay: float = 0.0):
        self.hwnd = hwnd
        self.key_delay = key_delay
        self.typed = ""
        self.moved = False      # focus left the window: no more typing into it
        self.closed = False     # final text is in: live updates must not touch it any more
        self.updates = 0        # edits sent
        self.fixes = 0          # edits that had to remove earlier text
        self.erased = 0         # characters removed in total
        self.trace: list[tuple[float, int, str]] = []

    def show(self, text: str, final: bool = False, wait_modifiers: float = 0.0) -> str:
        """Make the window show `text`. Returns "ok", "moved" (other window) or "busy" (Ctrl/Alt/Win held).
        Live updates (final=False) never just shorten the text: a pass that only lacks the ending
        is usually a cut-off word, and erasing it would make the text flicker."""
        if self.moved:
            return "moved"
        if not final and self.typed.startswith(text):
            return "ok"
        deadline = time.monotonic() + wait_modifiers
        while modifiers_down():
            if time.monotonic() >= deadline:
                return "busy"
            time.sleep(0.05)
        if foreground() != self.hwnd:
            self.moved = True
            return "moved"
        keep = common_prefix(self.typed, text)
        back, add = len(self.typed) - keep, text[keep:]
        if not (back or add):
            return "ok"
        self.updates += 1
        self.fixes += 1 if back else 0
        self.erased += back
        self.trace.append((time.monotonic(), back, add))
        if not self.key_delay:
            send(edit_events(back, add))
            self.typed = text
            return "ok"
        removed = added = 0
        for step in range(back + len(add)):
            if foreground() != self.hwnd:      # checked before every key while typing slowly
                self.moved = True
                break
            if step < back:
                send(edit_events(1, ""))
                removed += 1
            else:
                send(edit_events(0, add[added]))
                added += 1
            time.sleep(self.key_delay)
        self.typed = self.typed[:len(self.typed) - removed] + add[:added]
        return "moved" if self.moved else "ok"
