# whispercpp-extras

**Hold a key, talk, and your words appear in whatever window you're typing in, while you speak.** Speech recognition runs on your own [whisper.cpp](https://github.com/ggml-org/whisper.cpp) server, so your audio never leaves machines you control.

![Live words: the text appears while talking, a word fixes itself as more speech comes in, and the pill at the bottom shows the voice level](docs/images/live-words.gif)

What's in the box:

- **Dictation for Windows and Linux** (macOS support is written but not tested yet). Hold a key, talk, let go. Words appear while you talk, fix themselves as more speech comes in, and get one last correction from a full pass when you let go. Works in editors, browsers, chat apps and terminals. A small pill at the bottom of the screen shows what it's doing.
- **`transcribe`**, a command for files: voice memos, recordings, videos, subtitles.
- **Server setups** for `whisper-server`: Docker (CPU, NVIDIA or AMD/Intel), a hardened systemd service (also inside a Proxmox container sharing a GPU), the official Windows build, or macOS with Metal. Plus model download with checksums, an optional HTTPS proxy with an API key, and a watch for new whisper.cpp releases.

**This is not a fork.** whisper.cpp is built unchanged from its official release tags, and everything here talks to its stock `whisper-server` over HTTP.

![The on-screen pill: recording, transcribing, nothing heard, mic silent, copied to clipboard, server not reachable](docs/images/pill-states.png)

## Why not just whisper.cpp?

whisper.cpp is the engine: it turns audio into text, very fast, on your own hardware. It comes with a command-line tool, an HTTP server and a live-microphone demo that prints to its own terminal. What it doesn't try to be is a dictation tool you use all day. That's the gap this repo fills:

| You want to | whisper.cpp alone | With these add-ons |
|---|---|---|
| Talk into any app: editor, browser, chat, terminal | Not covered | Hold a key; the words land in the window you're in |
| See words while talking, without losing accuracy | The stream demo transcribes short slices, which garbles numbers and names | Re-reads everything said so far and fixes earlier words in place ([how](docs/live-words.md)) |
| Use one GPU for your laptop, desktop and phone | The server exists; the rest is up to you | Clients for each, plus ready server setups with silence detection, sandboxing and checksummed models |
| Dictate into a terminal or SSH session safely | Not covered | Never presses Enter, always one line, stops typing if you switch windows |
| Transcribe a video or voice memo from any machine | Run the model where the file is | `transcribe memo.m4a` sends it to the server; subtitles with `-f srt` |
| Hear about whisper.cpp updates | Watch the releases yourself | An issue opens here when a new release is out |

And compared with other dictation tools: built-in dictation (Windows voice typing, macOS Dictation) is convenient, but you can't pick the model or teach it your vocabulary, and depending on the system and language the audio may go to the vendor's servers. Many Whisper dictation apps run the model on the same computer, so every machine needs a strong GPU. Here, one server does the work for every device, and a laptop without a GPU gets GPU speed.

## How it fits together

```mermaid
flowchart LR
  subgraph Clients
    D["Dictation app<br>Windows, Linux, macOS"]
    T["transcribe<br>bash + curl"]
    P["Phone shortcut<br>or browser"]
  end
  subgraph Server["Your server"]
    S["whisper-server<br>(whisper.cpp, unchanged)"]
    G["GPU: NVIDIA, AMD, Intel, Apple<br>(or CPU)"]
    S --> G
  end
  D -->|"audio, about once a second while you talk"| S
  T -->|"any audio or video file"| S
  P -->|upload| S
```

All clients use one OpenAI-style endpoint: `POST http://<server>:<port>/v1/audio/transcriptions`.

## What works where

