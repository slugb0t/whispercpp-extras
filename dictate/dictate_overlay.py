"""
dictate_overlay: a small pill at the bottom of the screen that shows what dictation is doing.

  recording   red dot, live mic level bars, timer
  working     amber dot, "Transcribing..."
  message     short note ("Nothing heard", "Mic is silent", ...) that fades out by itself

RecorderPill is the Recorder's own pill (Windows), wider, below the dictation pill while a
recording runs: a red dot, "Recording", the sound level and the time; or what needs a look
("Server offline, still recording", "No computer sound: check the device").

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
RECORDER_SIZE = (300, 40)
RECORDER_BARS = 16
GAP = 8               # between the Recorder's pill and the dictation pill above it
FADE_IN, FADE_OUT = 0.10, 0.18
LEVEL_ATTACK, LEVEL_RELEASE = 0.045, 0.12   # seconds: follow speech quickly, settle more gently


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
        self.visual_levels = [0.0] * BARS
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
            self.visual_levels = [0.0] * len(self.levels)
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
            if mode in ("recording", "follow"):
                if len(self.visual_levels) != len(levels):
                    self.visual_levels = [0.0] * len(levels)
                self.visual_levels = [
                    shown + (target - shown) * -math.expm1(-dt / (LEVEL_ATTACK if target > shown else LEVEL_RELEASE))
                    for shown, target in zip(self.visual_levels, levels)
                ]
                levels = list(self.visual_levels)
            text, color = self.text, self.color
        try:
            if mode != "hidden":
                if not self.visible:
                    self.scale = self.display.place()
                self.frame = self.draw(mode, now, levels, now - started, text, color)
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

    def draw(self, mode, now, levels, elapsed, text, color) -> Image.Image:
        return render(mode, now, levels, elapsed, text, color, self.scale, self.font)


class RecorderPill(Overlay):
    """The Recorder's pill. follow(source) shows what source() returns, about ten times a second:
    (text, color, level as RMS, seconds) while there is something to show, None to fade out.
    "Recording" gets the level bars; other texts are shown as they are, with the time when there is one.
    message() works as for the dictation pill."""

    def __init__(self, display, font_files: list[str]):
        self.source = None
        self.seconds: float | None = None
        self.next_read = 0.0
        super().__init__(display, font_files)
        self.levels = deque([0.0] * RECORDER_BARS, maxlen=RECORDER_BARS)

    def follow(self, source):
        with self.lock:
            self.source, self.next_read = source, 0.0
            self.mode, self.text = "follow", ""
            self.levels.extend([0.0] * RECORDER_BARS)
            self.visual_levels = [0.0] * RECORDER_BARS
        self.display.wake()

    def message(self, text: str, color=GREY, seconds: float = 1.6):
        with self.lock:
            self.source = None
        super().message(text, color, seconds)

    def hide(self):
        with self.lock:
            self.source = None
        super().hide()

    def _tick(self) -> bool:
        now = time.monotonic()
        with self.lock:
            source = self.source if self.mode == "follow" and now >= self.next_read else None
        if source is not None:
            try:
                state = source()
            except Exception:
                log.exception("recorder pill")
                state = None
            with self.lock:
                if self.mode == "follow" and self.source is source:
                    self.next_read = now + 0.1
                    if state is None:
                        self.mode, self.source = "hidden", None
                    else:
                        self.text, self.color, rms, self.seconds = state
                        self.levels.append(max(level_from_rms(rms), self.levels[-1] * 0.55))
        return super()._tick()

    def draw(self, mode, now, levels, elapsed, text, color) -> Image.Image:
        if mode == "message":
            return render_recorder(text, color, None, None, now, self.scale, self.font)
        return render_recorder(text, color, levels if text == "Recording" else None, self.seconds, now,
                               self.scale, self.font)


def clock(seconds: float) -> str:
    """12:41, or 1:02:41 from an hour on."""
    s = int(seconds)
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def render_recorder(text, color, levels, seconds, now=0.0, scale=1.0, font=None) -> Image.Image:
    """One frame of the Recorder's pill: a dot in `color` (red pulses), the text, level bars when
    `levels` is given, and the time when `seconds` is."""
    k = 2 * scale
    W, H = int(RECORDER_SIZE[0] * k), int(RECORDER_SIZE[1] * k)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, W - 1, H - 1), radius=H // 2, fill=(17, 17, 19, 238),
                        outline=(255, 255, 255, 34), width=max(1, int(k)))
    cy = H / 2
    font = font or Fonts([])
    a = 255
    if color == RED:
        a = int(255 * (0.6 + 0.4 * (0.5 + 0.5 * math.sin(now * 2 * math.pi * 1.1))))
    r = 5.5 * k
    d.ellipse((20 * k - r, cy - r, 20 * k + r, cy + r), fill=(*color, a))
    f = font(int(12.5 * k))
    right = W - 16 * k
    if seconds is not None:
        t = clock(seconds)
        d.text((right, cy), t, font=font(int(12 * k)), fill=(255, 255, 255, 170), anchor="rm")
        right -= d.textlength(t, font=font(int(12 * k))) + 12 * k
    while len(text) > 1 and d.textlength(text, font=f) > right - 34 * k:
        text = text[:-2] + "…"
    d.text((34 * k, cy), text, font=f, fill=(255, 255, 255, 230), anchor="lm")
    if levels:
        x0 = 34 * k + d.textlength(text, font=f) + 12 * k
        slot = (right - x0) / len(levels)
        bw = max(k, slot * 0.5)
        hmax, hmin = H - 18 * k, 3 * k
        for i, v in enumerate(levels):
            h = hmin + (hmax - hmin) * v
            x = x0 + i * slot + (slot - bw) / 2
            d.rounded_rectangle((x, cy - h / 2, x + bw, cy + h / 2), radius=bw / 2, fill=(255, 255, 255, 235))
    return img.resize((W // 2, H // 2), Image.LANCZOS)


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
