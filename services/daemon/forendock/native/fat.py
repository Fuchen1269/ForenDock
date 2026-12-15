"""Bounded, read-only FAT directory walking. All offsets in results refer to the original image."""
from __future__ import annotations

import struct
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field

from ..protocol import Fault
from ..workspace import reader
from .headers import disk_summary, is_fat
from .members import Member, publish, verified_stream

AUTO_SIZE = 4*1024**2
TOTAL_SIZE = 32*1024**2
MAX_DIR_BYTES = 8*1024**2
MAX_ENTRIES = 2048
MAX_FILES = 128
MAX_CLUSTERS = 131072
MAX_DEPTH = 16
MAX_PARTITIONS = 128
EXTENDED = {"0x05", "0x0f", "0x85"}


class ClusterLimit(Exception):
    """Stop enumeration without mistaking an unfinished file for a complete member."""


def read_at(stream, start, size):
    stream.seek(start)
    raw = stream.read(size)
    if len(raw) != size:
        raise Fault("FAT 结构或成员截断")
    return raw


def long_name(slots, short):
    """A long name is usable only when its complete sequence belongs to this 8.3 entry."""
    checksum = 0
    for byte in short:
        checksum = (((checksum & 1) << 7) + (checksum >> 1) + byte) & 255
    if not slots or len(slots) > 20 or slots[0][0] != 0x40+len(slots):
        return None
    buf = bytearray()
    for i, slot in enumerate(reversed(slots), 1):
        if (slot[0] != (i | (0x40 if i == len(slots) else 0)) or slot[13] != checksum
                or slot[12] != 0 or slot[26:28] != b"\0\0"):
            return None
        buf.extend(slot[1:11]+slot[14:26]+slot[28:32])
    try:
        value, _, padding = buf.decode("utf-16le").partition("\0")
    except UnicodeError:
        return None
    if padding.strip("\uffff") or "\uffff" in value or len(value.encode("utf-16le")) > 510:
        return None
    return value or None


def short_name(entry, encoding="cp437"):
    raw = (b"\xe5"+entry[1:11]) if entry[0] == 5 else entry[:11]
    base = raw[:8].rstrip(b" ").decode(encoding)
    ext = raw[8:].rstrip(b" ").decode(encoding)
    if entry[12] & 8:
        base = base.lower()
    if entry[12] & 16:
        ext = ext.lower()
    return base+("."+ext if ext else "")


def name_details(entry, offsets):
    # FAT carries no OEM code page. Keep original bytes, mark the fallback and show a
    # separately labelled GBK alternative when the short alias is valid in both encodings.
    info = {"short_name_hex": entry[:11].hex(), "short_name_codepage": "cp437"}
    if offsets:
        info["long_name_offsets"] = offsets
    if entry[0] == 5 or not entry[:11].isascii():
        try:
            info["short_name_gbk"] = short_name(entry, "gbk")
        except UnicodeDecodeError:
            pass
    return info


@dataclass
class Walk:
    check: Callable[[], None]
    target: int | None = None
    members: list[Member] = field(default_factory=list)
    entries: list[dict] = field(default_factory=list)
    volumes: list[dict] = field(default_factory=list)
    data_bytes: int = 0
    dir_bytes: int = 0
    clusters: int = 0
    partial: bool = False

    def defer(self, reason, offset=None):
        self.partial = True
        info = self.volumes[-1]
        info["partial"] = True
        if reason not in info["reasons"]:
            info["reasons"].append(reason)
        if offset is not None:
            info.setdefault("limit_offset", offset)

    def select(self, item):
        if self.target is not None:
            if item["offset"] != self.target:
                return False
            if item["bytes"] > TOTAL_SIZE:
                raise Fault("磁盘成员超过按需提取上限 32 MiB")
            return True
        if (len(self.members) >= MAX_FILES or item["bytes"] > AUTO_SIZE or
                self.data_bytes+item["bytes"] > TOTAL_SIZE):
            item["on_demand"] = item["bytes"] <= TOTAL_SIZE
            item["reason"] = "超过自动提取预算" if item["on_demand"] else "超过按需提取上限 32 MiB"
            self.defer(item["reason"])
            return False
        return True


