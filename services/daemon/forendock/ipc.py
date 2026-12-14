"""Local-only, one JSON request per connection. Never unpickle a pipe message."""
from __future__ import annotations

import hmac
import json
import os
import secrets
import socket
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .protocol import FRAME, Fault, decode, encode
from .workspace import atomic_write

DESCRIPTOR = ".control.json"


def dispatch(service, raw: bytes, capability: str) -> bytes | None:
    ident, notification = None, False
    try:
        req = decode(raw)
        if not isinstance(req, dict) or req.get("jsonrpc") != "2.0" or not isinstance(req.get("method"), str):
            raise Fault("无效的 JSON-RPC 请求", -32600)
        auth = req.get("auth")
        if not isinstance(auth, str):
            raise Fault("未授权的本地连接", -32003)
        token = req.get("id")
        if type(token) not in (int, str, type(None)) or len(encode(token)) > 128:
            raise Fault("无效请求 id", -32600)
        ident, notification = token, "id" not in req
        if not isinstance(req.get("params", {}), dict):
            raise Fault("参数必须为对象")
        owner = hmac.compare_digest(auth.encode(), capability.encode())
        if hasattr(service, "bind_channel"):
            body = service.call(req["method"], req.get("params", {}),
                                capability=None if owner else auth, project=req.get("project"))
        elif owner:
            body = service.call(req["method"], req.get("params", {}))
        else:
            raise Fault("未授权的本地连接", -32003)
        response = {"result": body}
    except Fault as exc:
        response = {"error": {"code": exc.code, "message": str(exc)[:280]}}
    except (ValueError, UnicodeError, OverflowError, RecursionError):
        response = {"error": {"code": -32602, "message": "参数或文件格式不正确"}}
    except OSError:
        response = {"error": {"code": -32004, "message": "本地文件或目录不可用"}}
    except Exception:
        response = {"error": {"code": -32603, "message": "案件服务处理失败"}}
    if notification:
        return None
    return encode({"jsonrpc": "2.0", "id": ident, **response})


def socket_line(conn):
    with conn.makefile("rb") as f:
        line = f.readline(FRAME + 1)
    if not line.endswith(b"\n"):
        return b""
    return line[:-1]


def call(root: Path | str, method: str, params=None, timeout=30, project=None):
    """Used by fdock and test clients. A new connection allows concurrent human tasks."""
    try:
        path = Path(root) / DESCRIPTOR
        if path.is_symlink() or path.stat().st_size > FRAME:
            raise Fault("控制端描述无效")
        config = decode(path.read_bytes())
        ident = secrets.token_hex(8)
        packet = encode({"jsonrpc": "2.0", "auth": config["auth"], "id": ident,
                         "project": project, "method": method, "params": params if params is not None else {}})
        if len(packet) >= FRAME:
            raise Fault("请求过长")
        mode, address = config["mode"], config["address"]
        if mode == "pipe" and os.name == "nt":
            from multiprocessing.connection import Client
            if not address.startswith(r"\\.\pipe\forendock-"):
                raise Fault("仅支持本机命名管道")
            with Client(address, family="AF_PIPE") as conn:
                conn.send_bytes(packet)
                if not conn.poll(timeout):
                    raise TimeoutError
                response = decode(conn.recv_bytes(FRAME))
        else:
            if mode == "loopback":
                addr = ("127.0.0.1", int(address))
                family = socket.AF_INET
            elif mode == "unix" and os.name == "posix":
                addr, family = address, socket.AF_UNIX
            else:
                raise Fault("不支持的本地通道")
            with socket.socket(family, socket.SOCK_STREAM) as conn:
                conn.settimeout(timeout)
                conn.connect(addr)
                conn.sendall(packet + b"\n")
                response = decode(socket_line(conn))
        if response.get("id") != ident or response.get("jsonrpc") != "2.0":
            raise Fault("无效守护进程响应")
        if error := response.get("error"):
            raise Fault(error["message"], error["code"])
        return response["result"]
    except (OSError, EOFError, KeyError, AttributeError, json.JSONDecodeError) as exc:
        raise Fault("请检查工作区及 forendock-daemon 连接", -32000) from exc


