#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
for d in "$HOME/.cargo/bin" /opt/homebrew/bin /usr/local/bin; do
    [ -d "$d" ] && PATH="$d:$PATH"
done
export PATH
if [ -z "${PYTHON:-}" ]; then
    for candidate in python3.12 python3.13 python3.14 python3; do
        if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null; then
            PYTHON="$candidate"
            break
        fi
    done
    : "${PYTHON:=python3}"
fi
export PYTHON PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1
export PYTHONPATH="$PWD/services/daemon:$PWD"
export npm_config_offline=true CARGO_NET_OFFLINE=true
exec "$PYTHON" scripts/start_dev.py "$@"
