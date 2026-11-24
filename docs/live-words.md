# Live words

![Live words in a text window on Linux: the words appear while talking, "team: The" fixes itself to "team, the", and the pill shows the voice level](images/live-words.gif)

Whisper is not a streaming model. It wants a whole stretch of speech, and it uses the words around each word to get spelling, numbers and punctuation right. Cutting speech into small pieces and transcribing each piece on its own loses that. The same 11-second recording, sent to the same server:

| How | Result |
|---|---|
| Whole recording at once | Quick update for the team, the Lisbon launch moves to Thursday the 14th, so let's review the budget at 3.30 and send the final slides to Dana tonight. |
| Cut into 2 s pieces | Quick update for the team \| The Lisbon launch moves to 3.5. \| Thursday 14th \| Let's review the budget at 3.30 \| and send the final slides to Dana. \| Tonight. |

## What the dictation does instead

1. About once a second, send **everything said so far** to the server again.
2. Compare the answer with what is already in the window. Erase (Backspace) only from the first character that differs, then type the new ending.
3. Hold back the newest word while you are talking, because it is often cut off mid-word. It shows once you pause.
4. Ignore a re-read that only comes back *shorter*; erasing there makes text flicker. Only real disagreements erase.
5. When you let go, one full pass over the whole recording corrects the text to its final form.

```mermaid
sequenceDiagram
  participant You
  participant App as Dictation app
  participant S as whisper-server
  participant W as Focused window
  You->>App: hold the hotkey, talk
  loop about once a second
    App->>S: everything said so far
    S-->>App: text
    App->>W: Backspace what changed, type the new ending
  end
  You->>App: let go
  App->>S: the whole recording
  S-->>App: final text
  App->>W: correct to the final text (often nothing left to do)
```

The recording in the GIF above, edit by edit (RTX 3090 server):

| Time | Erased | Typed |
|---|---|---|
| 1.2 s | | `Quick update for` |
| 2.2 s | | ` the` |
| 3.2 s | | ` team, the` |
| 4.2 s | 5 letters | `: The Lisbon launch moves` |
| 5.2 s | | ` to Thursday` |
| 6.3 s | 37 letters | `, the Lisbon launch moves to Thursday` |
| 7.3 s | | ` the 14th, so let's review the` |
| 8.3 s to 11.4 s | | ` budget at 3.30 and send the final slides to Dana tonight.` |
| 12.3 s | | final pass: nothing left to fix |

## Typing into any window

The app presses keys, like a very fast typist: Backspaces, then the characters. It never presses Enter, and the text is always one line.

| System | How it types | Notes |
|---|---|---|
| Windows | `SendInput`, characters as Unicode key presses | Each edit is one block that your own key presses cannot land in the middle of. Independent of the keyboard layout |
| macOS | Quartz keyboard events with Unicode text | Needs the Accessibility permission. Not tested yet |
| Linux X11 | XTEST | Characters your keyboard layout lacks get a spare key code for a moment |
| Linux Wayland | `wtype`, else `ydotool`, else the clipboard | `wtype` needs the compositor's virtual keyboard: Sway (tested) and other wlroots desktops such as Hyprland have it. Where it is missing (GNOME), `ydotool` can type, or the text goes to the clipboard when you let go |

- The hotkey is hidden from other programs while you hold it, so letters typed meanwhile do not turn into shortcuts (Right Ctrl + C in a terminal would be Ctrl+C). If you press another key while holding it, the dictation is cancelled and the hotkey plus that key reach the window as usual, so Right Ctrl + C still copies.
- Before every edit the app checks that the same window still has focus. If you switched away, live words stop and the final text goes to the clipboard instead. On desktops that do not say which window has focus (GNOME on Wayland), live words are off and the text is typed once when you let go.
- It never erases more than it typed in this dictation.
- On Linux X11, a held Ctrl, Alt, Shift or Super would apply to the typed keys too, so with such a hotkey the text is typed when you let go. Pick `menu`, `pause` or `scroll_lock` for live words there.

Some programs cannot keep up with keys typed at full speed. Windows 11 Notepad drops, repeats and reorders letters even at one key every 2 ms, and needs about 25 ms per key; it is in `slow_apps` by default. Add any program that shows jumbled letters:

```json
{ "slow_apps": { "notepad.exe": 25, "other.exe": 25 } }
```

On Linux and macOS, the program name is the process name (`ps` shows it), for example `gedit`.

## Tested apps

A recording played through a fake microphone into the real app and a real server; then what each app ended up with was read back and compared with the final transcript.

| System | App | Live corrections | Final text exact |
|---|---|---|---|
| Windows 11 | Windows Terminal, SSH to a Linux bash prompt | yes | yes |
| Windows 11 | Git Bash window (mintty), SSH to a Linux bash prompt | yes | yes |
| Windows 11 | VS Code editor | yes | yes |
| Windows 11 | Firefox text area | yes | yes |
| Windows 11 | Chrome rich text editor (contenteditable, as in chat apps) | yes | yes |
| Windows 11 | Notepad | yes, with `slow_apps` | yes |
| Linux X11 (Openbox) | GTK text window, hotkey held through XTEST | yes | yes |
| Linux Wayland (Sway) | GTK text window, typed by `wtype` | yes | yes |
| macOS | | not tested yet | |

The Linux tests run in containers on every change (`tests/linux/`). Not covered: the hotkey pressed by hand (the app ignores simulated key presses on purpose, except in the Linux test), web-based terminals.

## What it costs

Each re-read covers everything said so far, so the cost grows with the length of one dictation. Measured with 60 s of continuous talking against an RTX 3090 (whisper.cpp v1.9.5, large-v3-turbo 8-bit):

| Time talking | One re-read | Server busy |
|---|---|---|
| 0 to 15 s | 0.4 s | 38% |
| 15 to 30 s | 0.7 s | 70% |
| 30 to 45 s | 1.1 s | 87% |
| 45 to 60 s | 1.5 s | 89% |

- GPU: about 12 W more on average, peaks around 180 W; no extra GPU memory.
- CPU on the server: about one core while you talk.
- Network: about 0.7 MB/s at the 60 s mark (the whole recording is uploaded each time).
- Final pass: 0.4 s for a short dictation, 1.7 s for 60 s. If a re-read is still running when you let go, the final pass waits for it.
- Other requests to the same server wait their turn (about a second).

Dictating in bites of 10 to 30 seconds keeps it cheap. Turn live words off with `"live": false`, or for one program with `live_skip`. Without a GPU, turn them off: a CPU needs several seconds per re-read.
