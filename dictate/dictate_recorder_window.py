# SPDX-License-Identifier: MIT
"""
dictate_recorder_window: the Recorder's two windows (Windows), drawn with tkinter.

  SoundCheck   before a recording: a name, the mic and the computer's sound with their levels
               right now, names and topics that help whisper spell them, then Start recording
  LiveWindow   while it records: the time, Stop recording, the transcript as it comes in, and the
               levels. Closing it does not stop the recording.

Tk runs on a thread of its own (the tray icon has the main one). UI.call(fn) runs fn there;
everything that touches a window goes through it. Controls is what the tray menu calls.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Callable

from dictate_overlay import clock as stamp, level_from_rms
from dictate_recorder import RecorderError

log = logging.getLogger("dictate")

TITLE = "Whisper dictation"
BLUE, GREY, RED, AMBER, TEXT = "#1f5fd0", "#6b7280", "#dc2626", "#b45309", "#111827"
QUIET_RMS = 100         # below this the level line reads "quiet right now"
POLL_MS = 100


class UI:
    """A Tk root (never shown) on its own thread. call(fn) runs fn on that thread, soon."""

    def __init__(self, icon=None):
        self.jobs: queue.SimpleQueue = queue.SimpleQueue()
        self.ready = threading.Event()
        self.root = None
        self.icon = icon            # a PIL image for the windows' title bar
        self.photo = None
        self.error = ""
        self.thread = threading.Thread(target=self._run, daemon=True, name="recorder-ui")
        self.thread.start()
        self.ready.wait(10)
        if self.root is None:
            raise RuntimeError(self.error or "the window toolkit did not start")

    def call(self, fn: Callable[[], None]) -> None:
        self.jobs.put(fn)

    def close(self) -> None:
        """Closes every window and ends the thread (for Quit)."""
        self.jobs.put(None)
        self.thread.join(3)

    def _run(self) -> None:
        try:
            import tkinter as tk
            self.root = tk.Tk()
            self.root.withdraw()
            if self.icon is not None:
                from PIL import ImageTk
                self.photo = ImageTk.PhotoImage(self.icon, master=self.root)
                self.root.iconphoto(True, self.photo)
        except Exception as e:
            log.exception("recorder windows")
            self.error, self.root = str(e), None
            self.ready.set()
            return
        self.ready.set()
        self.root.after(50, self._poll)
        self.root.mainloop()
        # Tk objects must go away on the thread that made them, or Tcl complains at exit
        self.photo = None
        self.root.destroy()
        self.root = None

    def _poll(self) -> None:
        while True:
            try:
                fn = self.jobs.get_nowait()
            except queue.Empty:
                break
            if fn is None:
                self.root.quit()
                return
            try:
                fn()
            except Exception:
                log.exception("recorder window")
        self.root.after(50, self._poll)


def px(widget, n: float) -> int:
    """n pixels at 100 % display scaling, in pixels on this display."""
    return int(n * float(widget.tk.call("tk", "scaling")) * 72 / 96)


class Bar:
    """A level meter: a thin bar that fills with the sound level."""

    def __init__(self, parent, width=220, height=10):
        import tkinter as tk
        width, height = px(parent, width), px(parent, height)
        self.width, self.height = width, height
        self.canvas = tk.Canvas(parent, width=width, height=height, highlightthickness=0, bg="#e5e7eb")
        self.fill = self.canvas.create_rectangle(0, 0, 0, height, width=0, fill="#16a34a")
        self.shown = 0.0

    def set(self, rms: float | None) -> None:
        v = level_from_rms(rms or 0.0)
        self.shown = max(v, self.shown * 0.7)           # quick rise, softer fall
        color = "#16a34a" if rms is not None else "#d1d5db"
        self.canvas.coords(self.fill, 0, 0, int(self.width * self.shown), self.height)
        self.canvas.itemconfigure(self.fill, fill=color)


def device_choices(names: list[str], default: str) -> list[str]:
    """Picker entries: Windows' default first (it follows Windows' choice), then each device."""
    return [f"Windows default ({default})" if default else "Windows default"] + names


def picked(choice: str, entries: list[str]) -> str:
    """The device name to record from for a picker entry; "" for Windows' default."""
    return "" if not entries or choice == entries[0] else choice


