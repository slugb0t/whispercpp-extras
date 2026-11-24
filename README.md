# whispercpp-extras

Add-ons for a [whisper.cpp](https://github.com/ggml-org/whisper.cpp) speech-to-text server:

- **Hold-to-talk dictation for Windows.** Hold a key, talk, let go. Words appear in whatever window has focus while you talk, fix themselves as more speech comes in, and get one last correction from a full pass when you let go. A small on-screen pill shows that it is listening.
- **`transcribe`**, a command for files: voice memos, recordings, videos, subtitles.
- **Server scripts** to build whisper.cpp with CUDA, fetch and verify the models, run `whisper-server` as a hardened systemd service, and check for new whisper.cpp releases. Tested in an unprivileged Proxmox container sharing the host's GPU.

**This is not a fork.** whisper.cpp is built unchanged from its official release tags, and everything here talks to its stock `whisper-server` over HTTP. This repo only maintains the tools around it.

![The on-screen pill: recording, transcribing, nothing heard, mic silent, copied to clipboard, server not reachable](docs/images/pill-states.png)

## How it fits together

```mermaid
flowchart LR
  D["Windows dictation<br>hold Right Ctrl"] -->|audio, about once a second| S["whisper-server<br>(whisper.cpp, unchanged)"]
  T["transcribe<br>bash + curl"] -->|any audio or video file| S
  P["Phone shortcut<br>or browser"] -->|upload| S
  S --> G[NVIDIA GPU]
```

All clients use one OpenAI-style endpoint: `POST http://<server>:<port>/v1/audio/transcriptions`.

## What is in the repo

| Path | What it is |
|---|---|
| `windows/dictate.py` | The dictation app: tray icon, global hotkey, microphone, live words, final pass |
| `windows/dictate_overlay.py` | The on-screen pill (layered Win32 window drawn with Pillow; never takes focus, clicks go through) |
| `windows/dictate_typing.py` | Types and corrects text in any window with key presses (Backspace only what changed) |
| `windows/dictate_sounds.py` | Soft chimes for start, stop and problems, generated at start-up |
| `cli/transcribe` | Command-line client for files |
| `server/whisper-build` | Build a whisper.cpp release with CUDA into `/opt/whisper.cpp/<tag>` (side by side, so switching back is one symlink) |
| `server/whisper-model-fetch` | Download large-v3-turbo (8-bit) and the Silero VAD model, checking SHA-256 |
| `server/whisper-server.service` | systemd unit with sandboxing and a memory cap |
| `server/whisper-update-check` | Compare the installed whisper.cpp with the latest release |
| `WHISPER_CPP_VERSION` | The whisper.cpp release these tools were last tested with |

## Quick start

### 1. Server
A Linux machine (or container) with an NVIDIA GPU, Debian 13 tested. Full steps: [docs/server-setup.md](docs/server-setup.md). In short:

```bash
install -m 755 server/whisper-build server/whisper-model-fetch server/whisper-update-check /usr/local/sbin/
install -m 644 server/whisper-build.env.example /etc/default/whisper-build      # set CUDA_VER and CUDA_ARCH
whisper-build "$(cat WHISPER_CPP_VERSION)"
ln -sfn "/opt/whisper.cpp/$(cat WHISPER_CPP_VERSION)" /opt/whisper.cpp/current
whisper-model-fetch
install -m 644 server/whisper-server.env.example /etc/default/whisper-server   # port, language, word list
install -m 644 server/whisper-server.service /etc/systemd/system/
systemctl enable --now whisper-server
curl http://localhost:8080/v1/health                                          # {"status":"ok"}
```

### 2. Windows dictation
Windows 10 or 11 with Python 3.11 or newer (tested with 3.13). In PowerShell:

```powershell
git clone https://github.com/slugb0t/whispercpp-extras
cd whispercpp-extras\windows
py -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
New-Item -ItemType Directory -Force "$HOME\.config\whisper" | Out-Null
Set-Content -Encoding ascii "$HOME\.config\whisper\url" "http://YOUR-SERVER:8080/v1/audio/transcriptions"
.venv\Scripts\python dictate.py --list-mics     # optional: see the microphones
.venv\Scripts\pythonw dictate.py                # tray icon appears; hold Right Ctrl and talk
```

Start it at every login:

```powershell
$s = (New-Object -ComObject WScript.Shell).CreateShortcut("$([Environment]::GetFolderPath('Startup'))\Whisper dictation.lnk")
$s.TargetPath = "$PWD\.venv\Scripts\pythonw.exe"
$s.Arguments = "`"$PWD\dictate.py`""
$s.WorkingDirectory = "$PWD"
$s.Save()
```

Other checks: `dictate.py --demo` shows every state of the pill once; `dictate.py --test file.wav` transcribes a file.

### 3. `transcribe`
Needs bash and curl (Linux, or Git Bash on Windows).

```bash
install -m 755 cli/transcribe ~/bin/        # or /usr/local/bin
mkdir -p ~/.config/whisper && echo "http://YOUR-SERVER:8080/v1/audio/transcriptions" > ~/.config/whisper/url
transcribe memo.m4a                         # prints the text
transcribe -f srt -s talk.mp4               # writes talk.mp4.srt
transcribe -h
```

## Dictation settings
Optional file `~/.config/whisper/dictate.json` (on Windows `C:\Users\<you>\.config\whisper\dictate.json`). Quit and start the app after a change.

| Key | Default | Meaning |
|---|---|---|
| `hotkey` | `"ctrl_r"` | Key to hold: `ctrl_r`, `alt_r`, `shift_r`, `scroll_lock`, `pause`, `f13` ... |
| `mic` | `""` | Part of a microphone name; empty = Windows default input |
| `language` | `"en"` | `"auto"`, `"es"`, ... |
| `prompt` | `""` | Words to expect; empty = the server's word list |
| `beeps` | `true` | Soft chimes on start, stop and problems |
| `sound_volume` | `0.5` | 0.1 quiet to 1.0 loud |
| `overlay` | `true` | The on-screen pill |
| `live` | `true` | Words appear while you talk; `false` = all at once when you let go |
| `live_skip` | `[]` | Programs that only get the final text, e.g. `["winword.exe"]` |
| `slow_apps` | `{"notepad.exe": 25}` | Milliseconds per key for programs that lose keys typed at full speed |
| `min_seconds` / `max_seconds` | `0.4` / `300` | Shorter presses are ignored; longer recordings stop by themselves |
| `trailing_space` | `true` | Add a space after the text |

The text is always one line and Enter is never pressed, so dictating into a terminal never runs anything by itself.

## Live words
About once a second the app sends everything said so far to the server again, types the new words, and erases and retypes words that changed (for example "Proxmox Container" becomes "Proxmox container 107," once the next second of speech is in). When you let go, a full pass over the whole recording corrects the text, so the result is as accurate as transcribing at the end. Details, measured costs and the apps it was tested in: [docs/live-words.md](docs/live-words.md).

Things to know:
- The hotkey is hidden from other programs while you hold it, so the letters typed meanwhile are not Ctrl shortcuts. Right Ctrl together with another key still works as a shortcut and cancels the dictation. Right Ctrl with a mouse click or scroll does not; use left Ctrl.
- Don't click inside the text while talking: corrections are Backspaces from where the cursor is.
- Long dictations cost more server time, because each re-read covers everything said so far. Short bites are cheap.

## Limits
- The dictation app is Windows only. `transcribe` and the server scripts are Linux (and Git Bash).
- Windows does not let a normal app type into programs running as administrator.
- On phones, no app can type into other apps, so there are no live words there. A phone can still upload audio to the same endpoint (for example an iOS Shortcut with "Get Contents of URL").
- `whisper-server` has no login. Keep it on your home network or a VPN; don't expose it to the internet.

## Staying up to date
- **whisper.cpp:** not maintained here. A weekly workflow opens an issue when a newer whisper.cpp release than `WHISPER_CPP_VERSION` is out. On the server, `whisper-update-check` says what to do. See [docs/updating.md](docs/updating.md).
- **Python packages:** Dependabot opens pull requests for `windows/requirements.txt`.

## Credits and license
- [whisper.cpp](https://github.com/ggml-org/whisper.cpp) (MIT) does the speech recognition; this repo only adds tools around it.
- Models are downloaded at install time and not included: OpenAI's Whisper large-v3-turbo in whisper.cpp's format, and the [Silero VAD](https://github.com/snakers4/silero-vad) model (MIT) in whisper.cpp's format.
- The Windows app uses pynput, pystray, sounddevice and Pillow, installed from PyPI.

MIT, see [LICENSE](LICENSE).
