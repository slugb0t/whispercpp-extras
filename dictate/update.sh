#!/usr/bin/env bash
# Updates the dictation app from GitHub (or wherever this clone came from): shows what is new,
# asks, then fast-forwards this clone and runs the installer again, which asks nothing, keeps the
# saved address and key, updates the Python packages and restarts the app. Nothing updates unless
# you run this, and it never overwrites changes of your own: with those, git stops and says why.
#
#   bash dictate/update.sh        Linux, macOS, and Git Bash on Windows
#   Windows PowerShell:           powershell -ExecutionPolicy Bypass -File dictate\update.ps1
set -euo pipefail

# All inside a function: bash reads a script while it runs it, and the update may replace this file.
main() {
  local here new answer
  here=$(cd "$(dirname "$0")" && pwd)
  command -v git >/dev/null || { echo "update.sh: git not found" >&2; return 1; }
  git -C "$here" rev-parse --abbrev-ref '@{u}' >/dev/null 2>&1 || {
    echo "update.sh: this branch follows no branch on GitHub. Set one: git branch -u origin/main" >&2
    return 1
  }
  git -C "$here" fetch --quiet
  new=$(git -C "$here" log --oneline 'HEAD..@{u}')
  if [ -z "$new" ]; then
    echo "Up to date: $(git -C "$here" log -1 --format='%h %s')"
    return 0
  fi
  echo "New since your copy:"
  sed 's/^/  /' <<<"$new"
  read -rp "Install these? [y/N] " answer || answer=""
  case "$answer" in
    y|Y|yes) ;;
    *) echo "Nothing changed."; return 0 ;;
  esac
  git -C "$here" merge --ff-only --quiet '@{u}'
  case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*)
      powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$(cygpath -w "$here/install.ps1")" ;;
    *) bash "$here/install.sh" ;;
  esac
}
main "$@"; exit
