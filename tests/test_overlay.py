"""The on-screen pill: drawing, and the fade state machine that drives a display."""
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


def test_pixels_for_windows_and_cairo():
    from PIL import Image
    img = Image.new("RGBA", (2, 1), (255, 0, 0, 255))
    img.putpixel((1, 0), (255, 255, 255, 128))
    assert o.bgra_premultiplied(img) == bytes([0, 0, 255, 255, 128, 128, 128, 128])
    assert o.with_alpha(img, 0.5).getpixel((0, 0))[3] == 127