| | Windows 10/11 | Linux X11 | Linux Wayland | macOS |
|---|---|---|---|---|
| Hold a key to talk | Yes | Yes | Through desktop shortcuts ([below](#linux)) | Yes |
| Words appear while you talk | Yes | Yes, with a non-modifier hotkey | Sway; other wlroots desktops such as Hyprland. Elsewhere the text arrives when you let go | Yes |
| Typing | Any app not running as administrator | Any app | `wtype` (wlroots), else `ydotool`, else clipboard | Any app |
| On-screen pill | Yes | Yes | Yes (GNOME: through XWayland) | Yes |
| Tray icon | Yes | Yes | Yes (GNOME needs the AppIndicator extension) | Menu bar |
| Recorder (calls, computer sound) | Yes | No | No | No |
| Tested | By hand and in [6 apps](docs/live-words.md#tested-apps) | Automatically, in a container | Automatically, Sway in a container | **Not yet** |

macOS support is written but has not run on a Mac yet. Reports and fixes are welcome.

## Install

You need a server (once), then the dictation app and/or `transcribe` on each computer.

### 1. A server

| Option | Good for |
|---|---|
| [Docker](docs/server-setup.md#docker) | Any Linux machine, or a Windows PC with Docker Desktop. NVIDIA, AMD/Intel or CPU |
| [Linux service](docs/server-setup.md#linux-service-systemd) | A home server, VM or Proxmox container with an NVIDIA GPU, without Docker |
| [Windows zip](docs/server-setup.md#windows-prebuilt-zip) | Trying it on a Windows PC |
| [macOS](docs/server-setup.md#macos-from-source) | A Mac with Apple silicon |

Quickest, with Docker:

```bash
git clone https://github.com/slugb0t/whispercpp-extras
cd whispercpp-extras/server/docker
cp .env.example .env          # set COMPOSE_PROFILES=cpu, cuda or vulkan
docker compose up -d          # builds whisper.cpp, downloads the models, starts the server
curl http://127.0.0.1:8080/v1/health          # {"status":"ok"}
```

A GPU makes the difference between words appearing as you talk and text arriving a few seconds after you stop ([numbers](docs/server-setup.md#how-fast)).

### 2. Point the clients at it

Every client reads the server address from `WHISPER_URL`, or from the first line of `~/.config/whisper/url` (on Windows `C:\Users\<you>\.config\whisper\url`):

```bash
mkdir -p ~/.config/whisper
echo "http://127.0.0.1:8080/v1/audio/transcriptions" > ~/.config/whisper/url      # server on this computer
```

The server listens on its own computer only, at first. For other devices, turn on the proxy and use its address (the machine's Tailscale name, its IP or a domain: [pick one](docs/security.md#pick-the-address)) and key instead:

```bash
echo "https://whisper.example.com/v1/audio/transcriptions" > ~/.config/whisper/url
echo "<the key>" > ~/.config/whisper/api_key && chmod 600 ~/.config/whisper/api_key
```

Details, and the plain-HTTP alternative for a network where you trust every device: [security](docs/security.md#the-server-has-no-login). The dictation installer (next step) asks for the address and key and writes both files for you; later, `dictate.py setup` does the same on its own.

### 3. The dictation app

Python 3.11 or newer.

**The installer** does everything below in one go: the Python environment (and on Linux the system packages, after asking), the server address and key (asked; the key is typed hidden and saved readable only by you, in the files `transcribe` reads too), start at login, a test request to the server, and it starts the app. Only a first install asks; later, `dictate/update.sh` (Windows: `dictate\update.ps1`) updates it: it shows what is new, asks, then pulls and runs the installer again. Not sure of the address or key? Type `?` at either question to see where to find them. A Tailscale machine's short name is enough; it becomes the full `.ts.net` name, and a server running on the same computer is found by itself. The questions and the test request are the app's own `setup` command, so a new address or key later needs only that, and `check` tests the server any time (both work over SSH too):

```bash
dictate/.venv/bin/python dictate/dictate.py setup     # Windows: dictate\.venv\Scripts\python dictate\dictate.py setup
dictate/.venv/bin/python dictate/dictate.py check
```

```powershell
# Windows, in PowerShell
git clone https://github.com/slugb0t/whispercpp-extras
powershell -ExecutionPolicy Bypass -File whispercpp-extras\dictate\install.ps1
```

```bash
# Linux, macOS
git clone https://github.com/slugb0t/whispercpp-extras
bash whispercpp-extras/dictate/install.sh
```

For scripts, give the answers as options (`-Url`, `-ApiKeyFile`, `-NoAutostart`, `-NoStart`; Linux and macOS: `--url`, `--api-key-file`, `--no-autostart`, `--no-start`, `--yes`); the top of each script lists them. On Wayland it prints the desktop shortcut to add. The macOS part is not tested yet.

Or step by step:

<details>
<summary><b>Windows</b></summary>

In PowerShell:

```powershell
git clone https://github.com/slugb0t/whispercpp-extras
cd whispercpp-extras\dictate
py -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
New-Item -ItemType Directory -Force "$HOME\.config\whisper" | Out-Null
Set-Content -Encoding ascii "$HOME\.config\whisper\url" "http://127.0.0.1:8080/v1/audio/transcriptions"   # or the proxy's https:// address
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
</details>

<details>
<summary><b>Linux</b></summary>

System packages first. Debian and Ubuntu (tested on Debian 13):

```bash
sudo apt install python3-venv python3-gi python3-gi-cairo gir1.2-gtk-3.0 \
  gir1.2-ayatanaappindicator3-0.1 libportaudio2 xclip                   # all desktops
sudo apt install wtype wl-clipboard gir1.2-gtklayershell-0.1            # Wayland
```

Fedora: `python3-gobject gtk3 libayatana-appindicator-gtk3 portaudio xclip wtype wl-clipboard gtk-layer-shell`. Arch: `python-gobject gtk3 libayatana-appindicator portaudio xclip wtype wl-clipboard gtk-layer-shell`. (Not tested on those yet.)

Then:

```bash
git clone https://github.com/slugb0t/whispercpp-extras
cd whispercpp-extras/dictate
python3 -m venv --system-site-packages .venv     # --system-site-packages: uses the GTK bindings installed above
.venv/bin/pip install -r requirements.txt
.venv/bin/python dictate.py
```

**X11:** hold Right Ctrl and talk. X11 applies a held Ctrl, Alt, Shift or Super to typed keys as well, so with Right Ctrl the text appears when you let go. For words while you talk, pick a key that isn't a modifier in `~/.config/whisper/dictate.json`, for example `{"hotkey": "menu"}` (or `pause`, `scroll_lock`, `insert`, `f9`).

**Wayland** does not let programs watch the keyboard, so the hotkey is a desktop shortcut that runs a command. Hold-to-talk on Sway:

```
bindsym --no-repeat Pause exec ~/whispercpp-extras/dictate/.venv/bin/python ~/whispercpp-extras/dictate/dictate.py start
bindsym --release Pause exec ~/whispercpp-extras/dictate/.venv/bin/python ~/whispercpp-extras/dictate/dictate.py stop
```

Hyprland: the same two commands with `bind = , Pause, exec, ... start` and `bindr = , Pause, exec, ... stop`. GNOME and KDE: add a custom shortcut in Settings that runs `... dictate.py toggle` (press once to start, again to stop). `cancel` and `status` work too.

Start it at login with a file `~/.config/autostart/whisper-dictate.desktop`:

```ini
[Desktop Entry]
Type=Application
Name=Whisper dictation
Exec=/home/YOU/whispercpp-extras/dictate/.venv/bin/python /home/YOU/whispercpp-extras/dictate/dictate.py
```

(On Sway, an `exec` line in the config does the same.)
</details>

<details>
<summary><b>macOS (not tested yet)</b></summary>

```bash
git clone https://github.com/slugb0t/whispercpp-extras
cd whispercpp-extras/dictate
python3 -m venv .venv                     # Python 3.11+ from python.org or Homebrew
.venv/bin/pip install -r requirements.txt
.venv/bin/python dictate.py               # hold Right Option and talk
```

macOS asks for three permissions for the app that runs it (Terminal, iTerm, ...): **Microphone**, **Accessibility** (to type) and **Input Monitoring** (to see the hotkey). Grant them in System Settings > Privacy & Security, then start it again.
</details>

Check it: `dictate.py --demo` shows every state of the pill once; `dictate.py --test file.wav` sends a file to the server and prints the text.

### 4. `transcribe`

Needs bash and curl: Linux, macOS, or Git Bash on Windows.

```bash
install -m 755 cli/transcribe ~/.local/bin/   # or anywhere on your PATH
transcribe memo.m4a                           # prints the text
transcribe -f srt -s talk.mp4                 # writes talk.mp4.srt
transcribe -l auto interview.mp3              # detect the language
transcribe -h
```

## Use

- **Hold the hotkey, talk, let go.** Default: Right Ctrl (Windows, Linux), Right Option (macOS). Words appear as you talk; the final pass tidies them up when you let go.
- **Shortcuts still work.** Pressing another key while holding the hotkey cancels the dictation and passes the shortcut on: Right Ctrl + C still copies.
- **Don't click inside the text while talking.** Corrections are Backspaces from where the cursor is.
- **If typing is impossible** (you switched windows, an administrator window on Windows, Wayland without `wtype`), the text goes to the clipboard and the pill says so.
- **Commands** for scripts and shortcuts: `dictate.py start`, `stop`, `toggle`, `cancel`, `status`, and on Windows `record-start` and `record-stop` for the Recorder.
- **Recorder (Windows):** tray menu > Start recording. A sound check shows how loud your mic and the computer's sound are, and takes a name and the names and topics that come up (they help spell them). The recording goes to `recordings` in the app's folder, one folder per recording with the audio in pieces of about a minute and `transcript.md`. A window shows the transcript as it comes in, about a minute behind, as You (your mic) and Others (the computer's sound, such as a call). Dictation keeps working while it records: the Recorder's pieces wait while you dictate. If the server drops out, the recording goes on and the transcript catches up when it is back. Tell everyone that you're recording.
- **Browse recordings:** click or double-click the Windows tray icon, or choose its Recordings menu item, to open Recent recordings, the full date-grouped recording history. Click a recording card to open its full transcript and audio. The title and arrow also work from the keyboard, the star toggles Keep, and Play controls audio without leaving the list. The mouse Back and Forward buttons, or `Alt+Left` and `Alt+Right`, move between the pages you visited and keep your place in each. Every sidebar destination has an icon; collapsing navigation leaves an icon rail for New recording, Recent recordings, Kept audio, Search, Recently deleted and Settings. Hover for labels, or expand to show them. On narrow windows, expanded navigation overlays the workspace; Escape returns to the rail. Recent uses a history icon and includes starred and unstarred recordings. Kept audio uses a star and includes recordings explicitly protected from automatic cleanup. Search recording names and transcript text with `Ctrl+K`; click outside search, press Escape or use its close button to dismiss it. `Ctrl+F` finds and highlights matches in an open conversation without hiding its context.
- **Saved speaker labels:** recordings with saved speaker annotations show individual computer voices as Speaker 1, Speaker 2 and so on, with your microphone kept as You. Labels and timing are estimates; uncertain text stays Computer audio. The display, search and transcript export use the saved annotations locally. Original audio and transcript files remain intact, and an edited transcript falls back to its original view until annotations are refreshed. Automatic speaker analysis for new recordings is not enabled yet.
- **Correct a conversation:** click a speaker name to edit its text, assign an existing or new computer speaker, rename that voice throughout the recording, adjust start/end seconds, or correct its overlap flag. Save with the check button or `Ctrl+Enter`. To split, place the text cursor between words and move the audio playhead to that boundary; Merge next block joins blocks from the same capture source. The conversation toolbar provides Undo/Redo, including after reopening the app. Corrections live in a separate local `.corrections.json` file, take priority over refreshed predictions, and are used by search, Copy and Export. Details > Use latest transcript returns to the current automatic text with Undo available. Original audio and transcript files stay intact. Editing sends no inference requests and does not train the model.
- **Review a short passage:** drag the waveform beneath its fixed playhead, use the zoom icons for finer movement, and select a range with adjustable start/end handles. Loop repeats that range across saved audio pieces; clearing it restores ordinary playback. While correcting a block, the handles adjust its proposed timing. Elapsed time and total duration appear beneath this single navigation control. These controls select a listening range without trimming or deleting audio.
- **Listen and read:** a docked player stays available while browsing History and Settings. Audio pieces play on one timeline, with a clickable waveform sampled from the saved audio, playback speed, and labeled 15-second skip icons. Click the waveform, a transcript timestamp or transcript text to seek, preserving play/pause state. Transcript text seeks to its segment's timestamp. The waveform also supports Left/Right and Home/End when focused. Hiding the player pauses audio; Show player in the header restores its position and speed. Switching recordings remembers listening positions until the window closes. Outside text fields and buttons, Space plays or pauses and Left/Right seek five seconds. Rename changes the display name without moving the original files. Copy and Export use the saved transcript, including timestamps. Show files opens its folder.
- **Appearance:** Recorder settings offers Follow Windows, Light and Dark themes, plus Comfortable or Compact history density. These preferences persist across launches.
- **Headphone playback:** Settings > Playback offers Merged (both sources in both ears, the default) or Separated (microphone left, computer sound right). The channel icon beside playback speed switches between them without losing position. This only changes playback; the original stereo recording and transcription stay intact.
- **Windows identity:** the tray, Recorder window and taskbar use the same audio icon. Windows runs the app as `WhisperDictation.exe` and the Recorder window as `WhisperRecorder.exe`, with matching file descriptions. Small hosts are compiled locally inside the app's virtual environment using the installed .NET Framework compiler. WebView2 keeps its own browser subprocesses. If named hosts cannot be built, the log explains why and the app falls back to Python.
- **Choose what to capture:** the sound check lets you turn off the microphone or computer sound for a voice memo or a stream. Keep at least one source selected. Leaving or closing the Recorder window keeps capture running; use Stop and save to finish. The saved recording view shows when its transcript is still finishing or has missing parts. Retry transcription uses saved audio and keeps a backup before replacing missing transcript segments.
- **Storage:** Recorder settings starts with automatic audio deletion off. If you enable 30-day or 90-day retention, the app previews affected recordings and asks before applying it. Keep audio exempts a recording, and transcripts survive audio expiration. Delete moves a whole recording to Recently deleted, where Restore brings it back. It stays there for 30 days by default; Settings also offers 7 days, 90 days, or until you delete it yourself. Choosing a shorter period lists any recordings it would remove right away and asks first. Delete now requires a separate confirmation. Cleanup runs while the app is open. These settings affect the Recorder, not hold-to-talk dictation.
- **Setup and checks:** `dictate.py setup` asks for the server address and key and saves them; `dictate.py check` shows the address, whether a key is saved (never the key), and tests the server.
- **From a phone:** no app can type into other apps there, but a phone can upload a recording to the same endpoint, for example an iOS Shortcut with "Get Contents of URL" (form field `file`, plus `response_format` = `text`).

### Settings

Optional file `~/.config/whisper/dictate.json`. Quit and start the app after a change.

| Key | Default | Meaning |
|---|---|---|
| `hotkey` | `"ctrl_r"` (macOS `"alt_r"`) | Key to hold: `ctrl_r`, `alt_r`, `shift_r`, `cmd_r`, `menu`, `pause`, `scroll_lock`, `insert`, `f1` to `f24` |
| `mic` | `""` | Part of a microphone name (see `--list-mics`); empty = the system's default input |
| `language` | `"en"` | `"auto"`, `"es"`, `"de"`, ... |
| `prompt` | `""` | Words to expect, e.g. `"Kubernetes, PostgreSQL"`; empty = the server's list |
| `beeps` | `true` | Soft chimes on start, stop and problems |
| `sound_volume` | `0.5` | 0.1 quiet to 1.0 loud |
| `overlay` | `true` | The on-screen pill |
| `live` | `true` | Words appear while you talk; `false` = all at once when you let go |
| `live_skip` | `[]` | Programs that only get the final text, e.g. `["winword.exe"]` |
| `slow_apps` | `{"notepad.exe": 25}` on Windows | Milliseconds per key, for programs that lose keys typed at full speed |
| `min_seconds` / `max_seconds` | `0.4` / `300` | Shorter presses are ignored; longer recordings stop by themselves |
| `trailing_space` | `true` | Add a space after the text |

## Security

Short version ([details](docs/security.md)):

- Audio goes only to the server you set, only while you hold the key. No telemetry, no cloud.
- The app's log has lengths and timings, never your words. The server keeps nothing on disk.
- **`whisper-server` has no login, no HTTPS, and lets any web page call it.** Both server setups therefore listen on their own machine only. **Sharing with other devices? Use the included Caddy proxy**: HTTPS plus an API key costs about 2 ms per request, and the dictation app and `transcribe` send for you.
- Uploads in other formats go through ffmpeg; both server setups run it as an unprivileged user in a read-only, locked-down sandbox.
- Dictating into a terminal can't run anything by itself: Enter is never pressed.
- If the proxy is turned on without an API key, it refuses to start instead of running unprotected. An API key sent over plain `http://` to another machine gets a warning.
- Found a problem? Report it privately: [SECURITY.md](SECURITY.md).

## Maintain

| What | How |
|---|---|
| whisper.cpp | Not maintained here. A daily workflow opens an issue once a release newer than `WHISPER_CPP_VERSION` is two weeks old; [docs/updating.md](docs/updating.md) has the steps per setup. On a systemd server, `whisper-server-update` does them in one run from this repo's releases, with no git on the server: it shows what changed and asks first |
| The app | `bash dictate/update.sh` (Windows PowerShell: `dictate\update.ps1`): shows the new commits, asks, then pulls, updates the Python packages and restarts the app. Nothing updates by itself |
| Python packages | Dependabot pull requests (weekly), tested by CI before merging |
| Uninstall | Delete the folder and `~/.config/whisper`; the app's own folder holds its log and sounds: `%LOCALAPPDATA%\whisper-dictate`, `~/.local/state/whisper-dictate` or `~/Library/Application Support/whisper-dictate`. Server: `docker compose down -v`, or disable the service and delete `/opt/whisper.cpp` and `/var/lib/whisper` |

## Troubleshooting

| You see | Try |
|---|---|
| Red pill "API key refused" or "API key needed" | The saved key is wrong or missing. `dictate.py setup` saves the right one, and the app uses it from the next dictation on, without a restart |
| Red pill "Server not reachable", or another red message | The app's log (`dictate.log`, in the app's folder under Uninstall above) says what went wrong. Run `dictate.py check`: it tests the server with your settings and says what is wrong (wrong address, server down, VPN off, missing or wrong key, certificate). By hand: open your URL with `/health` in place of `/audio/transcriptions` (through the proxy: `curl -H "Authorization: Bearer <key>" ...`) |
| "Mic is silent: check mute" | The mic is muted or the wrong one is used: `dictate.py --list-mics`, then set `mic` |
| "Copied: paste with Ctrl+V" | It couldn't type: you switched windows, the window runs as administrator (Windows), or Wayland without `wtype`. Paste it |
| Words appear only when you let go | Live words are off: no GPU (`"live": false` is the better setting then), a modifier hotkey on X11, GNOME on Wayland, or the app is in `live_skip` |
| Jumbled or missing letters in one program | Add it to `slow_apps` |
| Names and jargon come out wrong | Add them to the server's prompt (`WHISPER_PROMPT`) or to `prompt` |
| Hotkey does nothing | Check the log (tray menu > Open log). X11: another program has the key. macOS: the permissions above. Wayland: set up the shortcut |
| No tray icon on Linux | The log says why. It needs a D-Bus session, which every desktop has: start the app from your desktop (autostart), not over SSH or on a bare X server. GNOME also needs the AppIndicator extension |
| `dictate.py toggle` says "dictation is not running" | Start the app first; the commands talk to the running app |
| Recorder pill "No computer sound: check the device" | Nothing has played on the computer for two minutes, or the call plays on other speakers or headphones. Pick the device you hear the call on in the sound check |
| Recorder pill "Server offline, still recording" | The audio is safe on disk. The transcript catches up when the server is back; parts it could not get say so in `transcript.md`, next to their audio |
| `404` from the server | The server was started without `--request-path /v1 --inference-path /audio/transcriptions` (or from Git Bash without `MSYS_NO_PATHCONV=1`) |

## FAQ

**Does it work without a GPU?** Yes, more slowly: a modern 8-core CPU takes about 6 seconds for 11 seconds of speech. Turn live words off (`"live": false`) and the text arrives a few seconds after you let go.

**Which languages?** Whisper's: about 100. Set `language` (or `"auto"`). Accuracy is best in widely spoken languages.

**Can I use a different model?** Yes. Any ggml Whisper model from [whisper.cpp's model list](https://huggingface.co/ggerganov/whisper.cpp) works: download it next to the others and point `--model` at it. Smaller models (base, small) are faster on a CPU and less accurate. large-v3-turbo was trained without translation, so for `transcribe -t` use a full large model.

**Several computers on one server?** Yes. Requests queue, so two people dictating at once each wait about a second longer.

**Does it need the internet?** Only to install. After that, everything runs on your network.

**Can I use another speech API?** It is built for `whisper-server`. Other servers that accept the same form upload (`file`, `response_format=text`) may work, but none are tested.

## Repository layout

| Path | What it is |
|---|---|
| `dictate/dictate.py` | The dictation app: hotkey, microphone, live words, final pass, tray, commands |
| `dictate/dictate_windows.py`, `dictate_linux.py`, `dictate_macos.py` | Keys, hotkey, pill window and clipboard for each system |
| `dictate/dictate_typing.py` | Decides what to erase and type as the transcript changes |
| `dictate/dictate_overlay.py`, `dictate_sounds.py` | The on-screen pill and the chimes |
| `dictate/install.ps1`, `dictate/install.sh` | Installers for the dictation app (Windows; Linux and macOS) |
| `dictate/update.ps1`, `dictate/update.sh` | Update the app: show what is new, ask, pull, run the installer again |
| `dictate/dictate_setup.py` | The `setup` and `check` commands: address and key questions, the key file, the server test |
| `dictate/dictate_recorder.py` | Recorder engine (Windows): records calls, streams or anything the computer plays, with mic and computer sound side by side and in sync, written in pieces; the sound check's levels; `--check` tests the devices |
| `dictate/dictate_recordings.py` | The Recorder in the app: one folder per recording, the live transcript (You and Others) sent piece by piece when dictation does not need the server, `transcript.md`, the Recorder's pill |
| `dictate/dictate_recorder_window.py` | The Recorder's windows: the sound check before a recording and the live transcript while it records |
| `dictate/dictate_recorder_web.py`, `dictate/recorder_ui/` | Recorder library, player, transcript, sound check, live view and settings in a separate pywebview process; local requests use its stdin/stdout pipes |
| `dictate/dictate_library.py`, `dictate/dictate_recorder_api.py` | Existing recording folders, display names, Keep, restore, retention, saved-transcript retry and the bridge to the recording engine |
| `cli/transcribe` | Command-line client for files |
| `server/docker/` | Dockerfile, compose file, `.env.example`, `compose.tailscale.yaml` (proxy on a Tailscale name) |
| `server/Caddyfile`, `server/caddy/` | The HTTPS and API key proxy, for both setups |
| `server/whisper-build`, `whisper-model-fetch`, `whisper-server.service`, `whisper-update-check` | The systemd setup |
| `server/whisper-server-update` | Update a systemd server in one run from a release of this repo: the server files and whisper.cpp. Checks the download, shows what is new and asks at each step; puts the old version back if the server does not come up |
| `server/macos/whisper-server.plist` | Start the server at login on a Mac |
| `tests/` | Unit tests (`pytest tests`) and the Linux desktop tests (`tests/linux/`, in Docker) |
| `WHISPER_CPP_VERSION` | The whisper.cpp release these tools were last tested with |
| `CHANGELOG.md` | What changed, newest first |
| `SECURITY.md`, `docs/security.md` | How to report a problem; what leaves your computer and how to run the server safely |

## Development

```bash
pip install -r dictate/requirements.txt -r tests/requirements.txt
python -m pytest tests                                    # no server, mic or desktop needed
docker build -f tests/linux/Dockerfile -t linux-test . && docker run --rm linux-test    # X11 + Wayland
```

CI runs the unit tests on Linux (Python 3.11 and 3.13) and the Linux desktop tests on every push and pull request. Windows and macOS unit-test jobs are already configured and run once the repository is public. Passing mocked tests does not establish that the app has been verified on a real Mac.

## Contributing and support

- [Contributing](CONTRIBUTING.md): issue reporting and pull request guidance.
- [Getting help](SUPPORT.md): troubleshooting, questions, bug reports, and feature requests.
- [Code of conduct](CODE_OF_CONDUCT.md): community standards and a private reporting contact.
- [Security](SECURITY.md): report vulnerabilities privately.

## Citation

If you use these tools in research, cite this repository using [CITATION.cff](CITATION.cff) and identify the commit or release you used. [CodeMeta](codemeta.json) provides machine-readable project information. Citation of whispercpp-extras does not replace appropriate credit for whisper.cpp and the models used.

## Credits and license

- [whisper.cpp](https://github.com/ggml-org/whisper.cpp) (MIT) does the speech recognition; this repo only adds tools around it.
- Models are downloaded at install time and not included: OpenAI's Whisper large-v3-turbo in whisper.cpp's format, and the [Silero VAD](https://github.com/snakers4/silero-vad) model (MIT) in whisper.cpp's format.
- The app uses Pillow, sounddevice, pystray, pynput, python-xlib, PyObjC, PyAudioWPatch and pywebview, installed from PyPI.

MIT, see [LICENSE](LICENSE).
