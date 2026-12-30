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


def test_audio_shape_moves_between_samples_and_settles_without_overshoot(monkeypatch):
    now=[10.0]
    monkeypatch.setattr(o.time,'monotonic',lambda:now[0])
    pill=o.Overlay(FakeDisplay(),[])
    pill.recording()
    pill.level(3000)
    target=list(pill.levels)
    pill._tick()
    now[0]+=.033
    pill._tick()
    first=list(pill.visual_levels)
    assert 0 < first[-1] < target[-1]
    now[0]+=.033
    pill._tick()
    assert first[-1] < pill.visual_levels[-1] < target[-1]
    assert list(pill.levels)==target  # smoothing does not invent or replace the measured history
    with pill.lock:
        pill.levels.clear()
        pill.levels.extend([0.0]*o.BARS)
    before=pill.visual_levels[-1]
    now[0]+=.033
    pill._tick()
    assert 0 < pill.visual_levels[-1] < before
    for _ in range(30):
        now[0]+=.033
        pill._tick()
    assert max(pill.visual_levels)<.001


def test_audio_smoothing_follows_time_instead_of_frame_count(monkeypatch):
    def animate(step):
        now=[10.0]
        monkeypatch.setattr(o.time,'monotonic',lambda:now[0])
        pill=o.Overlay(FakeDisplay(),[])
        pill.recording()
        pill.level(3000)
        pill._tick()
        for _ in range(round(.2/step)):
            now[0]+=step
            pill._tick()
        return pill.visual_levels[-1]
    assert animate(1/30)==pytest.approx(animate(1/60))


def test_a_new_recording_resets_the_smoothed_audio_history():
    pill=o.RecorderPill(RecorderDisplay(),[])
    pill.visual_levels=[.8]*o.RECORDER_BARS
    pill.follow(lambda:('Recording',o.RED,1000,0))
    assert pill.visual_levels==[0]*o.RECORDER_BARS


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


# ---------- the Recorder's pill ----------
class RecorderDisplay(FakeDisplay):
    def __init__(self):
        super().__init__()
        self.frames = []

    def show(self, img, alpha):
        assert img.size == o.RECORDER_SIZE
        self.frames.append(img)
        self.shown.append(alpha)


def test_recorder_pill_follows_the_recording_and_fades_when_it_ends():
    d = RecorderDisplay()
    pill = o.RecorderPill(d, [])
    state = {"now": ("Recording", o.RED, 3000, 61.0)}
    pill.follow(lambda: state["now"])
    run_ticks(d, 8)
    assert d.shown and pill.text == "Recording" and pill.seconds == 61.0
    assert max(pill.levels) > 0.5, "the level bars did not move"
    state["now"] = ("Server offline, still recording", o.RED, 0.0, 70.0)
    run_ticks(d, 5)
    assert pill.text == "Server offline, still recording"
    state["now"] = None                             # the transcript is finished
    assert run_ticks(d, 40) is False
    assert d.hidden == 1 and not pill.visible


def test_recorder_pill_message_replaces_what_it_follows():
    d = RecorderDisplay()
    pill = o.RecorderPill(d, [])
    calls = []
    pill.follow(lambda: calls.append(1) or ("Recording", o.RED, 0, 1.0))
    run_ticks(d, 3)
    pill.message("Saved in Recordings", o.GREEN, seconds=0.15)
    seen = len(calls)
    assert run_ticks(d, 40) is False
    assert len(calls) == seen and pill.source is None


def test_recorder_pill_survives_a_source_that_fails():
    d = RecorderDisplay()
    pill = o.RecorderPill(d, [])
    pill.follow(lambda: 1 / 0)
    assert run_ticks(d, 40) is False                # logged, then hidden


@pytest.mark.parametrize("scale", [1.0, 1.5, 2.0])
@pytest.mark.parametrize("text,levels,seconds", [
    ("Recording", [0.5] * o.RECORDER_BARS, 3725.0),
    ("Finishing the transcript (3 left)", None, None),
    ("Computer sound stopped: check the device, and a lot more text that cannot fit", None, 12.0)])
def test_recorder_render_size(scale, text, levels, seconds):
    img = o.render_recorder(text, o.AMBER, levels, seconds, 0.0, scale)
    assert img.size == (int(o.RECORDER_SIZE[0] * scale), int(o.RECORDER_SIZE[1] * scale))
    assert img.getpixel((0, 0))[3] == 0
    assert img.getpixel((int(8 * scale), img.height // 2))[3] > 200


def test_recorder_clock():
    assert o.clock(0) == "0:00"
    assert o.clock(61.9) == "1:01"
    assert o.clock(3599) == "59:59"
    assert o.clock(3725) == "1:02:05"
