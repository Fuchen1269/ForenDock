#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ -z "${PYTHON:-}" ]; then
    if command -v python3.12 >/dev/null 2>&1; then PYTHON=python3.12; else PYTHON=python3; fi
fi
export PYTHON PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1 npm_config_offline=true CARGO_NET_OFFLINE=true
export PYTHONPATH="$PWD/services/daemon:$PWD"
"$PYTHON" -c 'import sys; assert sys.version_info >= (3,12), "Python 3.12+ required"'
"$PYTHON" scripts/check.py
"$PYTHON" scripts/protocol.py --check
"$PYTHON" scripts/gen_fixtures.py
if [ -f apps/desktop/package.json ]; then
    (cd apps/desktop && npm run check && npm run build)
    "$PYTHON" scripts/check_dist.py
else
    node --experimental-strip-types --check apps/desktop/src/protocol.ts
fi
if [ -f apps/desktop/src-tauri/Cargo.toml ]; then
    "$PYTHON" scripts/build_native.py --check
fi
"$PYTHON" -m unittest discover -s tests -p 'test_*.py'
"$PYTHON" scripts/ui_test.py --optional
"$PYTHON" scripts/ui_test.py --webkit --optional
if [ "${1:-}" = "--clean" ]; then
    test -z "$(git status --porcelain)" || { git status --short; exit 1; }
fi
git branch
printf '%s\n' "ForenDock checks passed"
