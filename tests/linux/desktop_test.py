"""
Linux desktop test for dictation. run.sh runs it inside the test container, on X11 (Xvfb +
Openbox) and on Wayland (headless Sway).

A fake microphone plays audio in real time into the real Dictation class. The real Linux code
types into a GTK test window (XTEST on X11, wtype on Wayland), and the window's text is read
back and compared with the final transcript.

  python desktop_test.py hotkey KEY   X11: hold KEY (pressed through XTEST), then let go
  python desktop_test.py command      any session: "dictate.py toggle" from another process

Audio: --wav FILE (real speech, for a real server in WHISPER_URL), else made-up speech for
tests/mock_whisper.py. --frames DIR saves a screenshot every 100 ms (for the README's GIF).
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fakes  # noqa: E402  (also puts dictate/ on the path)

import dictate  # noqa: E402
import dictate_linux  # noqa: E402

PILL_FRAMES = [0]
TARGET_FILE = Path(os.environ.get("TARGET_FILE", "/tmp/lt-target.txt"))


def focus_target():
    if os.environ.get("WAYLAND_DISPLAY"):
        subprocess.run(["swaymsg", '[app_id="lt-target"] focus'], check=True, capture_output=True)
    else:
        subprocess.run(["xdotool", "search", "--sync", "--class", "lt-target", "windowactivate", "--sync"], check=True)
    time.sleep(0.3)


def capture(frames: Path, stop: threading.Event):
    frames.mkdir(parents=True, exist_ok=True)
    i = 0
    t0 = time.monotonic()
    while not stop.is_set():
        path = frames / f"{i:04d}.png"
        if os.environ.get("WAYLAND_DISPLAY"):
            subprocess.run(["grim", str(path)], check=False)
        else:
            from PIL import ImageGrab
            ImageGrab.grab(xdisplay=os.environ["DISPLAY"]).save(path)
        i += 1
        time.sleep(max(0.0, t0 + i * 0.1 - time.monotonic()))


def press(keysym: str, down: bool):
    from Xlib import X, XK, display
    from Xlib.ext import xtest
    d = display.Display()
    code = d.keysym_to_keycode(XK.string_to_keysym(dictate_linux.KEYSYMS.get(keysym, keysym)))
    xtest.fake_input(d, X.KeyPress if down else X.KeyRelease, code)
    d.sync()
    d.close()


def wait_done(d):
    fakes.wait_done(d)
    time.sleep(0.8)                  # let the window write its file


def window_text(want: str, seconds: float = 5.0) -> str:
    """The test window's text once it matches, or after `seconds`: on a slow machine the last
    keystrokes can still be on their way when the dictation itself is done."""
    end = time.monotonic() + seconds
    got = TARGET_FILE.read_text(encoding="utf-8")
    while got != want and time.monotonic() < end:
        time.sleep(0.1)
        got = TARGET_FILE.read_text(encoding="utf-8")
    return got


def report(d, extra: dict) -> int:
    want = d.last_text
    got = window_text(want)
    t = d.typer
    extra.setdefault("checks", {})["pill shown"] = PILL_FRAMES[0] > 0
    result = {"session": d.p.name, "match": got == want, "want": want, "got": got, "edits": t.updates,
              "fixes": t.fixes, "erased": t.erased, "moved": t.moved,
              "trace": [(round(ts - d.started, 1), b, a) for ts, b, a in t.trace], **extra}
    ok = result["match"] and bool(want.strip()) and all(extra.get("checks", {}).values())
    print(json.dumps(result, indent=1))
    print("PASS" if ok else "FAIL", flush=True)
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("case", choices=["hotkey", "command"])
    ap.add_argument("key", nargs="?", default="pause")
    ap.add_argument("--wav", type=Path)
    ap.add_argument("--frames", type=Path)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    pcm = fakes.read_wav(a.wav) if a.wav else fakes.speech_like()
    seconds = len(pcm) / 32000

    p = dictate_linux.Platform()
    cfg = dictate.load_settings(p)
    # the command case runs the whole app as a user would, tray icon included
    cfg.update(beeps=False, overlay=True, tray=a.case == "command", live=True, hotkey=a.key)
    d = fakes.file_mic(dictate.Dictation, pcm)(cfg, p)
    show = d.overlay.display.show

    def counted(img, alpha):          # the pill must appear: count the frames drawn with something visible
        if alpha > 0:
            PILL_FRAMES[0] += 1
        show(img, alpha)
    d.overlay.display.show = counted
    subprocess.run(["pkill", "-USR1", "-f", "target_app.py"], check=False)      # empty the test window
    time.sleep(0.3)
    focus_target()
    stop = threading.Event()
    if a.frames:
        threading.Thread(target=capture, args=(a.frames, stop), daemon=True).start()
        time.sleep(0.5)
    rc = [1]

    if a.case == "hotkey":
        d.hotkey = p.hotkey(a.key, d.events.put)
        d.hotkey.start()
        threading.Thread(target=d.control, daemon=True).start()

        def steps():
            time.sleep(0.3)
            press(a.key, True)
            time.sleep(seconds + 0.4)
            press(a.key, False)
            wait_done(d)
            time.sleep(1.0)
            stop.set()
            live_expected = not d.hotkey.blocks_live
            rc[0] = report(d, {"case": f"hold {a.key}", "checks": {
                "live words as expected": (d.typer.updates > 1) == live_expected}})
        p.run_ui(steps)
    else:
        me = [sys.executable, str(fakes.ROOT / "dictate" / "dictate.py")]

        def steps():
            def cmd(c):
                return subprocess.run(me + [c], capture_output=True, text=True).stdout.strip()
            time.sleep(1.0)
            replies = [cmd("toggle")]
            time.sleep(0.5)
            replies.append(cmd("status"))
            time.sleep(seconds - 0.1)
            replies.append(cmd("toggle"))
            wait_done(d)
            replies.append(cmd("status"))
            time.sleep(1.0)
            stop.set()
            rc[0] = report(d, {"case": "dictate.py toggle", "replies": replies, "checks": {
                "replies": replies == ["ok", "recording", "ok", "idle"],
                "live words": d.typer.updates > 1, "tray icon": d.icon is not None}})
            d.quit(d.icon)

        threading.Thread(target=steps, daemon=True).start()
        d.run()
    sys.exit(rc[0])


if __name__ == "__main__":
    main()
