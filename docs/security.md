# Security and privacy

Everything here runs on machines you control. There is no account, no telemetry and no cloud service. This page lists what goes where, what to lock down, and why.

```mermaid
flowchart LR
  subgraph PC["Your computer"]
    M[Microphone] --> A["Dictation app"]
    A -->|types| W[Focused window]
    A -. "fallback" .-> C[Clipboard]
  end
  subgraph N["Your network or VPN"]
    P["Reverse proxy<br>HTTPS + API key<br>(optional)"]
    S["whisper-server<br>no login"]
    P --> S
  end
  A -->|"audio while the key is held"| P
  A -.->|"or directly, on a trusted network"| S
  S --> F["ffmpeg<br>(uploads in other formats)"]
```

## What leaves your computer

| Piece | Sends | When |
|---|---|---|
| Dictation app | Microphone audio as WAV, to the server URL you set | Only while the hotkey is held (or between `start` and `stop`). With live words on, the recording so far is sent again about once a second |
| `transcribe` | The files you name | When you run it |
| Neither | Anything else | Never: no update checks, no usage data |

The dictation app does not send audio when the microphone delivers silence (a muted mic), and skips live passes until it hears something, because Whisper tends to invent words for silence.

## What is stored

| Where | What |
|---|---|
| Dictation log (`dictate.log`, see below) | Times, lengths and counts ("11.9 s audio -> 151 chars in 0.41 s"), errors, and the server URL. **Never the words.** Rotated at 1 MB |
| Server log (journald or `docker logs`) | Per request: the uploaded file's name and length. Not the words (unless you add `--print-realtime`) |
| Server disk | Nothing. Audio stays in memory; with `--convert` the upload is written to a temporary file and deleted after conversion. A failed conversion can leave it behind. Docker and the Linux service give the server a private `/tmp` that is emptied on restart; the macOS setup uses a folder in your own Library that other users cannot read |
| Clipboard | The text, when it could not be typed (focus changed, a shortcut key held, a program running as administrator). Clipboard history (Windows Win+V, clipboard managers) keeps it |

Dictation log folder: Windows `%LOCALAPPDATA%\whisper-dictate`, macOS `~/Library/Application Support/whisper-dictate`, Linux `~/.local/state/whisper-dictate`. The tray menu has "Open log".

## The server has no login

`whisper-server` has no authentication and no HTTPS, and it tells browsers that any web page may read its answers (`Access-Control-Allow-Origin: *`); none of this can be switched off in the server itself. What that allows, for any device that can reach its port, and for a web page opened on such a device that knows the address:

| Possible | Not possible |
|---|---|
| Transcribe its own audio on your GPU | Hear your dictation or read earlier transcripts: the server keeps nothing between requests |
| Call `/v1/load` with another model path, which stops the server until it is restarted | Read files from the server |
| Overhear dictation by intercepting traffic on the network (plain HTTP) | Reach it from the internet, unless you forward the port |

So it is mostly a cost and a nuisance rather than a leak, on a network where you trust every device: count guests' phones and smart devices too. Pick the smallest exposure that works:

| Who needs it | Setup |
|---|---|
| Only this computer | Both server setups' default (`127.0.0.1`) |
| Devices at home | The reverse proxy below. Or, on a network where you trust every device, bind to the network (`WHISPER_BIND=0.0.0.0` or `WHISPER_HOST=0.0.0.0`) |
| Your devices, away from home | A VPN (WireGuard, or a mesh VPN such as Tailscale). Nothing is opened to the internet, traffic is encrypted |
| Other people, or a network you don't trust | The reverse proxy below: HTTPS plus an API key |

Never forward the bare server port from your router to the internet.

## Reverse proxy with an API key

