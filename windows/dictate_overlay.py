"""
dictate_overlay: a small pill at the bottom of the screen that shows what dictation is doing.

  recording   red dot, live mic level bars, timer
  working     amber dot, "Transcribing..."
  message     short note ("Nothing heard", "Mic is silent", ...) that fades out by itself

It shows on the monitor of the window you are typing into, never takes focus and lets clicks
pass through. Drawn with Pillow into a Win32 layered window (per-pixel alpha, smooth corners),
on its own thread with its own message loop. Every public method is safe to call from any thread.
"""
from __future__ import annotations

import ctypes
import logging
import math
import threading
import time
from collections import deque
from ctypes import wintypes as wt

from PIL import Image, ImageDraw, ImageFont

log = logging.getLogger("dictate")

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
try:
    shcore = ctypes.WinDLL("shcore")
except OSError:
    shcore = None

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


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
_sig(user32.UpdateLayeredWindow, wt.BOOL, wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT), ctypes.POINTER(wt.SIZE),
     wt.HDC, ctypes.POINTER(wt.POINT), wt.COLORREF, ctypes.POINTER(BLENDFUNCTION), wt.DWORD)
_sig(user32.GetDC, wt.HDC, wt.HWND)
_sig(user32.ReleaseDC, ctypes.c_int, wt.HWND, wt.HDC)
_sig(user32.GetForegroundWindow, wt.HWND)
_sig(user32.MonitorFromWindow, wt.HMONITOR, wt.HWND, wt.DWORD)
_sig(user32.GetMonitorInfoW, wt.BOOL, wt.HMONITOR, ctypes.POINTER(MONITORINFO))
_sig(gdi32.CreateCompatibleDC, wt.HDC, wt.HDC)
_sig(gdi32.CreateDIBSection, wt.HBITMAP, wt.HDC, ctypes.POINTER(BITMAPINFOHEADER), wt.UINT,
     ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD)
_sig(gdi32.SelectObject, wt.HGDIOBJ, wt.HDC, wt.HGDIOBJ)
_sig(gdi32.DeleteObject, wt.BOOL, wt.HGDIOBJ)
_sig(gdi32.DeleteDC, wt.BOOL, wt.HDC)
_sig(kernel32.GetModuleHandleW, wt.HMODULE, wt.LPCWSTR)
if shcore:
    _sig(shcore.GetDpiForMonitor, ctypes.c_long, wt.HMONITOR, ctypes.c_int, ctypes.POINTER(wt.UINT),
         ctypes.POINTER(wt.UINT))

WS_POPUP = 0x80000000
WS_EX = 0x00080000 | 0x00000020 | 0x00000008 | 0x00000080 | 0x08000000  # layered, click-through, topmost, no taskbar, no focus
WM_APP, WM_TIMER, WM_MOUSEACTIVATE, MA_NOACTIVATE = 0x8000, 0x0113, 0x0021, 3
SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
ULW_ALPHA, AC_SRC_ALPHA = 2, 1

RED, AMBER, GREY, BLUE, GREEN = (239, 68, 68), (245, 158, 11), (156, 163, 175), (96, 165, 250), (52, 211, 153)
BARS = 26
SIZE = (220, 40)      # logical pixels at 100 % scaling
MARGIN = 14           # above the taskbar
FADE_IN, FADE_OUT = 0.10, 0.18


def level_from_rms(rms: float) -> float:
    """int16 RMS -> 0..1 on a dB scale: -50 dBFS and below is flat, -10 dBFS is full."""
    db = 20 * math.log10(max(rms, 1.0) / 32768)
    return min(1.0, max(0.0, (db + 50) / 40))


