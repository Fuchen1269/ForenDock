"""Declarative inventory. Probing and metadata reads never accept user command lines."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .protocol import Fault, page, result

# Tool families often share a version query but have different verbs and effects.
METADATA_BINARY = {"tsk": "mmls", "tsk-fls": "fls", "ewfmount": "ewfinfo"}
CLI_FORMATS = {
    "tsk": ("raw", "ewf"), "tsk-fls": ("raw",), "ewfmount": ("ewf",),
    "qemu-img": ("raw", "qcow2", "vhd", "vhdx", "vmdk"),
    "capinfos": ("pcap", "pcapng"), "tshark": ("pcap", "pcapng"),
    "7zz": ("zip", "apk", "tar", "rar", "7z", "gzip"),
    "exiftool": ("jpeg", "png", "tiff", "gif", "bmp", "pdf"),
}


@dataclass(frozen=True)
class Tool:
    id: str
    category: str
    names: tuple[str, ...]
    version: str
    fallback: str
    metadata: tuple[str, ...] | None = None

    @property
    def tier(self):
        return 2 if self.category == "agent" else 1


def spec(category, id, fallback, version="--version", names="", metadata=None):
    return Tool(id, category, tuple((names or id).split()), version, fallback, metadata)


CATALOG = (
    spec("disk_fs", "ewfmount", "EWF 头与分段编号", "-V", "ewfinfo ewfmount", ("-m",)),
    spec("disk_fs", "qemu-img", "虚拟磁盘签名与容量", metadata=("info", "--output=json")),
    spec("disk_fs", "qemu-nbd", "本地只读文件，不映射块设备"),
    spec("disk_fs", "tsk", "MBR / GPT 与 FAT 目录", "-V", "mmls fls icat fsstat", ("-B",)),
    spec("disk_fs", "tsk-fls", "FAT 文件系统目录", "-V", "fls", ("-r", "-p", "-u")),
    spec("disk_fs", "7zz", "ZIP / TAR 只读目录", "--help", "7zz 7z", ("l", "-slt")),
    spec("memory", "memprocfs", "导入已导出的进程清单", "-version"),
    spec("memory", "volatility3", "离线文件类型与标记统计", "-h", "vol volatility3"),
    spec("memory", "yara", "内置文件签名匹配"),
    spec("mobile_reverse", "jadx", "APK 清单与网络地址摘要"),
    spec("mobile_reverse", "apktool", "资源字符串池与 ABX", "-version"),
    spec("mobile_reverse", "tesseract", "本案图片的局部文字及位置，可在媒体检视器选择本机语言"),
    spec("mobile_reverse", "ffprobe", "音视频流与容器标签，可在媒体检视器核对", "-version"),
    spec("mobile_reverse", "exiftool", "JPEG / TIFF 定位与拍摄时间", "-ver", metadata=(
        "-json", "-Model", "-DateTimeOriginal", "-GPSLatitude", "-GPSLongitude")),
    spec("mobile_reverse", "adb", "只读离线镜像", "version"),
    spec("crypto_db", "sqlcipher", "加密状态待复核", "-version"),
    spec("crypto_db", "dislocker", "卷标记待复核", "-h"),
    spec("crypto_db", "veracrypt", "卷标记待复核", "--version"),
    spec("crypto_db", "hashcat", "仅清单，人工核查加密状态"),
    spec("crypto_db", "john", "仅清单，人工核查加密状态", "--list=build-info"),
    spec("crypto_db", "duckdb", "SQLite 精确资金汇总"),
    spec("network_pcap", "capinfos", "PCAP / PCAPNG 包计数与时差", "-v", metadata=("-c", "-u")),
    spec("network_pcap", "tshark", "TCP 会话、HTTP 方法与状态码", "-v",
         metadata=("-n", "-q", "-z", "io,phs", "-r")),
    spec("network_pcap", "zeek", "离线协议统计"),
    spec("simulation", "qemu-system-x86_64", "COW 预演与静态索引"),
    spec("simulation", "tmux", "本地任务桥接", "-V"),
    spec("simulation", "container-engine", "归档静态解析", "--version", "docker limactl orb"),
    spec("agent", "codex", "使用 fdock CLI 或本地 MCP"),
    spec("agent", "claude-code", "使用 fdock CLI 或本地 MCP", "--version", "claude"),
    spec("agent", "opencode", "使用 fdock CLI 或本地 MCP"),
    spec("agent", "pi", "使用 fdock CLI 或本地 MCP"),
)
BY_ID = {tool.id: tool for tool in CATALOG}
NATIVE = {"disk_fs": "文件签名、MBR / GPT、归档、服务器配置",
          "memory": "文件头与离线标记统计", "mobile_reverse": "ABX、EXIF、APK",
          "crypto_db": "SQLite、资金核算、加密状态复核", "network_pcap": "PCAP / PCAPNG",
          "simulation": "COW 配置预演"}


class Runner:
    def open_viewer(self, args, *, timeout):
        # The timeout covers launch acknowledgement, never the user's interactive session.
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, shell=False, start_new_session=True,
                                cwd=Path(args[0]).parent)
        try:
            return proc.wait(timeout=timeout if args[0] == "/usr/bin/open" else min(0.45, timeout)), ""
        except subprocess.TimeoutExpired:
            def reap():
                while proc.poll() is None:
                    try:
                        proc.wait(timeout=3600)
                    except subprocess.TimeoutExpired:
                        continue

            threading.Thread(target=reap, name="viewer-exit", daemon=True).start()
            if args[0] == "/usr/bin/open":
                raise
            return 0, ""

    def media(self,args,*,timeout,out,errors,cwd,check):
        """Keep text and diagnostics separate. Reap the child even on job cancellation."""
        deadline = time.monotonic()+timeout
        check()
        with subprocess.Popen(args, shell=False, cwd=cwd, stdin=subprocess.DEVNULL,
                              stdout=out, stderr=errors) as child:
            try:
                while True:
                    check()
                    if time.monotonic()>deadline:
                        raise Fault("本地媒体处理超时，任务已终止")
                    if shutil.disk_usage(cwd).free<128*1024**2:
                        raise Fault("本地存储空间不足，停止接收媒体输出")
                    try:
                        return child.wait(timeout=0.2)
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait(timeout=5)

    def capture(self,args,*,timeout,out,cwd):
        status = subprocess.run(args, shell=False, timeout=timeout, stdin=subprocess.DEVNULL,
                                stdout=out, stderr=subprocess.STDOUT, cwd=cwd)
        return status.returncode

    def __call__(self, args: list[str], *, timeout: float) -> tuple[int, str]:
        # A version banner may include a very long help page. Bound memory and time.
        with tempfile.TemporaryFile() as out:
            call = subprocess.run(args, shell=False, timeout=timeout, stdin=subprocess.DEVNULL,
                                  stdout=out, stderr=subprocess.STDOUT, cwd=Path(args[0]).parent)
            out.seek(0)
            return call.returncode, out.read(65537).decode("utf8", "replace")


class Adapter:
    def __init__(self, tool: Tool, executable: str | None, runner):
        self.tool, self.path, self.runner = tool, executable, runner
        self.captures = None

    @property
    def template(self):
        binary = METADATA_BINARY.get(self.tool.id)
        if binary and self.path and Path(self.path).name.lower().removesuffix(".exe") != binary:
            return None
        return self.tool.metadata

    def probe(self):
        entry = {"id": self.tool.id, "category": self.tool.category, "tier": self.tool.tier,
                 "path": self.path, "version": None, "fallback": self.tool.fallback,
                 "status": "missing", "mode": "metadata" if self.template else "inventory"}
        if self.template:
            entry["kinds"] = list(CLI_FORMATS[self.tool.id])
            offset = ["-b", "<sector>", "-o", "<LBA>"] if self.tool.id == "tsk-fls" else []
            entry["template"] = [METADATA_BINARY.get(self.tool.id, self.tool.id), *self.template, *offset, "<copy>"]
        if self.tool.tier == 2:
            entry["mode"] = "bridge"
        if not self.path:
            return entry
        try:
            code, output = self.runner([self.path, self.tool.version], timeout=3)
            line = next((s.strip() for s in output.splitlines() if s.strip()), "")
            clean = "".join(c for c in line if c.isprintable())[:140]
            version = re.search(r"(?<![\w.])[vV]?(\d+(?:\.\d+){1,4}[\w.-]*)", clean)
            entry.update(status="ready" if code == 0 and clean else "unverified",
                         version=version[1] if version else clean or None)
        except subprocess.TimeoutExpired:
            entry["status"] = "timeout"
        except OSError:
            entry["status"] = "unavailable"
        return entry

    def metadata(self, source: Path, *, record=None, partition=None):
        """Limited adapter for non-mutating metadata commands. Not an arbitrary CLI tunnel."""
        if not self.template or not self.path:
            return result("使用内置解析或人工核查", {"available": False}, hints=[self.tool.fallback])
        if source.is_symlink() or not source.is_file() or not source.is_absolute():
            raise Fault("外部适配器仅支持已登记的本地普通文件")
        template = list(self.template)
        if self.tool.id == "tsk-fls":
            if not partition:
                raise Fault("缺少已核验的分区起点")
            sector, start = partition
            if (type(sector) is not int or type(start) is not int or sector not in (512, 4096)
                    or start < 0 or (start+1)*sector > source.stat().st_size):
                raise Fault("分区起点超出镜像范围")
            template.extend(["-b", str(sector), "-o", str(start)])
        args = [self.path, *template, str(source)]
        try:
            if self.captures is None:
                code,text = self.runner(args,timeout=15)
                body = text.encode("utf-8")
            else:
                stack,streams = self.captures
                out = stack.enter_context(tempfile.TemporaryFile(dir=source.parent))
                if callable(getattr(type(self.runner),"capture",None)):
                    code = self.runner.capture(args,timeout=15,out=out,cwd=source.parent)
                else:
                    code,text = self.runner(args,timeout=15)
                    out.write(text.encode("utf-8"))
                if record is not None:
                    record.update(returncode=code,output_bytes=out.tell())
                    streams.append((record,out))
                out.seek(0)
                body = out.read(65537)
        except (subprocess.TimeoutExpired, OSError) as exc:
            if record is not None:
                record["failure"] = type(exc).__name__
            return result("外部工具不可用", {"available": False}, hints=[self.tool.fallback])
        prefix = body[:65536]
        try:
            rows,replaced = prefix.decode("utf-8").splitlines(),False
        except UnicodeDecodeError:
            rows,replaced = prefix.decode("utf-8","replace").splitlines(),True
        if code:
            rows = []
        lines = [s[:100] for s in rows[:5] if s.strip()]
        if code == 0 and record is not None:
            record.update(tool=self.tool.id, executable=Path(self.path).name, template=template,
                          partial=len(body)>65536 or replaced, lines=rows,preview_encoding="utf-8",
                          preview_replacement=replaced)
        return result("元数据读取完成" if code == 0 else "读取失败",
                      {"available": code == 0, "lines": lines}, hints=[self.tool.fallback])


class ToolRegistry:
    def __init__(self, workspace, *, runner=None, which=shutil.which, settings=None):
        self.settings = settings
        self.ws, self.runner, self.which = workspace, runner or Runner(), which

    def adapter(self, id):
        if id not in BY_ID:
            raise Fault("未知工具标识")
        tool = BY_ID[id]
        custom = self.ws.get("paths", id)
        if not custom and self.settings:
            custom = self.settings.shared.paths.get(id)
        found = custom or next((p for name in tool.names if (p := self.which(name))), None)
        if found and (not Path(found).is_absolute() or (custom and not self.valid_path(tool, found))):
            found = None
        return Adapter(tool, found, self.runner)

    def valid_path(self, tool, path):
        p = Path(path)
        if not p.is_absolute() or not p.is_file() or not os.access(p, os.X_OK):
            return False
        if p.name.removesuffix(".exe") not in tool.names or p.resolve().is_relative_to(self.ws.hub_root):
            return False
        with self.ws.lock:
            return not self.ws.db.execute("SELECT 1 FROM nodes WHERE path=?", (str(p.resolve()),)).fetchone()

    def set_path(self, id, path, scope="case"):
        if scope not in ("case", "global"):
            raise Fault("无效路径范围")
        if id not in BY_ID or (path and not self.valid_path(BY_ID[id], path)):
            raise Fault("请选择清单中对应的可执行文件，或留空恢复 PATH")
        if scope == "global":
            if not self.settings:
                raise Fault("全局设置未启用")
            with self.settings.shared.lock:
                self.settings.shared.store(paths={**self.settings.shared.paths, id: path})
        with self.ws.transaction():
            if scope == "case":
                self.ws.put("paths", id, path)
            self.ws.put("probes", id, None)
            self.ws.emit("TOOLS_CHANGED", {"id": id})
        return result("已更新案件工具路径", self.describe(id))

    def describe(self, id):
        adapter = self.adapter(id)
        cached = self.ws.get("probes", id)
        if cached and cached["path"] == adapter.path:
            return cached
        info = Adapter(adapter.tool, None, None).probe()
        if adapter.path:
            info.update(status="detected", path=adapter.path)
        return info

    def probe(self, id):
        info = self.adapter(id).probe()
        with self.ws.transaction():
            self.ws.put("probes", id, info)
            self.ws.emit("TOOLS_CHANGED", {"id": id, "status": info["status"]})
        return result("探测完成", info, hints=[] if info["status"] == "ready" else [info["fallback"]])

    def list(self, cursor=0, category=None):
        ids = [t.id for t in CATALOG if category is None or t.category == category]
        data = page((self.describe(id) for id in ids[cursor:]), cursor, budget=3250)
        data["native"] = NATIVE
        return result("本地工具清单", data)
