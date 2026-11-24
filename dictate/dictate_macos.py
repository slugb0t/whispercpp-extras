"""
dictate_macos: the macOS parts of dictation.

Status: written against Apple's documented APIs and checked by the test suite's macOS run, but
not yet used by hand on a Mac. Reports are welcome.

Permissions (System Settings > Privacy & Security) for the app that runs Python, such as
Terminal or iTerm2 (or the Python binary itself when started at login):
  Accessibility     to hide the hotkey from other apps and to type for you
  Input Monitoring  to see the hotkey (macOS asks the first time)
  Microphone        to record (macOS asks the first time)

  Hotkey   a Quartz event tap (through pynput) that swallows the hotkey. Another key pressed
           while holding it cancels the dictation and reaches the app as a normal shortcut.
  Keys     Quartz keyboard events that carry the text as Unicode, with the modifier flags
           cleared, so the held hotkey does not turn letters into shortcuts
  Focus    the frontmost app and its front window (CGWindowList)
  Pill     a borderless, click-through NSPanel that shows on every Space
"""
from __future__ import annotations

import io
import logging
import subprocess
import threading
from pathlib import Path

import AppKit
import Quartz
from PyObjCTools import AppHelper

from dictate_overlay import MARGIN, SIZE

log = logging.getLogger("dictate")

MARK = 0x57485350        # "WHSP" in kCGEventSourceUserData: events this app typed, which the tap lets pass
BACKSPACE = 51           # kVK_Delete
# name: (key code, device-dependent flag bit, generic modifier flag)
KEYS = {
    "alt_r": (61, 0x40, 0x80000), "alt_l": (58, 0x20, 0x80000),
    "cmd_r": (54, 0x10, 0x100000), "cmd_l": (55, 0x08, 0x100000),
    "ctrl_r": (62, 0x2000, 0x40000), "ctrl_l": (59, 0x01, 0x40000),
    "shift_r": (60, 0x04, 0x20000), "fn": (63, 0x800000, 0x800000),
    "f13": (105, 0, 0), "f14": (107, 0, 0), "f15": (113, 0, 0), "f16": (106, 0, 0),
    "f17": (64, 0, 0), "f18": (79, 0, 0), "f19": (80, 0, 0), "f20": (90, 0, 0),
}
HELD_BITS = 0x01 | 0x2000 | 0x08 | 0x10 | 0x20 | 0x40      # left/right Control, Command, Option


class Keys:
    can_type = True

    def __init__(self):
        self.exclude = 0          # the hotkey's own flag bit
        self.source = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStatePrivate)

    def foreground(self):
        app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None:
            return 0
        pid = app.processIdentifier()
        options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
        for w in Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or []:
            if w.get("kCGWindowOwnerPID") == pid and w.get("kCGWindowLayer") == 0:
                return pid, int(w.get("kCGWindowNumber", 0))      # front to back: its front window
        return pid, 0

    def app_name(self, target) -> str:
        """Executable name of the app ("textedit", "terminal"), lower case, or ""."""
        try:
            app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(target[0])
            return str(app.executableURL().lastPathComponent()).lower()
        except Exception:
            return ""

    def modifiers_down(self) -> bool:
        flags = Quartz.CGEventSourceFlagsState(Quartz.kCGEventSourceStateHIDSystemState)
        return bool(flags & (HELD_BITS & ~self.exclude))

    def send_edit(self, back: int, text: str):
        for _ in range(back):
            self._key(BACKSPACE, None)
        for ch in text:           # one character per event: some apps read only the first of several
            self._key(0, ch)

    def _key(self, code: int, text: str | None):
        for down in (True, False):
            ev = Quartz.CGEventCreateKeyboardEvent(self.source, code, down)
            if text is not None:
                Quartz.CGEventKeyboardSetUnicodeString(ev, len(text.encode("utf-16-le")) // 2, text)
            Quartz.CGEventSetFlags(ev, 0)
            Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGEventSourceUserData, MARK)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)


class Hotkey:
    blocks_live = False

    def __init__(self, name: str, emit, keys: Keys):
        if name not in KEYS:
            raise ValueError(f"unknown hotkey {name!r}; on a Mac use one of: {', '.join(KEYS)}")
        from pynput import keyboard
        self.code, self.bit, self.mask = KEYS[name]
        keys.exclude = self.bit
        self.emit = emit
        self.held = self.combo = False
        self.listener = keyboard.Listener(darwin_intercept=self._intercept)

    def start(self):
        if not getattr(self.listener, "IS_TRUSTED", True):
            log.warning("no Accessibility permission: the hotkey will not work. System Settings > "
                        "Privacy & Security > Accessibility: allow the app that runs Python")
        self.listener.start()

    def stop(self):
        self.listener.stop()

    def _intercept(self, etype, event):
        Q = Quartz
        if Q.CGEventGetIntegerValueField(event, Q.kCGEventSourceUserData) == MARK:
            return event
        code = Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventKeycode)
        if code == self.code:
            if etype == Q.kCGEventFlagsChanged:
                down = bool(Q.CGEventGetFlags(event) & self.bit)
            elif etype == Q.kCGEventKeyDown:
                down = True
            elif etype == Q.kCGEventKeyUp:
                down = False
            else:
                return event
            if down and not self.held:
                self.held, self.combo = True, False
                self.emit("down")
            elif not down and self.held:
                self.held = False
                if not self.combo:
                    self.emit("up")
            return event if self.combo else None         # None: other apps never see it
        if etype == Q.kCGEventKeyDown and self.held and not self.combo:
            # another key while holding: a shortcut, not dictation. Cancel, and let the key
            # through with the hotkey's modifier added, so Right Option + key still works.
            self.combo = True
            self.emit("cancel")
            if self.mask:
                Q.CGEventSetFlags(event, Q.CGEventGetFlags(event) | self.mask | self.bit)
        return event