class Overlay:
    def __init__(self):
        self.lock = threading.Lock()
        self.mode = "hidden"
        self.shown_mode = "hidden"
        self.text, self.color, self.until = "", GREY, 0.0
        self.started = 0.0
        self.levels: deque[float] = deque([0.0] * BARS, maxlen=BARS)
        self.alpha = 0.0
        self.last_tick = 0.0
        self.visible = False
        self.timer_on = False
        self.frame: tuple[bytes, int, int] | None = None
        self.pos = (0, 0)
        self.scale = 1.0
        self.fonts: dict = {}
        self.hwnd = None
        self.ready = threading.Event()
        threading.Thread(target=self._thread, daemon=True, name="overlay").start()
        self.ready.wait(5)

    # ---------- public, any thread ----------
    def recording(self):
        with self.lock:
            self.mode, self.started = "recording", time.monotonic()
            self.levels.extend([0.0] * BARS)
        self._wake()

    def level(self, rms: float):
        v = level_from_rms(rms)
        with self.lock:
            self.levels.append(max(v, self.levels[-1] * 0.55))   # quick rise, softer fall

    def working(self):
        with self.lock:
            self.mode, self.started = "working", time.monotonic()
        self._wake()

    def message(self, text: str, color=GREY, seconds: float = 1.6):
        with self.lock:
            self.mode, self.text, self.color, self.until = "message", text, color, time.monotonic() + seconds
        self._wake()

    def hide(self):
        with self.lock:
            self.mode = "hidden"
        self._wake()

    # ---------- window thread ----------
    def _wake(self):
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_APP, 0, 0)

    def _thread(self):
        hinst = kernel32.GetModuleHandleW(None)
        self._proc = WNDPROC(self._wndproc)            # keep a reference, or Python frees it
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.lpszClassName = "WhisperDictateOverlay"
        user32.RegisterClassExW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(WS_EX, "WhisperDictateOverlay", "Whisper dictation", WS_POPUP,
                                           0, 0, 1, 1, None, None, hinst, None)
        self.ready.set()
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _wndproc(self, hwnd, msg, wp, lp):
        try:
            if msg == WM_APP:
                if not self.timer_on:
                    self.last_tick = time.monotonic()
                    user32.SetTimer(hwnd, 1, 33, None)
                    self.timer_on = True
                self._tick()
                return 0
            if msg == WM_TIMER:
                self._tick()
                return 0
            if msg == WM_MOUSEACTIVATE:
                return MA_NOACTIVATE
        except Exception:
            log.exception("overlay error")
            return 0
        return user32.DefWindowProcW(hwnd, msg, wp, lp)

    def _tick(self):
        now = time.monotonic()
        dt, self.last_tick = now - self.last_tick, now
        with self.lock:
            if self.mode == "message" and now >= self.until:
                self.mode = "hidden"
            mode, levels, started = self.mode, list(self.levels), self.started
            text, color = self.text, self.color

        if mode != "hidden":
            if not self.visible:
                self._place()
            self.shown_mode = mode
            img = self._render(mode, now, levels, now - started, text, color)
            self.frame = (_bgra_premultiplied(img), *img.size)
            self.alpha = min(1.0, self.alpha + dt / FADE_IN)
        else:
            self.alpha = max(0.0, self.alpha - dt / FADE_OUT)

        if self.alpha <= 0.0:
            if self.visible:
                user32.ShowWindow(self.hwnd, SW_HIDE)
                self.visible = False
            if mode == "hidden":
                user32.KillTimer(self.hwnd, 1)
                self.timer_on = False
            return
        if self.frame:
            self._blit(*self.frame)
            if not self.visible:
                user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
                self.visible = True

    def _place(self):
        """Bottom centre of the monitor that holds the focused window."""
        hmon = user32.MonitorFromWindow(user32.GetForegroundWindow(), 1)
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        user32.GetMonitorInfoW(hmon, ctypes.byref(mi))
        self.scale = 1.0
        if shcore:
            dx, dy = wt.UINT(), wt.UINT()
            if shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy)) == 0:
                self.scale = dx.value / 96
        w, h = int(SIZE[0] * self.scale), int(SIZE[1] * self.scale)
        work = mi.rcWork
        self.pos = (work.left + (work.right - work.left - w) // 2, work.bottom - h - int(MARGIN * self.scale))

    def _blit(self, data: bytes, w: int, h: int):
        screen = user32.GetDC(None)
        mem = gdi32.CreateCompatibleDC(screen)
        bmi = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        bmp = gdi32.CreateDIBSection(mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        try:
            ctypes.memmove(bits, data, len(data))
            old = gdi32.SelectObject(mem, bmp)
            blend = BLENDFUNCTION(0, 0, int(self.alpha * 255), AC_SRC_ALPHA)
            user32.UpdateLayeredWindow(self.hwnd, screen, ctypes.byref(wt.POINT(*self.pos)), ctypes.byref(wt.SIZE(w, h)),
                                       mem, ctypes.byref(wt.POINT(0, 0)), 0, ctypes.byref(blend), ULW_ALPHA)
            gdi32.SelectObject(mem, old)
        finally:
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mem)
            user32.ReleaseDC(None, screen)

    # ---------- drawing ----------
    def _font(self, px: int):
        if px not in self.fonts:
            for name in ("seguisb.ttf", "segoeui.ttf", "arial.ttf"):
                try:
                    self.fonts[px] = ImageFont.truetype(name, px)
                    break
                except OSError:
                    continue
            else:
                self.fonts[px] = ImageFont.load_default()
        return self.fonts[px]

    def _render(self, mode, now, levels, elapsed, text, color) -> Image.Image:
        return render(mode, now, levels, elapsed, text, color, self.scale, self._font)


def render(mode, now, levels, elapsed, text="", color=GREY, scale=1.0, font=None) -> Image.Image:
    """One frame of the pill. Drawn at 2x and scaled down for smooth edges."""
    k = 2 * scale
    W, H = int(SIZE[0] * k), int(SIZE[1] * k)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, W - 1, H - 1), radius=H // 2, fill=(17, 17, 19, 238),
                        outline=(255, 255, 255, 34), width=max(1, int(k)))
    cy = H / 2
    font = font or (lambda px: ImageFont.truetype("seguisb.ttf", px))

    def dot(x, c, r=5.0, a=255):
        d.ellipse((x - r * k, cy - r * k, x + r * k, cy + r * k), fill=(*c, a))

    if mode == "recording":
        pulse = 0.6 + 0.4 * (0.5 + 0.5 * math.sin(now * 2 * math.pi * 1.1))
        dot(20 * k, RED, 5.5, int(255 * pulse))
        x0, x1 = 36 * k, W - 52 * k
        slot = (x1 - x0) / BARS
        bw = max(2 * k * 0.5, slot * 0.5)
        hmax, hmin = H - 18 * k, 3 * k
        for i, v in enumerate(levels):
            h = hmin + (hmax - hmin) * v
            x = x0 + i * slot + (slot - bw) / 2
            d.rounded_rectangle((x, cy - h / 2, x + bw, cy + h / 2), radius=bw / 2, fill=(255, 255, 255, 235))
        t = f"{int(elapsed) // 60}:{int(elapsed) % 60:02d}"
        f = font(int(12 * k))
        d.text((W - 16 * k, cy), t, font=f, fill=(255, 255, 255, 170), anchor="rm")
    elif mode == "working":
        dot(20 * k, AMBER, 5.5)
        f = font(int(12.5 * k))
        d.text((34 * k, cy), "Transcribing", font=f, fill=(255, 255, 255, 230), anchor="lm")
        tx = 34 * k + d.textlength("Transcribing", font=f) + 6 * k
        for i in range(3):
            lift = max(0.0, math.sin(now * 2 * math.pi * 1.4 - i * 0.7)) * 3 * k
            r = 2 * k
            x = tx + i * 7 * k
            d.ellipse((x - r, cy - r - lift + 2 * k, x + r, cy + r - lift + 2 * k), fill=(255, 255, 255, 200))
    else:  # message
        dot(20 * k, color, 5.5)
        f = font(int(12.5 * k))
        while text and d.textlength(text, font=f) > W - 50 * k:
            text = text[:-2] + "…"
        d.text((34 * k, cy), text, font=f, fill=(255, 255, 255, 230), anchor="lm")
    return img.resize((W // 2, H // 2), Image.LANCZOS)


def _bgra_premultiplied(img: Image.Image) -> bytes:
    r, g, b, a = img.convert("RGBa").split()
    return Image.merge("RGBA", (b, g, r, a)).tobytes()
