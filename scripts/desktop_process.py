"""Shared process lifetime for the developer launcher and the local macOS bundle."""
from __future__ import annotations

import os
import queue
import secrets
import subprocess
import sys
import threading
from pathlib import Path

from forendock.protocol import Fault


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


def start_daemon(stack, root, workspace):
    mode = "loopback" if os.name == "nt" else "auto"
    return start(stack, [sys.executable, "-I", "-B", str(root/"scripts/desktop_server.py"),
                         "--workspace", str(workspace), "--transport", mode], stdout=True, cwd=root)


def start_preview(stack, preview, workspace, dist, port=0):
    server = start(stack, [preview, workspace, dist, str(port)], stdin=True, stdout=True)
    token = secrets.token_hex(32)
    server.stdin.write((token+"\n").encode())
    server.stdin.flush()
    url = ready(server)
    if not url.startswith("http://127.0.0.1:"):
        raise Fault("预览地址错误")
    return server, url+"#"+token
