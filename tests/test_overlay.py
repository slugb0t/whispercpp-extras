"""The on-screen pill: drawing, and the fade state machine that drives a display."""
import sys
import time

import pytest

import dictate_overlay as o


class FakeDisplay:
    def __init__(self):
        self.tick = None
        self.shown: list[float] = []
        self.hidden = 0

    def start(self, tick):
        self.tick = tick

    def wake(self):
        pass

    def place(self) -> float:
        return 1.0

    def show(self, img, alpha):
        assert img.size == o.SIZE
        self.shown.append(alpha)

    def hide(self):
        self.hidden += 1


def run_ticks(display, n):
    """Call the tick like a display's 30 fps timer would; stop when it asks to stop."""
    for _ in range(n):
        keep = display.tick()
        if not keep:
            return False
        time.sleep(0.033)
    return True


def test_pill_fades_in_and_out():
    d = FakeDisplay()
    ov = o.Overlay(d, [])
    ov.recording()
    ov.level(3000)
    run_ticks(d, 8)
    assert d.shown, "the pill never appeared"
    assert d.shown[0] < 1.0 and d.shown[-1] == 1.0
    ov.hide()
    assert run_ticks(d, 30) is False                # the timer stops once it is gone
    assert d.hidden == 1 and not ov.visible


def test_message_goes_away_by_itself():
    d = FakeDisplay()
    ov = o.Overlay(d, [])
    ov.message("Copied", o.BLUE, seconds=0.15)
    assert run_ticks(d, 40) is False
    assert d.shown and d.hidden == 1


@pytest.mark.parametrize("mode", ["recording", "working", "message"])
@pytest.mark.parametrize("scale", [1.0, 1.5, 2.0])
def test_render_size(mode, scale):
    img = o.render(mode, 0.0, [0.5] * o.BARS, 65, "A long message that has to be cut to fit the pill",
                   o.GREEN, scale)
    assert img.size == (int(o.SIZE[0] * scale), int(o.SIZE[1] * scale))
    assert img.mode == "RGBA"
    assert img.getpixel((0, 0))[3] == 0            # rounded corner: see-through
    assert img.getpixel((int(8 * scale), img.height // 2))[3] > 200      # the pill itself: solid


def test_level_scale():
    assert o.level_from_rms(0) == 0.0
    assert o.level_from_rms(32767) == 1.0
    assert 0.0 < o.level_from_rms(1000) < 1.0


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows pill window")
def test_windows_pill_comes_back_on_top():
    """Windows can move the hidden pill down the stack, behind normal windows. Showing it again
    must put it back above them, or it is drawn where nobody can see it."""
    import ctypes
    from ctypes import wintypes as wt

    from PIL import Image

    import dictate_windows as w

    u = ctypes.WinDLL("user32")       # own function table: leaves the app module's signatures alone
    u.CreateWindowExW.restype = wt.HWND
    u.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
    u.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
    u.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
    u.DestroyWindow.argtypes = [wt.HWND]
    u.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    u.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
    enum_proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    u.EnumWindows.argtypes = [enum_proc, wt.LPARAM]
    HWND_TOP, HWND_BOTTOM, GWL_EXSTYLE, WS_EX_TOPMOST, WM_QUIT = wt.HWND(0), wt.HWND(1), -20, 0x8, 0x12
    still = w.SWP_NOMOVE | w.SWP_NOSIZE | w.SWP_NOACTIVATE

    def stack() -> list:
        """All top-level windows, top first."""
        order = []
        u.EnumWindows(enum_proc(lambda h, _: order.append(h) or True), 0)
        return order

    d = w.Display()
    assert d.hwnd, "the pill window was not created"
    # A normal window (not always on top), off screen, at the top of the normal windows.
    other = u.CreateWindowExW(0x80 | 0x08000000, "Static", "test window", w.WS_POPUP,
                              -32000, -32000, 1, 1, None, None, None, None)
    try:
        u.SetWindowPos(other, HWND_TOP, 0, 0, 0, 0, still | w.SWP_SHOWWINDOW)
        u.SetWindowPos(d.hwnd, HWND_BOTTOM, 0, 0, 0, 0, still)          # stands in for Windows moving it down
        order = stack()
        assert order.index(d.hwnd) > order.index(other), "the test could not push the pill down"

        d.show(Image.new("RGBA", (4, 4), (0, 0, 0, 0)), 1.0)            # see-through: nothing on screen
        order = stack()
        assert order.index(d.hwnd) < order.index(other), "the pill stayed behind a normal window"
        assert u.GetWindowLongW(d.hwnd, GWL_EXSTYLE) & WS_EX_TOPMOST
    finally:
        d.hide()
        u.DestroyWindow(other)
        # Ends the pill's thread; its window goes with it.
        u.PostThreadMessageW(u.GetWindowThreadProcessId(d.hwnd, None), WM_QUIT, 0, 0)


def test_pixels_for_windows_and_cairo():
    from PIL import Image
    img = Image.new("RGBA", (2, 1), (255, 0, 0, 255))
    img.putpixel((1, 0), (255, 255, 255, 128))
    assert o.bgra_premultiplied(img) == bytes([0, 0, 255, 255, 128, 128, 128, 128])
    assert o.with_alpha(img, 0.5).getpixel((0, 0))[3] == 127
