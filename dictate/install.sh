#!/usr/bin/env bash
# Sets up the dictation app on Linux or macOS: missing system packages (Linux, asks first), a
# Python environment next to this script, the server address and API key, start at login, then
# starts it. Run it again to update after a `git pull`; it keeps your saved address and key
# unless you give new ones.
#
#   bash dictate/install.sh
#
# Options:
#   --url ADDRESS        Server address, asked if missing (type ? there for where to find it).
#                        "name.your-tailnet.ts.net" or a short Tailscale machine name becomes
#                        https://name.your-tailnet.ts.net/v1/audio/transcriptions; with a port
#                        ("192.168.1.20:8080") it is http://; "localhost" is http://localhost:8080.
#   --api-key-file FILE  Read the API key from this file. Asked (typing hidden) if missing.
#   --no-api-key         The server needs no key (on this computer, or a trusted network).
#   --yes                Install missing system packages without asking (Linux).
#   --no-autostart       Do not start it at login.
#   --no-start           Do not start the app now.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
APP="$HERE/dictate.py"
VENV="$HERE/.venv"
PYTHON="$VENV/bin/python"
CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}/whisper"
TRANSCRIPTION_PATH=/v1/audio/transcriptions
LABEL=whispercpp-extras.dictate
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"   # macOS
OS=$(uname -s)

URL="" KEY_FILE="" NO_KEY=0 YES=0 AUTOSTART=1 START=1
while [ $# -gt 0 ]; do
  case "$1" in
    --url) URL=${2:?--url needs an address}; shift 2 ;;
    --api-key-file) KEY_FILE=${2:?--api-key-file needs a file}; shift 2 ;;
    --no-api-key) NO_KEY=1; shift ;;
    --yes|-y) YES=1; shift ;;
    --no-autostart) AUTOSTART=0; shift ;;
    --no-start) START=0; shift ;;
    -h|--help) sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "install.sh: unknown option $1 (see --help)" >&2; exit 2 ;;
  esac
done

