"""
dictate_typing: keeps the text typed into one window in step with the latest transcript.

This part only decides what to erase and what to type. The keys themselves are pressed by the
platform module (dictate_windows, dictate_macos or dictate_linux), through a `keys` object with:

  foreground()       the window that has focus now (None when the desktop cannot tell)
  modifiers_down()   Ctrl, Alt, Cmd or the Windows key held (typed letters would become shortcuts)
  send_edit(n, s)    press Backspace n times, then type s
"""
from __future__ import annotations

import time


def common_prefix(a: str, b: str) -> int:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return i


class WindowTyper:
    """
    Keeps the text typed into one window in step with the latest transcript. Each update
    Backspaces only the characters that changed since the last one (never more than this
    dictation typed) and types the new ending.

    target is the window that had focus when dictation started. None means the desktop cannot
    say which window has focus (some Wayland desktops); then nothing can be checked, and the
    caller only uses the final text.

    key_delay > 0 types one key at a time with that pause, for programs that lose keys typed
    at full speed (Windows 11 Notepad needs about 25 ms).
    """

    def __init__(self, keys, target, key_delay: float = 0.0):
        self.keys = keys
        self.target = target
        self.key_delay = key_delay
        self.typed = ""
        self.moved = False      # focus left the window: no more typing into it
        self.closed = False     # final text is in: live updates must not touch it any more
        self.updates = 0        # edits sent
        self.fixes = 0          # edits that had to remove earlier text
        self.erased = 0         # characters removed in total
        self.trace: list[tuple[float, int, str]] = []

    def _focus_left(self) -> bool:
        return self.target is not None and self.keys.foreground() != self.target

    def show(self, text: str, final: bool = False, wait_modifiers: float = 0.0) -> str:
        """Make the window show `text`. Returns "ok", "moved" (other window) or "busy" (Ctrl/Alt/Cmd held).
        Live updates (final=False) never just shorten the text: a pass that only lacks the ending
        is usually a cut-off word, and erasing it would make the text flicker."""
        if self.moved:
            return "moved"
        if not final and self.typed.startswith(text):
            return "ok"
        deadline = time.monotonic() + wait_modifiers
        while self.keys.modifiers_down():
            if time.monotonic() >= deadline:
                return "busy"
            time.sleep(0.05)
        if self._focus_left():
            self.moved = True
            return "moved"
        keep = common_prefix(self.typed, text)
        back, add = len(self.typed) - keep, text[keep:]
        if not (back or add):
            return "ok"
        self.updates += 1
        self.fixes += 1 if back else 0
        self.erased += back
        self.trace.append((time.monotonic(), back, add))
        if not self.key_delay:
            self.keys.send_edit(back, add)
            self.typed = text
            return "ok"
        removed = added = 0
        for step in range(back + len(add)):
            if self._focus_left():             # checked before every key while typing slowly
                self.moved = True
                break
            if step < back:
                self.keys.send_edit(1, "")
                removed += 1
            else:
                self.keys.send_edit(0, add[added])
                added += 1
            time.sleep(self.key_delay)
        self.typed = self.typed[:len(self.typed) - removed] + add[:added]
        return "moved" if self.moved else "ok"
