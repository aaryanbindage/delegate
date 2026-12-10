#!/bin/sh
# Installs delegate, then runs `delegate setup`, which installs Tailscale if needed.
#   curl -fsSL https://raw.githubusercontent.com/aaryanbindage/delegate/main/install.sh | sh
set -e

REPO="git+https://github.com/aaryanbindage/delegate.git"

PY=""
for p in python3 python; do
  if command -v "$p" >/dev/null 2>&1 && "$p" -c 'import sys; sys.exit(sys.version_info < (3, 8))'; then
    PY="$p"; break
  fi
done
if [ -z "$PY" ]; then
  echo "delegate needs Python 3.8+. Install it from https://www.python.org/downloads/ and rerun." >&2
  exit 1
fi

echo "==> installing delegate"
if command -v pipx >/dev/null 2>&1; then
  pipx install --force "$REPO"
elif command -v uv >/dev/null 2>&1; then
  uv tool install --force "$REPO"
else
  "$PY" -m pip install --user --upgrade "$REPO" 2>/dev/null \
    || "$PY" -m pip install --user --upgrade --break-system-packages "$REPO"
fi

if ! command -v delegate >/dev/null 2>&1; then
  BIN="$("$PY" -c 'import site, os; print(os.path.join(site.USER_BASE, "bin"))')"
  echo "note: add $BIN to your PATH to use 'delegate' directly." >&2
  export PATH="$BIN:$PATH"
fi

echo "==> setting up (installs Tailscale if it's missing)"
if [ -t 1 ] && [ -r /dev/tty ]; then
  delegate setup "$@" </dev/tty
else
  delegate setup -y "$@"
fi