step() { printf '==> %s\n' "$*"; }
note() { printf '    %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

# Questions go to the terminal, so they work even when the output is piped or logged
can_ask() { { : < /dev/tty; } 2>/dev/null; }
ask() { local reply=""; printf '%s' "$1" > /dev/tty; IFS= read -r reply < /dev/tty || true; printf '%s' "$reply"; }

first_line() {
  if [ -f "$1" ]; then head -n 1 "$1" | tr -d '\r' | sed 's/^[[:space:]]*//; s/[[:space:]]*$//'; fi
}

address_help() {
  cat > /dev/tty <<'HELP'
    Where to find the server address:
      - The server runs on this computer: localhost
      - Through Tailscale (the HTTPS proxy): the server's machine name, from the Machines page
        of the Tailscale admin console or "tailscale status". The short name is enough.
      - On a home network without the proxy: its IP and port, like 192.168.1.20:8080
        (on the server: "hostname -I" on Linux, "ipconfig" on Windows)
      - A computer that is already set up has it in ~/.config/whisper/url
        (Windows: %USERPROFILE%\.config\whisper\url)
      With a port it uses http://, without one https://. Type http:// or https:// to choose.
HELP
}

key_help() {
  cat > /dev/tty <<'HELP'
    Where to find the API key:
      - Only a server behind the HTTPS proxy has one. Without the proxy (http://), press Enter.
      - A computer that is already set up has it in ~/.config/whisper/api_key
        (Windows: %USERPROFILE%\.config\whisper\api_key)
      - On the server: WHISPER_API_KEY in server/docker/.env (Docker setup) or in
        /etc/caddy/whisper.env (Linux service). Ask whoever runs it.
      - No key yet: it is made on the server when the proxy is set up, with
        "openssl rand -hex 32" (docs/security.md). Every device uses that same key.
HELP
}

# A short machine name ("myserver") -> its full Tailscale name, which the certificate is for
tailscale_name() {
  local ts
  if command -v tailscale >/dev/null 2>&1; then ts=tailscale
  elif [ -x /Applications/Tailscale.app/Contents/MacOS/Tailscale ]; then ts=/Applications/Tailscale.app/Contents/MacOS/Tailscale
  else return 1; fi
  "$ts" status --json 2>/dev/null | "$PYTHON" -c '
import json, sys
name = sys.argv[1].lower()
try:
    s = json.load(sys.stdin)
except ValueError:
    sys.exit(1)
for m in [s.get("Self") or {}] + list((s.get("Peer") or {}).values()):
    dns = (m.get("DNSName") or "").rstrip(".")
    if dns and name in (dns.split(".")[0].lower(), (m.get("HostName") or "").lower()):
        print(dns)
        sys.exit(0)
sys.exit(1)
' "$1"
}

local_server() {
  "$PYTHON" -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/v1/health', timeout=1)" 2>/dev/null
}

# "name.ts.net" or a short Tailscale name -> https://name.ts.net/v1/audio/transcriptions;
# "192.168.1.20:8080" -> http://...; "localhost" -> http://localhost:8080/...
server_url() {
  local u rest hostport host full
  u=$(printf '%s' "$1" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
  case "$u" in
    *://*) ;;
    *) hostport=${u%%/*}; host=${hostport%%:*}
       case "$host" in
         localhost|127.0.0.1)
           case "$hostport" in *:[0-9]*) ;; *) u="$host:8080${u#"$hostport"}" ;; esac
           u="http://$u" ;;
         *)
           case "$host" in
             *.*) ;;
             *) if full=$(tailscale_name "$host"); then
                  note "Tailscale machine $host is $full" >&2
                  u="$full${u#"$host"}"
                fi ;;
           esac
           case "$hostport" in *:[0-9]*) u="http://$u" ;; *) u="https://$u" ;; esac ;;
       esac ;;
  esac
  rest=${u#*://}
  case "$rest" in
    */?*) ;;
    *) u="${u%/}$TRANSCRIPTION_PATH" ;;
  esac
  printf '%s\n' "$u"
}

plain_http_is_local() {
  case "$1" in
    http://localhost|http://localhost[:/]*|http://127.0.0.1|http://127.0.0.1[:/]*|http://\[::1\]*) return 0 ;;
    http://*) return 1 ;;
    *) return 0 ;;
  esac
}

# The app itself ("python .../dictate.py"), not commands like "dictate.py stop"
running_pids() {
  if command -v pgrep >/dev/null 2>&1; then pgrep -f 'dictate\.py$' || true; return; fi
  local d
  for d in /proc/[0-9]*; do
    case "$(tr '\0' ' ' < "$d/cmdline" 2>/dev/null)" in *dictate.py\ ) printf '%s\n' "${d#/proc/}" ;; esac
  done
}

linux_packages() {
  local wayland=0 pm missing="" p sudo="" cmd reply=""
  if [ "${XDG_SESSION_TYPE:-}" = wayland ] || [ -n "${WAYLAND_DISPLAY:-}" ]; then wayland=1; fi
  if command -v apt-get >/dev/null 2>&1; then
    pm=apt
    set -- python3-venv python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1 libportaudio2 xclip
    if [ $wayland = 1 ]; then set -- "$@" wtype wl-clipboard gir1.2-gtklayershell-0.1; fi
    for p in "$@"; do dpkg -s "$p" >/dev/null 2>&1 || missing="$missing $p"; done
  elif command -v dnf >/dev/null 2>&1; then
    pm=dnf
    set -- python3-gobject gtk3 libayatana-appindicator-gtk3 portaudio xclip
    if [ $wayland = 1 ]; then set -- "$@" wtype wl-clipboard gtk-layer-shell; fi
    for p in "$@"; do rpm -q "$p" >/dev/null 2>&1 || missing="$missing $p"; done
  elif command -v pacman >/dev/null 2>&1; then
    pm=pacman
    set -- python-gobject gtk3 libayatana-appindicator portaudio xclip
    if [ $wayland = 1 ]; then set -- "$@" wtype wl-clipboard gtk-layer-shell; fi
    for p in "$@"; do pacman -Qi "$p" >/dev/null 2>&1 || missing="$missing $p"; done
  else
    warn "unknown package manager: install GTK 3 with its Python bindings, AppIndicator, PortAudio, and xclip (X11) or wtype and wl-clipboard (Wayland); see the README"
    return 0
  fi
  if [ -z "$missing" ]; then note "System packages: all there"; return 0; fi
  if [ "$(id -u)" -ne 0 ]; then sudo="sudo "; fi
  case $pm in
    apt) cmd="${sudo}apt-get update -qq && ${sudo}apt-get install -y$missing" ;;
    dnf) cmd="${sudo}dnf install -y$missing" ;;
    pacman) cmd="${sudo}pacman -S --needed --noconfirm$missing" ;;
  esac
  step "Missing system packages:$missing"
  if [ $YES = 0 ]; then
    if can_ask; then reply=$(ask "Install them now? This runs: $cmd [y/N] "); fi
    case "$reply" in y|Y|yes) ;; *) die "install them first: $cmd" ;; esac
  fi
  sh -c "$cmd" || die "installing the system packages failed"
}