class Display:
    """All AppKit calls happen on the main thread, which runs the app's event loop."""

    def __init__(self):
        self.tick = None
        self.panel = None
        self.view = None
        self.timer_on = False
        self.visible = False

    def start(self, tick):
        self.tick = tick

    def wake(self):
        AppHelper.callAfter(self._wake)

    def _make(self):
        rect = AppKit.NSMakeRect(0, 0, SIZE[0], SIZE[1])
        style = AppKit.NSWindowStyleMaskBorderless | AppKit.NSWindowStyleMaskNonactivatingPanel
        p = AppKit.NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            rect, style, AppKit.NSBackingStoreBuffered, False)
        p.setLevel_(AppKit.NSStatusWindowLevel)
        p.setOpaque_(False)
        p.setBackgroundColor_(AppKit.NSColor.clearColor())
        p.setHasShadow_(False)
        p.setIgnoresMouseEvents_(True)
        p.setHidesOnDeactivate_(False)
        p.setCollectionBehavior_(AppKit.NSWindowCollectionBehaviorCanJoinAllSpaces
                                 | AppKit.NSWindowCollectionBehaviorStationary
                                 | AppKit.NSWindowCollectionBehaviorFullScreenAuxiliary
                                 | AppKit.NSWindowCollectionBehaviorIgnoresCycle)
        v = AppKit.NSImageView.alloc().initWithFrame_(rect)
        v.setImageScaling_(AppKit.NSImageScaleAxesIndependently)
        p.setContentView_(v)
        self.panel, self.view = p, v

    def _run(self) -> bool:
        if self.panel is None:
            self._make()
        return bool(self.tick and self.tick())

    def _wake(self):
        if not self.timer_on and self._run():
            self.timer_on = True
            AppHelper.callLater(1 / 30, self._timer)

    def _timer(self):
        if self._run():
            AppHelper.callLater(1 / 30, self._timer)
        else:
            self.timer_on = False

    def place(self) -> float:
        """Bottom centre of the screen with the mouse pointer, above the Dock."""
        mouse = AppKit.NSEvent.mouseLocation()
        screen = AppKit.NSScreen.mainScreen()
        for s in AppKit.NSScreen.screens():
            if AppKit.NSPointInRect(mouse, s.frame()):
                screen = s
                break
        vf = screen.visibleFrame()
        x = vf.origin.x + (vf.size.width - SIZE[0]) / 2
        self.panel.setFrame_display_(AppKit.NSMakeRect(x, vf.origin.y + MARGIN, SIZE[0], SIZE[1]), False)
        return float(screen.backingScaleFactor())

    def show(self, img, alpha: float):
        buf = io.BytesIO()
        img.save(buf, "PNG")
        data = buf.getvalue()
        image = AppKit.NSImage.alloc().initWithData_(AppKit.NSData.dataWithBytes_length_(data, len(data)))
        image.setSize_(AppKit.NSMakeSize(*SIZE))          # points; the pixels are at the screen's scale
        self.view.setImage_(image)
        self.panel.setAlphaValue_(alpha)
        if not self.visible:
            self.panel.orderFrontRegardless()
            self.visible = True

    def hide(self):
        self.panel.orderOut_(None)
        self.visible = False


class Platform:
    name = "macos"
    default_hotkey = "alt_r"
    default_slow_apps: dict = {}
    paste_keys = "Cmd+V"
    hotkey_hint = None
    font_files = ["/System/Library/Fonts/SFNS.ttf", "/System/Library/Fonts/SFNSText.ttf",
                  "/System/Library/Fonts/Helvetica.ttc", "/Library/Fonts/Arial.ttf"]

    def __init__(self):
        self.app_dir = Path.home() / "Library" / "Application Support" / "whisper-dictate"
        self.keys = Keys()
        self._lock = None

    def setup(self):
        app = AppKit.NSApplication.sharedApplication()
        app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)     # no Dock icon

    def single_instance(self):
        import fcntl
        self.app_dir.mkdir(parents=True, exist_ok=True)
        f = open(self.app_dir / "lock", "w")
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return None
        self._lock = f
        return f

    def hotkey(self, name: str, emit):
        return Hotkey(name, emit, self.keys)

    def display(self):
        return Display()

    def clipboard(self, text: str) -> bool:
        env = {"LANG": "en_US.UTF-8", "PATH": "/usr/bin:/bin"}
        return subprocess.run(["pbcopy"], input=text.encode("utf-8"), env=env, check=False).returncode == 0

    def open_path(self, path: Path):
        subprocess.Popen(["open", str(path)])

    def input_devices(self, sd) -> list[tuple[int, str]]:
        return [(i, d["name"]) for i, d in enumerate(sd.query_devices()) if d["max_input_channels"] > 0]

    def main_loop(self, icon):
        if icon:
            icon.run()            # pystray runs the AppKit event loop on this (main) thread
        else:
            AppHelper.runConsoleEventLoop(installInterrupt=True)

    def quit(self, icon):
        if icon:
            icon.stop()
        else:
            AppHelper.stopEventLoop()

    def run_ui(self, fn):
        def work():
            try:
                fn()
            finally:
                AppHelper.callAfter(AppHelper.stopEventLoop)
        threading.Thread(target=work, daemon=True).start()
        AppHelper.runConsoleEventLoop(installInterrupt=True)
