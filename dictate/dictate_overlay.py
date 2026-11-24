"""
dictate_overlay: a small pill at the bottom of the screen that shows what dictation is doing.

  recording   red dot, live mic level bars, timer
  working     amber dot, "Transcribing..."
  message     short note ("Nothing heard", "Mic is silent", ...) that fades out by itself

The pill is drawn here with Pillow, the same on every system. The platform module supplies a
`display`: a window that never takes focus and lets clicks pass through, with

  start(tick)         remember the function to call; tick() returns False once nothing is shown
  wake()              (any thread) call tick() soon on the window's own thread, then about 30
                      times a second until tick() returns False
  place() -> scale    move to the bottom centre of the active screen; returns the screen scale
  show(image, alpha)  show this RGBA image with this overall opacity (0..1)
  hide()

Every public method of Overlay is safe to call from any thread.
"""
from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque

from PIL import Image, ImageDraw, ImageFont

log = logging.getLogger("dictate")

RED, AMBER, GREY, BLUE, GREEN = (239, 68, 68), (245, 158, 11), (156, 163, 175), (96, 165, 250), (52, 211, 153)
BARS = 26
SIZE = (220, 40)      # logical pixels at 100 % scaling
MARGIN = 14           # above the taskbar / dock
FADE_IN, FADE_OUT = 0.10, 0.18


def level_from_rms(rms: float) -> float:
    """int16 RMS -> 0..1 on a dB scale: -50 dBFS and below is flat, -10 dBFS is full."""
    db = 20 * math.log10(max(rms, 1.0) / 32768)
    return min(1.0, max(0.0, (db + 50) / 40))


class Fonts:
    """The first of `files` that loads, per pixel size; Pillow's own font as the last resort."""

    def __init__(self, files: list[str]):
        self.files = files
        self.cache: dict[int, ImageFont.FreeTypeFont] = {}

    def __call__(self, px: int):
        if px not in self.cache:
            for name in self.files:
                try:
                    self.cache[px] = ImageFont.truetype(name, px)
                    break
                except OSError:
                    continue
            else:
                self.cache[px] = ImageFont.load_default(px)
        return self.cache[px]


class Overlay:
    def __init__(self, display, font_files: list[str]):
        self.display = display
        self.font = Fonts(font_files)
        self.lock = threading.Lock()
        self.mode = "hidden"
        self.text, self.color, self.until = "", GREY, 0.0
        self.started = 0.0
        self.levels: deque[float] = deque([0.0] * BARS, maxlen=BARS)
        self.alpha = 0.0
        self.last_tick = 0.0
        self.visible = False
        self.frame: Image.Image | None = None
        self.scale = 1.0
        display.start(self._tick)

    # ---------- public, any thread ----------
    def recording(self):
        with self.lock:
            self.mode, self.started = "recording", time.monotonic()
            self.levels.extend([0.0] * BARS)
        self.display.wake()

    def level(self, rms: float):
        v = level_from_rms(rms)
        with self.lock:
            self.levels.append(max(v, self.levels[-1] * 0.55))   # quick rise, softer fall

    def working(self):
        with self.lock:
            self.mode, self.started = "working", time.monotonic()
        self.display.wake()

    def message(self, text: str, color=GREY, seconds: float = 1.6):
        with self.lock:
            self.mode, self.text, self.color, self.until = "message", text, color, time.monotonic() + seconds
        self.display.wake()

    def hide(self):
        with self.lock:
            self.mode = "hidden"
        self.display.wake()

    # ---------- on the display's thread ----------
    def _tick(self) -> bool:
        now = time.monotonic()
        dt = now - self.last_tick
        dt = 0.0 if dt > 0.2 else min(dt, 0.05)      # 0 on the first frame after a pause: the fade starts there
        self.last_tick = now
        with self.lock:
            if self.mode == "message" and now >= self.until:
                self.mode = "hidden"
            mode, levels, started = self.mode, list(self.levels), self.started
            text, color = self.text, self.color
        try:
            if mode != "hidden":
                if not self.visible:
                    self.scale = self.display.place()
                self.frame = render(mode, now, levels, now - started, text, color, self.scale, self.font)
                self.alpha = min(1.0, self.alpha + dt / FADE_IN)
            else:
                self.alpha = max(0.0, self.alpha - dt / FADE_OUT)
            if self.alpha <= 0.0:
                if self.visible:
                    self.display.hide()
                    self.visible = False
                return mode != "hidden"
            if self.frame is not None:
                self.display.show(self.frame, self.alpha)
                self.visible = True
        except Exception:
            log.exception("overlay error")
            return False
        return True


def render(mode, now, levels, elapsed, text="", color=GREY, scale=1.0, font=None) -> Image.Image:
    """One frame of the pill, at `scale` times the logical size. Drawn at 2x and scaled down for smooth edges."""
    k = 2 * scale
    W, H = int(SIZE[0] * k), int(SIZE[1] * k)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, W - 1, H - 1), radius=H // 2, fill=(17, 17, 19, 238),
                        outline=(255, 255, 255, 34), width=max(1, int(k)))
    cy = H / 2
    font = font or Fonts([])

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


def with_alpha(img: Image.Image, alpha: float) -> Image.Image:
    """The image with its opacity scaled by alpha, for displays that cannot fade a window."""
    if alpha >= 1.0:
        return img
    r, g, b, a = img.split()
    return Image.merge("RGBA", (r, g, b, a.point(lambda v: int(v * alpha))))


def bgra_premultiplied(img: Image.Image) -> bytes:
    """Pixels as premultiplied BGRA, the layout of Win32 DIBs and cairo's ARGB32 (little endian)."""
    r, g, b, a = img.convert("RGBa").split()
    return Image.merge("RGBA", (b, g, r, a)).tobytes()