`server/Caddyfile` puts [Caddy](https://caddyserver.com) in front of the server:

- Traffic is encrypted (HTTPS).
- Requests without `Authorization: Bearer <key>` get 401 before they reach the server. A web page does not know the key, and the browser's own check before sending it fails, so pages cannot use the server either.
- Only transcription and the health check pass; `/v1/load` and the browser upload page are blocked.
- The any-page header is removed and uploads are capped at 500 MB.

What it costs: about 2 ms per request, measured for a 1 MB upload (30 s of audio) on a new connection each time (0.25 ms plain, 1.5 ms over TLS 1.3, plus one extra round trip, under 1 ms on a home network), next to 120 to 400 ms of transcription on a GPU.

The API key is a long random password shared by the proxy and your devices. Anyone with it can use the server, so treat it like a password: one line in a file only you can read, never in a repository. To change it, make a new one and update the proxy and each device.

Docker setup:

1. Make a key: `openssl rand -hex 32` (letters and digits only: the Caddyfile matches it literally).
2. In `server/docker/.env`: `COMPOSE_PROFILES=cuda,proxy` (your backend plus `proxy`), `WHISPER_API_KEY=<key>`, `WHISPER_DOMAIN=<name>`. The proxy refuses to start without a key of at least 32 characters, so a forgotten key never leaves the server open. Keep `WHISPER_BIND=127.0.0.1` so the server itself stays private and only the proxy is reachable.
3. `docker compose up -d`.

Linux service: step 6 of [server setup](server-setup.md#6-share-it-safely-https-and-an-api-key) (Caddy from your distribution, same Caddyfile, same key rules).

On each client, put the key in `~/.config/whisper/api_key` (one line; on Linux and macOS `chmod 600` it), or set `WHISPER_API_KEY`. Change the URL to `https://<name>/v1/audio/transcriptions`. The dictation app and `transcribe` then send the key with every request; `transcribe` passes it to curl on stdin, so it does not show in the process list.

Certificates: a real domain name that points at the machine gets a trusted Let's Encrypt certificate automatically (ports 80 and 443 must reach it). For an IP address (`WHISPER_DOMAIN=192.168.1.20`) or `localhost`, Caddy makes its own certificate authority. Other names count as public even if only your network knows them, and getting a certificate fails (the Docker image's newer Caddy also treats names ending in `.internal` as private; Debian's Caddy 2.6 does not). With its own authority, clients must trust its root certificate (Docker: `docker compose exec proxy cat /data/caddy/pki/authorities/local/root.crt`; Linux service: `/var/lib/caddy/.local/share/caddy/pki/authorities/local/root.crt`), or use a VPN that provides HTTPS names instead.

Test it:

```bash
curl -i https://<name>/v1/health                                    # 401
curl -i -H "Authorization: Bearer <key>" https://<name>/v1/health   # 200 {"status":"ok"}
curl -i -X POST -H "Authorization: Bearer <key>" https://<name>/v1/load   # 404: blocked
```

## Uploads go through ffmpeg

With `--convert` (on in both setups, so `transcribe` accepts any audio or video), every upload in another format is opened by ffmpeg, a large program that parses untrusted files. Both setups box it in:

| | systemd unit | Docker |
|---|---|---|
| Runs as | user `whisper` | user `whisper` (uid 10001) |
| File system | read-only system, private `/tmp`, no home folders | read-only, `/tmp` in memory (1 GB) |
| Privileges | `NoNewPrivileges`, no SUID, kernel settings protected | all capabilities dropped, `no-new-privileges` |
| Limits | 1.5 GB memory | 4 GB memory, 256 processes |

If only the dictation app uses the server (it always sends WAV), you can drop `--convert`; then ffmpeg never runs.

## The dictation app on your computer

| System | Permissions and what they mean |
|---|---|
| Windows | A keyboard hook sees every key press, to notice the hotkey; the app reacts only to the hotkey and does not record anything else. Windows does not let it type into programs running as administrator: the text goes to the clipboard |
| macOS | Accessibility (to type), Input Monitoring (to see the hotkey), Microphone. All three are asked for the first time; grant them to the terminal or Python that runs the app |
| Linux X11 | X11 lets every program read and send key presses; the app needs nothing extra |
| Linux Wayland | Typing with `wtype` uses the compositor's virtual keyboard. `ydotool` writes to `/dev/uinput`, which can send any input to anything; prefer `wtype` where it works |

- The text is always one line and Enter is never pressed, so dictating into a terminal or an SSH session can never run a command by itself.
- Live corrections only ever erase what this dictation typed, and stop as soon as the focus moves to another window.
- `dictate.py toggle` and the other commands talk to the running app through a local pipe (Windows) or socket (`$XDG_RUNTIME_DIR`, mode 600), with a random 32-byte key in a file only you can read (`control.key` in the log folder). Other users on the same machine cannot start or stop your recording. Messages are short plain text, read only after the key check.

## Supply chain

- whisper.cpp is built from its official release tags, unchanged. This repo is not a fork and carries no patches.
- The models are downloaded from Hugging Face and checked against pinned SHA-256 sums.
- The prebuilt Windows zips: compare their SHA-256 with the value on the release page before unzipping ([server setup](server-setup.md#windows-prebuilt-zip)).
- Python packages are pinned to exact versions in `dictate/requirements.txt`; Dependabot proposes updates, and the tests run on each one.
- GitHub Actions run with read-only permissions, except the release watch, which may open issues. Third-party actions are pinned to full commit hashes, which Dependabot keeps current.

Found a security problem? See [SECURITY.md](../SECURITY.md): please report it privately rather than in a public issue.
