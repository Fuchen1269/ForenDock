"""Non-executing disk plans. The VM never receives the source path as its writable disk."""
import hashlib
import ipaddress
import re

from .protocol import BUDGET, FRAME, Fault, decode, encode, result
from .workspace import atomic_write, now, private_dir, reader

FORMATS = {"raw": "raw", "qcow2": "qcow2", "vmdk": "vmdk", "vhd": "vpc", "vhdx": "vhdx"}
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}\Z")
VMDK_OPTIONS = "adapter_type=lsilogic,subformat=monolithicSparse"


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


class Simulation:
    def __init__(self, ws, tools):
        self.ws, self.tools = ws, tools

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
        if item["kind"] not in FORMATS:
            raise Fault("此格式仅支持离线分析，请使用原始磁盘或已登记的虚拟磁盘")
        fmt = FORMATS[item["kind"]]
        directory = private_dir(self.ws.overlays / node)
        overlay = directory / "session.qcow2"
        parent = directory / "source-copy.vmdk"
        clone = directory / "protected.vmdk"
        vmx = directory / "protected.vmx"
        plan_path = directory / "plan.json"
        if any(p.exists() or p.is_symlink() for p in (overlay, parent, clone)):
            raise Fault("已有差分文件，请使用新的节点名")
        image_tool = self.tools.adapter("qemu-img").path
        virtualizer = self.tools.adapter("qemu-system-x86_64").path
        block = {"driver": "qcow2", "node-name": "session",
                 "file": {"driver": "file", "filename": str(overlay)}}
        # Only the create plan refers to the backing image. Boot accepts a generated overlay.
        plan = {
            "dry_run": True, "node": node, "source": item["uri"], "sha256": item["sha256"],
            "source_path": str(path), "format": fmt,
            "create": [image_tool or "qemu-img", "create", "-f", "qcow2", "-F", fmt,
                       "-b", str(path), str(overlay)],
            "boot": [virtualizer or "qemu-system-x86_64", "-nodefaults", "-nic", "none",
                     "-display", "none", "-blockdev", encode(block).decode(),
                     "-device", "virtio-blk-pci,drive=session", "-serial", "stdio"],
            "vmware_prepare": [image_tool or "qemu-img", "convert", "-f", fmt, "-O", "vmdk",
                               "-o", VMDK_OPTIONS, str(path), str(parent)],
            "vmware_link": [image_tool or "qemu-img", "create", "-f", "vmdk", "-F", "vmdk",
                            "-o", VMDK_OPTIONS, "-b", parent.name, str(clone)],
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
        if len(contents) > FRAME:
            raise Fault("预演路径过长，请缩短工作区或工具路径")
        with self.ws.transaction():
            existing = self.ws.get("vm", node)
            if existing:
                if existing["uri"] == item["uri"] and existing["network"] == str(subnet):
                    self.detail(node)
                    return result("已存在相同预演方案", existing, plan_path)
                raise Fault("节点已绑定其他方案")
            if any(p.exists() or p.is_symlink() for p in (plan_path, vmx)):
                raise Fault("节点下已有其他配置，请使用新的节点名")
            doc = {"node": node, "uri": item["uri"], "sha256": item["sha256"], "network": str(subnet),
                   "format": fmt, "overlay": str(overlay), "vmx": str(vmx), "plan": str(plan_path),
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
        contents = checked(path, vm.get("plan_sha256"))
        checked(path.with_name("protected.vmx"), vm.get("vmx_sha256"))
        doc = decode(contents)
        if doc.get("sha256") != vm["sha256"] or not doc.get("dry_run"):
            raise Fault("仿真计划已变化")
        if len(contents) > BUDGET:
            return result("路径较长，请从本机查看已校验的完整预演文件",
                          {"partial": True, "dry_run": True, "node": node, "source": vm["uri"],
                           "plan_sha256": vm["plan_sha256"], "vmx_sha256": vm["vmx_sha256"]}, path)
        return result("预演计划", doc, path)

    def list(self, cursor=0):
        return result("隔离仿真拓扑", self.ws.listing("vm", cursor))

    def control(self, node, action, actor, name=None):
        if actor not in {"agent", "human"}:
            raise Fault("控制人无效")
        with self.ws.transaction():
            doc = self.ws.require("vm", node)
            if action != "release":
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
                    doc.update(state=snap["state"], revision=snap["revision"])
                else:
                    raise Fault("未知预演操作")
            if len(encode(doc)) > BUDGET - 256:
                raise Fault("节点记录已满，请建立新节点")
            self.ws.put("vm", node, doc)
            self.ws.emit(event, {"node": node, "owner": doc["owner"], "action": action})
        return result("已更新预演状态", doc, doc["plan"], ["仅操作预演元数据，未写入磁盘镜像"])
