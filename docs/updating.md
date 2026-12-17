# Staying up to date

This repo does not contain or patch whisper.cpp. Every server setup builds an official whisper.cpp release tag, and the tools here talk to its `whisper-server` over HTTP. Updating whisper.cpp means building a newer tag; nothing in this repo has to change unless whisper.cpp changes its server's flags or API.

## Who watches what

| Part | How you hear about updates |
|---|---|
| whisper.cpp releases | The **whisper.cpp release watch** workflow (daily) opens an issue here once a release newer than `WHISPER_CPP_VERSION` is 14 days old (`WAIT_DAYS` in the workflow), so others find its early bugs first. On a systemd server, `whisper-update-check` compares the installed build with the latest release |
| Python packages of the dictation app | Dependabot pull requests for `dictate/requirements.txt` and `tests/requirements.txt` (weekly); the tests run on each |
| GitHub Actions used by workflows | Dependabot pull requests (weekly) |
| Models | Rarely change. A new model means new URLs and SHA-256 sums in `whisper-model-fetch` |

GitHub turns off scheduled workflows in public repositories after 60 days without activity; re-enable it in the Actions tab if that happens.

## Updating whisper.cpp on the server

Let a release age about two weeks first, so early bugs are found and fixed in a follow-up release.

**Docker:** set the new tag in `server/docker/.env`, then build and switch:

```bash
docker compose up -d --build      # builds the new image next to the old one, then restarts on it
```

Something wrong? Put the old tag back in `.env` and `docker compose up -d` (the old image is still there). Once happy: `docker image rm whisper-server:<old tag>-cuda` (or `-cpu`, `-vulkan`).

**systemd:** pulled a newer copy of this repo too? Install its server files first ([Updating the server files](#updating-the-server-files)), so the restart below also picks up a changed service file.

```bash
whisper-update-check                      # what is installed, what is out, how old it is; prints these steps with the tag filled in
tag=v1.9.7                                # the new release (example)
whisper-build $tag --check                # tag and CUDA packages exist?
whisper-build $tag                        # builds next to the current version; nothing switches yet
ln -sfn /opt/whisper.cpp/$tag /opt/whisper.cpp/current && systemctl restart whisper-server
```

Something wrong? Point `current` back at the old folder and restart. Delete old folders once happy.

**Windows zip:** download the zip from the numbered pre-release that the new release's notes link as **Nightly build** ([server-setup.md](server-setup.md#windows-prebuilt-zip)), unzip it next to the old one, and start the new `whisper-server.exe` with the same options.

Then test:

| Test | Good result |
|---|---|
| `curl http://localhost:8080/v1/health` | `{"status":"ok"}` |
| `transcribe` on a file you know | The same words as before |
| `transcribe` on a few seconds of silence | Empty (the VAD still works) |
| The server's log (`journalctl -u whisper-server -n 30` or `docker compose logs`) | No unknown-flag errors |
| Dictation: hold the hotkey and talk | Words appear and get corrected |

After a driver update on the host, `CUDA_VER` in `/etc/default/whisper-build` must stay at or below what the new driver supports, and in a container the pinned driver libraries must be updated to match (see [server-setup.md](server-setup.md#proxmox-container)).

## Updating the server files

The server scripts and the service file are copied out of this repo when you set up a server, so pulling a newer copy of the repo changes nothing on a running server. When [CHANGELOG.md](../CHANGELOG.md) lists a change to one of them, install them again from the repo folder:

```bash
install -m 755 server/whisper-build server/whisper-model-fetch server/whisper-update-check /usr/local/sbin/
install -m 644 server/whisper-server.service /etc/systemd/system/
systemctl daemon-reload && systemctl restart whisper-server
```

Keep your `/etc/default/whisper-server`: it holds your settings. Docker reads `compose.yaml` from the repo folder, so `docker compose up -d` after pulling is enough.

## Updating the dictation app

```bash
bash whispercpp-extras/dictate/update.sh       # Linux, macOS, Git Bash on Windows
```

```powershell
powershell -ExecutionPolicy Bypass -File whispercpp-extras\dictate\update.ps1     # Windows PowerShell
```

It shows the commits that are new since your copy and asks first. Then it fast-forwards the clone and runs the installer again, which asks nothing this time: it keeps the saved address and key, updates the Python packages and restarts the app. It never overwrites changes of your own; git stops and says why. Nothing updates by itself: you decide when, after seeing what changed.

By hand: `git pull`, then run the installer again. Without the installer: `cd dictate && .venv/bin/pip install -r requirements.txt` (Windows: `.venv\Scripts\pip`), then quit the app from the tray icon and start it again.

## After testing a new release

Update `WHISPER_CPP_VERSION`, the Docker defaults in `server/docker/` (`compose.yaml` and `.env.example`) and the version in the docs, add a line to [CHANGELOG.md](../CHANGELOG.md) under Unreleased, and close the release-watch issue.
