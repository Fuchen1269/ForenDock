"""Dry-run plans and explicit, separately gated operations on isolated working disks."""
import hashlib
import ipaddress
import os
import re
import stat
import struct

from .disk import preflight, source, vmdk
from .protocol import BUDGET, FRAME, Fault, decode, encode, result
from .simulation_runtime import ACTIONS, OfflineRuntime, boot_args, image_commands
from .workspace import atomic_write, fingerprint, now, private_dir, reader

FORMATS = {"raw": "raw", "qcow2": "qcow2", "vmdk": "vmdk", "vhd": "vpc", "vhdx": "vhdx"}
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}\Z")


def disk_spec(ws, uri):
    spec = source.describe(ws, uri)
    head = spec["parts"][0]
    if spec["mode"] == "raw" and head["kind"] != "raw":
        if head["kind"] not in ("unknown", "binary") or spec["order"] != "numbered":
            raise Fault("此格式仅支持离线分析，请使用原始磁盘或已登记的虚拟磁盘")
    # Never resolve filenames from a VMDK descriptor. Reuse an explicitly ordered,
    # successful scan if it identifies the registered companion extents.
    if spec["mode"] == "vmdk" and spec["order"] == "single":
        with ws.lock:
            row = ws.db.execute("""SELECT id FROM docs WHERE topic='job'
                AND json_extract(body,'$.uri')=? AND json_extract(body,'$.operation')='scan'
                AND json_extract(body,'$.verified')=1 AND json_extract(body,'$.state')='SUCCEEDED'
                ORDER BY seq DESC LIMIT 1""", (uri,)).fetchone()
            if row and (prior := ws.get("disk_spec", row[0])) and len(prior["parts"]) > 1:
                source.valid(ws, prior)
                spec = source.describe(ws, uri, [p["uri"] for p in prior["parts"]])
    return spec


def checked(path, expected):
    if not expected:
        raise Fault("旧方案缺少文件摘要，请使用新节点重新生成")
    if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
        raise Fault("仿真计划不可用")
    with reader(path) as stream:
        data = stream.read(FRAME + 1)
    if len(data) > FRAME or hashlib.sha256(data).hexdigest() != expected:
        raise Fault("仿真计划已变化，请使用新节点重新生成")
    return data


def _qcow_parent(stream, size):
    header = stream.read(104)
    if len(header) < 72 or header[:4] != b"QFI\xfb":
        raise Fault("差分 QCOW2 头截断或签名不符")
    version, offset, length, bits = struct.unpack_from(">IQII", header, 4)
    if version not in (2, 3) or not 9 <= bits <= 21:
        raise Fault("差分 QCOW2 版本或簇大小无效")
    minimum = 72
    if version == 3:
        if len(header) != 104 or int.from_bytes(header[72:80], "big") & ~16:
            raise Fault("差分 QCOW2 含外部数据文件、异常状态或未知特性")
        minimum = int.from_bytes(header[100:104], "big")
        if not 104 <= minimum <= min(size, 1 << bits) or minimum % 8:
            raise Fault("差分 QCOW2 扩展头长度无效")
    if offset == length == 0:
        return None
    if not 0 < length <= 1023 or offset < minimum or offset+length > min(size, 1 << bits):
        raise Fault("差分 QCOW2 父盘名越界")
    stream.seek(offset)
    name = stream.read(length)
    if len(name) != length:
        raise Fault("差分 QCOW2 父盘名截断")
    return name


