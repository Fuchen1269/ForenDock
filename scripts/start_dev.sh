#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ -z "${PYTHON:-}" ]; then
    if command -v python3.12 >/dev/null 2>&1; then PYTHON=python3.12; else PYTHON=python3; fi
fi
export PYTHON PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1
export PYTHONPATH="$PWD/services/daemon:$PWD"
export npm_config_offline=true CARGO_NET_OFFLINE=true
exec "$PYTHON" scripts/start_dev.py "$@"
