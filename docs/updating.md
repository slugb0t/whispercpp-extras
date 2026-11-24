# Staying up to date

This repo does not contain or patch whisper.cpp. The server builds an official whisper.cpp release tag, and the tools here talk to its `whisper-server` over HTTP. Updating whisper.cpp means building a newer tag; nothing in this repo has to change unless whisper.cpp changes its server's flags or API.

## Who watches what

| Part | How you hear about updates |
|---|---|
| whisper.cpp releases | The **whisper.cpp release watch** workflow (weekly) opens an issue here when a release newer than `WHISPER_CPP_VERSION` is out. On the server, `whisper-update-check` compares the installed build with the latest release |
| Python packages for the Windows app | Dependabot pull requests for `windows/requirements.txt` (weekly) |
| GitHub Actions used by workflows | Dependabot pull requests (weekly) |
| Models | Rarely change. A new model means new URLs and SHA-256 sums in `whisper-model-fetch` |

GitHub turns off scheduled workflows in public repositories after 60 days without activity; re-enable it in the Actions tab if that happens.

## Updating whisper.cpp on the server
Let a release age about two weeks first, so early bugs are found and fixed in a follow-up release.

```bash
whisper-update-check                      # what is installed, what is out, how old it is
whisper-build v1.9.6 --check              # tag and CUDA packages exist?
whisper-build v1.9.6                      # builds next to the current version; nothing switches yet
ln -sfn /opt/whisper.cpp/v1.9.6 /opt/whisper.cpp/current && systemctl restart whisper-server
```

Then test:

| Test | Good result |
|---|---|
| `curl http://localhost:8080/v1/health` | `{"status":"ok"}` |
| `transcribe` on a file you know | The same words as before |
| `transcribe` on a few seconds of silence | Empty (the VAD still works) |
| `journalctl -u whisper-server -n 30` | No unknown-flag errors |
| Dictation: hold the hotkey and talk | Words appear and get corrected |

Something wrong? Point `current` back at the old folder and restart. Delete old folders once happy.

After a driver update on the host, `CUDA_VER` in `/etc/default/whisper-build` must stay at or below what the new driver supports, and in a container the pinned driver libraries must be updated to match (see [server-setup.md](server-setup.md#proxmox-container)).

## After testing a new release
Update `WHISPER_CPP_VERSION` and the version in the README and docs, and close the release-watch issue.