def _vmdk_parent(stream, size, filename, *, complete=False):
    # The ordinary image reader rejects every backing file. Here we only inspect
    # the descriptor of a plan's own monolithic disk, never open a named extent.
    head = stream.read(512)
    start, length = 0, size
    if head[:4] == b"KDMV":
        if len(head) != 512 or int.from_bytes(head[4:8], "little") not in (1, 2, 3):
            raise Fault("VMDK 稀疏头无效")
        sector, count = struct.unpack_from("<QQ", head, 28)
        if not sector and not count:
            if complete:
                raise Fault("物化 VMDK 缺少内嵌描述符")
            return None
        if not sector:
            raise Fault("VMDK 描述符与头部重叠")
        start, length = sector*512, count*512
    if not 0 < length <= 1024*1024 or start+length > size:
        raise Fault("VMDK 描述符截断或超过预算")
    stream.seek(start)
    data = stream.read(length)
    body, _, tail = data.partition(b"\0")
    if len(data) != length or any(tail) or not body.strip():
        raise Fault("VMDK 描述符内容不完整")
    fields = {}
    for raw in body.removeprefix(b"\xef\xbb\xbf").splitlines():
        line = raw.strip()
        if not line or line.startswith(b"#"):
            continue
        if extent := vmdk.EXTENT.fullmatch(line):
            if extent[3].upper() != b"SPARSE" or extent[4] != filename.encode():
                raise Fault("VMDK 区段不属于本节点的单文件磁盘")
            continue
        key, sep, value = line.partition(b"=")
        key, value = key.strip().lower(), value.strip()
        if not sep or not re.fullmatch(rb"[a-z0-9_.-]+", key) or key in fields:
            raise Fault("VMDK 描述符字段重复或未知")
        if len(value) >= 2 and value[:1] == value[-1:] == b'"':
            value = value[1:-1]
        fields[key] = value
    parent = fields.get(b"parentfilenamehint")
    if not fields or (parent is None and fields.get(b"parentcid", b"ffffffff").lower() != b"ffffffff"):
        raise Fault("VMDK 缺少可核验的描述符或父盘名")
    return parent


