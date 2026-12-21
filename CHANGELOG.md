# Changelog

All notable changes to this project are written down here, newest first.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and releases use [Semantic Versioning](https://semver.org/spec/v2.0.0.html). Versions stay below 1.0.0 until every platform is tested (macOS is not yet).

## [Unreleased]

### Fixed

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

[Unreleased]: https://github.com/slugb0t/whispercpp-extras/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/slugb0t/whispercpp-extras/releases/tag/v0.1.0
