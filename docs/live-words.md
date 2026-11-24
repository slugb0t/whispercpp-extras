# Live words

Whisper is not a streaming model. It wants a whole stretch of speech, and it uses the words around each word to get spelling, numbers and punctuation right. Cutting speech into small pieces and transcribing each piece on its own loses that:

| Input | Whole recording at once | Cut into 2 s pieces |
|---|---|---|
| "Check the Proxmox container 107, then restart Syncthing ..." | correct | "Container 106. \| 7, then Restart Sync Things" |
| "ask not what your country can do for you" | correct | "Ask \| Not what your country \| What country can do for you?" |

## What the dictation does instead
1. About once a second, send **everything said so far** to the server again.
2. Compare the answer with what is already in the window. Erase (Backspace) only from the first character that differs, then type the new ending.
3. Hold back the newest word while you are talking, because it is often cut off mid-word. It shows once you pause.
4. Ignore a re-read that only comes back *shorter*; erasing there makes text flicker. Only real disagreements erase.
5. When you let go, one full pass over the whole recording corrects the text to its final form.

One recorded run (18 s of speech), the edits typed into the window:

| Time | Erased | Typed |
|---|---|---|
| 1.2 s | | `Check the` |
| 2.2 s | | ` Proxmox Container` |
| 4.3 s | | ` 107, then restart` |
| 6.4 s | 50 letters | `container 107, then restart Syncthing and open the Obsidian` |
| 11.4 s | 27 letters | `. And so my fellow Americans,` |
| 19.0 s | | final pass: the rest |

## Typing into any window
Text is typed with Windows `SendInput`: Backspaces, then the characters as Unicode key presses (independent of keyboard layout, never Enter). Each edit is one `SendInput` call, which Windows inserts as one block, so your own key presses cannot land in the middle of it.

- The hotkey is swallowed by the keyboard hook, so programs never see it. Otherwise letters typed while you hold Right Ctrl would arrive as Ctrl+letter (in a terminal, Ctrl+C or Ctrl+D). If you press another key while holding it, the dictation is cancelled and the hotkey plus that key are sent on, so Right Ctrl+C still copies.
- Before every edit the app checks that the same window still has focus. If you switched away, live words stop and the final text goes to the clipboard instead.
- It never erases more than it typed in this dictation.

Some programs cannot keep up with keys typed at full speed. Windows 11 Notepad drops, repeats and reorders letters even at one key every 2 ms, and needs about 25 ms per key; it is in `slow_apps` by default. Add any program that shows jumbled letters:

```json
{ "slow_apps": { "notepad.exe": 25, "other.exe": 25 } }
```

## Tested apps
An 18-second recording played through a fake microphone into the real app and server; then what each app ended up with was read back and compared with the final transcript.

| App | Live corrections | Final text exact |
|---|---|---|
| Windows Terminal, SSH to a Linux bash prompt | yes | yes |
| Git Bash window (mintty), SSH to a Linux bash prompt | yes | yes |
| VS Code editor | yes | yes |
| Firefox text area | yes | yes |
| Chrome rich text editor (contenteditable, as in Slack or claude.ai) | yes | yes |
| Windows 11 Notepad | yes, with `slow_apps` | yes |

Not covered by that test: the hotkey pressed by hand (the app ignores simulated key presses on purpose), Proxmox's web shell, Obsidian.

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

Dictating in bites of 10 to 30 seconds keeps it cheap. Turn live words off with `"live": false`, or for one program with `live_skip`.