class Volume:
    def __init__(self, stream, partition, state):
        self.stream, self.state = stream, state
        self.number, self.start, self.length = partition
        boot = self.read(0, 512)
        bps, sectors, reserved, copies, entries, small, media, fat16 = struct.unpack_from("<HBHBHHBH", boot, 11)
        blocks, fat32, flags = struct.unpack_from("<IIH", boot, 32)
        total, fat = small or blocks, fat16 or fat32
        if (boot[510:512] != b"\x55\xaa" or bps not in (512, 1024, 2048, 4096) or
                sectors not in (1, 2, 4, 8, 16, 32, 64, 128) or not reserved or not fat or
                copies not in (1, 2) or total*bps > self.length):
            raise Fault("FAT 引导扇区参数无效")
        root_sectors = (entries*32+bps-1)//bps
        data_sector = reserved+fat*copies+root_sectors
        count = (total-data_sector)//sectors
        self.bits = 12 if count < 4085 else 16 if count < 65525 else 32
        if (not 1 <= count <= 0x0fffffee or (count+2)*self.bits > 8*fat*bps or
                (self.bits == 32 and (fat16 or entries)) or (self.bits != 32 and not (fat16 and entries))):
            raise Fault("FAT 簇数或分配表容量无效")
        self.end_cluster = count+1
        self.cluster_size = bps*sectors
        self.first_data = data_sector*bps
        self.root = (reserved+copies*fat)*bps
        self.root_len = entries*32
        self.root_cluster = struct.unpack_from("<I", boot, 44)[0] if self.bits == 32 else 0
        active = flags & 15 if self.bits == 32 and flags & 128 else 0
        if active >= copies:
            raise Fault("FAT 活动副本索引无效")
        self.fat = (reserved+active*fat)*bps
        self.fat_size = fat*bps
        if self.read(self.fat, 1)[0] != media:
            raise Fault("FAT 介质标志不一致")
        self.format = f"FAT{self.bits}"
        self.mask = 0x0fffffff if self.bits == 32 else (1 << self.bits)-1
        self.used = set()
        self.cache = {}
        state.volumes.append({"partition": self.number, "format": self.format, "offset": self.start,
                              "cluster_size": self.cluster_size, "clusters": count, "bytes": total*bps,
                              "partial": False, "reasons": []})

    def read(self, offset, size):
        if offset < 0 or size < 0 or offset+size > self.length:
            raise Fault("磁盘读取超出分区")
        return read_at(self.stream, self.start+offset, size)

    def next_cluster(self, cluster):
        pos = cluster*self.bits//8
        width = 4 if self.bits == 32 else 2
        block = pos//4096*4096
        if block not in self.cache:
            if len(self.cache) >= 128:
                self.cache.pop(next(iter(self.cache)))
            self.cache[block] = self.read(self.fat+block, min(4096+width, self.fat_size-block))
        value = int.from_bytes(self.cache[block][pos-block:pos-block+width], "little")
        if self.bits == 12 and cluster & 1:
            value >>= 4
        return value & self.mask

    def cluster_offset(self, cluster):
        if not 2 <= cluster <= self.end_cluster or cluster >= self.mask-15:
            raise Fault("FAT 数据簇越界或保留")
        return self.first_data + (cluster-2)*self.cluster_size

    def chain(self, cluster):
        while True:
            self.state.check()
            offset = self.cluster_offset(cluster)
            if cluster in self.used:
                raise Fault("FAT 簇链有环或交叉引用")
            if self.state.clusters >= MAX_CLUSTERS:
                reason = "FAT 遍历簇数达到上限"
                self.state.defer(reason, self.start+offset)
                raise ClusterLimit(reason)
            self.used.add(cluster)
            self.state.clusters += 1
            yield offset
            cluster = self.next_cluster(cluster)
            if cluster >= self.mask-7:
                return

    def file(self, item):
        size = item["bytes"]
        body = bytearray()
        extents = []
        if size or item["cluster"]:
            for offset in self.chain(item["cluster"]):
                length = min(self.cluster_size, size-len(body))
                if not length:
                    raise Fault("FAT 簇链长于声明文件长度")
                body.extend(self.read(offset, length))
                absolute = self.start+offset
                if extents and sum(extents[-1]) == absolute:
                    extents[-1][1] += length
                else:
                    extents.append([absolute, length])
        if len(body) != size:
            raise Fault("FAT 簇链短于声明文件长度")
        self.state.data_bytes += size
        details = {**item, "partition_offset": self.start, "cluster_size": self.cluster_size, "extents": extents}
        self.state.members.append(Member(item["path"], bytes(body), details))

    def dir_blocks(self, cluster):
        if cluster is None:
            yield self.root, self.root_len
        else:
            for offset in self.chain(cluster):
                yield offset, self.cluster_size

    def walk(self, parent=None, cluster=None, depth=0):
        if depth > MAX_DEPTH:
            raise Fault("FAT 目录递归层数超限")
        if parent is None:
            parent = f"p{self.number}"
            cluster = self.root_cluster if self.bits == 32 else None
        slots, locations, seen = [], [], set()
        done = False
        for offset, size in self.dir_blocks(cluster):
            self.state.check()
            if done:
                continue
            size_read = min(size, (MAX_DIR_BYTES-self.state.dir_bytes)//32*32)
            self.state.dir_bytes += size_read
            raw = self.read(offset, size_read)
            for i in range(0, len(raw), 32):
                if not i % 4096:
                    self.state.check()
                entry = raw[i:i+32]
                if entry[0] == 0:
                    done = True
                    break
                if entry[0] == 0xe5:
                    slots.clear()
                    locations.clear()
                    continue
                if entry[11] == 0x0f:
                    if entry[0] & 0x40:
                        slots.clear()
                        locations.clear()
                    if len(slots) < 21:
                        slots.append(entry)
                        locations.append(self.start+offset+i)
                    continue
                long = long_name(slots, entry[:11])
                invalid_lfn = bool(slots and not long)
                lfn_offsets = locations
                slots, locations = [], []
                if entry[11] & 8:
                    continue
                short = short_name(entry)
                if short in (".", "..") and not long:
                    continue
                name = long or short
                path = parent+"/"+name
                if (not name or name in (".", "..") or any(c in name for c in "/\\:")
                        or any(ord(c) < 32 for c in name) or len(path) > 1024 or name.casefold() in seen):
                    raise Fault("FAT 目录成员名称不安全或重复")
                seen.add(name.casefold())
                start, length = struct.unpack_from("<HI", entry, 26)
                if self.bits == 32:
                    start |= (struct.unpack_from("<H", entry, 20)[0] & 0xfff) << 16
                directory = bool(entry[11] & 16)
                fact = {"path": path, "partition": self.number, "format": self.format,
                        "directory": directory, "bytes": length, "cluster": start,
                        "offset": self.start+offset+i, "attributes": entry[11]}
                if start or directory or length:
                    fact["data_offset"] = self.start+self.cluster_offset(start)
                    if start in self.used:
                        raise Fault("FAT 簇链有环或交叉引用")
                if len(self.state.entries) >= MAX_ENTRIES:
                    self.state.defer("FAT 目录项数量达到上限", fact["offset"])
                    done = True
                    break
                if invalid_lfn:
                    fact["invalid_long_name"] = True
                if long:
                    fact["short_name"] = short
                # Keep display metadata separate so existing member proof records remain reusable.
                display = name_details(entry, lfn_offsets)
                self.state.entries.append(fact)
                if directory:
                    fact.update(display)
                    if depth >= MAX_DEPTH:
                        fact.update(partial=True, reason="FAT 目录递归层数达到上限")
                        self.state.defer(fact["reason"], fact["data_offset"])
                    else:
                        self.walk(path, start, depth+1)
                    continue
                if self.state.select(fact):
                    try:
                        self.file(fact)
                    except ClusterLimit as exc:
                        fact.update(display, reason=str(exc), on_demand=True)
                        raise
                fact.update(display)
            if not done and size_read < size:
                self.state.defer("FAT 目录读取字节数达到上限", self.start+offset+size_read)
                done = True


def logical_partitions(stream, container, sector, check):
    """An EBR volume is relative to that EBR, its link is relative to the extended partition."""
    base, last = container["start"], container["end"]
    current, limit = base, last
    seen, logical = set(), []
    while True:
        check()
        if current in seen or len(seen) >= MAX_PARTITIONS:
            raise Fault("EBR 链有环或数量超限")
        if not base <= current <= limit <= last:
            raise Fault("EBR 链超出扩展分区")
        seen.add(current)
        block = read_at(stream, current*sector, 512)
        if block[510:512] != b"\x55\xaa":
            raise Fault("EBR 分区表签名无效")
        link = volume = None
        for pos in range(446, 510, 16):
            status, code, rel, length = struct.unpack_from("<B3xB3xII", block, pos)
            if not code and not rel and not length:
                continue
            if status not in (0, 128) or not code or not length or not rel or code == 0xee:
                raise Fault("EBR 分区记录无效")
            kind = f"0x{code:02x}"
            if kind in EXTENDED:
                if link is not None or base+rel+length-1 > last:
                    raise Fault("EBR 后继指针重复或越界")
                link = base+rel, base+rel+length-1
            else:
                start = current+rel
                end = start+length-1
                if volume is not None or end > limit:
                    raise Fault("EBR 逻辑分区重复或越界")
                volume = {"index": 5+len(logical), "type": kind, "start": start, "end": end,
                          "offset": start*sector, "valid": True, "ebr_offset": current*sector,
                          "container": container["index"]}
        if volume is not None:
            logical.append(volume)
        if link is None:
            break
        current, limit = link
    # Never hand a filesystem reader an overlapping volume or a sector containing an EBR.
    ranges = [(n, n) for n in seen]+[(p["start"], p["end"]) for p in logical]
    previous = base-1
    for start, end in sorted(ranges):
        if start <= previous:
            raise Fault("EBR 与逻辑分区重叠")
        previous = end
    return logical


def partitions(stream, size, layout, check=lambda: None):
    parts = layout.get("partitions", [])
    sector = layout.get("sector_size", 512)
    if sector not in (512, 1024, 2048, 4096):
        raise Fault("扇区大小无效")
    if layout.get("warning"):
        raise Fault(layout["warning"])
    if layout.get("scheme") == "GPT":
        header = bytearray(read_at(stream, sector, sector))
        length, expected = struct.unpack_from("<II", header, 12)
        header[16:20] = bytes(4)
        first, last = struct.unpack_from("<QQ", header, 40)
        if (not 92 <= length <= sector or zlib.crc32(header[:length]) != expected or first > last
                or any(p["start"] < first or p["end"] > last for p in parts)):
            raise Fault("GPT 头部 CRC 或可用范围无效")
    elif any(p["type"] == "0xee" for p in parts):
        raise Fault("保护性 MBR 缺少有效 GPT")
    end = sector
    extended = None
    usable = []
    for part in sorted(parts, key=lambda p: p["start"]):
        check()
        if (not part["valid"] or part["offset"] < end or len(parts) > MAX_PARTITIONS
                or part["start"]*sector != part["offset"] or part["start"] > part["end"]
                or (part["end"]+1)*sector > size):
            raise Fault("分区重叠、越界或数量超限")
        end = (part["end"]+1)*sector
        if part["type"] in EXTENDED:
            if extended is not None:
                raise Fault("MBR 含多个扩展分区")
            extended = part
        else:
            usable.append(part)
    if extended is not None:
        logical = logical_partitions(stream, extended, sector, check)
        if len(usable)+len(logical) > MAX_PARTITIONS:
            raise Fault("MBR 与逻辑分区数量超限")
        layout["logical_partitions"] = logical
        usable.extend(logical)
    for part in sorted(usable, key=lambda p: p["start"]):
        yield part["index"], part["offset"], (part["end"]-part["start"]+1)*sector
    if not parts and size >= 512 and layout.get("scheme") != "GPT":
        yield 0, 0, size


def fat_volumes(stream, size, layout, check):
    candidates = []
    for partition in partitions(stream, size, layout, check):
        check()
        if is_fat(read_at(stream, partition[1], 512)):
            candidates.append(partition)
    return candidates


def scan(ws, node, check, target=None, layout=None):
    state = Walk(check, target)
    check()
    with reader(ws.resolve(node["uri"])) as stream:
        if layout is None:
            layout = disk_summary("raw", stream.read(65536), b"", node["size"])
        extended = any(p["type"] in EXTENDED for p in layout.get("partitions", []))
        candidates = [] if extended else fat_volumes(stream, node["size"], layout, check)
    if candidates or extended:
        inspected = dict(layout)
        with verified_stream(ws, node, check) as stream:
            if extended:
                candidates = fat_volumes(stream, node["size"], inspected, check)
            for partition in candidates:
                check()
                volume = Volume(stream, partition, state)
                try:
                    volume.walk()
                except ClusterLimit as exc:
                    if target is not None and not state.members:
                        raise Fault(str(exc)) from exc
        # The initial disk fact references layout. Do not expose EBR results until the
        # post-read SHA and file identity checks have succeeded.
        if extended:
            layout["logical_partitions"] = inspected["logical_partitions"]
    if target is not None and len(state.members) != 1:
        raise Fault("该偏移不对应可提取的 FAT 文件")
    return state


def analyze(ctx, layout):
    state = scan(ctx.ws, ctx.node, ctx.check, layout=layout)
    if not state.volumes:
        return
    children = publish(ctx.ws, ctx.node, "fat-member", state.members, ctx.check)
    outputs = {n["relative"]: n for n in children}
    ctx.members.extend(children)
    for info in state.volumes:
        ctx.add("computer", "filesystem", dict(info, deferred=info["partial"]), offset=info["offset"])
    for item in state.entries:
        if child := outputs.get(item["path"]):
            item.update(derived=child["uri"], sha256=child["sha256"])
        ctx.add("computer", "disk_entry", item, offset=item["offset"])
