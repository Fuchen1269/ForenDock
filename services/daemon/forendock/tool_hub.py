"""Eight-domain catalog with fixed CLI templates and disposable GUI working copies."""
from __future__ import annotations

import hashlib
import os
import plistlib
import re
import tempfile
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import tool_order
from .protocol import Fault, encode, page, result
from .tools import Adapter, BY_ID, CLI_FORMATS, ToolRegistry, spec
from .workspace import atomic_write, digest, fingerprint, key, now, private_dir, reader

DOMAINS = {
    "computer_binary": ("tsk", "tsk-fls", "ewfmount", "7zz", "volatility3", "memprocfs", "yara", "binwalk"),
    "mobile_forensics": ("adb",),
    "server_database": ("duckdb", "container-engine"),
    "reverse_program": ("jadx", "apktool"),
    "crypto_container": ("sqlcipher", "dislocker", "veracrypt", "hashcat", "john"),
    "network_pcap": ("capinfos", "tshark", "zeek"),
    "iov_aigc": ("exiftool","tesseract","ffprobe"),
    "simulation": ("qemu-img", "qemu-nbd", "qemu-system-x86_64", "qemu-system-aarch64", "tmux"),
    "agent_host": ("codex", "claude-code", "opencode", "pi"),
}
CLI = {**BY_ID, "binwalk": spec("computer_binary", "binwalk", "内置嵌套签名扫描"),
       "qemu-system-aarch64": spec("simulation", "qemu-system-aarch64", "ARM64 离线引导预检")}
GUI = {
    "winhex": ("computer_binary", ("WinHex", "WinHex64", "X-Ways Forensics")),
    "rstudio": ("computer_binary", ("R-Studio", "RStudio64", "RStudio")),
    "office-gui": ("computer_binary", ("LibreOffice", "soffice", "Microsoft Word", "Microsoft Excel")),
    "android-emulator": ("mobile_forensics", ("Nox", "NoxAppPlayer", "dnplayer", "LDPlayer")),
    "db-gui": ("server_database", ("Navicat Premium", "navicat", "SQLiteExpert", "DB Browser for SQLite")),
    "fqlite": ("server_database", ("FQLite", "fqlite")),
    "dbeaver": ("server_database", ("DBeaver", "dbeaver")),
    "ida-x64dbg-cff": ("reverse_program", ("IDA Pro", "ida", "ida64", "x64dbg", "CFF Explorer")),
    "jadx-gui": ("reverse_program", ("jadx-gui", "JADX")),
    "veracrypt-passware": ("crypto_container", ("VeraCrypt", "Passware Kit")),
    "wireshark-gui": ("network_pcap", ("Wireshark", "wireshark")),
    "external-iov-audio-gui": ("iov_aigc", ("Audacity", "Sonic Visualiser", "SavvyCAN")),
    "vmware-workstation": ("simulation", ("VMware Fusion", "vmware", "vmware-vmx")),
}
NATIVE = {
    "computer_binary": "Hex、文件头、嵌套、哈希、文档与模型",
    "mobile_forensics": "Android、iOS、鸿蒙",
    "server_database": "站点与容器、SQLite、资金精算",
    "reverse_program": "PE / ELF / APK 静态画像",
    "crypto_container": "加密容器标记、人工复核",
    "network_pcap": "PCAP / PCAPNG 离线解析",
    "iov_aigc": "CAN / EDR、EXIF、媒体溯源",
    "simulation": "隔离 COW 预演",
}
CATEGORIES = {id: category for category, ids in DOMAINS.items() for id in ids}
CATEGORIES.update({id: values[0] for id, values in GUI.items()})
EXTENSIONS = {"wireshark-gui": {"pcap", "pcapng"}, "android-emulator": {"apk"},
              "db-gui": {"sqlite"}, "fqlite": {"sqlite"}, "dbeaver": {"sqlite"},
              "jadx-gui": {"apk", "dex"}}


def suffix(source: Path):
    return source.suffix if re.fullmatch(r"\.[A-Za-z0-9]{1,15}", source.suffix) else ".bin"


