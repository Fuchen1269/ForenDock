"""Run one local daemon for a workspace."""
import argparse
import os
import signal
import sys
from pathlib import Path

from .ipc import LocalServer
from .protocol import Fault
from .project_hub import ProjectHub


def main():
    parser = argparse.ArgumentParser(prog="forendock-daemon")
    parser.add_argument("--workspace", type=Path, default=os.getenv("FDOCK_WORKSPACE", "workspace"))
    parser.add_argument("--transport", choices=("auto", "unix", "pipe", "loopback"), default="auto")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        service = ProjectHub(args.workspace)
        try:
            server = LocalServer(service, args.transport).start()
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
            service.close()
    except (OSError, Fault) as exc:
        print(f"ForenDock: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