[ -f "$APP" ] || die "dictate.py not found next to this script ($HERE)"
for name in WHISPER_URL WHISPER_API_KEY; do
  if [ -n "$(printenv "$name" || true)" ]; then
    warn "$name is set in your environment; the app uses it instead of the saved setting"
  fi
done

# 1. System packages and Python
case "$OS" in
  Linux)
    step "System packages"
    linux_packages
    candidates="python3" ;;   # the system Python: the GTK bindings belong to it
  Darwin)
    candidates="python3.13 python3.12 python3.11 python3" ;;
  *) die "unsupported system $OS (Windows: use install.ps1)" ;;
esac
step "Python 3.11 or newer"
PY=""
for c in $candidates; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
    PY=$(command -v "$c"); break
  fi
done
if [ -z "$PY" ]; then
  if [ "$OS" = Darwin ]; then die "Python 3.11 or newer not found: install it from python.org or with 'brew install python'"; fi
  die "Python 3.11 or newer not found (Debian 12 and Ubuntu 24.04 have it)"
fi
note "$("$PY" -c 'import sys; print(sys.executable, sys.version.split()[0])')"

# 2. Python environment and packages
if [ -x "$PYTHON" ] && "$PYTHON" -c '' 2>/dev/null; then
  step "Updating the Python environment in $VENV"
else
  step "Creating a Python environment in $VENV"
  rm -rf "$VENV"
  if [ "$OS" = Linux ]; then
    "$PY" -m venv --system-site-packages "$VENV"   # uses the GTK bindings from the system packages
  else
    "$PY" -m venv "$VENV"
  fi
fi
"$PYTHON" -m pip install --disable-pip-version-check --quiet -r "$HERE/requirements.txt"
if [ "$OS" = Linux ] && ! "$PYTHON" -c 'import gi; gi.require_version("Gtk", "3.0")' 2>/dev/null; then
  warn "the GTK bindings (python3-gi) are missing: the on-screen pill and tray icon will not work"
fi

