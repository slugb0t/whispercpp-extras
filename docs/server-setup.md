# Server setup

Runs the stock `whisper-server` from whisper.cpp with CUDA, as a systemd service. Tested on Debian 13 in an unprivileged Proxmox VE container with an RTX 3090 shared from the host (driver 595.112.07, CUDA 13.2, whisper.cpp v1.9.5).

What you get:

| Item | Value |
|---|---|
| Program | `/opt/whisper.cpp/<tag>/bin/whisper-server`, `current` points to the active build |
| Models | `/var/lib/whisper/models`: large-v3-turbo 8-bit (874 MB, about 1.4 GB of VRAM) and Silero VAD |
| Service | `whisper-server`, runs as user `whisper`, sandboxed, memory capped at 1.5 GB |
| Endpoint | `POST /v1/audio/transcriptions` (OpenAI-style), `GET /v1/health`, a test upload page at `/v1/` |
| Speed (RTX 3090) | 11 s of speech in about 0.5 s; 5.5 minutes in 3.8 s |

## 1. GPU and CUDA packages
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

## 2. User, folders, tools

```bash
apt install -y ffmpeg curl                   # ffmpeg turns any upload (m4a, mp3, mp4) into 16 kHz audio
useradd --system --home-dir /var/lib/whisper --create-home --shell /usr/sbin/nologin whisper
usermod -aG video whisper                    # access to /dev/nvidia*
install -m 755 server/whisper-build server/whisper-model-fetch server/whisper-update-check /usr/local/sbin/
```

## 3. Build whisper.cpp

```bash
whisper-build v1.9.5 --check     # the tag and every CUDA package exist?
whisper-build v1.9.5             # about 10 minutes with 4 cores; installs the CUDA build tools, removes them after
ln -sfn /opt/whisper.cpp/v1.9.5 /opt/whisper.cpp/current
```

The build tools take several GB while building and are removed afterwards (`--keep-toolchain` keeps them). Give a small container 4 cores and 6 GB of RAM while building; 2 cores and 2 GB are enough to run the server.

## 4. Models

```bash
whisper-model-fetch              # downloads and checks SHA-256; skips files that are already correct
```

Tip: put `/var/lib/whisper/models` on its own disk or mount point without backups. The models are easy to download again; run `whisper-model-fetch` after a restore.

## 5. Service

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
| `WHISPER_PORT` | Port to listen on |
| `WHISPER_LANGUAGE` | Default language; clients can send `language=auto` or a code per request |
| `WHISPER_PROMPT` | Words to expect, comma separated. The biggest accuracy win for names and jargon: without it, "Proxmox" came out as "Proxmix". A client's own prompt replaces the list for that request |
| `WHISPER_EXTRA_ARGS` | Any other `whisper-server` flags |

The service always runs with:
- `--vad` and the Silero model: silence is skipped. Without it, Whisper invents text on silence (4 s of silence came back as "you can see the next one.").
- `--convert`: uploads go through ffmpeg, so any audio or video format works. Because of that the unit is sandboxed (read-only system, private `/tmp`, no new privileges, memory cap).
- `--request-path /v1 --inference-path /audio/transcriptions`: OpenAI-style paths, so tools that speak OpenAI's transcription API can use it with the base URL `http://<server>:<port>/v1`.

`whisper-server` has no login. Keep it on your home network or a VPN.

## Proxmox container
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