class ToolHub(ToolRegistry):
    process_output = None

    def product(self,id,path):
        info = dict(name=Path(path).stem if path else None,build=None,entry_sha256=None,
                    entry_stamp=None,bundle_id=None,origin=self.binding(id)[1])
        if not path:
            return info
        target = Path(path)
        entry = target.resolve()
        if target.suffix==".app":
            entry = self._bundle_executable(target)
            try:
                with reader(target/"Contents/Info.plist") as src:
                    props = plistlib.loads(src.read(1024**2+1))
                if isinstance(props,dict):
                    for name,field in (("CFBundleShortVersionString","version"),("CFBundleVersion","build"),
                                       ("CFBundleIdentifier","bundle_id"),("CFBundleName","name")):
                        if isinstance(props.get(name),str) and props[name]:
                            info[field] = props[name]
            except (ValueError,plistlib.InvalidFileException,OSError):
                info["bundle_issue"] = "无法读取应用版本"
        if entry.is_file():
            info.update(entry_stamp=fingerprint(entry.lstat()),entry_sha256=digest(entry))
        if id in CLI:
            for scope in ("case","global"):
                probe = self.ws.get("probes",scope+"."+id)
                if (probe and probe.get("path")==str(path) and info["entry_stamp"]
                        and probe.get("entry_stamp")==info["entry_stamp"]):
                    info["build"] = probe.get("version")
                    break
        return info

    @contextmanager
    def work_order(self,node,tool,mode,product,job):
        doc = tool_order.begin(self.ws,node,tool,mode,product,job)
        try:
            yield doc
        except BaseException as exc:
            if doc["state"] not in ("REJECTED","MANAGED"):
                issue = str(exc) if isinstance(exc,Fault) else type(exc).__name__
                tool_order.transition(self.ws,doc,"REJECTED",issues=[issue],partial=True)
            raise

    def binding(self, id, scope="case"):
        if scope not in ("case", "global") or id not in CATEGORIES:
            raise Fault("未知工具或路径范围")
        if scope == "case" and (path := self.ws.get("paths", id)):
            return path, "case"
        if self.settings and (path := self.settings.shared.paths.get(id)):
            return path, "global"
        return "", "auto"

    def _trusted(self, path):
        real = Path(path).resolve()
        if not Path(path).is_absolute() or real.is_relative_to(self.ws.hub_root):
            return False
        with self.ws.lock:
            return not self.ws.db.execute("SELECT 1 FROM nodes WHERE path=?", (str(real),)).fetchone()

    def valid_gui(self, id, path):
        p = Path(path)
        names = {n.casefold() for n in GUI[id][1]}
        name = p.name.casefold().removesuffix(".app").removesuffix(".exe")
        if (not self._trusted(p) or p.resolve() != p or
                (name not in names and not (id == "ida-x64dbg-cff" and re.fullmatch(r"ida pro [\d.]+", name)))):
            return False
        if sys.platform == "darwin" and p.suffix == ".app":
            try:
                p = self._bundle_executable(p)
            except (OSError, ValueError, TypeError, plistlib.InvalidFileException):
                return False
        return p.is_file() and p.stat().st_nlink == 1 and os.access(p, os.X_OK)

    def _bundle_executable(self, app):
        plist = app/"Contents/Info.plist"
        if not plist.is_file() or plist.resolve() != plist or plist.stat().st_size > 1024**2:
            raise Fault("应用包元数据不可用")
        with reader(plist) as stream:
            info = plistlib.loads(stream.read(1024**2+1))
        name = info.get("CFBundleExecutable") if isinstance(info, dict) else None
        if not isinstance(name, str) or not name or Path(name).name != name or name in (".", ".."):
            raise Fault("无效的应用包执行入口")
        path = app/"Contents/MacOS"/name
        if path.resolve() != path or not self._trusted(path):
            raise Fault("应用包入口不在可信路径")
        return path

    def viewer_identity(self, id):
        """Pin a user binding across queueing, copying and launch. A probe alone cannot execute."""
        bound, origin = self.binding(id)
        if not bound or not self.valid_gui(id, bound):
            raise Fault("请先在设置中心绑定可用的本机工具，或仅生成工作副本与清单")
        path = Path(bound)
        entry = self._bundle_executable(path) if path.suffix == ".app" else path
        return bound, origin, fingerprint(entry.lstat())

    def gui_path(self, id, scope="case"):
        if custom := self.binding(id, scope)[0]:
            return custom if self.valid_gui(id, custom) else None
        for name in GUI[id][1]:
            path = Path("/Applications") / (name + ".app")
            if sys.platform == "darwin" and path.exists() and self.valid_gui(id, path):
                return str(path)
            if (value := self.which(name)) and self.valid_gui(id, value):
                return value
        return None

    def adapter(self, id, scope="case"):
        if id not in CLI:
            raise Fault("未知 CLI 工具")
        tool = CLI[id]
        path = self.binding(id, scope)[0]
        if path and not self.valid_path(tool, path):
            path = None
        elif not path:
            path = next((p for name in tool.names if (p := self.which(name)) and self._trusted(p)), None)
        return Adapter(tool, path, self.runner)

    def describe(self, id, scope="case"):
        bound, origin = self.binding(id, scope)
        extra = {"binding": bound if origin == scope else "", "origin": origin, "category": CATEGORIES[id]}
        if id not in GUI:
            adapter = self.adapter(id, scope)
            cached = self.ws.get("probes", scope+"."+id)
            if cached and cached["path"] == adapter.path:
                info = cached
            else:
                info = Adapter(adapter.tool, None, None).probe()
                if adapter.path:
                    info.update(status="detected", path=adapter.path)
                    if not adapter.template and info["mode"] == "metadata":
                        info.update(mode="inventory", kinds=[], template=[])
            return {**info, **extra, "names": list(adapter.tool.names)}
        path = self.gui_path(id, scope)
        version = None
        if path and Path(path).suffix == ".app":
            try:
                plist = Path(path)/"Contents/Info.plist"
                if plist.stat().st_size <= 1024**2:
                    obj = plistlib.loads(plist.read_bytes())
                    if isinstance(obj, dict):
                        version = str(obj.get("CFBundleShortVersionString", ""))[:64]
            except (OSError, ValueError, plistlib.InvalidFileException):
                pass
        policy = {"vmware-workstation": "vm", "veracrypt-passware": "review"}.get(id, "viewer")
        return {**extra, "id": id, "tier": 1, "mode": "gui", "policy": policy,
                "path": path, "version": version, "status": "detected" if path else "missing",
                "kinds": sorted(EXTENSIONS.get(id, ())),
                "fallback": NATIVE[CATEGORIES[id]], "names": list(GUI[id][1])}

    def set_path(self, id, path, scope="case"):
        if id not in CATEGORIES or scope not in {"case", "global"} or len(path.encode()) > 640:
            raise Fault("无效工具设置")
        if path and not (self.valid_gui(id, path) if id in GUI else self.valid_path(CLI[id], path)):
            raise Fault("请绑定受支持的可执行程序，或清空以恢复自动探测")
        if scope == "global":
            with self.settings.shared.lock:
                self.settings.shared.store(paths={**self.settings.shared.paths, id: path})
        with self.ws.transaction():
            if scope == "case":
                self.ws.put("paths", id, path)
            self.ws.put("probes", scope+"."+id, None)
            self.ws.emit("TOOLS_CHANGED", {"id": id, "scope": scope})
        return result("已更新工具路径", self.describe(id, scope))

    def list(self, cursor=0, category=None, scope="case"):
        if scope not in ("global", "case") or (category is not None and category not in DOMAINS):
            raise Fault("未知工具分类或路径范围")
        ids = [id for id, domain in CATEGORIES.items() if category is None or domain == category]
        data = page((self.describe(id, scope) for id in ids[cursor:]), cursor, budget=3100)
        return result("三模态工具清单", dict(data, native=NATIVE, total=len(ids)))

    def probe(self, id, scope="case"):
        if id in GUI:
            info = self.describe(id, scope)
            return result("GUI 路径探测完成", info, hints=[info["fallback"]] if not info["path"] else [])
        adapter = self.adapter(id,scope)
        entry = Path(adapter.path).resolve() if adapter.path else None
        stamp = fingerprint(entry.lstat()) if entry and entry.is_file() else None
        info = adapter.probe()
        if stamp:
            if fingerprint(entry.lstat())!=stamp:
                raise Fault("探测期间工具已变化")
            info["entry_stamp"] = stamp
        info["category"] = CATEGORIES[id]
        with self.ws.transaction():
            self.ws.put("probes", scope+"."+id, info)
            self.ws.emit("TOOLS_CHANGED", {"id": id, "status": info["status"], "scope": scope})
        return result("探测完成", info, hints=[] if info["status"] == "ready" else [info["fallback"]])

    def probe_all(self, scope="case"):
        with ThreadPoolExecutor(max_workers=6) as pool:
            rows = pool.map(lambda name: self.probe(name, scope), CATEGORIES)
            statuses = {r["data"]["id"]: r["data"]["status"] for r in rows}
        return result("本机工具探测完成", {"statuses": statuses})

    def media(self):
        from .audiovisual.provider import MediaTools
        return MediaTools(self)

    def _verify_copy(self, node, path, progress, stage):
        if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
            raise Fault("工作副本路径已变化")
        sha = hashlib.sha256()
        with reader(path) as stream:
            progress(stage, 0)
            while block := stream.read(1024**2):
                sha.update(block)
                progress(stage, stream.tell())
        if sha.hexdigest() != node["sha256"]:
            raise Fault("工作副本校验失败，未采纳输出")

    def _recheck(self, node, copy, stamp, progress):
        if not copy.is_file() or copy.is_symlink() or fingerprint(copy.lstat()) != stamp:
            raise Fault("外部工具更改了输入副本，输出未采纳")
        self._verify_copy(node, copy, progress, "recheck")
        source = self.ws.resolve(node["uri"])
        with reader(source) as stream:
            sha = hashlib.sha256()
            while block := stream.read(1024**2):
                sha.update(block)
                progress("recheck", stream.tell())
            if sha.hexdigest() != node["sha256"]:
                raise Fault("原始检材摘要已变化")
        self.ws.resolve(node["uri"])
        if fingerprint(copy.lstat()) != stamp:
            raise Fault("工作副本在复核期间发生变化")

    def _working_copy(self, node, dest, progress):
        uri = node["uri"]
        source = self.ws.resolve(uri)
        folder = private_dir(dest.parent)
        if node["size"] > shutil.disk_usage(folder).free - 128*1024**2:
            raise Fault("可用空间不足以制作独立工作副本")
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
            path = Path(tmp.name)
            try:
                with reader(source) as inp:
                    progress("copy", 0)
                    while block := inp.read(1024**2):
                        tmp.write(block)
                        progress("copy", inp.tell())
                tmp.flush()
                os.fsync(tmp.fileno())
                tmp.close()
                self._verify_copy(node, path, progress, "verify")
                self.ws.resolve(uri)
                if dest.exists() or dest.is_symlink():
                    raise Fault("工具副本已存在")
                os.replace(path, dest)
            finally:
                path.unlink(missing_ok=True)

    @staticmethod
    def _list_volumes(adapter, copy, stamp, details, progress):
        from .native.fat import partitions
        from .native.headers import disk_summary

        size = copy.stat().st_size
        with reader(copy) as stream:
            head = stream.read(65536)
            layout = disk_summary("raw", head, b"", size)
            volumes = list(partitions(stream, size, layout, lambda: progress("invoke", 0)))
        sector = layout.get("sector_size", 512)
        results = []
        for number, offset, length in volumes[:16]:
            progress("invoke", 0)
            if fingerprint(copy.lstat()) != stamp:
                raise Fault("工作副本在分区枚举期间发生变化")
            part = {"partition": number, "offset": offset, "bytes": length}
            reply = adapter.metadata(copy, record=part, partition=(sector, offset//sector))
            part["available"] = reply["data"]["available"]
            results.append(part)
        available = any(p["available"] for p in results)
        details.update(tool=adapter.tool.id, partitions=results, sector_size=sector,
                       partial=len(volumes) > len(results) or any(
                           not p["available"] or p["partial"] for p in results))
        return result("目录枚举完成" if available else "未读取到文件系统目录", {"available": available})

    def run(self,id,uri,*,progress=lambda stage,n: None,job=None,expected=None):
        path,node = self.ws.resolve(uri),self.ws.node(uri)
        adapter = self.adapter(id)
        if not adapter.path or not adapter.template:
            if expected:
                raise Fault("工具路径已变化，请重新确认")
            return adapter.metadata(path)
        if node["kind"] not in CLI_FORMATS[id]:
            raise Fault("检材格式与只读模板不匹配")
        product = self.product(id,adapter.path)

        def confirm():
            if (self.adapter(id).path!=adapter.path or self.product(id,adapter.path)!=product or
                    expected and expected!=[adapter.path,product]):
                raise Fault("工具路径已变化，请重新确认")

        confirm()
        with self.work_order(node,id,"cli",product,job) as order, \
                tempfile.TemporaryDirectory(dir=private_dir(self.ws.derived),prefix="cli-") as temp, ExitStack() as stack:
            copy = Path(temp)/("sample"+suffix(path))
            self._working_copy(node,copy,progress)
            stamp = fingerprint(copy.lstat())
            progress("invoke",0)
            confirm()
            tool_order.transition(self.ws,order,"INVOKING",copy=dict(name=copy.name,stamp=stamp,
                                  sha256=node["sha256"],disposable=True),template=list(adapter.template))
            details = dict(source=node["uri"],sha256=node["sha256"],order=order["id"],product=product)
            streams = []
            adapter.captures = stack,streams
            reply = (self._list_volumes(adapter,copy,stamp,details,progress) if id=="tsk-fls"
                     else adapter.metadata(copy,record=details))
            self._recheck(node,copy,stamp,progress)
            confirm()
            codes = [item["returncode"] for item,_ in streams]
            if codes:
                tool_order.transition(self.ws,order,"ENDED",returncodes=codes)
            accepted = bool(reply["data"]["available"])
            outputs = []
            with self.ws.transaction():
                for i,(record,stream) in enumerate(streams):
                    stream.seek(0)
                    raw = self.ws.derive(uri,f"{id}-{order['id']}-{i}.out",
                        lambda out:shutil.copyfileobj(stream,out,1024**2),"text",
                        metadata=dict(operation="cli-output",order=order["id"],tool=id,
                                      returncode=record["returncode"],streams="stdout+stderr"))
                    ref = tool_order.reference(raw,"diagnostic" if record["returncode"] else "raw")
                    record["output"] = ref
                    outputs.append(ref)
                if not accepted:
                    tool_order.transition(self.ws,order,"REJECTED",partial=True,outputs=outputs,
                                          issues=[details.get("failure",reply["summary"])])
                    reply["data"]["order"] = order["id"]
                    return reply
                entry = self.ws.derive(uri,f"{id}-{order['id']}.json",
                       lambda out:out.write(encode(details)),"json",
                       metadata=dict(operation="cli-metadata",order=order["id"],tool=id))
                outputs.append(tool_order.reference(entry,"summary"))
                self.ws.resolve(uri)
            issues = []
            if details.get("partial"):
                issues.append("显示预览有界或存在未完成分区，请复核原始输出与分区范围")
            if not product["build"]:
                issues.append("未核实工具版本，保留程序身份及实际模板")
            indexed = []
            if self.process_output:
                for ref in outputs:
                    if ref["role"]=="diagnostic":
                        continue
                    warning = self.process_output(self.ws.node(ref["uri"]))
                    indexed.append(dict(uri=ref["uri"],warning=warning))
                    if warning:
                        issues.append("已保留产物，解析有未完成项")
            tool_order.transition(self.ws,order,"MANAGED",outputs=outputs,partial=bool(details.get("partial")),
                                  issues=issues,indexed=indexed)
            return result(reply["summary"],dict(available=True,uri=entry["uri"],order=order["id"],
                          partial=order["partial"]),entry["path"],issues)

    def launch(self, id, uri, execute=False, prepare=False, *, progress=lambda stage, n: None, expected=None,
               job=None):
        if id not in GUI:
            raise Fault("请选择图形工具")
        node, src = self.ws.node(uri), self.ws.resolve(uri)
        if id == "vmware-workstation" or src.suffix.lower() == ".vmx":
            return result("请在仿真中心生成受保护的 VMX 计划", {"executed": False})
        if id in EXTENSIONS and node["kind"] not in EXTENSIONS[id]:
            raise Fault("检材格式与所选工具不匹配")
        if id == "veracrypt-passware":
            return result("仅登记工具状态与人工复核项", {"executed": False})
        if type(execute) is not bool or type(prepare) is not bool or (prepare and execute):
            raise Fault("请分别选择投递准备或打开副本")
        executable = self.gui_path(id)
        if execute:
            if not executable or not self.binding(id)[0]:
                return result("请绑定可执行路径，或选择生成副本与清单", {"executed": False},
                              hints=[NATIVE[GUI[id][0]]])
            identity = self.viewer_identity(id)
            if identity[0] != executable or (expected is not None and expected != identity):
                raise Fault("工具路径已变化，请重新确认")
        folder = self.ws.derived / ("gui-" + key())
        copy = folder / ("sample" + suffix(src))
        program = executable or GUI[id][1][0]
        args = (["/usr/bin/open", "-a", program, str(copy)] if program.endswith(".app")
                else [program, str(copy)])
        data = {"argv": args, "detected": bool(executable), "executed": False,
                "imports": str(self.ws.imports), "source_sha256": node["sha256"]}
        if not (execute or prepare):
            return result("仅预览，尚未创建工作副本", data)
        product = self.product(id,executable)
        with self.work_order(node,id,"gui",product,job) as order:
            data["order"] = order["id"]
            return self._deliver(order,node,src,copy,progress,data,prepare,identity if execute else None)

    def _deliver(self,order,node,src,copy,progress,data,prepare,identity):
        id,uri,args,folder = order["tool"],node["uri"],data["argv"],copy.parent
        self._working_copy(node, copy, progress)
        stamp = fingerprint(copy.lstat())
        progress("handoff", 0)
        provenance = {"source": node["uri"], "path": str(src), "source_sha256": node["sha256"],
                      "sha256": node["sha256"], "tool": id, "ts": now(), "operation": "gui-copy"}
        atomic_write(folder/(copy.name+".provenance.json"), encode(provenance))
        manifest = folder / "handoff.json"
        atomic_write(manifest, encode({**data, "sample": str(copy), "source": node["uri"], "tool": id}))
        copies = [tool_order.copy_ref(self.ws,p) for p in (copy,folder/(copy.name+".provenance.json"),manifest)]
        if copies[0]["stamp"]!=stamp or copies[0]["sha256"]!=node["sha256"]:
            raise Fault("工作副本已变化")
        self._recheck(node,copy,stamp,progress)
        tool_order.transition(self.ws,order,"PREPARED",copies=copies)
        if prepare:
            self.ws.emit("TOOL_LAUNCH", {"id": id, "uri": uri, "executed": False, "prepared": True})
            return result("已生成隔离投递清单与工作副本", dict(data, prepared=True), manifest,
                          hints=["未启动外部程序。结果可通过本案回流箱导入。"])
        progress("invoke", 0)
        self.ws.resolve(uri)
        if (self.viewer_identity(id) != identity or self.product(id,identity[0])!=order["product"]
                or copy.resolve() != copy or
                fingerprint(copy.lstat()) != stamp or copy.stat().st_nlink != 1):
            raise Fault("工具路径或工作副本已变化，未投递")
        tool_order.transition(self.ws,order,"INVOKING")
        try:
            launch = getattr(self.runner, "open_viewer", self.runner)
            code, _ = launch(args, timeout=15)
            data.update(executed=code == 0, returncode=code)
        except (OSError, subprocess.TimeoutExpired):
            data.update(executed=False, error="外部工具未确认启动")
        self._recheck(node, copy, stamp, progress)
        if self.viewer_identity(id)!=identity or self.product(id,identity[0])!=order["product"]:
            raise Fault("投递期间工具路径已变化")
        tool_order.check(self.ws,order,physical=False)
        tool_order.transition(self.ws,order,"STARTED" if data["executed"] else "REJECTED",
                              launcher_code=data.get("returncode"),confirmation="launcher",
                              issues=[] if data["executed"] else ["外部工具未确认启动"])
        self.ws.emit("TOOL_LAUNCH", {"id": id, "uri": uri, "executed": data["executed"]})
        return result("已提交派生副本" if data["executed"] else "外部工具未确认启动", data, copy)
