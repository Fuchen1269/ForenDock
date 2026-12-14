"""Entry point for the local macOS .app. No build tools are needed at launch."""
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import select
import signal
import sys

ROOT = Path(__file__).resolve().parents[1]


def check_runtime(root):
    assets = json.loads((root/"runtime.json").read_bytes())
    if not isinstance(assets, dict) or not {"apps/desktop/dist/index.html", "scripts/desktop_server.py",
                                          "services/daemon/forendock/server.py"} <= assets.keys():
        raise ValueError("桌面资源清单不完整")
    for name, expected in assets.items():
        path = root / name
        if Path(name).is_absolute() or path.resolve() != path or not path.is_relative_to(root) or not path.is_file():
            raise ValueError("桌面资源路径无效")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError("桌面资源已变化，请重新打包")


def main(workspace):
    os.umask(0o077)
    check_runtime(ROOT)
    sys.path[:0] = [str(ROOT/"services/daemon"), str(ROOT/"scripts")]
    from desktop_process import ready, start_daemon, start_preview
    from forendock.ipc import call

    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    with ExitStack() as stack:
        daemon = start_daemon(stack, ROOT, workspace)
        ready(daemon)
        call(workspace, "case.status", timeout=5)
        bridge = ROOT.parents[1]/"MacOS/forendock-preview"
        server, entry = start_preview(stack, bridge, workspace, ROOT/"apps/desktop/dist")
        # A single private pipe carries the session address to the native process.
        print(entry, flush=True)
        while not select.select([sys.stdin], [], [], 0.3)[0]:
            if daemon.poll() is not None or server.poll() is not None:
                raise ValueError("本机服务意外退出")
    return 0


if __name__ == "__main__":
    try:
        directory = Path(sys.argv[1]).expanduser()
        if not directory.is_absolute() or directory.resolve().is_relative_to(ROOT.parents[2]):
            raise ValueError("案件工作区必须位于程序包之外")
        sys.exit(main(directory))
    except KeyboardInterrupt:
        sys.exit(0)
    except (ValueError, OSError, KeyError) as exc:
        print("ForenDock ·", exc, file=sys.stderr)
        sys.exit(1)
