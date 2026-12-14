#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ "$#" -gt 1 ] || { [ "$#" -eq 1 ] && [ "$1" != "--clean" ]; }; then
    printf '%s\n' "Usage: ./scripts/verify.sh [--clean]" >&2
    exit 2
fi
if [ -z "${PYTHON:-}" ]; then
    if command -v python3.12 >/dev/null 2>&1; then PYTHON=python3.12; else PYTHON=python3; fi
fi
export PYTHON PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1 PYTHONOPTIMIZE=0 npm_config_offline=true CARGO_NET_OFFLINE=true
export PYTHONPATH="$PWD/services/daemon:$PWD"
"$PYTHON" -c 'import sys; assert sys.version_info >= (3,12), "Python 3.12+ required"'
"$PYTHON" scripts/check.py
"$PYTHON" scripts/protocol.py --check
"$PYTHON" scripts/gen_fixtures.py
(cd apps/desktop && npm run check && npm run build)
"$PYTHON" scripts/check_dist.py
"$PYTHON" scripts/build_native.py --check
"$PYTHON" -c 'from forendock.microtools import _NATIVE_CRC; assert _NATIVE_CRC is not None, "CRC64 native bridge unavailable"'
"$PYTHON" -m unittest discover -s tests -p 'test_*.py'
if [ -n "${FDOCK_LARGE_GIB:-}" ]; then
    "$PYTHON" scripts/verify_large.py --gib "$FDOCK_LARGE_GIB"
fi
if [ "${1:-}" = "--clean" ]; then
    "$PYTHON" scripts/ui_test.py
    if [ "$(uname -s)" = "Darwin" ]; then
        "$PYTHON" scripts/ui_test.py --webkit
        "$PYTHON" scripts/package_desktop.py --no-build --test
    fi
    "$PYTHON" scripts/check.py
    state=$(git status --porcelain --untracked-files=all)
    test -z "$state" || { printf '%s\n' "$state" >&2; exit 1; }
else
    "$PYTHON" scripts/ui_test.py --optional
    "$PYTHON" scripts/ui_test.py --webkit --optional
fi
git branch
printf '%s\n' "ForenDock checks passed"
