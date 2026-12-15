"""Bounded, read-only FAT directory walking. All offsets in results refer to the original image."""
from __future__ import annotations

import struct
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field

from ..protocol import Fault
from ..workspace import reader
from .headers import disk_summary
from .members import Member, publish, verified_stream

AUTO_SIZE = 4*1024**2
TOTAL_SIZE = 32*1024**2
MAX_DIR_BYTES = 8*1024**2
MAX_ENTRIES = 2048
MAX_FILES = 128
MAX_CLUSTERS = 131072
MAX_DEPTH = 16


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


def short_name(entry):
    raw = (b"\xe5"+entry[1:11]) if entry[0] == 5 else entry[:11]
    base = raw[:8].rstrip(b" ").decode("cp437")
    ext = raw[8:].rstrip(b" ").decode("cp437")
    if entry[12] & 8:
        base = base.lower()
    if entry[12] & 16:
        ext = ext.lower()
    return base+("."+ext if ext else "")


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
            item["reason"] = "超过自动提取预算"
            self.partial = True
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
                              "cluster_size": self.cluster_size, "clusters": count, "bytes": total*bps})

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
            self.used.add(cluster)
            self.state.clusters += 1
            if self.state.clusters > MAX_CLUSTERS:
                raise Fault("FAT 遍历簇数超限")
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
        slots, seen = [], set()
        done = False
        for offset, size in self.dir_blocks(cluster):
            self.state.dir_bytes += size
            if self.state.dir_bytes > MAX_DIR_BYTES:
                raise Fault("FAT 目录读取超限")
            if done:
                continue
            raw = self.read(offset, size)
            for i in range(0, len(raw), 32):
                entry = raw[i:i+32]
                if entry[0] == 0:
                    done = True
                    break
                if entry[0] == 0xe5:
                    slots.clear()
                    continue
                if entry[11] == 0x0f:
                    if entry[0] & 0x40:
                        slots.clear()
                    if len(slots) < 21:
                        slots.append(entry)
                    continue
                long = long_name(slots, entry[:11])
                invalid_lfn = bool(slots and not long)
                slots.clear()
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
                if len(self.state.entries) >= MAX_ENTRIES:
                    raise Fault("FAT 目录项数量超过读取预算")
                start, length = struct.unpack_from("<HI", entry, 26)
                if self.bits == 32:
                    start |= (struct.unpack_from("<H", entry, 20)[0] & 0xfff) << 16
                directory = bool(entry[11] & 16)
                fact = {"path": path, "partition": self.number, "format": self.format,
                        "directory": directory, "bytes": length, "cluster": start,
                        "offset": self.start+offset+i, "attributes": entry[11]}
                if start or directory or length:
                    fact["data_offset"] = self.start+self.cluster_offset(start)
                if invalid_lfn:
                    fact["invalid_long_name"] = True
                if long:
                    fact["short_name"] = short
                self.state.entries.append(fact)
                if directory:
                    self.walk(path, start, depth+1)
                elif self.state.select(fact):
                    self.file(fact)


def partitions(stream, size, layout):
    parts = layout.get("partitions", [])
    sector = layout.get("sector_size", 512)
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
    for part in sorted(parts, key=lambda p: p["start"]):
        if not part["valid"] or part["offset"] < end or len(parts) > 128:
            raise Fault("分区重叠、越界或数量超限")
        end = (part["end"]+1)*sector
        yield part["index"], part["offset"], end-part["offset"]
    if not parts and size >= 512 and layout.get("scheme") != "GPT":
        yield 0, 0, size


def is_fat(boot):
    return (boot[510:512] == b"\x55\xaa" and boot[:1] in (b"\xeb", b"\xe9") and
            boot[3:11] not in (b"EXFAT   ", b"NTFS    ", b"-FVE-FS-") and
            (boot[54:57] == b"FAT" or boot[82:85] == b"FAT" or
             (boot[16] in (1, 2) and boot[11:13] in (b"\0\2", b"\0\4", b"\0\10", b"\0\20"))))


def scan(ws, node, check, target=None, layout=None):
    state = Walk(check, target)
    check()
    with reader(ws.resolve(node["uri"])) as stream:
        if node["size"] >= 512 and is_fat(read_at(stream, 0, 512)):
            layout = {"partitions": []}
        if layout is None:
            stream.seek(0)
            layout = disk_summary("raw", stream.read(65536), b"", node["size"])
        candidates = []
        for partition in partitions(stream, node["size"], layout):
            check()
            boot = read_at(stream, partition[1], 512)
            if is_fat(boot):
                candidates.append(partition)
    if candidates:
        with verified_stream(ws, node, check) as stream:
            for partition in candidates:
                Volume(stream, partition, state).walk()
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
        ctx.add("computer", "filesystem", dict(info, deferred=state.partial), offset=info["offset"])
    for item in state.entries:
        if child := outputs.get(item["path"]):
            item.update(derived=child["uri"], sha256=child["sha256"])
        ctx.add("computer", "disk_entry", item, offset=item["offset"])