def acquire_workspace(root):
    lockpath = root / ".daemon.lock"
    if lockpath.is_symlink() or (lockpath.exists() and not lockpath.is_file()):
        raise Fault("工作区锁无效")
    lockfd = os.open(lockpath, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lockfd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lockfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(lockfd)
        raise Fault("此案件已有守护进程") from exc
    return lockfd


class LocalServer:
    def __init__(self, service, mode="auto", *, lockfd=None):
        self.service = service
        self.mode = ("pipe" if os.name == "nt" else "unix") if mode == "auto" else mode
        self.root = service.root if hasattr(service, "bind_channel") else service.ws.root
        self.stopping = threading.Event()
        self.capability = secrets.token_hex(32)
        self.slots = threading.BoundedSemaphore(32)
        self.pool = ThreadPoolExecutor(max_workers=32, thread_name_prefix="ipc")
        self.private = None
        self.lockfd = lockfd
        self.owns_lock = lockfd is None
        self.listener = None

    def start(self):
        if self.listener:
            raise Fault("服务已启动")
        if self.lockfd is None:
            self.lockfd = acquire_workspace(self.root)
        try:
            if self.mode == "pipe" and os.name == "nt":
                from multiprocessing.connection import Listener
                address = r"\\.\pipe\forendock-" + secrets.token_hex(16)
                self.listener = Listener(address, family="AF_PIPE")
            else:
                if self.mode == "loopback":
                    self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    self.listener.bind(("127.0.0.1", 0))
                    address = self.listener.getsockname()[1]
                elif self.mode == "unix" and os.name == "posix":
                    self.private = tempfile.TemporaryDirectory(prefix="fd-", dir="/tmp")
                    address = str(Path(self.private.name) / "control.sock")
                    self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    self.listener.bind(address)
                    os.chmod(address, 0o600)
                else:
                    raise Fault("当前系统不支持此传输")
                self.listener.listen(32)
                self.listener.settimeout(0.3)
            self.address = address
            descriptor = {"mode": self.mode, "address": address,
                          "auth": self.capability, "pid": os.getpid()}
            atomic_write(self.root / DESCRIPTOR, encode(descriptor))
            if hasattr(self.service, "bind_channel"):
                self.service.bind_channel(descriptor)
        except BaseException:
            self.close()
            raise
        return self

    def serve(self):
        while not self.stopping.is_set():
            try:
                conn = self.listener.accept()
            except TimeoutError:
                continue
            except OSError:
                if self.stopping.is_set():
                    break
                raise
            if self.mode != "pipe":
                conn = conn[0]
            if self.slots.acquire(blocking=False):
                self.pool.submit(self.handle, conn)
            else:
                conn.close()

    def handle(self, conn):
        try:
            with conn:
                if self.mode == "pipe":
                    if not conn.poll(5):
                        return
                    packet = conn.recv_bytes(FRAME)
                else:
                    conn.settimeout(5)
                    packet = socket_line(conn)
                response = dispatch(self.service, packet, self.capability)
                if response is not None and len(response) < FRAME:
                    if self.mode == "pipe":
                        conn.send_bytes(response)
                    else:
                        conn.sendall(response + b"\n")
        except (OSError, EOFError):
            pass
        finally:
            self.slots.release()

    def stop(self):
        self.stopping.set()
        if self.mode == "pipe" and self.listener:
            from multiprocessing.connection import Client
            try:
                Client(self.address, family="AF_PIPE").close()
            except OSError:
                pass

    def close(self):
        self.stopping.set()
        if self.listener:
            self.listener.close()
        self.pool.shutdown(wait=True)
        if self.private:
            self.private.cleanup()
        if self.lockfd is not None:
            (self.root / DESCRIPTOR).unlink(missing_ok=True)
            if self.owns_lock:
                os.close(self.lockfd)
            self.lockfd = None
