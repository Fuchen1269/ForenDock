#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ -z "${PYTHON:-}" ]; then
    if command -v python3.12 >/dev/null 2>&1; then PYTHON=python3.12; else PYTHON=python3; fi
fi
export PYTHON PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1 npm_config_offline=true CARGO_NET_OFFLINE=true
export PYTHONPATH="$PWD/services/daemon:$PWD"
exec "$PYTHON" scripts/package_desktop.py "$@"
