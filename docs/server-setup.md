# Server setup

The dictation app and `transcribe` send audio to `whisper-server`, the HTTP server that comes with [whisper.cpp](https://github.com/ggml-org/whisper.cpp). Every option below runs that same program, built unchanged from an official release, with the same settings: the large-v3-turbo model (8-bit), voice activity detection (silence is skipped), ffmpeg for any audio or video format, and OpenAI-style paths (`POST /v1/audio/transcriptions`).

```mermaid
flowchart TD
  Q1{"Where will it run?"}
  Q1 -->|"Linux box, VM or<br>Proxmox container"| Q2{"Docker there?"}
  Q1 -->|"Windows PC"| Q3{"Always on?"}
  Q1 -->|"Mac"| MAC["macOS, from source<br>(Metal)"]
  Q2 -->|yes| DOCKER["Docker"]
  Q2 -->|"no / NVIDIA in an LXC"| SYSTEMD["Linux service (systemd)"]
  Q3 -->|yes| DOCKER
  Q3 -->|"just trying"| WIN["Windows, prebuilt zip"]
```

| Option | GPU | Tested |
|---|---|---|
| [Docker](#docker) (Linux, or Windows with Docker Desktop) | NVIDIA (CUDA), AMD or Intel (Vulkan, Linux only), or none | CPU and CUDA: Docker Desktop on Windows 11, RTX 5080 |
| [Linux service](#linux-service-systemd) | NVIDIA | Debian 13 in a Proxmox container, RTX 3090 |
| [Windows, prebuilt zip](#windows-prebuilt-zip) | NVIDIA, or none | CPU and CUDA zips, Windows 11, RTX 5080 |
| [macOS, from source](#macos-from-source) | Apple silicon (Metal) | Not yet |

## How fast

large-v3-turbo 8-bit, whisper.cpp v1.9.5, one request at a time (best of several runs):

| Hardware | 11 s of speech | 58 s of speech | Live words |
|---|---|---|---|
| RTX 5080 (Windows CUDA zip, on the same PC) | 0.12 s | 0.46 s | Smooth |
| RTX 3090 (Linux service, over the network, 300 W power limit) | 0.37 s | 1.4 s | Smooth |
| Ryzen 7 9800X3D, 8 threads, no GPU (Docker) | 6.0 s | 23 s | Too slow: set `"live": false` |

v1.9.6 on the RTX 3090, side by side with v1.9.5 on the same server (a 2-core container, best of 8, the same text every time):

| Release | 11 s of speech | 55 s of speech |
|---|---|---|
| v1.9.5 | 0.33 s | 1.26 s |
| v1.9.6 | 0.36 s | 1.38 s |
| v1.9.6 with the thread cap below | 0.23 s | 0.74 s |

v1.9.6 is a little slower at voice detection (`--vad`), and the thread cap more than makes up for it. The other rows of the first table were measured with v1.9.5, without the cap.

**Voice detection and CPU threads.** whisper.cpp runs voice detection with 4 CPU threads, whatever `--threads` says. With fewer cores than that, the threads get in each other's way: in the 2-core container above, checking 55 s of audio took 0.87 s with 4 threads and 0.24 s with 2. So the systemd service and the Docker setup cap whisper.cpp's threads at `WHISPER_THREADS` (through `OMP_THREAD_LIMIT`). Keep `WHISPER_THREADS` at or below your number of cores. Voice detection never uses more than 4 threads, so the cap changes nothing when `WHISPER_THREADS` is 4 or more. The Windows zip and macOS setups have no cap, which matters only on a computer with fewer than 4 cores.

Live words re-read everything said so far about once a second, so they need a GPU (any NVIDIA card from the last few generations does it). Without one, dictation still works: the text arrives a few seconds after you let go.

Memory: the model takes about 1.4 GB of GPU memory (or RAM without a GPU).

## Docker

You need Docker Engine with Compose v2 (Linux) or Docker Desktop (Windows, with the WSL 2 backend). For NVIDIA: on Linux the NVIDIA driver and the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html); on Windows a current NVIDIA driver is enough. AMD and Intel GPUs (Vulkan) work on Linux only. Docker on a Mac has no GPU access: use the [macOS build](#macos-from-source) instead.

```bash
git clone https://github.com/slugb0t/whispercpp-extras
cd whispercpp-extras/server/docker
cp .env.example .env          # PowerShell: Copy-Item .env.example .env
# edit .env: COMPOSE_PROFILES=cpu, cuda or vulkan, and the rest
docker compose up -d          # builds whisper.cpp, downloads the models (874 MB) once, starts the server
docker compose ps             # STATUS shows (healthy) after about a minute
curl http://127.0.0.1:8080/v1/health
```

First build on an 8-core desktop: about 2 minutes for CPU, about 9 minutes for CUDA with one GPU generation (`CUDA_ARCH=120`). The default builds four generations and takes longer: set `CUDA_ARCH` to just yours to save time. The CUDA image is about 7 GB, the CPU one under 1 GB.

Settings, all in `.env` (`docker compose up -d` again after a change):

| Setting | Default | Notes |
|---|---|---|
| `COMPOSE_PROFILES` | `cpu` | `cpu`, `cuda` or `vulkan`; add `,proxy` for HTTPS and an API key ([security.md](security.md#reverse-proxy-with-an-api-key)) |
| `WHISPER_CPP_VERSION` | `v1.9.6` | The release to build |
| `WHISPER_BIND` | `127.0.0.1` | Only this computer. `0.0.0.0` lets your network in (the server has no login: see [security.md](security.md)) |
| `WHISPER_PORT` | `8080` | Port on this computer |
| `WHISPER_LANGUAGE` | `en` | Default language; clients can send `auto` or another code |
| `WHISPER_PROMPT` | a few tech words | Words to expect, comma separated: the biggest accuracy win for names and jargon |
| `WHISPER_THREADS` | `4` | CPU threads; for CPU-only, about your number of physical cores. Voice detection is capped at this too ([How fast](#how-fast)) |
| `CUDA_ARCH` | `75;86;89;120` | NVIDIA generations: 75 RTX 20xx, 86 RTX 30xx, 89 RTX 40xx, 120 RTX 50xx |
| `RENDER_GID` | | Vulkan: the group that owns `/dev/dri/renderD128` (`getent group render`) |
| `NATIVE` | `ON` | `OFF` if the image will run on a different CPU than the one that built it |

Everyday commands:

```bash
docker compose logs -f server-cuda        # or server-cpu / server-vulkan
docker compose restart
docker compose down                       # stop (models stay); add -v to delete the models too
```

The container runs as a normal user with a read-only file system, no capabilities, and memory and process limits; see [security.md](security.md#uploads-go-through-ffmpeg).

## Linux service (systemd)

Runs `whisper-server` with CUDA as a systemd service, without Docker. This is also the way to share an NVIDIA GPU with an unprivileged Proxmox container. Tested on Debian 13 in an unprivileged Proxmox VE container with an RTX 3090 shared from the host (driver 595.112.07, CUDA 13.2, whisper.cpp v1.9.6).

What you get:

| Item | Value |
|---|---|
| Program | `/opt/whisper.cpp/<tag>/bin/whisper-server`, `current` points to the active build |
| Models | `/var/lib/whisper/models`: large-v3-turbo 8-bit (874 MB, about 1.4 GB of VRAM) and Silero VAD |
| Service | `whisper-server`, runs as user `whisper`, sandboxed, memory capped at 1.5 GB |
| Endpoint | `POST /v1/audio/transcriptions` (OpenAI-style), `GET /v1/health`, a test upload page at `/v1/` |
| Updates | `whisper-server-update`, from the releases of this repo ([updating.md](updating.md#updating-whispercpp-on-the-server)) |

Run the commands below as root in a copy of this repo: the newest [release](https://github.com/slugb0t/whispercpp-extras/releases) unpacked (check it with its `SHA256SUMS` as in [updating.md](updating.md#updating-whispercpp-on-the-server)), or a clone. The server keeps no copy of the repo: the files are installed from it.

### 1. GPU and CUDA packages
The machine needs a working NVIDIA driver, and the CUDA runtime from NVIDIA's apt repository.

- **Bare metal or VM with the GPU passed through:** install the NVIDIA driver as usual. `nvidia-smi` shows the highest CUDA version the driver supports (top right).
- **Proxmox container sharing the host GPU:** the driver runs on the host. In the container you need the driver's user-space libraries in **exactly** the host's version. See [Proxmox container](#proxmox-container) below.

Add NVIDIA's CUDA repository (Debian 13 shown; use your distribution's path):

```bash
apt install -y curl ca-certificates
curl -fLO https://developer.download.nvidia.com/compute/cuda/repos/debian13/x86_64/cuda-keyring_1.1-1_all.deb
dpkg -i cuda-keyring_1.1-1_all.deb && rm cuda-keyring_1.1-1_all.deb
```

Optional but recommended: let that repository supply only what your distribution lacks, so it never replaces other packages:

```bash
cat > /etc/apt/preferences.d/zz-nvidia-repo-driver-only <<'EOF'
Package: *
Pin: origin developer.download.nvidia.com
Pin-Priority: 100
EOF
apt update
```

Pick the CUDA version for the build: not newer than what your driver supports. Write it, and your GPU's compute capability, to `/etc/default/whisper-build` (copy `server/whisper-build.env.example`):

```bash
CUDA_VER=13-2     # CUDA 13.2
CUDA_ARCH=86      # 75 RTX 20xx, 86 RTX 30xx, 89 RTX 40xx, 120 RTX 50xx
```

### 2. User, folders, tools

```bash
apt install -y ffmpeg curl                   # ffmpeg turns any upload (m4a, mp3, mp4) into 16 kHz audio
useradd --system --home-dir /var/lib/whisper --create-home --shell /usr/sbin/nologin whisper
usermod -aG video whisper                    # access to /dev/nvidia*
install -m 755 server/whisper-server-update server/whisper-build server/whisper-model-fetch server/whisper-update-check /usr/local/sbin/
```

### 3. Build whisper.cpp

```bash
whisper-build v1.9.6 --check     # the tag and every CUDA package exist?
whisper-build v1.9.6             # about 10 minutes with 4 cores; installs the CUDA build tools, removes them after
ln -sfn /opt/whisper.cpp/v1.9.6 /opt/whisper.cpp/current
```

The build tools take several GB while building and are removed afterwards (`--keep-toolchain` keeps them). Give a small container 4 cores and 6 GB of RAM while building; 2 cores and 2 GB are enough to run the server.

### 4. Models

```bash
whisper-model-fetch              # downloads and checks SHA-256; skips files that are already correct
chown -R whisper: /var/lib/whisper/models
```

Tip: put `/var/lib/whisper/models` on its own disk or mount point without backups. The models are easy to download again; run `whisper-model-fetch` after a restore.

### 5. Service

```bash
install -m 644 server/whisper-server.env.example /etc/default/whisper-server
install -m 644 server/whisper-server.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now whisper-server
curl http://localhost:8080/v1/health     # {"status":"ok"} once the model is loaded (a few seconds)
```

Settings live in `/etc/default/whisper-server`; restart the service after a change.

| Setting | Notes |
|---|---|
| `WHISPER_HOST` | `127.0.0.1` (default): this machine only. For other devices, add the proxy (step 6), or use `0.0.0.0` on a network where you trust every device |
| `WHISPER_PORT` | Port to listen on |
| `WHISPER_LANGUAGE` | Default language; clients can send `language=auto` or a code per request |
| `WHISPER_PROMPT` | Words to expect, comma separated. The biggest accuracy win for names and jargon: without it, "Proxmox" came out as "Proxmix". A client's own prompt replaces the list for that request |
| `WHISPER_EXTRA_ARGS` | Any other `whisper-server` flags |

The service always runs with:
- `--vad` and the Silero model: silence is skipped. Without it, Whisper invents text on silence (4 s of silence came back as "you can see the next one.").
- `OMP_THREAD_LIMIT` set to `WHISPER_THREADS`, so voice detection uses no more threads than you allow ([How fast](#how-fast)).
- `--convert`: uploads go through ffmpeg, so any audio or video format works. Because of that the unit is sandboxed (read-only system, private `/tmp`, no new privileges, memory cap).
- `--request-path /v1 --inference-path /audio/transcriptions`: OpenAI-style paths, so tools that speak OpenAI's transcription API can use it with the base URL `http://<server>:<port>/v1`.

`whisper-server` has no login, so the service listens on this machine only until you choose otherwise.

### 6. Share it safely: HTTPS and an API key

Caddy, from your distribution, in front of the service: other devices connect over HTTPS and must send the API key; `whisper-server` itself stays on `127.0.0.1`. It is the same `server/Caddyfile` the Docker setup uses, and costs about 2 ms per request ([security.md](security.md#reverse-proxy-with-an-api-key)).

```bash
apt install caddy                         # in Debian 12, Ubuntu 24.04 and newer
install -m 644 server/Caddyfile /etc/caddy/Caddyfile
install -m 600 server/caddy/whisper.env.example /etc/caddy/whisper.env
openssl rand -hex 32                      # the key: put it in /etc/caddy/whisper.env, with the address clients use
install -D -m 644 server/caddy/caddy-whisper.conf /etc/systemd/system/caddy.service.d/whisper.conf
systemctl daemon-reload && systemctl restart caddy
curl -i https://<address>/v1/health       # 401 without the key
```

Keep `WHISPER_HOST=127.0.0.1`. Caddy refuses to start while the key is missing or shorter than 32 characters. Clients: the key goes in `~/.config/whisper/api_key` and the URL becomes `https://<address>/v1/audio/transcriptions`. The address can be the machine's Tailscale name (then also add `TS_PERMIT_CERT_UID=caddy` to `/etc/default/tailscaled` and restart `tailscaled`), its IP address, or a domain: [pick the address](security.md#pick-the-address).

### Proxmox container
An unprivileged container can share the host's GPU with other containers.

1. On the host: the NVIDIA driver works (`nvidia-smi`), and `ls /dev/nvidia*` lists `nvidia0`, `nvidiactl`, `nvidia-uvm` and `nvidia-uvm-tools`. The tested host runs `nvidia-persistenced`. If the two `uvm` nodes are missing after a boot, `nvidia-modprobe -u -c=0` creates them; make that run at boot.
2. In `/etc/pve/lxc/<id>.conf` (or Resources > Add > Device Passthrough):

   ```
   dev0: /dev/nvidia0,gid=44
   dev1: /dev/nvidiactl,gid=44
   dev2: /dev/nvidia-uvm,gid=44
   dev3: /dev/nvidia-uvm-tools,gid=44
   ```

   `gid=44` is the `video` group inside Debian containers.
3. In the container, after adding NVIDIA's repository (step 1 above), install the driver's user-space libraries pinned to the host's driver version, for example for 595.112.07:

   ```bash
   apt install -y nvidia-driver-pinning-595.112.07
   apt install -y libcuda1 libnvidia-ml1
   ```

   Without the pinning package, apt picks the newest driver libraries, which then don't match the host's kernel module and CUDA fails. After a driver update on the host, update the pinning package in every container that shares the GPU.
4. In NVIDIA's repository `nvidia-smi` is only a transitional package, so there is no working `nvidia-smi` in the container. Check GPU memory from the host with `nvidia-smi` instead.

## Windows, prebuilt zip

whisper.cpp publishes Windows builds, but not on the version tags themselves: they are on a numbered pre-release, linked as **Nightly build** at the top of each release's notes. For v1.9.6 that is **b5907**, published three days before the tag; it differs from v1.9.6 only by a one-line change to a build file. Asset names change now and then; look for:

| File | For |
|---|---|
| `whisper-bin-x64.zip` | Any 64-bit PC, CPU only (picks the fastest code for your CPU at start) |
| `whisper-bin-win-cuda-12.4.0-x64.zip` | NVIDIA GPUs (includes the CUDA libraries; 650 MB) |

1. Check the download is intact and unchanged: the release page shows a `sha256:` value next to each file, which must match the output of `(Get-FileHash .\whisper-bin-win-cuda-12.4.0-x64.zip).Hash` in PowerShell (capital letters are fine). Then unzip it, for example to `C:\whisper` (the programs are in `C:\whisper\Release`).
2. Models: in Git Bash, from this repo, `WHISPER_MODELS_DIR=/c/whisper/models bash server/whisper-model-fetch`. Or download the two files listed in `server/whisper-model-fetch` by hand.
3. Run it in PowerShell:

   ```powershell
   C:\whisper\Release\whisper-server.exe --host 127.0.0.1 --port 8080 `
     --model C:\whisper\models\ggml-large-v3-turbo-q8_0.bin `
     --vad --vad-model C:\whisper\models\ggml-silero-v6.2.0.bin `
     --language en --threads 8 --request-path /v1 --inference-path /audio/transcriptions
   ```

   `--host 0.0.0.0` lets other devices in (Windows asks to allow it through the firewall). For `transcribe` with formats other than WAV, install ffmpeg (`winget install Gyan.FFmpeg`) and add `--convert --tmp-dir $env:TEMP`.

On an RTX 50 card the CUDA zip works, but the very first request takes about 30 seconds: that build predates these cards, so the NVIDIA driver compiles its GPU code on first use. The driver keeps the result, so later starts answer at once; expect the wait again after a driver update.

Run from Git Bash instead of PowerShell, set `MSYS_NO_PATHCONV=1` first: Git Bash otherwise rewrites `/v1` into a Windows folder path and every request gets 404.

For a server that is always on, Docker Desktop (above) restarts by itself and keeps the server boxed in; the zip is the quick way to try things.

## macOS, from source

Not tested yet. Homebrew's `whisper.cpp` package leaves the server out, so build it (Metal is used automatically on Apple silicon):

```bash
xcode-select --install                    # compilers, if not installed yet
brew install cmake ffmpeg
git clone --depth 1 --branch v1.9.6 https://github.com/ggml-org/whisper.cpp ~/whisper.cpp
cd ~/whisper.cpp
cmake -B build -DCMAKE_BUILD_TYPE=Release -DWHISPER_BUILD_SERVER=ON
cmake --build build -j --target whisper-server
WHISPER_MODELS_DIR=~/whisper-models bash /path/to/whispercpp-extras/server/whisper-model-fetch
mkdir -m 700 -p ~/Library/Caches/whisper-server   # private folder for uploads (not the shared /tmp)
~/whisper.cpp/build/bin/whisper-server --host 127.0.0.1 --port 8080 \
  --model ~/whisper-models/ggml-large-v3-turbo-q8_0.bin \
  --vad --vad-model ~/whisper-models/ggml-silero-v6.2.0.bin \
  --language en --convert --tmp-dir ~/Library/Caches/whisper-server \
  --request-path /v1 --inference-path /audio/transcriptions
```

With `--convert` every upload is written to `--tmp-dir` for a moment. On a Mac `/tmp` is shared by all its users, so use a folder only you can read, as above.

To start it at login, use `server/macos/whisper-server.plist` (the steps are at the top of the file).

## Check it works

On the server:

```bash
curl http://127.0.0.1:8080/v1/health                    # {"status":"ok"}
```

From another device, through the proxy (or `http://<server>:8080` if you opened the server to your network):

```bash
curl -H "Authorization: Bearer <key>" https://<address>/v1/health   # {"status":"ok"}
transcribe some-recording.m4a                                    # the words
```

The server also has a small upload page for a quick test in a browser, on the server itself: `http://127.0.0.1:8080/v1/` (the proxy does not pass it on).
