"""
dictate_linux: the Linux parts of dictation, for X11 and Wayland sessions.

X11
  Hotkey   grabbed with XGrabKey, so other programs never see it. Another key pressed while
           holding it cancels the dictation (seen through XInput2 raw events).
  Keys     typed with the XTEST extension. Characters the keyboard layout lacks are typed
           through a spare keycode, mapped to that character for the moment.
  Focus    _NET_ACTIVE_WINDOW, from the window manager.
  Limit    X11 applies a held Ctrl/Alt/Shift/Super to typed keys too, so with such a hotkey the
           text appears when you let go. With a key such as menu, pause or scroll_lock the
           words appear while you talk.

Wayland
  Programs cannot watch or fake the keyboard there (by design), so:
  Start    a keyboard shortcut of your desktop runs "dictate.py toggle" (or start / stop).
  Keys     wtype (Sway, Hyprland and other wlroots desktops), else ydotool (any desktop; needs
           its ydotoold service), else the text goes to the clipboard.
  Focus    asked from the compositor where it can tell: Sway, Hyprland, niri, KDE (with
           kdotool). Elsewhere (GNOME) live words are off and the text is typed when you stop.

Both
  Pill     a GTK 3 window: a click-through popup on X11, a layer-shell surface on Wayland
           (KDE, Sway, Hyprland); on GNOME through XWayland.
  Tray     pystray, through AppIndicator.
"""
from __future__ import annotations

import atexit
import json
import logging
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

from dictate_overlay import MARGIN, SIZE, bgra_premultiplied, with_alpha

log = logging.getLogger("dictate")

KEYSYMS = {"ctrl_r": "Control_R", "ctrl_l": "Control_L", "alt_r": "Alt_R", "alt_l": "Alt_L",
           "alt_gr": "ISO_Level3_Shift", "shift_r": "Shift_R", "shift_l": "Shift_L", "cmd_r": "Super_R",
           "cmd_l": "Super_L", "super_r": "Super_R", "menu": "Menu", "pause": "Pause",
           "scroll_lock": "Scroll_Lock", "insert": "Insert", "print_screen": "Print",
           **{f"f{i}": f"F{i}" for i in range(1, 25)}}
UTF8 = {**os.environ, "LC_ALL": "C.UTF-8"}
GENERIC_EVENT = 35        # X11 GenericEvent, which carries XInput2 events
MODIFIERS = {"Control_L", "Control_R", "Alt_L", "Alt_R", "Shift_L", "Shift_R", "Super_L", "Super_R",
             "Meta_L", "Meta_R", "Hyper_L", "Hyper_R", "ISO_Level3_Shift"}


def run(cmd: list[str], data: str | None = None, timeout: float = 2.0, env=None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, input=data.encode() if data is not None else None, capture_output=True,
                          timeout=timeout, check=False, env=env)


def comm(pid) -> str:
    try:
        return Path(f"/proc/{int(pid)}/comm").read_text().strip().lower()
    except (OSError, ValueError, TypeError):
        return ""


def raw_key(data) -> tuple[int, int]:
    """Key code and source device of an XInput2 raw key event. python-xlib leaves these events
    as bytes: device id (2), time (4), detail = key code (4), source id (2), ..."""
    if isinstance(data, (bytes, bytearray)):
        _, _, detail, source = struct.unpack_from("=HIIH", data, 0)
        return detail, source
    return data.detail, data.sourceid


def char_keysym(ch: str) -> int:
    o = ord(ch)
    return o if (0x20 <= o <= 0x7E or 0xA0 <= o <= 0xFF) else 0x01000000 | o