def verify_parents(directory, *, complete=False):
    """Check all three fixed names through one pinned directory, including dangling links."""
    names = ("session.qcow2", "protected.vmdk", "source-copy.vmdk")
    try:
        if directory.resolve(strict=True) != directory:
            raise Fault("仿真节点目录包含链接")
        flags = os.O_RDONLY | os.O_NOFOLLOW
        fd = os.open(directory, flags | os.O_DIRECTORY)
        try:
            def inspect(name):
                try:
                    item = os.stat(name, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    return None
                if item.st_nlink != 1:
                    raise Fault("仿真差分文件存在硬链接")
                if complete and name == names[2] and stat.S_IMODE(item.st_mode) != 0o400:
                    raise Fault("仿真父盘必须保持只读 0400")
                return fingerprint(item)

            before = {name: inspect(name) for name in names}
            for name, original in before.items():
                if original is None:
                    if complete:
                        raise Fault(f"物化文件缺失：{name}")
                    continue
                with os.fdopen(os.open(name, flags | os.O_NONBLOCK, dir_fd=fd), "rb") as stream:
                    item = os.fstat(stream.fileno())
                    if fingerprint(item) != original:
                        raise Fault("差分文件在打开前变化")
                    parent = (_qcow_parent(stream, item.st_size) if name == names[0]
                              else _vmdk_parent(stream, item.st_size, name, complete=complete))
                    if fingerprint(os.fstat(stream.fileno())) != original:
                        raise Fault("差分文件在读取中变化")
                if complete and name != names[2] and parent != names[2].encode():
                    raise Fault("物化子盘须且仅须指向同目录 source-copy.vmdk")
                if parent is None:
                    continue
                # Compare bytes, never resolve any path supplied by the guest.
                if name == names[2] or parent not in (
                        names[2].encode(), b"./source-copy.vmdk", os.fsencode(directory / names[2])):
                    raise Fault("仿真父盘越出方案范围或父链超过一层")
                if before[names[2]] is None:
                    raise Fault("仿真父盘缺失")
            if (not os.path.samestat(os.fstat(fd), directory.lstat()) or directory.resolve(strict=True) != directory
                    or before != {name: inspect(name) for name in names}):
                raise Fault("仿真节点或差分文件在核验期间变化")
            return before
        finally:
            os.close(fd)
    except (OSError, RuntimeError) as exc:
        raise Fault("仿真父链无法安全读取") from exc


class Simulation:
    def __init__(self, ws, tools, *, session_factory=None):
        self.ws, self.tools = ws, tools
        self.runtime = OfflineRuntime(ws, tools, verify_parents, session_factory=session_factory)

    def close(self):
        self.runtime.close()

    def plan(self, uri, node, network="192.168.56.0/24"):
        if not LABEL.fullmatch(node):
            raise Fault("节点名仅允许 1–40 个字母、数字、下划线或短横线")
        try:
            subnet = ipaddress.IPv4Network(network, strict=True)
        except ValueError as exc:
            raise Fault("请提供 IPv4 网络地址及前缀") from exc
        if not subnet.is_private or subnet.prefixlen > 29 or subnet.is_loopback:
            raise Fault("请使用隔离的私有实验网段")
        path, item = self.ws.resolve(uri), self.ws.node(uri)
        spec = disk_spec(self.ws, item["uri"])
        fmt = FORMATS.get(spec["mode"], spec["mode"])
        with source.open_image(self.ws, spec, lambda: None) as image:
            info = preflight.inspect(image)
        info.update(segments=len(spec["parts"]), logical_bytes=image.size)
        info["input_sha256"] = hashlib.sha256(encode(spec)).hexdigest()
        export = len(spec["parts"]) > 1 or spec["mode"] not in FORMATS
        if export:
            info["requires_logical_export"] = True
            info["boot_blockers"].append("verified_logical_copy_required")
        directory = private_dir(self.ws.overlays / node)
        overlay = directory / "session.qcow2"
        parent = directory / "source-copy.vmdk"
        clone = directory / "protected.vmdk"
        vmx = directory / "protected.vmx"
        plan_path = directory / "plan.json"
        if any(p.exists() or p.is_symlink() for p in (overlay, parent, clone)):
            raise Fault("已有差分文件，请使用新的节点名")
        image_tool = self.tools.adapter("qemu-img").path
        target = "qemu-system-aarch64" if info["arch"] == "aarch64" else "qemu-system-x86_64"
        virtualizer = self.tools.adapter(target).path
        # Non-native formats have no direct qemu-img conversion command. In particular
        # never treat a single segment or an Android Sparse container as raw sectors.
        commands = image_commands(image_tool or "qemu-img", fmt, path, directory, export=export)
        plan = {
            "dry_run": True, "node": node, "source": item["uri"], "sha256": item["sha256"],
            "source_path": str(path), "format": fmt,
            "preflight": info,
            "create": commands["create"],
            "boot": boot_args(virtualizer or target, info, parent, overlay),
            "vmware_prepare": commands["vmware_prepare"],
            "vmware_link": commands["vmware_link"],
            "network": {"cidr": str(subnet), "bridge": "isolated", "connected": False},
        }
        config = ['.encoding = "UTF-8"', 'config.version = "8"', 'virtualHW.version = "18"',
                  f'displayName = "{node}"', 'memsize = "2048"', 'guestOS = "other-64"',
                  'scsi0.present = "TRUE"', 'scsi0.virtualDev = "lsilogic"',
                  'scsi0:0.present = "TRUE"', 'scsi0:0.fileName = "protected.vmdk"',
                  'scsi0:0.mode = "independent-nonpersistent"', 'ethernet0.present = "FALSE"',
                  'sharedFolder.maxNum = "0"']
        contents = encode(plan)
        vmx_bytes = ("\n".join(config)+"\n").encode()
        if len(contents) >= BUDGET:
            # Keep all safety diagnostics. Paths common to both hypervisors can be
            # made relative to the declared working directory without truncation.
            plan["cwd"] = str(directory)
            plan["boot"] = boot_args(virtualizer or target, info, parent.name, overlay.name)
            plan["create"][-1] = overlay.name
            plan["vmware_link"][-1] = clone.name
            if plan["vmware_prepare"]:
                plan["vmware_prepare"][-1] = parent.name
            contents = encode(plan)
        if len(contents) >= BUDGET:
            raise Fault("预演路径过长，请缩短工作区或工具路径")
        with self.ws.transaction():
            source.valid(self.ws, spec)
            existing = self.ws.get("vm", node)
            if existing:
                if existing["uri"] == item["uri"] and existing["network"] == str(subnet):
                    self.detail(node)
                    return result("已存在相同预演方案", existing, plan_path)
                raise Fault("节点已绑定其他方案")
            if any(p.exists() or p.is_symlink() for p in (plan_path, vmx)):
                raise Fault("节点下已有其他配置，请使用新的节点名")
            doc = {"node": node, "uri": item["uri"], "sha256": item["sha256"], "network": str(subnet),
                   "format": fmt, "preflight": info, "overlay": str(overlay), "vmx": str(vmx), "plan": str(plan_path),
                   "plan_sha256": hashlib.sha256(contents).hexdigest(),
                   "vmx_sha256": hashlib.sha256(vmx_bytes).hexdigest(), "linked": True,
                   "mode": "dry-run", "detected": bool(image_tool and virtualizer),
                   "state": "planned", "owner": "agent", "snapshots": [], "revision": 0}
            if len(encode(doc)) > BUDGET - 256:
                raise Fault("节点路径过长，请缩短工作区路径")
            atomic_write(plan_path, contents)
            atomic_write(vmx, vmx_bytes)
            self.ws.put("vm", node, doc)
            self.ws.emit("VM_UPDATED", {"node": node})
        return result("差分仿真预演已生成", doc, plan_path,
                      ["未启动虚拟机，VMware 方案从派生父盘生成链接子盘，VMX 仅引用子盘"])

    def detail(self, node):
        if not LABEL.fullmatch(node):
            raise Fault("节点名无效")
        vm = self.ws.require("vm", node)
        self.ws.resolve(vm["uri"])
        path = self.ws.overlays / node / "plan.json"
        verify_parents(path.parent, complete=bool(vm.get("prepared")))
        contents = checked(path, vm.get("plan_sha256"))
        checked(path.with_name("protected.vmx"), vm.get("vmx_sha256"))
        doc = decode(contents)
        if doc.get("sha256") != vm["sha256"] or not doc.get("dry_run"):
            raise Fault("仿真计划已变化")
        if "preflight" in doc:
            spec = disk_spec(self.ws, vm["uri"])
            if hashlib.sha256(encode(spec)).hexdigest() != doc["preflight"]["input_sha256"]:
                raise Fault("预检镜像分段已变化，请重新生成方案")
        if len(contents) > BUDGET:
            return result("路径较长，请从本机查看已校验的完整预演文件",
                          {"partial": True, "dry_run": True, "node": node, "source": vm["uri"],
                           "plan_sha256": vm["plan_sha256"], "vmx_sha256": vm["vmx_sha256"]}, path)
        return result("预演计划", doc, path)

    def list(self, cursor=0):
        return result("隔离仿真拓扑", self.ws.listing("vm", cursor))

    def control(self, node, action, actor, name=None):
        if not LABEL.fullmatch(node) or actor not in {"agent", "human"}:
            raise Fault("控制人无效")
        with self.runtime.lock:
            if action in ACTIONS:
                if action == "seal_artifact":
                    name = "final" if name is None else name
                    if not LABEL.fullmatch(name):
                        raise Fault("封存标签无效")
                return self.runtime.control(node, action, actor, name, self.detail)
            return self._preview(node, action, actor, name)

    def _preview(self, node, action, actor, name):
        with self.ws.transaction():
            doc = self.ws.require("vm", node)
            if action == "release":
                # A modified plan alone must not prevent the human from releasing the lock.
                verify_parents(self.ws.overlays / node)
            else:
                self.detail(node)
            if action in ("take", "release"):
                if actor != "human":
                    raise Fault("仅人工可切换键鼠互斥锁")
                doc["owner"] = "human" if action == "take" else "agent"
                event = "VM_LOCK_CHANGED"
            else:
                if doc["owner"] != actor:
                    raise Fault("键鼠由另一方占用")
                event = "VM_UPDATED"
                if action in ("start", "stop", "rollback") and doc["state"] == "running_offline":
                    raise Fault("请先终止离线会话，再切换预演状态")
                if action in ("start", "stop"):
                    doc["state"] = "preview" if action == "start" else "planned"
                    doc["revision"] += 1
                elif action == "snapshot":
                    if not name or not LABEL.fullmatch(name) or len(doc["snapshots"]) >= 12:
                        raise Fault("请使用简短快照名，每节点最多 12 个预演快照")
                    if any(s["name"] == name for s in doc["snapshots"]):
                        raise Fault("快照名已存在")
                    doc["snapshots"].append({"name": name, "state": doc["state"],
                                             "revision": doc["revision"], "ts": now()})
                elif action == "rollback":
                    snap = next((s for s in doc["snapshots"] if s["name"] == name), None)
                    if not snap:
                        raise Fault("快照不存在")
                    if snap["state"] == "running_offline":
                        raise Fault("预演回滚不能恢复离线进程")
                    doc.update(state=snap["state"], revision=snap["revision"])
                else:
                    raise Fault("未知预演操作")
            if len(encode(doc)) > BUDGET - 256:
                raise Fault("节点记录已满，请建立新节点")
            self.ws.put("vm", node, doc)
            self.ws.emit(event, {"node": node, "owner": doc["owner"], "action": action})
        return result("已更新预演状态", doc, doc["plan"], ["仅操作预演元数据，未写入磁盘镜像"])
