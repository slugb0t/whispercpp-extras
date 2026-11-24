"""A plain GTK 3 text window for the desktop test. Whatever is typed into it is written to the
file given as the first argument after every change, so the test can read it back. SIGUSR1
empties it (between test cases)."""
import sys

import gi
from gi.repository import GLib

GLib.set_prgname("lt-target")          # the tests find the window by this (X11 class, Wayland app id)
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk  # noqa: E402

out = sys.argv[1]
open(out, "w").close()

win = Gtk.Window(title="Notes")
win.set_default_size(980, 250)
win.move(60, 40)
css = Gtk.CssProvider()
css.load_from_data(b"textview, textview text { font: 20px Inter, sans-serif; color: #1f2328; background: #ffffff; }")
Gtk.StyleContext.add_provider_for_screen(win.get_screen(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD, left_margin=22, right_margin=22, top_margin=18)
buf = view.get_buffer()


def changed(b):
    with open(out, "w", encoding="utf-8") as f:
        f.write(b.get_text(b.get_start_iter(), b.get_end_iter(), False))


buf.connect("changed", changed)
GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, 10, lambda: buf.set_text("") or True)     # 10 = SIGUSR1
win.add(view)
win.connect("destroy", Gtk.main_quit)
win.show_all()
view.grab_focus()
Gtk.main()