# ---------- X11 ----------
class X11Keys:
    can_type = True

    def __init__(self):
        from Xlib import X, XK, display
        from Xlib.ext import xtest
        self.X, self.fake = X, xtest.fake_input
        self.d = display.Display()            # own connection: Xlib connections are not shared between threads
        self.lock = threading.Lock()
        self.root = self.d.screen().root
        self.atom_active = self.d.intern_atom("_NET_ACTIVE_WINDOW")
        self.atom_pid = self.d.intern_atom("_NET_WM_PID")

        def code(name):
            return self.d.keysym_to_keycode(XK.string_to_keysym(name))
        self.held_codes = {code(n) for n in MODIFIERS} - {0}
        self.exclude: set[int] = set()        # the hotkey
        self.backspace, self.shift = code("BackSpace"), code("Shift_L")
        first, last = self.d.display.info.min_keycode, self.d.display.info.max_keycode
        mapping = self.d.get_keyboard_mapping(first, last - first + 1)
        self.spare = [first + i for i, syms in enumerate(mapping) if not any(syms)]
        self.borrowed: dict[int, int] = {}    # keysym -> spare keycode, oldest first
        atexit.register(self._give_back)

    def foreground(self):
        with self.lock:
            prop = self.root.get_full_property(self.atom_active, self.X.AnyPropertyType)
            if prop and len(prop.value) and prop.value[0]:
                return int(prop.value[0])
            focus = self.d.get_input_focus().focus
            return int(getattr(focus, "id", focus) or 0)

    def app_name(self, wid) -> str:
        """Program name of a window ("firefox", "gnome-terminal-server"), lower case, or ""."""
        with self.lock:
            try:
                w = self.d.create_resource_object("window", wid)
                prop = w.get_full_property(self.atom_pid, self.X.AnyPropertyType)
                if prop and len(prop.value) and comm(prop.value[0]):
                    return comm(prop.value[0])
                cls = w.get_wm_class()
                return cls[1].lower() if cls else ""
            except Exception:
                return ""

    def modifiers_down(self) -> bool:
        with self.lock:
            keymap = self.d.query_keymap()
        return any(keymap[c >> 3] & (1 << (c & 7)) for c in self.held_codes - self.exclude)

    def send_edit(self, back: int, text: str):
        X, d = self.X, self.d
        with self.lock:
            for _ in range(back):
                self.fake(d, X.KeyPress, self.backspace)
                self.fake(d, X.KeyRelease, self.backspace)
            for ch in text:
                code, shifted = self._code(char_keysym(ch))
                if not code:
                    continue
                if shifted:
                    self.fake(d, X.KeyPress, self.shift)
                self.fake(d, X.KeyPress, code)
                self.fake(d, X.KeyRelease, code)
                if shifted:
                    self.fake(d, X.KeyRelease, self.shift)
            d.sync()

    def _code(self, keysym: int) -> tuple[int, bool]:
        if keysym in self.borrowed:
            return self.borrowed[keysym], False
        for code, index in self.d.keysym_to_keycodes(keysym):
            if index in (0, 1):
                return code, index == 1
        if self.spare:
            code = self.spare.pop(0)
        elif self.borrowed:
            code = self.borrowed.pop(next(iter(self.borrowed)))     # reuse the oldest
        else:
            return 0, False
        self.d.change_keyboard_mapping(code, [(keysym, keysym)])
        self.d.sync()
        time.sleep(0.03)                      # let programs pick up the new mapping first
        self.borrowed[keysym] = code
        return code, False

    def _give_back(self):
        try:
            with self.lock:
                for code in self.borrowed.values():
                    self.d.change_keyboard_mapping(code, [(0, 0)])
                self.d.sync()
        except Exception:
            pass