class SoundCheck:
    """Board 2: before a recording. start(name, mic, speakers, prompt) starts it, or raises
    RecorderError with what went wrong, which the window shows."""

    def __init__(self, root, backend, start: Callable[[str, str, str, str], None], open_folder: Callable[[], None],
                 mic: str = "", speakers: str = "", topics: str = "", meter=None, on_close=None, show=True):
        import tkinter as tk
        from tkinter import ttk
        from dictate_recorder import Meter
        self.root, self.backend, self.start_fn = root, backend, start
        self.make_meter = meter or (lambda m, s: Meter(m, s, backend))
        self.on_close = on_close
        self.meter = None
        self.closed = False
        top = self.top = tk.Toplevel(root)
        if not show:
            top.withdraw()
        top.title(TITLE)
        top.resizable(False, False)
        top.protocol("WM_DELETE_WINDOW", self.close)
        top.bind("<Escape>", lambda e: self.close())
        f = ttk.Frame(top, padding=16)
        f.grid(sticky="nsew")
        f.columnconfigure(1, weight=1)

        ttk.Label(f, text="Start a recording", font=("Segoe UI", 13, "bold")).grid(row=0, column=0, columnspan=3,
                                                                                    sticky="w", pady=(0, 10))
        ttk.Label(f, text="Name").grid(row=1, column=0, sticky="w")
        self.name = ttk.Entry(f, width=44)
        self.name.grid(row=1, column=1, columnspan=2, sticky="ew", pady=2)

        ttk.Label(f, text="Sound check", font=("Segoe UI", 10, "bold")).grid(row=2, column=0, columnspan=3,
                                                                              sticky="w", pady=(12, 2))
        try:
            ch = backend.choices()
        except Exception as e:
            log.warning("recorder: cannot list the devices: %s", e)
            ch = {"mics": [], "outputs": [], "mic": "", "output": ""}
        self.mics = device_choices(ch["mics"], ch["mic"])
        self.outputs = device_choices(ch["outputs"], ch["output"])
        self.rows = {}
        for r, (label, title, entries, current) in enumerate(
                (("mic", "You", self.mics, mic), ("system", "Computer sound", self.outputs, speakers))):
            ttk.Label(f, text=title).grid(row=3 + 2 * r, column=0, sticky="w", padx=(0, 10))
            box = ttk.Combobox(f, values=entries, state="readonly", width=42)
            box.set(current if current in entries else entries[0])
            box.grid(row=3 + 2 * r, column=1, columnspan=2, sticky="ew", pady=(4, 2))
            box.bind("<<ComboboxSelected>>", lambda e: self.restart())
            bar = Bar(f)
            bar.canvas.grid(row=4 + 2 * r, column=1, sticky="w", pady=(0, 4))
            note = ttk.Label(f, text="", foreground=GREY, width=30)
            note.grid(row=4 + 2 * r, column=2, sticky="w", padx=(8, 0))
            self.rows[label] = (box, bar, note)

        ttk.Label(f, text="Names and topics (optional, helps spell names right)").grid(
            row=7, column=0, columnspan=3, sticky="w", pady=(12, 2))
        self.topics = tk.Text(f, height=3, width=50, wrap="word", font=("Segoe UI", 10), relief="solid",
                              borderwidth=1)
        self.topics.insert("1.0", topics)
        self.topics.grid(row=8, column=0, columnspan=3, sticky="ew")

        where = ttk.Frame(f)
        where.grid(row=9, column=0, columnspan=3, sticky="w", pady=(10, 0))
        ttk.Label(where, text="Saved in Recordings on this PC, with a transcript.").pack(side="left")
        ttk.Button(where, text="Open folder", command=open_folder).pack(side="left", padx=8)
        ttk.Label(f, text="Tell everyone that you're recording before you start.",
                  font=("Segoe UI", 10, "bold")).grid(row=10, column=0, columnspan=3, sticky="w", pady=(10, 0))
        self.error = ttk.Label(f, text="", foreground=RED, wraplength=px(top, 440))
        self.error.grid(row=11, column=0, columnspan=3, sticky="w")

        buttons = ttk.Frame(f)
        buttons.grid(row=12, column=0, columnspan=3, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="Cancel", command=self.close).pack(side="left", padx=(0, 8))
        self.go = ttk.Button(buttons, text="Start recording", command=self.start, default="active")
        self.go.pack(side="left")
        top.bind("<Return>", lambda e: self.start() if e.widget is not self.topics else None)

        self.restart()
        self.name.focus_set()
        if show:
            top.lift()
            top.attributes("-topmost", True)
            top.after(300, lambda: top.attributes("-topmost", False))
        top.after(POLL_MS, self._poll)

    def choice(self, label: str) -> str:
        box = self.rows[label][0]
        return picked(box.get(), self.mics if label == "mic" else self.outputs)

    def restart(self) -> None:
        """(Re)opens both devices for the levels: at the start and after another device is picked."""
        if self.meter is not None:
            self.meter.close()
        self.meter = self.make_meter(self.choice("mic"), self.choice("system"))
        try:
            self.meter.start()
        except RecorderError as e:
            self.error.configure(text=str(e))
            return
        self.error.configure(text="")

    def _poll(self) -> None:
        if self.closed:
            return
        levels = self.meter.levels() if self.meter else {}
        for label, (box, bar, note) in self.rows.items():
            rms = levels.get(label)
            bar.set(rms)
            err = self.meter.errors.get(label) if self.meter else None
            if err:
                note.configure(text="cannot open it", foreground=RED)
            elif rms is not None and rms < QUIET_RMS:
                note.configure(text="quiet right now", foreground=GREY)
            else:
                note.configure(text="")
        if self.meter and self.meter.errors and not self.error.cget("text"):
            self.error.configure(text="; ".join(self.meter.errors.values()))
        self.top.after(POLL_MS, self._poll)

    def start(self) -> None:
        if self.closed:
            return
        mic, speakers = self.choice("mic"), self.choice("system")
        if self.meter is not None:              # free the devices for the recording
            self.meter.close()
            self.meter = None
        try:
            self.start_fn(self.name.get(), mic, speakers, self.topics.get("1.0", "end").strip())
        except RecorderError as e:
            log.error("recording could not start: %s", e)
            self.restart()                      # the levels again, for another try
            self.error.configure(text=f"Could not start: {e}")
            return
        self.close()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self.meter is not None:
            self.meter.close()
            self.meter = None
        self.top.destroy()
        if self.on_close:
            self.on_close()


