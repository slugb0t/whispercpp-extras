# Changelog

All notable changes to this project are written down here, newest first.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and releases use [Semantic Versioning](https://semver.org/spec/v2.0.0.html). Versions stay below 1.0.0 until every platform is tested (macOS is not yet).

## [Unreleased]

### Changed

- The README shows the Recorder with pictures, and its details moved to their own page, [docs/recorder.md](docs/recorder.md).

## [0.2.0] - 2026-12-30

### Added

- Local conversation corrections for speaker names and assignments, text, timing and overlap, with split/merge and persistent Undo/Redo. Separate saved overrides take priority over refreshed predictions and feed search and export without rewriting originals or training the model.
- Audio review with a draggable waveform beneath a fixed playhead, zoom, adjustable range handles and looping across audio pieces. Review selections do not trim or delete audio.
- Persistent sidebar icon rail with labeled navigation controls in expanded mode and tooltip labels when collapsed. Recent recordings opens the full date-grouped history with a history icon, while Kept audio has a separate star icon. Narrow windows keep the rail accessible and expand navigation as an overlay. Clicking a recording opens its conversation.
- Shared Windows app icon across the tray, Recorder and taskbar, with visible status badges. Named `WhisperDictation.exe` and `WhisperRecorder.exe` hosts identify app processes in Task Manager, and the installer uses the branded launcher and shortcut icon.
- Merged headphone playback by default, with both recording sources in both ears, plus an optional separated microphone-left/computer-right layout. The channel icon and Settings switch layouts while retaining listening position and playback state. Original audio stays unchanged. Play/pause and conversation actions use icons with tooltips and accessible labels.
- The Recorder, Windows only, in its first version (improvements to its windows will follow): it records your mic and the computer's sound for calls, Discord or streams. It puts the mic on the left channel and the computer's sound (what a call app plays) on the right, keeps the two in sync, and writes them to disk as it goes in pieces of up to a minute. `python dictate/dictate_recorder.py --check 60` records a test and reports each channel's level and clock drift; `--list` shows the devices. The installer now also installs PyAudioWPatch, which can record what the computer plays.
- Recorder in the tray menu: Start recording, Stop recording, Show recording, Recordings and Recorder settings, with a red mark on the tray icon while it records.
- Recorder pill at the bottom of the screen while it records: the time and level, or what needs a look (a device that stopped, no computer sound, server offline), and "Saved in Recordings" at the end. The dictation pill moves up to make room.
- Sound check before a recording: mic and computer sound levels, the devices to record, a name, and names and topics that help spell them.
- Live transcript while recording, as You (your mic) and Others (the computer's sound), saved as `transcript.md` next to the audio. Pieces wait while you dictate, so dictation stays quick. A server that drops out does not stop the recording: the transcript marks the gap and catches up when the server is back.
- `dictate.py record-start` and `record-stop` start and stop the Recorder from scripts and shortcuts.
- Recordings library, Windows only: browse existing recordings, search names and transcripts, play audio continuously across pieces, seek from transcript timestamps, rename, copy and export. The sound check, live transcript and settings use the same design, in a separate pywebview/WebView2 process that communicates through pipes, so dictation never waits for a window. The installer also installs pywebview.
- Date-grouped History with transcript snippets, recent recordings in an adaptive sidebar, a Kept audio view, and global search with Ctrl+K. Conversations highlight transcript search matches without hiding context, follow playback by segment, and offer a collapsible details panel. A docked player continues across library navigation, shows a waveform sampled from saved audio, and remembers listening positions while the window stays open. Light, Dark and Follow Windows themes and history density are saved in Recorder settings.
- Microphone-only and computer-sound-only recordings, with real source levels before starting. Leaving a Recorder window keeps capture running; finishing and offline states stay visible.
- Keep audio, Recently deleted with restore for 7, 30 (default) or 90 days or until deleted by hand, confirmed permanent deletion, and optional 30-day or 90-day audio retention. Automatic audio retention starts off, previews affected recordings before it is enabled, and preserves transcripts. Retry missing transcript parts from saved audio, keeping a backup of the previous transcript.
- Back and forward through the Recorder's pages with the mouse Back and Forward buttons or `Alt+Left` and `Alt+Right`, keeping the scroll position of each page.
- `WHISPER_DICTATE_PREVIEW` adds a label to the tray tooltip, to tell a branch being tried from the installed app.

### Fixed

- Keep saved waveform bars anchored to recording time during dragging, preserving their heights as they move beneath the playhead. Ignore delayed playback-position events while the drag is held.
- Remove the redundant overview waveform and seek slider beneath the fixed-playhead audio navigator. Show elapsed time and total duration under the remaining waveform.
- Windows tray activation opens Recordings. Global search dismisses on a backdrop click and has a close button. Waveform and transcript text clicks seek audio while preserving playback state, skip controls use labeled icons, and a hidden player can be restored without losing position or speed. Clarify that recent recordings include unstarred audio and Keep protects audio from automatic cleanup.
- Smooth the audio-driven waveform between samples, with a quick rise and gentler fall. Recorder window level meters ease between updates too.
- macOS: the dictation app no longer leaks memory on every key event (PyObjC 13.1).

## [0.1.0] - 2026-12-18

### Added

- This changelog.
- Dictation app for Windows and Linux (macOS support is written but not tested yet). Hold a key and talk: words appear while you speak, fix themselves as more speech comes in, and get one last correction from a full pass when you let go. An on-screen pill and a tray icon show what it is doing. It never types control characters from a transcript.
- Installers for the dictation app (Windows; Linux and macOS), `setup` and `check` commands, and update scripts that show what is new and ask before installing.
- `transcribe`, a command-line client for files, with an optional API key.
- Server setups for `whisper-server`: Docker (CPU, CUDA, Vulkan), a hardened systemd service that listens on localhost by default (`whisper-build`, `whisper-model-fetch`, `whisper-update-check`), the official Windows build, and macOS with a launch agent.
- An HTTPS proxy with an API key for both server setups. It lets only transcription and health checks through and can get its certificate from Tailscale.
- A release watch that opens an issue once a new whisper.cpp release is two weeks old.
- `whisper-server-update` updates a systemd server in one run from this repo's releases, with no git on the server. It checks the download against the release's `SHA256SUMS`, shows what changed since the installed release and a diff of each server file, then builds the whisper.cpp release that release was tested with, after showing its age, notes and reported issues. It asks before each step, keeps the old files and build, and puts them back if the server does not come up after the restart ([Updating whisper.cpp on the server](docs/updating.md#updating-whispercpp-on-the-server)).
- A release workflow: pushing a version tag on `main` publishes a release with its changelog section, the repo as a `.tar.gz` and `SHA256SUMS`, once `CHANGELOG.md`, `CITATION.cff` and `codemeta.json` all name that version ([Releasing](CONTRIBUTING.md#releasing)).
- Unit tests and Linux desktop tests (X11 and Wayland) in CI, Dependabot, a security guide with a private reporting policy, contributing and support guides, and citation metadata.

### Changed

- whisper.cpp v1.9.6 is now the tested release and the default for Docker and the build steps ([#3](https://github.com/slugb0t/whispercpp-extras/issues/3)). On an RTX 3090 it gives the same text as v1.9.5 and is about 7 to 10% slower, almost all of it in voice detection. The voice detection fix below more than makes up for it.
- The systemd update steps use a `tag` variable instead of a fixed version, and the Windows steps point at the **Nightly build** link in each release's notes, because version tags have no Windows zips of their own.

### Fixed

- Voice detection no longer uses more CPU threads than `WHISPER_THREADS` in the systemd service and Docker. whisper.cpp always gives it 4 threads, which made it more than 3 times slower on a 2-core server. With the cap, 11 s of speech on an RTX 3090 takes 0.23 s instead of 0.36 s, with the same text. An existing systemd server gets it by installing the service file again ([Updating the server files](docs/updating.md#updating-the-server-files)).

[Unreleased]: https://github.com/slugb0t/whispercpp-extras/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/slugb0t/whispercpp-extras/releases/tag/v0.2.0
[0.1.0]: https://github.com/slugb0t/whispercpp-extras/releases/tag/v0.1.0