class X11Hotkey:
    """
    The hotkey is grabbed with XGrabKey, so other programs never see it being pressed. A grab
    that fires takes the whole keyboard until the key is let go, which would send the words we
    type to ourselves; so the keyboard is handed back at once, and letting go is seen through
    XInput2 raw events, which arrive whoever has the keyboard. Without XInput2 the keyboard
    stays with us while the key is held, and the words appear when you let go.
    """

    def __init__(self, name: str, emit, keys: X11Keys):
        from Xlib import X, XK, display, error
        self.X, self.emit = X, emit
        sym = KEYSYMS.get(name, name)
        self.d = display.Display()
        self.root = self.d.screen().root
        keysym = XK.string_to_keysym(sym)
        self.code = self.d.keysym_to_keycode(keysym) if keysym else 0
        if not self.code:
            raise ValueError(f"unknown hotkey {name!r}, or no such key on this keyboard")
        self.modifier = sym in MODIFIERS
        keys.exclude = {self.code}
        catch = error.CatchError(error.BadAccess)
        self.root.grab_key(self.code, X.AnyModifier, False, X.GrabModeAsync, X.GrabModeAsync, onerror=catch)
        self.d.sync()
        if catch.get_error():
            raise RuntimeError("another program already uses this key (a desktop shortcut?)")
        self.xi = None
        self.xtest_ids: set[int] = set()
        try:
            from Xlib.ext import xinput
            info = self.d.query_extension("XInputExtension")
            if info and info.present:
                self.d.xinput_query_version()
                self.root.xinput_select_events(
                    [(xinput.AllMasterDevices, xinput.RawKeyPressMask | xinput.RawKeyReleaseMask)])
                self.xtest_ids = {dev.deviceid for dev in self.d.xinput_query_device(xinput.AllDevices).devices
                                  if "XTEST" in str(dev.name)}
                self.xi = (info.major_opcode, xinput.RawKeyPress, xinput.RawKeyRelease)
        except Exception as e:
            log.info("no XInput2 (%s): the words appear when you let go of the hotkey", e)
        # X11 applies a held Ctrl/Alt/Shift/Super to the keys we type, and without XInput2 the
        # keyboard is ours while the key is held: either way, no typing until it is let go
        self.blocks_live = self.modifier or self.xi is None
        self.held = self.combo = False
        self.stopped = False

    def start(self):
        threading.Thread(target=self._loop, daemon=True, name="hotkey").start()

    def stop(self):
        self.stopped = True

    def _down(self):
        if not self.held:
            self.held, self.combo = True, False
            self.emit("down")

    def _up(self):
        if self.held:
            self.held = False
            if not self.combo:
                self.emit("up")

    def _still_down(self) -> bool:
        """Auto-repeat sends releases while the key is still held: check the key itself."""
        time.sleep(0.04)
        keymap = self.d.query_keymap()
        return bool(keymap[self.code >> 3] & (1 << (self.code & 7)))

    def _loop(self):
        X = self.X
        while not self.stopped:
            ev = self.d.next_event()
            if ev.type == X.KeyPress and ev.detail == self.code:
                if self.xi:
                    self.d.ungrab_keyboard(X.CurrentTime)     # hand the keyboard back for typing
                    self.d.flush()
                self._down()
            elif ev.type == X.KeyRelease and ev.detail == self.code and not self.xi:
                if not self._still_down():
                    self._up()
            elif self.xi and ev.type == GENERIC_EVENT and ev.extension == self.xi[0]:
                detail, source = raw_key(ev.data)
                if ev.evtype == self.xi[2] and detail == self.code:
                    if self.held and not self._still_down():
                        self._up()
                elif (ev.evtype == self.xi[1] and self.held and not self.combo and detail != self.code
                      and source not in self.xtest_ids):
                    self.combo = True          # a shortcut such as Right Ctrl + C: it reaches the window as usual
                    self.emit("cancel")


# ---------- Wayland ----------
class WaylandKeys:
    def __init__(self):
        env = os.environ
        desktop = env.get("XDG_CURRENT_DESKTOP", "").upper()
        if env.get("SWAYSOCK") and shutil.which("swaymsg"):
            self.compositor = "sway"
        elif env.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
            self.compositor = "hyprland"
        elif env.get("NIRI_SOCKET") and shutil.which("niri"):
            self.compositor = "niri"
        elif "KDE" in desktop and shutil.which("kdotool"):
            self.compositor = "kde"
        else:
            self.compositor = None
        self.pids: dict = {}
        self.tool = None
        if shutil.which("wtype") and run(["wtype", "-s", "1"]).returncode == 0:
            self.tool = "wtype"
        elif shutil.which("ydotool"):
            self.tool = "ydotool"
        self.can_type = self.tool is not None

    def foreground(self):
        try:
            if self.compositor == "sway":
                node = _focused(json.loads(run(["swaymsg", "-t", "get_tree"]).stdout))
                if node:
                    self.pids[node["id"]] = node.get("pid")
                    return node["id"]
            elif self.compositor == "hyprland":
                w = json.loads(run(["hyprctl", "-j", "activewindow"]).stdout or "{}")
                if w.get("address"):
                    self.pids[w["address"]] = w.get("pid")
                    return w["address"]
            elif self.compositor == "niri":
                w = json.loads(run(["niri", "msg", "-j", "focused-window"]).stdout or "null")
                if w:
                    self.pids[w["id"]] = w.get("pid")
                    return w["id"]
            elif self.compositor == "kde":
                wid = run(["kdotool", "getactivewindow"]).stdout.decode().strip()
                if wid:
                    if wid not in self.pids:
                        self.pids[wid] = run(["kdotool", "getwindowpid", wid]).stdout.decode().strip()
                    return wid
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            log.info("could not ask the compositor for the focused window: %s", e)
            return ""                     # not None: a known desktop that failed counts as "focus moved"
        return None if self.compositor is None else ""

    def app_name(self, target) -> str:
        return comm(self.pids.get(target))

    def modifiers_down(self) -> bool:
        return False                      # Wayland does not tell other programs

    def send_edit(self, back: int, text: str):
        if self.tool == "wtype":
            # One call, everything on stdin, Backspaces as \b characters. In tests, GTK ignored a
            # call that only pressed Backspace (and the press of a lone "-k BackSpace"); typing a
            # space and erasing it again makes such an edit land. wtype reads stdin in the
            # locale's encoding, so it gets a UTF-8 one.
            run(["wtype", "-"], "\b" * back + (text or " \b"), timeout=30, env=UTF8)
        elif self.tool == "ydotool":
            if back:
                run(["ydotool", "key"] + ["14:1", "14:0"] * back, timeout=30)    # 14 = Backspace
            if text:
                run(["ydotool", "type", "-f", "-"], text, timeout=30)


