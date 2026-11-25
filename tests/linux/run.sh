#!/usr/bin/env bash
# Runs the Linux desktop tests inside the test container (see Dockerfile): first on X11, then
# on Wayland. Without WHISPER_URL it starts tests/mock_whisper.py; with WHISPER_URL (a real
# server) pass a recording too: TEST_ARGS="--wav /path/to/speech.wav".
set -uo pipefail
cd "$(dirname "$0")/../.."
PY=${PY:-/venv/bin/python}
export TARGET_FILE=/tmp/lt-target.txt
read -r -a EXTRA <<< "${TEST_ARGS:-}"
failed=()

if [ -z "${WHISPER_URL:-}" ]; then
  $PY tests/mock_whisper.py --port 8091 > /dev/null &
  export WHISPER_URL=http://127.0.0.1:8091/v1/audio/transcriptions
  sleep 1
fi

run_case() {      # run_case "label" desktop_test.py-arguments...
  local label=$1 rc; shift
  echo; echo "=== $label"
  $PY tests/linux/desktop_test.py "$@" "${EXTRA[@]}" > /tmp/case.log 2>&1
  rc=$?
  if [ $rc -eq 0 ]; then
    grep -v -E "^[0-9]{4}-[0-9]{2}-[0-9]{2} " /tmp/case.log      # the result, without the app's log lines
  else
    cat /tmp/case.log; failed+=("$label")
  fi
}

wait_for() {      # wait_for seconds command...
  local end=$((SECONDS + $1)); shift
  until "$@" > /dev/null 2>&1; do [ $SECONDS -lt $end ] || return 1; sleep 0.2; done
}

# ---------- X11 ----------
export DISPLAY=:99
Xvfb :99 -screen 0 1100x480x24 -nolisten tcp -noreset > /tmp/xvfb.log 2>&1 &
wait_for 10 xdotool getmouselocation
xsetroot -solid "#e9edf2"
openbox > /tmp/openbox.log 2>&1 &
sleep 1
GDK_BACKEND=x11 $PY tests/linux/target_app.py "$TARGET_FILE" &
TARGET=$!
wait_for 10 xdotool search --class lt-target
run_case "X11: hold Pause (words appear while talking)" hotkey pause
run_case "X11: hold Right Ctrl (text appears on release)" hotkey ctrl_r
run_case "X11: dictate.py toggle" command
kill $TARGET; pkill openbox; pkill Xvfb
unset DISPLAY

# ---------- Wayland (Sway) ----------
export XDG_RUNTIME_DIR=/tmp/xdg-$(id -u)
mkdir -p -m 700 "$XDG_RUNTIME_DIR"
WLR_BACKENDS=headless WLR_LIBINPUT_NO_DEVICES=1 WLR_RENDERER=pixman sway -c tests/linux/sway.conf > /tmp/sway.log 2>&1 &
wait_for 10 test -S "$XDG_RUNTIME_DIR/wayland-1" || { echo "sway did not start:"; cat /tmp/sway.log; exit 1; }
export WAYLAND_DISPLAY=wayland-1 XDG_CURRENT_DESKTOP=sway
SWAYSOCK=$(ls "$XDG_RUNTIME_DIR"/sway-ipc.*.sock)
export SWAYSOCK
swaymsg -t get_outputs | grep -q HEADLESS || swaymsg create_output > /dev/null
# A desktop always has a keyboard; headless Sway has none. Without one, every wtype call adds a
# keyboard and takes it away again, and the test window, attaching to each new keyboard, can
# miss its first key press (slow CI runners lost the final space). A wtype that only waits keeps
# one keyboard on the seat, as on a real desktop.
wtype -s 86400000 &
KEYBOARD=$!
wait_for 10 sh -c 'swaymsg -t get_inputs | grep -q "\"type\": \"keyboard\""'
GDK_BACKEND=wayland $PY tests/linux/target_app.py "$TARGET_FILE" &
TARGET=$!
wait_for 10 sh -c 'swaymsg -t get_tree | grep -q lt-target'
run_case "Wayland (Sway): dictate.py toggle, typed by wtype" command
kill $TARGET $KEYBOARD; pkill sway

echo
if [ ${#failed[@]} -eq 0 ]; then echo "ALL PASSED"; else printf 'FAILED: %s\n' "${failed[@]}"; exit 1; fi