class LiveWindow:
    """Board 3: one recording as it goes. session: a dictate_recordings.Session; stop() stops it."""

    def __init__(self, root, session, stop: Callable[[], None], open_path: Callable, hotkey: str = "",
                 on_close=None, show=True):
        import tkinter as tk
        from tkinter import ttk
        self.root, self.session, self.stop_fn, self.open_path = root, session, stop, open_path
        self.on_close = on_close
        self.closed = False
        self.version = -1
        top = self.top = tk.Toplevel(root)
        if not show:
            top.withdraw()
        top.title(f"{session.title} - {TITLE}")
        top.geometry(f"{px(top, 620)}x{px(top, 520)}")
        top.minsize(px(top, 420), px(top, 320))
        top.protocol("WM_DELETE_WINDOW", self.close)
        f = ttk.Frame(top, padding=12)
        f.pack(fill="both", expand=True)

        head = ttk.Frame(f)
        head.pack(fill="x")
        d = px(top, 14)
        self.dot = tk.Canvas(head, width=d, height=d, highlightthickness=0)
        self.dot.create_oval(d // 7, d // 7, d - d // 7, d - d // 7, fill=RED, width=0, tags="dot")
        self.dot.pack(side="left", padx=(0, 6))
        ttk.Label(head, text=session.title, font=("Segoe UI", 12, "bold")).pack(side="left")
        self.clock = ttk.Label(head, text="Recording 0:00", foreground=GREY)
        self.clock.pack(side="left", padx=10)
        self.button = ttk.Button(head, text="Stop recording", command=self.stop)
        self.button.pack(side="right")

        self.status = ttk.Label(f, text="", foreground=GREY, wraplength=px(top, 580))
        self.status.pack(fill="x", pady=(6, 4))

        body = ttk.Frame(f)
        body.pack(fill="both", expand=True)
        self.text = tk.Text(body, wrap="word", font=("Segoe UI", 10), relief="flat", padx=8, pady=6,
                            state="disabled", cursor="arrow")
        scroll = ttk.Scrollbar(body, command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        self.text.tag_configure("time", foreground=GREY)
        self.text.tag_configure("You", foreground=BLUE, font=("Segoe UI", 10, "bold"))
        self.text.tag_configure("Others", foreground=TEXT, font=("Segoe UI", 10, "bold"))
        self.text.tag_configure("note", foreground=GREY, font=("Segoe UI", 10, "italic"))

        levels = ttk.Frame(f)
        levels.pack(fill="x", pady=(8, 0))
        self.bars = {}
        for label, title in (("mic", "You"), ("system", "Others")):
            ttk.Label(levels, text=title, width=7).pack(side="left")
            bar = Bar(levels, width=160)
            bar.canvas.pack(side="left", padx=(0, 16))
            self.bars[label] = bar
        keys = f", and {hotkey} still dictates" if hotkey else ""
        ttk.Label(f, foreground=GREY, wraplength=px(top, 580), justify="left",
                  text="Saved on this PC as it records, in Recordings. If the server drops out, the recording goes "
                       "on and the transcript catches up when it is back. You can close this window: the "
                       f"recording goes on{keys}.").pack(fill="x", pady=(8, 0))
        if show:
            top.lift()
        self._poll()

    def stop(self) -> None:
        if self.session.stopping:
            self.open_path(self.session.folder)
            return
        self.button.configure(state="disabled")
        self.stop_fn()

    def _poll(self) -> None:
        if self.closed:
            return
        s = self.session
        st = s.status()
        seconds = st["seconds"]
        clock = stamp(seconds)
        if not s.stopping:
            self.clock.configure(text=f"Recording {clock}")
            on = int(time.monotonic() * 2) % 2 == 0
            self.dot.itemconfigure("dot", fill=RED if on else "#fca5a5")
            for label, bar in self.bars.items():
                bar.set((st[label] or {}).get("live") if st[label] else None)
        else:
            self.dot.itemconfigure("dot", fill=GREY)
            self.clock.configure(text=f"Stopped at {clock}")
            self.button.configure(text="Open folder", state="normal")
            for bar in self.bars.values():
                bar.set(0.0)
        self.status.configure(**self.status_line(st))
        if st["version"] != self.version:
            self.version = st["version"]
            self.fill(s.snapshot())
        self.top.after(POLL_MS * 2, self._poll)

    @staticmethod
    def status_line(st: dict) -> dict:
        if st["error"]:
            return {"text": f"The recording stopped: {st['error']}. What was recorded is kept.", "foreground": RED}
        if st["finished"]:
            n = st["missing"]
            if n:
                return {"text": f"Saved. {n} part{'s' if n != 1 else ''} could not be transcribed: the transcript "
                                "says which, and their audio is in the folder.", "foreground": AMBER}
            return {"text": "Saved. The transcript is in the folder next to the audio.", "foreground": "#15803d"}
        if st["offline"]:
            if not st["recording"]:
                return {"text": f"{st['offline']}: trying a little longer. The audio is saved.", "foreground": RED}
            return {"text": f"{st['offline']}: still recording. The transcript catches up when the server is back.",
                    "foreground": RED}
        problems = "; ".join(st["problems"])
        if problems:
            return {"text": problems, "foreground": AMBER}
        if st["waiting"]:
            n = st["waiting"]
            return {"text": f"Transcribing ({n} part{'s' if n != 1 else ''} to go)", "foreground": GREY}
        return {"text": "The transcript shows up here about a minute behind.", "foreground": GREY}

    def fill(self, lines) -> None:
        t = self.text
        at_end = t.yview()[1] >= 0.99
        t.configure(state="normal")
        t.delete("1.0", "end")
        for when, who, text, state in lines:
            t.insert("end", f"{when}  ", "time")
            if who:
                t.insert("end", f"{who}  ", who)
            if state == "done":
                t.insert("end", text + "\n\n")
            elif state == "waiting":
                t.insert("end", "(waiting for the server)\n\n", "note")
            else:
                t.insert("end", f"(not transcribed: {text})\n\n", "note")
        t.configure(state="disabled")
        if at_end:
            t.see("end")

    def raise_(self) -> None:
        self.top.deiconify()
        self.top.lift()
        self.top.focus_force()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.top.destroy()
        if self.on_close:
            self.on_close()


class Controls:
    """What the tray menu calls: Start recording (with the sound check), Show recording, Stop recording.
    recordings: a dictate_recordings.Recordings. Without tkinter, Start recording starts right away."""

    def __init__(self, recordings, open_path: Callable, hotkey: str = "", topics: str = "", icon=None,
                 on_error: Callable[[str], None] | None = None):
        self.recordings, self.open_path, self.hotkey = recordings, open_path, hotkey
        self.icon = icon
        self.on_error = on_error or (lambda msg: None)
        self.topics = topics
        self.ui: UI | None = None
        self.check: SoundCheck | None = None
        self.live: LiveWindow | None = None
        self.lock = threading.Lock()

    def _ui(self) -> UI | None:
        with self.lock:
            if self.ui is None:
                try:
                    self.ui = UI(self.icon)
                except Exception as e:
                    log.error("recorder: no windows (%s), recording with the default devices", e)
                    return None
            return self.ui

    def start(self) -> None:
        """Tray: Start recording. Shows the sound check (or the running recording)."""
        if self.recordings.recording:
            self.show()
            return
        ui = self._ui()
        if ui is None:
            self.start_now()
            return
        ui.call(self._open_check)

    def start_now(self) -> str:
        """Starts with the devices picked last (Windows' defaults at first). Returns "ok" or why not."""
        try:
            self.recordings.start()
        except RecorderError as e:
            log.error("recording could not start: %s", e)
            self.on_error(str(e))
            return f"could not start: {e}"
        return "ok"

    def stop(self) -> None:
        self.recordings.stop()

    def show(self) -> None:
        """Tray: Show recording."""
        s = self.recordings.session or self.recordings.last
        ui = self._ui() if s is not None else None
        if ui is not None:
            ui.call(lambda: self._open_live(s))

    def open_folder(self) -> None:
        root = self.recordings.root
        root.mkdir(parents=True, exist_ok=True)
        self.open_path(root)

    def close(self) -> None:
        """For Quit: closes the windows (and the sound check's devices), then Tk."""
        if self.ui is not None:
            self.ui.call(self._close_windows)
            self.ui.close()

    # ---------- on the UI thread ----------
    def _close_windows(self) -> None:
        for w in (self.check, self.live):
            if w is not None:
                w.close()
        self.check = self.live = None      # let go of Tk's objects here, on its own thread

    def _open_check(self) -> None:
        if self.check is not None and not self.check.closed:
            self.check.top.deiconify()
            self.check.top.lift()
            return
        try:
            from dictate_recorder import WasapiBackend
            backend = WasapiBackend()
        except RecorderError as e:
            log.error("recording: %s", e)
            self.on_error(str(e))
            return
        self.check = SoundCheck(self.ui.root, backend, self._start_from_check, self.open_folder,
                                self.recordings.mic, self.recordings.speakers, self.topics,
                                on_close=lambda: backend.close())

    def _start_from_check(self, name: str, mic: str, speakers: str, topics: str) -> None:
        self.topics = topics
        s = self.recordings.start(mic, speakers, name, topics)
        self._open_live(s)

    def _open_live(self, s) -> None:
        if self.live is not None and not self.live.closed:
            if self.live.session is s:
                self.live.raise_()
                return
            self.live.close()
        self.live = LiveWindow(self.ui.root, s, self.stop, self.open_path, self.hotkey)
