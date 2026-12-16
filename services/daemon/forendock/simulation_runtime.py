"""Materialize verified copies, own offline children and seal small VM artifacts."""
from __future__ import annotations

import hashlib
import inspect
import os
import shutil
import subprocess
import tempfile
import threading
import weakref
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .disk import source
from .protocol import BUDGET, Fault, decode, encode, result
from .tools import Runner
from .workspace import digest, fingerprint, now, reader

ACTIONS = {
    "prepare": "已物化只读父盘和单层差分盘",
    "launch_offline": "已启动断网仿真会话",
    "terminate": "离线会话已停止，原件与父盘已复核",
    "seal_artifact": "已封存仿真收据",
}
PARENT, OVERLAY, CLONE = "source-copy.vmdk", "session.qcow2", "protected.vmdk"
SERIAL_LIMIT = 4 * 1024**2
VMDK_OPTIONS = "adapter_type=lsilogic,subformat=monolithicSparse"
DEVICES = {
    "virtio-blk-pci": ["virtio-blk-pci,drive=session"],
    "virtio-scsi-pci": ["virtio-scsi-pci,id=scsi", "scsi-hd,bus=scsi.0,drive=session"],
    "mptsas1068": ["mptsas1068,id=scsi", "scsi-hd,bus=scsi.0,drive=session"],
    "nvme": ["nvme,serial=FD001,drive=session"],
    "ahci": ["ich9-ahci,id=sata", "ide-hd,bus=sata.0,drive=session"],
    "ide-hd": ["ide-hd,drive=session"],
    "unresolved": [],
}


def image_commands(tool, fmt, path, directory, *, export=False):
    return {
        "create": [tool, "create", "-f", "qcow2", "-F", "vmdk", "-b", PARENT, str(directory / OVERLAY)],
        "vmware_prepare": [] if export else [
            tool, "convert", "-f", fmt, "-O", "vmdk", "-o", VMDK_OPTIONS, str(path), str(directory / PARENT)],
        "vmware_link": [tool, "create", "-f", "vmdk", "-F", "vmdk", "-o", VMDK_OPTIONS,
                        "-b", PARENT, str(directory / CLONE)],
    }


def boot_args(virtualizer, info, parent, overlay):
    base = {"driver": "vmdk", "read-only": True,
            "file": {"driver": "file", "filename": str(parent), "read-only": True}}
    block = {"driver": "qcow2", "node-name": "session", "backing": base,
             "file": {"driver": "file", "filename": str(overlay)}}
    args = [virtualizer, "-nodefaults", "-no-user-config", "-nic", "none", "-display", "none",
            "-accel", info["accelerator"]]
    if info["arch"] == "aarch64":
        args.extend(["-machine", "virt", "-cpu", "host" if info["accelerator"] == "hvf" else "max"])
    args.extend(["-blockdev", encode(block).decode()])
    for device in DEVICES[info["recommended_storage"]]:
        args.extend(["-device", device])
    return args + ["-serial", "stdio"]


def _offline_argv(plan, directory, executable):
    info = plan["preflight"]
    if (info.get("boot_blockers") != [] or info.get("recommended_storage") not in DEVICES
            or info["recommended_storage"] == "unresolved" or info.get("accelerator") not in ("tcg", "hvf")):
        raise Fault("预检存在引导阻断项或存储控制器未确定，拒绝启动")
    boot = plan.get("boot")
    if not isinstance(boot, list) or not boot or not all(isinstance(arg, str) for arg in boot):
        raise Fault("离线引导参数无效")
    # Rebuild the exact allowlist, including every device. Required switches alone
    # would not exclude extra network interfaces, drives or management channels.
    root = Path() if "cwd" in plan else directory
    argv = [executable, *boot[1:]]
    if (argv != boot_args(executable, info, root / PARENT, root / OVERLAY)
            or argv[1:5] != ["-nodefaults", "-no-user-config", "-nic", "none"]
            or argv.count("-blockdev") != 1 or any(plan["source_path"] in arg for arg in argv)):
        raise Fault("离线启动命令未通过断网与原件隔离检查")
    block = decode(argv[argv.index("-blockdev")+1].encode())
    backing = block["backing"]
    if (backing["read-only"] is not True or backing["file"]["read-only"] is not True
            or any(plan["source_path"] in disk["file"]["filename"] for disk in (block, backing))):
        raise Fault("离线引导要求独立只读父盘")
    return argv