# 3. Server address
mkdir -p "$CONFIG"
saved=$(first_line "$CONFIG/url")
if [ -z "$URL" ]; then
  default=$saved
  if can_ask; then
    prompt="Server address (? for help)"
    if [ -n "$saved" ]; then
      prompt="$prompt [Enter keeps $saved]"
    else
      address_help
      if local_server; then
        default="http://127.0.0.1:8080$TRANSCRIPTION_PATH"
        prompt="$prompt [Enter uses the server found on this computer]"
      fi
    fi
    while :; do
      URL=$(ask "$prompt: " | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
      if [ "$URL" = "?" ]; then address_help; continue; fi
      if [ -z "$URL" ]; then URL=$default; fi
      if [ -n "$URL" ]; then break; fi
      warn "an address is needed. Type ? for where to find it, or Ctrl+C to stop."
    done
  fi
  if [ -z "$URL" ]; then URL=$saved; fi
fi
[ -n "$URL" ] || die "a server address is needed (--url ADDRESS; --help says where to find it)"
URL=$(server_url "$URL")
printf '%s\n' "$URL" > "$CONFIG/url"
step "Server: $URL"

# 4. API key: never shown, readable only by you
if [ $NO_KEY = 1 ]; then
  if [ -f "$CONFIG/api_key" ]; then rm -f "$CONFIG/api_key"; step "Removed the saved API key"; else step "No API key"; fi
else
  key=""
  if [ -n "$KEY_FILE" ]; then
    [ -f "$KEY_FILE" ] || die "API key file not found: $KEY_FILE"
    key=$(head -n 1 "$KEY_FILE" | tr -d '\r[:space:]')
  elif can_ask; then
    if [ -f "$CONFIG/api_key" ]; then hint="Enter keeps the saved key"; else hint="Enter if the server has none"; fi
    case "$URL" in https://*) [ -f "$CONFIG/api_key" ] || key_help ;; esac
    while :; do
      IFS= read -r -s -p "API key ($hint; ? for help; typing is hidden): " key < /dev/tty || key=""
      printf '\n' > /dev/tty
      key=$(printf '%s' "$key" | tr -d '[:space:]')
      if [ "$key" != "?" ]; then break; fi
      key_help
    done
  fi
  if [ -n "$key" ]; then
    (umask 077; printf '%s\n' "$key" > "$CONFIG/api_key")
    chmod 600 "$CONFIG/api_key"
    step "API key saved to $CONFIG/api_key (${#key} characters, only you can read it)"
  elif [ -f "$CONFIG/api_key" ]; then
    step "Keeping the saved API key ($CONFIG/api_key)"
  else
    step "No API key"
  fi
  key=""
fi
if [ -f "$CONFIG/api_key" ] && ! plain_http_is_local "$URL"; then
  warn "the API key would travel unencrypted over http://: use the proxy's https:// address"
fi

# 5. Check: send half a second of silence with the app's own settings and request code, without
# starting the app (which on Linux needs a desktop; this works over SSH too)
CHECK="import sys, time; sys.path.insert(0, sys.argv[1]); import dictate as d; cfg = d.load_settings(type('P', (), {'default_hotkey': '', 'default_slow_apps': {}})()); t = time.monotonic(); text = d.clean(d.transcribe(cfg, open(sys.argv[2], 'rb').read())); print(repr(text), '(%.2f s)' % (time.monotonic() - t))"
step "Checking the server"
wav=$(mktemp "${TMPDIR:-/tmp}/whisper-install-check.XXXXXX")
"$PYTHON" -c "import sys, wave; w = wave.open(sys.argv[1], 'wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(bytes(16000)); w.close()" "$wav"
check_ok=0
if out=$("$PYTHON" -c "$CHECK" "$HERE" "$wav" 2>&1); then
  check_ok=1
  note "OK: the server answered ($(printf '%s\n' "$out" | sed -n 's/.*(\([0-9.]* s\)).*/\1/p' | tail -n 1))"
else
  case "$out" in
    *"HTTP Error 401"*)
      if [ -f "$CONFIG/api_key" ]; then warn "the server refused the API key (401). Run this again with the right key."
      else warn "the server needs an API key (401). Run this again; at the key question, ? shows where to find it."; fi ;;
    *"Hostname mismatch"*) warn "the server's certificate is for another name. Use its full name (with Tailscale, the one ending in .ts.net)." ;;
    *CERTIFICATE_VERIFY_FAILED*)
      warn "this computer does not trust the server's certificate. With an IP address, the proxy uses its own certificate: install its root certificate (docs/security.md, \"Pick the address\")."
      if [ "$OS" = Darwin ]; then note "Python from python.org also needs its certificates once: open /Applications/Python 3.x/Install Certificates.command"; fi ;;
    *) warn "could not reach the server. Is it running, and is Tailscale (or your VPN) connected?"
       note "$(printf '%s\n' "$out" | grep -v '^[[:space:]]*$' | tail -n 1)" ;;
  esac
