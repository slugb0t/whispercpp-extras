#!/usr/bin/env bash
# Sets up the dictation app on Linux or macOS: missing system packages (Linux, asks first), a
# Python environment next to this script, the server address and API key (asked by "dictate.py
# setup", which also checks the server), start at login, then starts it. Only a first install
# asks for the address and key; a re-run (update.sh runs one after pulling) keeps them and only
# checks the server. Later, "dictate.py setup" changes them and "dictate.py check" tests it.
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
    -h|--help) sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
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

# 3. Server address and API key, then a test request. "dictate.py setup" asks (? there shows
# where to find them), saves them where the app and transcribe read them, and checks the server.
# Exit status: 0 the server answered, 1 the check failed (settings saved), 2 stopped.
set -- setup --keep-saved                   # a re-run asks nothing
if [ -n "$URL" ]; then set -- "$@" --url "$URL"; fi
if [ $NO_KEY = 1 ]; then set -- "$@" --no-api-key
elif [ -n "$KEY_FILE" ]; then set -- "$@" --api-key-file "$KEY_FILE"; fi
setup_code=0
if can_ask; then "$PYTHON" "$APP" "$@" < /dev/tty || setup_code=$?
else "$PYTHON" "$APP" "$@" < /dev/null || setup_code=$?; fi
[ $setup_code -lt 2 ] || die "setup stopped (see above). Run this again when ready."
check_ok=0
if [ $setup_code = 0 ]; then check_ok=1; fi

# 4. Start at login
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

# 5. Start it (stops a running copy first: only one can run per user)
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

# 6. How to use it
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
note "Settings: $CONFIG/dictate.json (README, Settings). Update: bash $HERE/update.sh"
note "New address or key: \"$PYTHON\" \"$APP\" setup"
note "Test the server:    \"$PYTHON\" \"$APP\" check"
if [ "$OS" = Darwin ]; then note "Remove: launchctl bootout gui/$(id -u)/$LABEL, delete $PLIST and $VENV"
else note "Remove: delete ${XDG_CONFIG_HOME:-$HOME/.config}/autostart/whisper-dictate.desktop and $VENV"; fi
[ $check_ok = 1 ] || exit 1
