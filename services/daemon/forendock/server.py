"""Run one local daemon for a workspace."""
import argparse
import os
import signal
import sys
from pathlib import Path

from .ipc import LocalServer, acquire_workspace
from .workspace import private_dir
from .protocol import Fault
from .project_hub import ProjectHub


def main():
    parser = argparse.ArgumentParser(prog="forendock-daemon")
    parser.add_argument("--workspace", type=Path, default=os.getenv("FDOCK_WORKSPACE", "workspace"))
    parser.add_argument("--transport", choices=("auto", "unix", "pipe", "loopback"), default="auto")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        workspace = args.workspace.expanduser()
        if workspace.is_symlink():
            raise Fault("项目中心不能使用符号链接")
        # Recovery and the imports watcher must run only after exclusive ownership.
        lockfd = acquire_workspace(private_dir(workspace.resolve()))
        try:
            service = ProjectHub(workspace)
        except BaseException:
            os.close(lockfd)
            raise
        try:
            server = LocalServer(service, args.transport, lockfd=lockfd).start()
            try:
                def terminate(*_):
                    raise KeyboardInterrupt
                signal.signal(signal.SIGTERM, terminate)
                print(f"ForenDock ready · {server.mode} · {service.root}", flush=True)
                server.serve()
            except KeyboardInterrupt:
                pass
            finally:
                server.close()
        finally:
            try:
                service.close()
            finally:
                os.close(lockfd)
    except (OSError, Fault) as exc:
        print(f"ForenDock: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
