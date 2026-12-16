"""Stream plain archive members into the case, retaining the exact container coordinates."""
from __future__ import annotations

import gzip
import hashlib
import shutil
import tarfile
import zipfile
import zlib
from collections import defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath

from ..dependencies import SQLITE_SIDECARS
from ..mobile.validity import withdraw
from ..protocol import Fault, encode
from ..workspace import reader
from .archives import Archive, LIMIT
from .members import verified_stream

# One accounting scope per outermost archive. Explicit continuation receives a fresh disk allowance.
AUTO_BYTES = 2 * 1024**3
MAX_DEPTH = 6
CHUNK = 256 * 1024
RESERVE = 128 * 1024**2
KINDS = ("zip", "apk", "tar", "gzip")
READ_ERRORS = (OSError, EOFError, zlib.error, zipfile.BadZipFile, tarfile.TarError, NotImplementedError)


@dataclass
class Budget:
    left: int
    entries: int = LIMIT
    written: int = 0


class Unreadable(Exception):
    pass


def available(ws):
    # Keep room for the case database, analysis indexes, journal and provenance.
    return max(0, (shutil.disk_usage(ws.derived).free-RESERVE)//2)


def selection(ws, node, index):
    ws.resolve(node["uri"])
    catalog = ws.get("coverage", node["uri"], {})
    entries = catalog.get("members", ())
    if node["kind"] not in KINDS or type(index) is not int or index < 1 or index > len(entries):
        raise Fault("请选择已登记归档目录中的有效成员序号")
    selected = entries[index-1]
    if not selected.get("extractable") or selected["entry"] != index:
        raise Fault("无法单独提取这个目录项，请复核格式、路径及预算")
    return entries


def continuation(ws, node, index, check):
    old = selection(ws, node, index)
    path = old[index-1]["path"]
    base = path.rsplit("-", 1)[0] if path.endswith(SQLITE_SIDECARS) else path
    related = {base+s for s in ("", *SQLITE_SIDECARS)}
    target = {r["entry"] for r in old if r.get("extractable") and r["path"] in related}
    work = Expansion(ws, node, check, selected=target, old=old)
    with ws.transaction():
        work.scan(node["kind"])
        if len(old) != len(work.archive.inventory):
            raise Fault("归档目录已改变，请重新导入")
        chosen = work.archive.inventory[index-1]
        if not chosen.get("child_uri"):
            raise Fault(chosen["reason"])
        children = work.children()
        if not any(n["uri"] == chosen["child_uri"] for n in children):
            raise Fault("缺少可核对的同组数据库输入，拒绝发布孤立快照")
        ws.put("coverage", node["uri"], work.coverage)
        ws.put("coverage_meta", "version", ws.get("coverage_meta", "version", 0)+1)
        return chosen["child_uri"], children, work.budget


class Expansion:
    def __init__(self, ws, node, check, *, budget=None, depth=0, selected=None, old=None):
        self.ws, self.node, self.check = ws, node, check
        self.depth = depth
        self.selected, self.old = selected, old
        self.budget = budget or Budget(min(available(ws), AUTO_BYTES) if selected is None else available(ws))
        self.archive = Archive(self.extract)
        self.coverage = {"members": self.archive.inventory, "catalog_complete": False, "depth": depth}
        self.outputs = {}

    def extract(self, row, opener):
        self.check()
        entry, name = row["entry"], row["path"]
        if self.old:
            previous = self.old[entry-1]
            if (previous["path"], previous["offset"]) != (name, row["offset"]):
                raise Fault("成员位置与登记目录不符")
            if entry not in self.selected:
                row.update(previous)
                if uri := row.get("child_uri"):
                    self.ws.resolve(uri)
                    self.outputs[entry] = self.ws.node(uri)
                return None
        row.update(extractable=True, depth=self.depth+1)
        size = row["size"]
        if self.depth >= MAX_DEPTH:
            row.update(state="PARTIAL", reason="达到单次嵌套深度，可从此层继续")
            return None
        if self.budget.entries <= 0 or (size is not None and size > self.budget.left):
            row.update(state="PARTIAL", reason="本次展开字节或成员预算不足，可单独继续")
            return None
        namespace = hashlib.sha256(encode(["archive-member", entry, name])).hexdigest()[:32]
        leaf = PurePosixPath(name).name
        if len(leaf.encode()) > 180:
            leaf = "member-" + namespace
        details = {k: row[k] for k in ("entry", "offset", "data_offset", "compressed_bytes",
                                       "method", "crc32", "flags") if k in row}
        details.update(operation="archive-member", member=name, container=self.node["kind"])
        self.budget.entries -= 1

        def write(out):
            crc, count = 0, 0
            try:
                with opener() as src:
                    while True:
                        self.check()
                        block = src.read(min(CHUNK, self.budget.left+1))
                        if not block:
                            break
                        count += len(block)
                        if (len(block) > self.budget.left or (size is not None and count > size)
                                or (size is None and count > max(65536, self.node["size"]*200))):
                            raise Unreadable("展开量超过预算或声明长度")
                        crc = zlib.crc32(block, crc)
                        out.write(block)
                        self.budget.left -= len(block)
                        self.budget.written += len(block)
                        row["read"] = count
            except READ_ERRORS as exc:
                raise Unreadable(f"成员读取失败 ({type(exc).__name__})") from exc
            if size is not None and count != size:
                raise Unreadable("成员长度不符")
            if "crc32" in row and row["crc32"] != f"{crc:08x}":
                raise Unreadable("成员 CRC-32 校验失败")
            row["size"] = details["bytes"] = count
            details["content_crc32"] = f"{crc:08x}"

        try:
            child = self.ws.derive(self.node["uri"], leaf, write, None, metadata=details,
                                   namespace=namespace, relative=name)
        except Unreadable as exc:
            row.update(state="FAILED", reason=str(exc))
            return None
        row.update(child_uri=child["uri"], child_kind=child["kind"], sha256=child["sha256"],
                   state="PENDING", reason="已校验并登记，待内容解析")
        self.outputs[entry] = child
        return lambda: reader(self.ws.resolve(child["uri"]))

    def scan(self, kind):
        arc = self.archive
        with verified_stream(self.ws, self.node, self.check) as stream:
            if kind == "gzip":
                name = PurePosixPath(self.node["relative"]).name
                if name.lower().endswith(".gz"):
                    name = name[:-3]
                elif name.lower().endswith(".tgz"):
                    name = name[:-4]+".tar"
                else:
                    name = "payload"
                if arc.record(name or "payload", True, None):
                    row = arc.inventory[-1]
                    row.update(compressed_bytes=self.node["size"], method="gzip")
                    self.extract(row, lambda: gzip.GzipFile(fileobj=stream, mode="rb"))
            else:
                try:
                    arc.scan(stream, kind)
                except (tarfile.TarError, EOFError, zipfile.BadZipFile, UnicodeError) as exc:
                    arc.warn(f"目录不完整 ({type(exc).__name__})")
            self.check()
        grouped = defaultdict(list)
        for item in arc.inventory:
            if item.get("child_uri"):
                item["read"] = item["size"]
            grouped[item["path"]].append(item)
        for entries in grouped.values():
            if len(entries) > 1:
                for row in entries:
                    if row.get("child_uri"):
                        row.update(duplicate_path=True, state="REVIEW", reason="相同逻辑路径，按目录序号分别保留")
        self.grouped = grouped
        self.coverage.update(catalog_complete=not arc.data["warnings"], expanded=sum(
            n["size"] for n in self.outputs.values()), remaining_bytes=self.budget.left,
            remaining_entries=self.budget.entries, complete_limit=MAX_DEPTH, warnings=arc.data["warnings"])
        return arc.data

    def children(self):
        children = []
        for child in self.outputs.values():
            if child["kind"] == "sqlite":
                name = child["relative"]
                sides = [i for s in SQLITE_SIDECARS for i in self.grouped[name+s]]
                if (any(not s.get("child_uri") or s.get("duplicate_path") for s in sides)
                        or (sides and len(self.grouped[name]) != 1)):
                    withdraw(self.ws, child["uri"], "归档内数据库伴随件缺失、不可读或重名，无法确认当前视图", "REVIEW")
                    continue
            children.append(child)
        return children


def analyze(ctx, uri, kind):
    node = ctx.ws.node(uri)
    work = Expansion(ctx.ws, node, ctx.check, budget=getattr(ctx, "archive_budget", None),
                     depth=getattr(ctx, "archive_depth", 0))
    ctx.archive_budget = work.budget
    ctx.coverage = work.coverage
    with ctx.ws.transaction():
        data = work.scan(kind)
        ctx.members.extend(work.children())
    return data