@contextmanager
def _anchor(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        def check():
            if (directory.resolve(strict=True) != directory
                    or not os.path.samestat(os.fstat(fd), directory.lstat())):
                raise Fault("仿真节点目录在操作期间变化")

        check()
        yield fd, check
    finally:
        os.close(fd)


def _regular(item):
    if item.st_nlink != 1:
        raise Fault("仿真文件存在硬链接")
    return fingerprint(item)


def _readonly(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if _regular(os.fstat(fd)) != _regular(path.lstat()):
            raise Fault("父盘在设置只读权限前变化")
        os.fchmod(fd, 0o400)
        return _regular(os.fstat(fd))
    finally:
        os.close(fd)


def _verify_source(ws, vm):
    path = ws.resolve(vm["uri"])
    if ws.node(vm["uri"])["sha256"] != vm["sha256"] or digest(path) != vm["sha256"]:
        raise Fault("原始检材 SHA-256 与登记值不符")
    ws.resolve(vm["uri"])


def _input_blocks(ws, spec, size):
    if spec["mode"] == "raw":
        # The copy loop hashes these exact bytes before handing off the file.
        # Avoid two additional full disk passes for a plain raw image.
        with reader(ws.resolve(spec["parts"][0]["uri"])) as stream:
            while chunk := stream.read(source.WINDOW):
                yield chunk
    else:
        with source.open_image(ws, spec, lambda: None) as image:
            if image.size != size:
                raise Fault("预检逻辑容量发生变化")
            yield from image.blocks(0, size)


def _stage_input(ws, vm, path):
    # Only the case reader interprets guest-provided filenames or disk maps.
    # The converter gets a disposable raw file, never a device or the original.
    spec = source.describe(ws, vm["uri"])
    info = vm["preflight"]
    if (len(spec["parts"]) != 1 or spec["parts"][0]["sha256"] != vm["sha256"]
            or hashlib.sha256(encode(spec)).hexdigest() != info["input_sha256"]):
        raise Fault("预检镜像分段已变化，请重新生成方案")
    size = info["logical_bytes"]
    if size > shutil.disk_usage(path.parent).free - 128 * 1024**2:
        raise Fault("没有足够空间制作独立工作副本")
    checksum = hashlib.sha256()
    with path.open("xb") as out:
        for block in _input_blocks(ws, spec, size):
            checksum.update(block)
            out.write(block)
        if out.tell() != size or (spec["mode"] == "raw" and checksum.hexdigest() != vm["sha256"]):
            raise Fault("原始检材长度或 SHA-256 与登记值不符")
    stamp = _readonly(path)
    if digest(path) != checksum.hexdigest():
        raise Fault("仿真工作副本 SHA-256 校验失败")
    source.valid(ws, spec)
    return stamp


def _run_image(runner, argv, directory):
    cwd = str(directory)
    if runner is None:
        status = subprocess.run(argv, cwd=cwd, stdin=subprocess.DEVNULL, shell=False, timeout=120,
                                capture_output=True, text=True, errors="replace")
        code = status.returncode
    else:
        # Older ToolHub test doubles accept only (args, *, timeout). All input
        # and output paths are absolute; never retry a command on TypeError.
        try:
            inspect.signature(runner).bind(argv, timeout=120, cwd=cwd)
        except TypeError:
            status = runner(argv, timeout=120)
        else:
            status = runner(argv, timeout=120, cwd=cwd)
        code = status[0] if isinstance(status, tuple) and status else getattr(status, "returncode", status)
    if type(code) is not int or code != 0:
        raise Fault(f"qemu-img {argv[1]} 未成功，未发布差分文件")


def _stamp_at(fd, name):
    try:
        return _regular(os.stat(name, dir_fd=fd, follow_symlinks=False))
    except FileNotFoundError:
        return None


class _Log:
    """Cap output at the sink. A process-wide file limit would also cap the QCOW2."""

    def __init__(self, path, limit, stack):
        self.failed = self.overflow = False
        self.limit = limit
        self.sha = hashlib.sha256()
        flags = os.O_NOFOLLOW | os.O_CREAT | os.O_EXCL | os.O_TRUNC | os.O_WRONLY
        out = os.fdopen(os.open(path, flags, 0o600), "wb")
        self.file = os.fstat(out.fileno())
        try:
            read_fd, self.writer = os.pipe()
            stack.callback(os.close, self.writer)
            self.thread = threading.Thread(target=self._drain, args=(read_fd, out), daemon=True,
                                           name="vm-" + path.name)
            try:
                self.thread.start()
            except BaseException:
                os.close(read_fd)
                raise
        except BaseException:
            out.close()
            raise

    def _drain(self, fd, out):
        remaining = self.limit
        try:
            with os.fdopen(fd, "rb", buffering=0) as stream, out:
                while chunk := stream.read(65536):
                    if len(chunk) > remaining:
                        self.overflow = True
                    if remaining:
                        chunk = chunk[:remaining]
                        out.write(chunk)
                        out.flush()
                        self.sha.update(chunk)
                        remaining -= len(chunk)
                os.fsync(out.fileno())
        except OSError:
            self.failed = True

    def finish(self):
        self.thread.join(timeout=3)
        if self.thread.is_alive() or self.failed:
            raise Fault("仿真输出未完整落盘")


def _stop(proc):
    try:
        if not hasattr(proc, "poll") or proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=3)
    except ProcessLookupError:
        proc.wait(timeout=3)
    except (subprocess.TimeoutExpired, OSError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        proc.wait(timeout=3)


class _Session:
    def __init__(self, argv, directory, stage, fd, check, factory):
        self.stage = stage
        self.previous = {name: _stamp_at(fd, name) for name in ("serial.log", "qemu.err")}
        self.proc = None
        self.stopped = threading.Event()
        try:
            with ExitStack() as pipes:
                self.serial = _Log(stage / "serial.log", SERIAL_LIMIT, pipes)
                self.errors = _Log(stage / "qemu.err", 256 * 1024, pipes)
                check()
                options = dict(cwd=str(directory), stdin=subprocess.DEVNULL, stdout=self.serial.writer,
                               stderr=self.errors.writer, start_new_session=True)
                if factory is None:
                    self.proc = subprocess.Popen(argv, shell=False, **options)
                else:
                    self.proc = factory(argv, shell=False, **options)
            if (type(getattr(self.proc, "pid", None)) is not int or self.proc.pid <= 0
                    or hasattr(self.proc, "poll") and self.proc.poll() is not None):
                raise Fault("离线会话未能启动")
        except BaseException:
            if self.proc is not None:
                self.stop()
            raise

    @contextmanager
    def publish(self, fd):
        # Keep old logs recoverable until the VM document and event both commit.
        # Never truncate an existing inode, even if it was swapped after lstat.
        moved = {}
        try:
            for name, log in (("serial.log", self.serial), ("qemu.err", self.errors)):
                new = self.stage / name
                item = new.lstat()
                _regular(item)
                if (not os.path.samestat(item, log.file)
                        or _stamp_at(fd, name) != self.previous[name]):
                    raise Fault("仿真输出路径在启动时变化")
                if self.previous[name] is not None:
                    os.replace(name, self.stage / (name+".old"), src_dir_fd=fd)
                moved[name] = item
                os.replace(new, name, dst_dir_fd=fd)
            yield
        except BaseException:
            for name, new in moved.items():
                try:
                    current = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if not os.path.samestat(current, new):
                        continue
                    os.unlink(name, dir_fd=fd)
                except FileNotFoundError:
                    pass
                if self.previous[name] is not None:
                    os.replace(self.stage / (name+".old"), name, dst_dir_fd=fd)
            raise

    def stop(self):
        if not self.stopped.is_set():
            _stop(self.proc)
            self.stopped.set()
        self.serial.finish()
        self.errors.finish()


def _watch(runtime, node, session):
    # The guest can power off before an explicit terminate. Do not retain the
    # workspace while waiting, or act on a later session reusing the same node.
    while not session.stopped.wait(0.2):
        if session.proc.poll() is None:
            continue
        owner = runtime()
        if owner is not None:
            with owner.lock:
                if not owner.closed and owner.sessions.get(node) is session:
                    owner._close_node(node)
        return


def _reap(sessions):
    # Interpreter exit / last-resort cleanup must not depend on an open case DB.
    for node, session in list(sessions.items()):
        try:
            session.stop()
        except (OSError, subprocess.SubprocessError, Fault):
            continue
        sessions.pop(node, None)


def _serial(fd):
    name = "serial.log"
    before = _stamp_at(fd, name)
    if before is None:
        return None, None
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as log:
        item = os.fstat(log.fileno())
        if _regular(item) != before or item.st_size > SERIAL_LIMIT:
            raise Fault("串口日志已变化或超过 4 MiB 上限")
        data = log.read(SERIAL_LIMIT + 1)
        if (len(data) != item.st_size or _regular(os.fstat(log.fileno())) != before
                or _stamp_at(fd, name) != before):
            raise Fault("串口日志在读取时变化")
    return data, hashlib.sha256(data).hexdigest()


def _receipt(vm, tag, directory, fd):
    serial, serial_sha = _serial(fd)
    if vm.get("serial_truncated"):
        raise Fault("串口输出超过 4 MiB，拒绝封存截断日志")
    if vm["state"] == "stopped_unverified":
        raise Fault("离线会话未通过停止复核")
    if vm["mode"] != "isolated-exec" and not serial:
        raise Fault("请先完成离线会话或提供已物化节点的非空串口输出")
    with reader(directory / OVERLAY) as stream:
        stamp = _regular(os.fstat(stream.fileno()))
        header = stream.read(104)
        stream.seek(0)
        overlay_sha = hashlib.file_digest(stream, "sha256").hexdigest()
        item = os.fstat(stream.fileno())
        if _regular(item) != stamp:
            raise Fault("封存期间差分盘已变化")
    return serial, {
        "node": vm["node"], "tag": tag, "source_uri": vm["uri"], "source_sha256": vm["sha256"],
        "source_sha256_verified": True, "parent_sha256": vm["parent_sha256"], "parent_sha256_verified": True,
        "overlay_sha256": overlay_sha, "overlay_bytes": item.st_size, "overlay_header_hex": header.hex(),
        "network_isolated": True, "session_executed": vm["mode"] == "isolated-exec",
        "serial_uri": None, "serial_bytes": len(serial or b""), "serial_sha256": serial_sha,
        "snapshots": vm["snapshots"], "sealed_ts": now(),
    }


def _seal(ws, vm, serial, record):
    tag = record["tag"]
    prefix = f"vm-{vm['node']}-{tag}-"

    def derive(filename, body, kind):
        def write(out):
            out.write(body)
            out.flush()
            os.fchmod(out.fileno(), 0o400)

        return ws.derive(vm["uri"], prefix + filename, write, kind,
                         metadata=dict(operation="vm.seal_artifact", node=vm["node"], tag=tag,
                                       parent_sha256=vm["parent_sha256"], overlay_sha256=record["overlay_sha256"]))

    if serial:
        output = derive("serial.log", serial, "text")
        record["serial_uri"] = output["uri"]
    receipt = derive("receipt.json", encode(record), "json")
    if serial:
        ws.bind_inputs(receipt["uri"], [("serial", output)])
    vm["last_sealed"] = dict(tag=tag, receipt_uri=receipt["uri"], serial_uri=record["serial_uri"])
    return receipt


class OfflineRuntime:
    """One handle table per Simulation. Never adopt a PID read from case metadata."""

    def __init__(self, ws, tools, verify_parents, *, session_factory=None):
        self.ws, self.tools = ws, tools
        self.parents = verify_parents
        self.session_factory = session_factory
        self.lock = threading.RLock()
        self.sessions = {}
        self._detail = None
        self.closed = False
        weakref.finalize(self, _reap, self.sessions)

    def _attach(self, detail):
        if self._detail is not None:
            return
        # Service.close currently closes the workspace directly. Install an
        # instance-local hook only once, when this case actually starts a VM.
        self._detail = detail
        close_case, runtime = self.ws.close, weakref.ref(self)

        def close():
            try:
                if owner := runtime():
                    owner.close()
            finally:
                close_case()

        self.ws.close = close

    def _close_node(self, node):
        try:
            vm = self.ws.require("vm", node)
            self.control(node, "terminate", vm["owner"], None, self._detail)
        except Fault:
            # An integrity fault has already stopped the child and been recorded.
            # Continue shutting down the rest of the case.
            pass

    def close(self):
        with self.lock:
            if self.closed:
                return
            try:
                for node in list(self.sessions):
                    self._close_node(node)
            finally:
                _reap(self.sessions)
                self.closed = True
                self._detail = None

    def _executable(self, name, injected):
        adapter = self.tools.adapter(name)
        if injected:
            return adapter.path or name, None
        if not adapter.path or not self.tools.valid_path(adapter.tool, adapter.path):
            if name == "qemu-img":
                raise Fault("未检测到受信任的 qemu-img，节点保持 dry-run 预演态")
            raise Fault(f"未检测到受信任的 {name}，无法启动离线会话")
        return adapter.path, fingerprint(Path(adapter.path).stat())

    def _prepare(self, vm, plan, directory, stage, check):
        if vm.get("prepared") or any(self.parents(directory).values()):
            raise Fault("已有物化文件，拒绝覆盖")
        runner = self.tools.runner
        injected = callable(runner) and type(runner) is not Runner
        executable, tool_stamp = self._executable("qemu-img", injected)
        root = Path() if "cwd" in plan else directory
        if not plan.get("create") or plan["create"][0] not in ("qemu-img", executable):
            raise Fault("转换工具路径已变化，请重新生成计划")
        templates = image_commands(plan["create"][0], vm["format"], plan["source_path"], root)
        if any(plan.get(key) != argv for key, argv in templates.items()):
            raise Fault("物化命令与固定模板不一致")
        copy = stage / "input.raw"
        original = _stage_input(self.ws, vm, copy)
        commands = image_commands(executable, "raw", copy, stage)
        parent = None
        for key in ("vmware_prepare", "create", "vmware_link"):
            check()
            argv = commands[key]
            files = self.parents(stage)
            if not injected and self._executable("qemu-img", False) != (executable, tool_stamp):
                raise Fault("转换工具在物化期间发生变化")
            if (files[Path(argv[-1]).name] is not None or files[PARENT] != parent
                    or any(plan["source_path"] in arg for arg in argv)):
                raise Fault("物化文件已变化或命令包含原件路径")
            _run_image(runner if injected else None, argv, directory)
            check()
            if key == "vmware_prepare":
                parent = _readonly(stage / PARENT)
                if _regular(copy.lstat()) != original:
                    raise Fault("转换期间工作副本已变化")
                copy.unlink()
        stamps = self.parents(stage, complete=True)
        if stamps[PARENT] != parent:
            raise Fault("物化期间只读父盘发生变化")
        vm.update(prepared=True, parent_sha256=digest(stage / PARENT), prepared_ts=now(), state="prepared")
        return stamps

    def _verified_disks(self, vm, directory):
        stamps = self.parents(directory, complete=True)
        parent = directory / PARENT
        if digest(parent) != vm.get("parent_sha256") or _regular(parent.lstat()) != stamps[PARENT]:
            raise Fault("只读父盘 SHA-256 校验失败")
        return stamps

    def _launch(self, vm, plan, directory, stage, fd, check):
        target = ("qemu-system-aarch64" if plan["preflight"]["arch"] == "aarch64"
                  else "qemu-system-x86_64")
        argv = _offline_argv(plan, directory, target)
        factory = self.session_factory or getattr(self.tools.runner, "popen", None)
        if factory is not None and not callable(factory):
            raise Fault("离线会话执行器不可用")
        argv[0], tool_stamp = self._executable(target, factory is not None)
        if plan["boot"][0] not in (target, argv[0]) or plan["source_path"] in argv[0]:
            raise Fault("仿真工具路径已变化，请重新生成计划")
        stamps = self._verified_disks(vm, directory)

        def recheck():
            check()
            self.ws.resolve(vm["uri"])
            if factory is None and self._executable(target, False) != (argv[0], tool_stamp):
                raise Fault("启动前仿真工具发生变化")
            if self.parents(directory, complete=True) != stamps:
                raise Fault("启动前仿真磁盘已变化")

        session = _Session(argv, directory, stage, fd, recheck, factory)
        self.sessions[vm["node"]] = session
        if hasattr(session.proc, "poll"):
            threading.Thread(target=_watch, args=(weakref.ref(self), vm["node"], session),
                             name="vm-exit-" + vm["node"], daemon=True).start()
        vm.update(state="running_offline", mode="isolated-exec", pid=session.proc.pid)
        vm.pop("serial_truncated", None)
        return session, stamps[PARENT]

    def _finish(self, node):
        session = self.sessions[node]
        try:
            session.stop()
        finally:
            if session.stopped.is_set():
                self.sessions.pop(node)
        return session

    def _terminate(self, vm, directory):
        session = self._finish(vm["node"])
        self._verified_disks(vm, directory)
        _verify_source(self.ws, vm)
        vm.update(state="stopped_offline")
        vm.pop("pid", None)
        if session.serial.overflow:
            vm["serial_truncated"] = True
        return session.serial.sha.hexdigest()

    def _save(self, vm, action, artifact, **extra):
        limit = BUDGET - 257 if action == "prepare" else BUDGET - 256
        if len(encode(vm)) > limit:
            raise Fault("节点记录已满，请建立新节点")
        self.ws.put("vm", vm["node"], vm)
        self.ws.emit("VM_UPDATED", dict(node=vm["node"], owner=vm["owner"], action=action, **extra))
        return result(ACTIONS[action], vm, artifact)

    def _execute(self, original, action, name, detail):
        vm = original.copy()
        node = vm["node"]
        directory = self.ws.overlays / node
        plan = detail(node)["data"]
        if (plan.get("node") != node or plan.get("source") != vm["uri"] or plan.get("format") != vm["format"]
                or plan.get("source_path") != str(self.ws.resolve(vm["uri"]))
                or plan.get("network") != {"cidr": vm["network"], "bridge": "isolated", "connected": False}
                or plan.get("preflight") != vm.get("preflight") or not plan.get("preflight")
                or plan.get("cwd", str(directory)) != str(directory)):
            raise Fault("仿真方案与登记信息不一致，请重新生成")
        if plan["preflight"].get("requires_logical_export"):
            raise Fault("多段或稀疏容器须先导出经校验的逻辑镜像副本后再物化差分层")
        if action != "prepare" and not vm.get("prepared"):
            raise Fault("请先物化仿真差分层")

        @contextmanager
        def commit():
            # Only publication needs the case write lock. Hashing, conversion
            # and child shutdown must not stall unrelated RPCs or event polling.
            with self.ws.transaction():
                check()
                if self.ws.require("vm", node) != original or detail(node)["data"] != plan:
                    raise Fault("仿真方案在操作期间变化")
                yield
                check()

        with _anchor(directory) as (fd, check):
            if action == "prepare":
                with tempfile.TemporaryDirectory(dir=directory) as tmp:
                    stage = Path(tmp)
                    stamps = self._prepare(vm, plan, directory, stage, check)
                    _verify_source(self.ws, vm)
                    with commit():
                        for file in (PARENT, OVERLAY, CLONE):
                            self.ws._publish_new(stage / file, directory / file, stamps[file])
                        self.parents(directory, complete=True)
                        return self._save(vm, action, vm["plan"])

            _verify_source(self.ws, vm)
            if action == "launch_offline":
                self._attach(detail)
                with tempfile.TemporaryDirectory(dir=directory) as tmp:
                    session, parent = self._launch(vm, plan, directory, Path(tmp), fd, check)
                    with session.publish(fd), commit():
                        if _regular((directory / PARENT).lstat()) != parent:
                            raise Fault("启动期间父盘发生变化")
                        return self._save(vm, action, vm["plan"])

            if action == "terminate":
                serial_sha = self._terminate(vm, directory)
                with commit():
                    self.ws.put("vm_serial", node, serial_sha)
                    return self._save(vm, action, vm["plan"])

            stamps = self._verified_disks(vm, directory)
            serial_stamp = _stamp_at(fd, "serial.log")
            serial, record = _receipt(vm, name, directory, fd)
            if vm["mode"] == "isolated-exec":
                expected = self.ws.get("vm_serial", node)
                if not expected or expected != record["serial_sha256"]:
                    raise Fault("受控串口输出在停止后变化")
            _verify_source(self.ws, vm)
            with commit():
                receipt = _seal(self.ws, vm, serial, record)
                if (self.parents(directory, complete=True) != stamps
                        or _stamp_at(fd, "serial.log") != serial_stamp):
                    raise Fault("仿真文件在封存期间发生变化")
                return self._save(vm, action, receipt["path"], receipt_uri=receipt["uri"],
                                  receipt_sha256=receipt["sha256"])

    def control(self, node, action, actor, name, detail):
        if self.closed:
            raise Fault("仿真会话管理器已关闭")
        vm = self.ws.require("vm", node)
        if vm["node"] != node or vm["owner"] != actor:
            raise Fault("键鼠由另一方占用")
        if action == "terminate":
            if node not in self.sessions:
                raise Fault("没有本节点的受控离线进程")
        elif node in self.sessions or vm["state"] == "running_offline" or "pid" in vm:
            raise Fault("离线会话运行中，请先终止")
        try:
            return self._execute(vm, action, name, detail)
        except BaseException as exc:
            if action in ("launch_offline", "terminate") and node in self.sessions:
                try:
                    self._finish(node)
                except (Fault, OSError, subprocess.SubprocessError) as cleanup:
                    exc.add_note(f"离线会话回收异常：{type(cleanup).__name__}")
            if action == "terminate" and node not in self.sessions:
                # An integrity failure cannot strand a child or attest to a clean stop.
                with self.ws.transaction():
                    vm.pop("pid", None)
                    vm.update(state="stopped_unverified")
                    self.ws.put("vm_serial", node, None)
                    self.ws.put("vm", node, vm)
                    self.ws.emit("VM_UPDATED", dict(node=node, action=action, verified=False))
            if isinstance(exc, (OSError, subprocess.SubprocessError)):
                raise Fault(f"仿真操作未完成：{type(exc).__name__}") from exc
            raise