fi
rm -f "$wav"

# 6. Start at login
if [ $AUTOSTART = 1 ]; then
  if [ "$OS" = Linux ]; then
    autostart="${XDG_CONFIG_HOME:-$HOME/.config}/autostart"
    mkdir -p "$autostart"
    cat > "$autostart/whisper-dictate.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Whisper dictation
Comment=Hold a key and talk; the words are typed where the cursor is
Exec="$PYTHON" "$APP"
EOF
    step "Starts at every login ($autostart/whisper-dictate.desktop)"
    case "${XDG_CURRENT_DESKTOP:-}" in
      *[Ss]way*|*Hyprland*) note "Sway and Hyprland do not read that folder: add  exec \"$PYTHON\" \"$APP\"  to their config instead." ;;
    esac
  else
    mkdir -p "$HOME/Library/LaunchAgents"
    xml() { printf '%s' "$1" | sed 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g'; }
    cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$(xml "$PYTHON")</string><string>$(xml "$APP")</string></array>
  <key>RunAtLoad</key><true/>
  <key>ProcessType</key><string>Interactive</string>
</dict>
</plist>
EOF
    step "Starts at every login ($PLIST)"
  fi
fi

# 7. Start it (stops a running copy first: only one can run per user)
if [ $START = 1 ]; then
  if [ "$OS" = Darwin ]; then launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true; fi
  pids=$(running_pids)
  if [ -n "$pids" ]; then
    step "Stopping the running copy"
    # shellcheck disable=SC2086  # one pid per word
    kill $pids 2>/dev/null || true
    sleep 2
  fi
  if [ "$OS" = Darwin ] && [ $AUTOSTART = 1 ]; then
    launchctl bootstrap "gui/$(id -u)" "$PLIST" || warn "launchctl could not start it; it starts at your next login"
  elif [ "$OS" = Linux ] && [ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
    warn "no desktop session in this terminal: it starts at your next login"
    START=0
  else
    nohup "$PYTHON" "$APP" >/dev/null 2>&1 &
  fi
  if [ $START = 1 ]; then
    sleep 4
    if [ -n "$(running_pids)" ]; then
      step "Running"
    else
      if [ "$OS" = Darwin ]; then log="$HOME/Library/Application Support/whisper-dictate/dictate.log"
      else log="${XDG_STATE_HOME:-$HOME/.local/state}/whisper-dictate/dictate.log"; fi
      warn "it stopped right away: see $log"
    fi
  fi
fi

# 8. How to use it
echo
if [ "$OS" = Darwin ]; then
  note "Hold Right Option, talk, let go. macOS asks to allow Python the Microphone, Accessibility (to type)"
  note "and Input Monitoring (to see the key): System Settings > Privacy & Security, then run this again."
elif [ -n "${WAYLAND_DISPLAY:-}" ] || [ "${XDG_SESSION_TYPE:-}" = wayland ]; then
  note "Wayland: the hotkey is a desktop shortcut. Sway, hold Pause to talk:"
  note "  bindsym --no-repeat Pause exec \"$PYTHON\" \"$APP\" start"
  note "  bindsym --release Pause exec \"$PYTHON\" \"$APP\" stop"
  note "GNOME, KDE: a custom shortcut that runs  \"$PYTHON\" \"$APP\" toggle  (press to start, again to stop)"
else
  note "Hold Right Ctrl, talk, let go. For words while you talk, pick a key that is not Ctrl (README, Linux)."
fi
note "Settings: $CONFIG/dictate.json (README, Settings). Update: git pull, then run this again."
if [ "$OS" = Darwin ]; then note "Remove: launchctl bootout gui/$(id -u)/$LABEL, delete $PLIST and $VENV"
else note "Remove: delete ${XDG_CONFIG_HOME:-$HOME/.config}/autostart/whisper-dictate.desktop and $VENV"; fi
[ $check_ok = 1 ] || exit 1
