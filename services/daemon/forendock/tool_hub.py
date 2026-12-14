"""Eight-domain catalog with fixed CLI templates and disposable GUI working copies."""
from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .protocol import Fault, encode, page, result
from .tools import Adapter, BY_ID, ToolRegistry, spec
from .workspace import atomic_write, digest, key, now, private_dir, reader

DOMAINS = {
    "computer_binary": ("tsk", "ewfmount", "7zz", "volatility3", "memprocfs", "yara", "binwalk"),
    "mobile_forensics": ("adb",),
    "server_database": ("duckdb", "container-engine"),
    "reverse_program": ("jadx", "apktool"),
    "crypto_container": ("sqlcipher", "dislocker", "veracrypt", "hashcat", "john"),
    "network_pcap": ("capinfos", "tshark", "zeek"),
    "iov_aigc": ("exiftool",),
    "simulation": ("qemu-img", "qemu-nbd", "qemu-system-x86_64", "tmux"),
    "agent_host": ("codex", "claude-code", "opencode", "pi"),
}
CLI = {**BY_ID, "binwalk": spec("computer_binary", "binwalk", "内置嵌套签名扫描")}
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


class ToolHub(ToolRegistry):
    def _configured(self, id):
        return (self.ws.get("paths", id) or
                (self.settings.shared.paths.get(id) if self.settings else None))

    def _trusted(self, path):
        real = Path(path).resolve()
        if not Path(path).is_absolute() or real.is_relative_to(self.ws.hub_root):
            return False
        with self.ws.lock:
            return not self.ws.db.execute("SELECT 1 FROM nodes WHERE path=?", (str(real),)).fetchone()

    def valid_gui(self, id, path):
        p = Path(path)
        names = {n.casefold() for n in GUI[id][1]}
        if not self._trusted(p) or p.name.lower().removesuffix(".app").removesuffix(".exe") not in names:
            if not self._trusted(p) or not (id == "ida-x64dbg-cff" and p.name.startswith("IDA Pro ")):
                return False
        if sys.platform == "darwin" and p.suffix == ".app":
            return p.is_dir() and (p/"Contents/Info.plist").is_file()
        return p.is_file() and os.access(p, os.X_OK)

    def gui_path(self, id):
        if custom := self._configured(id):
            return custom if self.valid_gui(id, custom) else None
        for name in GUI[id][1]:
            path = Path("/Applications") / (name + ".app")
            if sys.platform == "darwin" and path.exists() and self.valid_gui(id, path):
                return str(path)
            if (value := self.which(name)) and self.valid_gui(id, value):
                return value
        return None

    def adapter(self, id):
        if id not in CLI:
            raise Fault("未知 CLI 工具")
        tool = CLI[id]
        path = self._configured(id)
        if path and not self.valid_path(tool, path):
            path = None
        elif not path:
            path = next((p for name in tool.names if (p := self.which(name)) and self._trusted(p)), None)
        return Adapter(tool, path, self.runner)

    def describe(self, id):
        if id not in CATEGORIES:
            raise Fault("工具不在清单中")
        if id not in GUI:
            info = super().describe(id)
            return dict(info, category=CATEGORIES[id])
        path = self.gui_path(id)
        version = None
        if path and Path(path).suffix == ".app":
            try:
                plist = Path(path)/"Contents/Info.plist"
                if plist.stat().st_size <= 1024**2:
                    version = str(plistlib.loads(plist.read_bytes()).get("CFBundleShortVersionString", ""))[:64]
            except (OSError, ValueError, plistlib.InvalidFileException):
                pass
        return {"id": id, "category": CATEGORIES[id], "tier": 1, "mode": "gui",
                "path": path, "version": version, "status": "detected" if path else "missing",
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
            self.ws.put("probes", id, None)
            self.ws.emit("TOOLS_CHANGED", {"id": id, "scope": scope})
        return result("已绑定工具路径", self.describe(id))

    def list(self, cursor=0, category=None):
        ids = [id for id, domain in CATEGORIES.items() if category is None or domain == category]
        data = page((self.describe(id) for id in ids[cursor:]), cursor, budget=3100)
        return result("三模态工具清单", dict(data, native=NATIVE, total=len(ids)))

    def probe(self, id):
        if id in GUI:
            info = self.describe(id)
            return result("GUI 路径探测完成", info, hints=[info["fallback"]] if not info["path"] else [])
        reply = super().probe(id)
        reply["data"]["category"] = CATEGORIES[id]
        return reply

    def probe_all(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            rows = list(pool.map(self.probe, CATEGORIES))
        statuses = {r["data"]["id"]: r["data"]["status"] for r in rows}
        return result("本机工具探测完成", {"statuses": statuses})

    def run(self, id, uri):
        path = self.ws.resolve(uri)
        reply = self.adapter(id).metadata(path)
        self.ws.resolve(uri)
        if reply["data"]["available"]:
            entry = self.ws.derive(uri, f"{id}-{key()}.json",
                                   lambda out: out.write(encode(reply["data"])), "json")
            return result(reply["summary"], {"available": True, "uri": entry["uri"]}, entry["path"])
        return reply

    def launch(self, id, uri, execute=False):
        if id not in GUI:
            raise Fault("请选择图形工具")
        node, src = self.ws.node(uri), self.ws.resolve(uri)
        if id in EXTENSIONS and node["kind"] not in EXTENSIONS[id]:
            raise Fault("检材格式与所选工具不匹配")
        if id == "vmware-workstation":
            return result("请在仿真中心生成受保护的 VMX 计划", {"executed": False})
        if id == "veracrypt-passware":
            return result("仅登记工具状态与人工复核项", {"executed": False})
        executable = self.gui_path(id)
        if execute and not executable:
            return result("工具未配置，保留内置分析", {"executed": False}, hints=[NATIVE[GUI[id][0]]])
        folder = self.ws.derived / ("gui-" + key())
        copy = folder / ("sample" + (src.suffix if len(src.suffix) <= 16 else ".bin"))
        program = executable or GUI[id][1][0]
        args = (["/usr/bin/open", "-a", program, str(copy)] if program.endswith(".app")
                else [program, str(copy)])
        data = {"argv": args, "detected": bool(executable), "executed": False,
                "imports": str(self.ws.imports), "source_sha256": node["sha256"]}
        if not execute:
            return result("仅预览，尚未创建工作副本", data)
        if id in {"android-emulator", "ida-x64dbg-cff", "office-gui"}:
            return result("已生成隔离环境投递指令，不在本机自动运行活跃内容", data,
                          hints=["请在隔离分析环境中核查"])
        if node["size"] > shutil.disk_usage(self.ws.derived).free - 128*1024**2:
            raise Fault("可用空间不足以制作独立工作副本")
        private_dir(folder)
        with reader(src) as inp, copy.open("xb") as out:
            shutil.copyfileobj(inp, out, 1024**2)
        if digest(copy) != node["sha256"]:
            raise Fault("工作副本校验失败")
        self.ws.resolve(uri)
        atomic_write(folder/(copy.name+".provenance.json"), encode(
            {"source": node["uri"], "path": str(src), "sha256": node["sha256"], "tool": id, "ts": now()}))
        try:
            code, _ = self.runner(args, timeout=15)
            data.update(executed=code == 0, returncode=code)
        except (OSError, subprocess.TimeoutExpired):
            data.update(executed=False, error="外部工具未确认启动")
        self.ws.resolve(uri)
        self.ws.emit("TOOL_LAUNCH", {"id": id, "uri": uri, "executed": data["executed"]})
        return result("已提交派生副本" if data["executed"] else "外部工具未确认启动", data, copy)