def _focused(node):
    if node.get("focused"):
        return node
    for child in node.get("nodes", []) + node.get("floating_nodes", []):
        found = _focused(child)
        if found:
            return found
    return None


# ---------- on-screen pill (GTK 3) ----------
class GtkDisplay:
    def __init__(self, layer: bool):
        import gi
        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        import cairo
        from gi.repository import Gdk, GLib, Gtk
        self.Gtk, self.Gdk, self.GLib, self.cairo = Gtk, Gdk, GLib, cairo
        self.tick = None
        self.timer = None
        self.surface = None
        self.data = None
        self.visible = False
        self.scale = 1
        self.size = (0, 0)
        self.layer = layer
        win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL if layer else Gtk.WindowType.POPUP)
        if layer:
            gi.require_version("GtkLayerShell", "0.1")
            from gi.repository import GtkLayerShell as L
            if not L.is_supported():
                raise RuntimeError("this Wayland desktop has no layer-shell (GNOME): no pill")
            L.init_for_window(win)
            L.set_layer(win, L.Layer.OVERLAY)
            L.set_anchor(win, L.Edge.BOTTOM, True)
            L.set_margin(win, L.Edge.BOTTOM, MARGIN)
            L.set_keyboard_mode(win, L.KeyboardMode.NONE)
            L.set_namespace(win, "whisper-dictate")
        screen = win.get_screen()
        self.composited = screen.is_composited()
        visual = screen.get_rgba_visual()
        if visual is not None:
            win.set_visual(visual)
        win.set_app_paintable(True)
        win.set_decorated(False)
        win.set_accept_focus(False)
        win.set_skip_taskbar_hint(True)
        win.set_skip_pager_hint(True)
        win.set_keep_above(True)
        win.set_default_size(*SIZE)
        win.connect("draw", self._draw)
        win.connect("realize", self._realize)
        self.win = win

    def _realize(self, win):
        win.get_window().input_shape_combine_region(self.cairo.Region(), 0, 0)    # clicks pass through

    def start(self, tick):
        self.tick = tick

    def wake(self):
        self.GLib.idle_add(self._wake)

    def _wake(self):
        if self.timer is None and self._run():
            self.timer = self.GLib.timeout_add(33, self._on_timer)
        return False

    def _on_timer(self):
        keep = self._run()
        if not keep:
            self.timer = None
        return keep

    def _run(self) -> bool:
        return bool(self.tick and self.tick())

    def place(self) -> float:
        display = self.Gdk.Display.get_default()
        if self.layer:
            gdk_win = self.win.get_window()
            monitor = (display.get_monitor_at_window(gdk_win) if gdk_win else None) or \
                display.get_primary_monitor() or display.get_monitor(0)
            return float(monitor.get_scale_factor()) if monitor else 1.0
        _, x, y = display.get_default_seat().get_pointer().get_position()
        monitor = display.get_monitor_at_point(x, y)
        area = monitor.get_workarea()
        self.win.move(area.x + (area.width - SIZE[0]) // 2, area.y + area.height - SIZE[1] - MARGIN)
        return float(monitor.get_scale_factor())

    def show(self, img, alpha: float):
        cairo = self.cairo
        if not self.composited:
            alpha = 1.0                   # no compositor: no fading, corners cut by a window shape below
        img = with_alpha(img, alpha)
        w, h = img.size
        scale = max(1.0, w / SIZE[0])
        self.data = bytearray(bgra_premultiplied(img))
        self.surface = cairo.ImageSurface.create_for_data(self.data, cairo.FORMAT_ARGB32, w, h, w * 4)
        self.surface.set_device_scale(scale, scale)
        size = (round(w / scale), round(h / scale))
        if size != self.size:
            self.size = size
            self.win.resize(*size)
            self.win.set_size_request(*size)
        if not self.composited:
            self.win.shape_combine_region(self.Gdk.cairo_region_create_from_surface(self.surface))
        if not self.visible:
            self.win.show_all()
            self.visible = True
        self.win.queue_draw()

    def hide(self):
        self.win.hide()
        self.visible = False

    def _draw(self, widget, cr):
        cr.set_operator(self.cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        if self.surface is not None:
            cr.set_source_surface(self.surface, 0, 0)
            cr.paint()
        return True


def font_files() -> list[str]:
    files = []
    if shutil.which("fc-match"):
        for pattern in ("Inter:semibold", "Cantarell:bold", "Noto Sans:semibold", "sans-serif:semibold"):
            out = run(["fc-match", "-f", "%{file}", pattern]).stdout.decode().strip()
            if out and out not in files:
                files.append(out)
    return files + ["DejaVuSans-Bold.ttf", "DejaVuSans.ttf", "LiberationSans-Bold.ttf"]


# ---------- the platform ----------
class Platform:
    default_hotkey = "ctrl_r"
    default_slow_apps: dict = {}
    paste_keys = "Ctrl+V"

    def __init__(self):
        env = os.environ
        self.wayland = bool(env.get("WAYLAND_DISPLAY"))
        if not self.wayland and not env.get("DISPLAY"):
            raise SystemExit("no desktop session found: neither WAYLAND_DISPLAY nor DISPLAY is set")
        self.name = "linux-wayland" if self.wayland else "linux-x11"
        state = Path(env.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
        self.app_dir = state / "whisper-dictate"
        self.keys = WaylandKeys() if self.wayland else X11Keys()
        self.font_files = font_files()
        self.layer = False
        if self.wayland:
            if "GNOME" in env.get("XDG_CURRENT_DESKTOP", "").upper() and env.get("DISPLAY"):
                env.setdefault("GDK_BACKEND", "x11")     # GNOME has no layer-shell: pill through XWayland
            else:
                self.layer = True
        me = f"{sys.executable} {Path(__file__).with_name('dictate.py')}"
        self.hotkey_hint = (f"Wayland: add keyboard shortcuts in your desktop's settings, for example one that "
                            f"runs '{me} toggle' (press once to start, again to stop)") if self.wayland else None
        self.gtk = False
        self.loop = None
        self._lock = None
        # The tray icon talks to the desktop over D-Bus; without a session bus it would hang
        bus = env.get("DBUS_SESSION_BUS_ADDRESS") or os.path.exists(f"/run/user/{os.getuid()}/bus")
        self.no_tray_reason = None if bus else "no D-Bus session bus (DBUS_SESSION_BUS_ADDRESS)"

    def setup(self):
        pass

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
        if self.wayland:
            return None
        return X11Hotkey(name, emit, self.keys)

    def display(self):
        try:
            d = GtkDisplay(self.layer)
        except Exception as e:
            log.info("no on-screen pill: %s", e)
            return None
        self.gtk = True
        return d

    def clipboard(self, text: str) -> bool:
        tools = ([["wl-copy"]] if self.wayland else []) + [["xclip", "-selection", "clipboard"], ["xsel", "-ib"]]
        for cmd in tools:
            if shutil.which(cmd[0]):
                # these tools stay in the background to serve the clipboard: do not wait for their output
                try:
                    done = subprocess.run(cmd, input=text.encode(), stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL, timeout=5, check=False)
                    if done.returncode == 0:
                        return True
                except subprocess.TimeoutExpired:
                    return True
        return False

    def open_path(self, path: Path):
        subprocess.Popen(["xdg-open", str(path)])

    def input_devices(self, sd) -> list[tuple[int, str]]:
        return [(i, d["name"]) for i, d in enumerate(sd.query_devices()) if d["max_input_channels"] > 0]

    def main_loop(self, icon):
        if icon:
            try:
                icon.run()                # pystray runs the GLib main loop, which also drives the pill
            except Exception as e:        # its clean-up fails when no notification service runs (bare window managers)
                log.info("tray clean-up: %s", e)
        elif self.gtk:
            from gi.repository import GLib
            self.loop = GLib.MainLoop()
            self.loop.run()
        else:
            threading.Event().wait()

    def quit(self, icon):
        if icon:
            icon.stop()
        elif self.loop:
            self.loop.quit()
        else:
            os._exit(0)

    def run_ui(self, fn):
        if not self.gtk:
            fn()
            return
        from gi.repository import GLib
        loop = GLib.MainLoop()

        def work():
            try:
                fn()
            finally:
                GLib.idle_add(loop.quit)
        threading.Thread(target=work, daemon=True).start()
        loop.run()
