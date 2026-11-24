"""WindowTyper: what gets erased and typed as the transcript changes."""
import threading
import time

from dictate_typing import WindowTyper, common_prefix
from fakes import FakeKeys


def test_common_prefix():
    assert common_prefix("Send the report", "Send the rep") == 12
    assert common_prefix("", "abc") == 0
    assert common_prefix("abc", "abc") == 3


def test_live_words_fix_only_what_changed():
    keys = FakeKeys()
    t = WindowTyper(keys, "editor")
    assert t.show("Send the") == "ok"
    assert t.show("Send the Quarterly report") == "ok"
    assert t.show("Send the quarterly report to") == "ok"
    assert keys.text == "Send the quarterly report to"
    assert keys.calls == [(0, "Send the"), (0, " Quarterly report"), (16, "quarterly report to")]
    assert (t.updates, t.fixes, t.erased) == (3, 1, 16)


def test_live_pass_never_shortens_the_text():
    """A pass that only lacks the ending is usually a cut-off word: erasing it would flicker."""
    keys = FakeKeys()
    t = WindowTyper(keys, "editor")
    t.show("Send the report")
    assert t.show("Send the rep") == "ok"
    assert keys.text == "Send the report" and t.updates == 1


def test_final_text_can_shorten():
    keys = FakeKeys()
    t = WindowTyper(keys, "editor")
    t.show("Send the report um")
    t.show("Send the report.", final=True)
    assert keys.text == "Send the report."


def test_nothing_is_typed_after_focus_moves():
    keys = FakeKeys()
    t = WindowTyper(keys, "editor")
    t.show("Send the")
    keys.focus = "chat"
    assert t.show("Send the report") == "moved"
    keys.focus = "editor"                       # coming back does not resume: the user may have typed
    assert t.show("Send the report to") == "moved"
    assert keys.text == "Send the"


def test_unknown_focus_types_anyway():
    """target None: the desktop cannot say which window has focus (some Wayland desktops)."""
    keys = FakeKeys(focus=None)
    t = WindowTyper(keys, None)
    keys.focus = "something"
    assert t.show("hello", final=True) == "ok"
    assert keys.text == "hello"


def test_held_shortcut_keys_make_it_busy():
    keys = FakeKeys()
    keys.mods = True
    t = WindowTyper(keys, "editor")
    assert t.show("hello", final=True, wait_modifiers=0.1) == "busy"
    assert keys.text == ""


def test_waits_for_shortcut_keys_to_be_let_go():
    keys = FakeKeys()
    keys.mods = True
    threading.Timer(0.1, lambda: setattr(keys, "mods", False)).start()
    t = WindowTyper(keys, "editor")
    assert t.show("hello", final=True, wait_modifiers=2.0) == "ok"
    assert keys.text == "hello"


def test_slow_apps_get_one_key_at_a_time():
    keys = FakeKeys()
    t = WindowTyper(keys, "editor", key_delay=0.001)
    t.show("abc")
    t.show("abd", final=True)
    assert keys.calls == [(0, "a"), (0, "b"), (0, "c"), (1, ""), (0, "d")]
    assert keys.text == "abd" and t.typed == "abd"


def test_slow_typing_stops_the_moment_focus_moves():
    keys = FakeKeys()

    def leave_after_two(k):
        if len(k.calls) == 2:
            k.focus = "chat"
    keys.after_key = leave_after_two
    t = WindowTyper(keys, "editor", key_delay=0.001)
    assert t.show("abcdef", final=True) == "moved"
    assert keys.text == "ab" and t.typed == "ab"


def test_no_edit_when_nothing_changed():
    keys = FakeKeys()
    t = WindowTyper(keys, "editor")
    t.show("same")
    start = time.monotonic()
    assert t.show("same", final=True) == "ok"
    assert len(keys.calls) == 1 and time.monotonic() - start < 0.05
