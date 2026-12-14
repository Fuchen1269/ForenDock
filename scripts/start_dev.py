"""Own and reap the local daemon, Rust preview server and optional macOS native window."""
from __future__ import annotations

import argparse
import os
import queue
import secrets
import signal
import subprocess
import sys
import threading
from contextlib import ExitStack
from pathlib import Path

from build_native import DESKTOP, NATIVE, PREVIEW, ROOT, WINDOW, build, command
from check_dist import check_bundle
from forendock.ipc import call
from forendock.protocol import Fault
from scripts.gen_fixtures import generate


def ready(proc, prefix=b"", timeout=20):
    lines = queue.Queue(maxsize=1)

    def read():
        for line in proc.stdout:
            if line.startswith(prefix):
                lines.put(line.strip())
                return
        lines.put(b"")

    threading.Thread(target=read, daemon=True).start()
    try:
        line = lines.get(timeout=timeout)
    except queue.Empty as exc:
        raise Fault("本地进程启动超时") from exc
    if not line:
        raise Fault("本地进程启动失败，请检查工作区占用与端口")
    return line.decode()


def terminate(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=25)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    if proc.stdout:
        proc.stdout.close()
    if proc.stdin:
        proc.stdin.close()


def start(stack, argv, *, stdin=False, stdout=False, **kwargs):
    proc = subprocess.Popen(argv, shell=False, stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
                            stdout=subprocess.PIPE if stdout else None, **kwargs)
    stack.callback(terminate, proc)
    return proc


def open_browser(url):
    if os.name == "nt":
        os.startfile(url)
    else:
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.run([opener, url], timeout=10, shell=False, check=True)


def supervise(args):
    workspace = args.workspace.expanduser().absolute()
    if not args.no_build:
        command("npm", "run", "build", cwd=DESKTOP)
        build()
        generate()
    if not (DESKTOP/"dist/index.html").is_file() or not PREVIEW.is_file():
        raise Fault("缺少构建产物，请去掉 --no-build 后重试")
    check_bundle()
    with ExitStack() as stack:
        daemon = None
        if not args.reuse:
            mode = "loopback" if os.name == "nt" else "auto"
            daemon = start(stack, [sys.executable, "-B", "-m", "forendock.server", "--workspace",
                                   str(workspace), "--transport", mode], stdout=True, cwd=ROOT)
            print(ready(daemon), flush=True)
        call(workspace, "case.status", timeout=5)
        window = server = None
        if args.tauri:
            command("cargo", "build", "--manifest-path", "host/Cargo.toml", "--offline")
            window = start(stack, [NATIVE/"target/debug/forendock-desktop"],
                           env={**os.environ, "FDOCK_WORKSPACE": str(workspace)})
        else:
            server = start(stack, [PREVIEW, workspace, DESKTOP/"dist", str(args.port)], stdin=True, stdout=True)
            token = secrets.token_hex(32)
            server.stdin.write((token+"\n").encode())
            server.stdin.flush()
            url = ready(server)
            if not url.startswith("http://127.0.0.1:"):
                raise Fault("预览地址错误")
            entry = url+"#"+token
            if not args.no_open and not args.browser and sys.platform == "darwin" and WINDOW.is_file():
                window = start(stack, [WINDOW], stdin=True)
                window.stdin.write((entry+"\n").encode())
                window.stdin.flush()
                print("证枢 · 本机桌面已启动，关闭窗口即结束会话", flush=True)
            else:
                print("工作台地址仅供本机会话使用，请勿分享", flush=True)
                print(entry, flush=True)
                if not args.no_open:
                    try:
                        open_browser(entry)
                    except (OSError, subprocess.SubprocessError):
                        print("请在本机浏览器打开上述地址", flush=True)
        while True:
            if daemon and daemon.poll() is not None:
                raise Fault("守护进程已退出")
            if server and server.poll() is not None:
                raise Fault("工作台已退出")
            try:
                code = (window or server).wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                continue
            if code:
                raise Fault("桌面进程异常退出")
            return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=Path(os.getenv("FDOCK_WORKSPACE", "workspace")))
    parser.add_argument("--port", type=int, default=0, help="本机端口，默认自动选择")
    parser.add_argument("--reuse", action="store_true", help="连接已启动的守护进程")
    parser.add_argument("--no-build", action="store_true", help="使用现有离线产物")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--no-open", action="store_true", help="打印预览地址，不打开窗口")
    modes.add_argument("--browser", action="store_true", help="用默认浏览器打开")
    modes.add_argument("--tauri", action="store_true", help="使用已有 Tauri 2 缓存编译并启动")
    os.umask(0o077)

    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        supervise(parser.parse_args())
    except KeyboardInterrupt:
        return 0
    except (Fault, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"启动失败 · {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
