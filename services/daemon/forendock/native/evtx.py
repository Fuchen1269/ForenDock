"""Read checked EVTX records and resolve System/EventID from bounded, chunk-local BinXML."""
from __future__ import annotations

import struct
import zlib

from ..protocol import Fault
from .hive import filetime_utc
from .pcap import seconds

BLOCK = 4096
CHUNK = 65536
MAX_CHUNKS = 4096
MAX_RECORDS = 4096
MAX_SLOTS = 1024
WIDTHS = {3: 1, 4: 1, 5: 2, 6: 2, 7: 4, 8: 4, 9: 8, 10: 8, 11: 4, 12: 8, 13: 4,
          15: 16, 17: 8, 18: 16, 21: 4, 22: 8}


def number(raw, kind):
    if kind in (1, 2) and len(raw) <= 16:
        try:
            text = raw.decode("utf-16le" if kind == 1 else "ascii").removesuffix("\0")
        except UnicodeError as exc:
            raise Fault("EventID 编码无效") from exc
        if not text.isascii() or not text.isdigit():
            raise Fault("EventID 并非数字")
        value = int(text)
    elif kind in (4, 6, 8, 21) and len(raw) == WIDTHS[kind]:
        value = int.from_bytes(raw, "little")
    else:
        raise Fault("未知 EventID 类型或宽度")
    if value > 65535:
        raise Fault("EventID 超出 UInt16 范围")
    return value


class BinXML:
    """Never infer an event ID from a record number, attribute, payload text or fixed slot."""
    def __init__(self, chunk, pos, end):
        self.chunk, self.pos, self.end = chunk, pos, end

    def take(self, count):
        start = self.pos
        if count < 0 or start+count > self.end:
            raise Fault("BinXML 片段越界")
        self.pos += count
        return self.chunk[start:self.pos]

    def read(self, count):
        return int.from_bytes(self.take(count), "little")

    def name(self):
        # Names are interned inside a chunk. Only a definition immediately following the
        # reference occupies bytes in this stream. Older names live in previous tokens.
        offset = self.read(4)
        if not 512 <= offset <= self.pos or offset+8 > self.end:
            raise Fault("BinXML 名称引用越界")
        length, = struct.unpack_from("<H", self.chunk, offset+6)
        end = offset+8+length*2+2
        if (not 0 < length <= 512 or end > self.end or self.chunk[end-2:end] != b"\0\0"
                or offset < self.pos < end):
            raise Fault("BinXML 名称长度无效")
        if offset == self.pos:
            self.pos = end
        try:
            return self.chunk[offset+8:end-2].decode("utf-16le").rsplit(":", 1)[-1]
        except UnicodeError as exc:
            raise Fault("BinXML 名称编码无效") from exc

    def fragment(self):
        if self.chunk[self.pos:self.pos+1] == b"\x0f" and self.take(4) != b"\x0f\x01\x01\x00":
            raise Fault("未知 BinXML 片段版本")

    def selector(self, *, template=True):
        self.fragment()
        stack = []
        start_tag = False
        for _ in range(1024):
            tag = self.read(1)
            token = tag & ~0x40
            if token == 1:
                if start_tag or len(stack) >= 32:
                    raise Fault("BinXML 元素层级无效")
                if template:
                    self.take(2)  # dependency identifier
                if self.read(4) > self.end-self.pos:
                    raise Fault("BinXML 元素长度越界")
                stack.append(self.name())
                if tag & 0x40 and self.read(4) > self.end-self.pos:
                    raise Fault("BinXML 属性长度越界")
                start_tag = True
            elif token == 2 and start_tag:
                start_tag = False
            elif token in (3, 4) and stack and (token == 3) == start_tag:
                stack.pop()
                start_tag = False
            elif token == 6 and start_tag:
                self.name()
            elif token in (5, 13, 14):
                target = not start_tag and stack == ["Event", "System", "EventID"]
                if token == 5:
                    kind = self.read(1)
                    if kind in (1, 2):
                        size = self.read(2)*(2 if kind == 1 else 1)
                    elif kind in WIDTHS:
                        size = WIDTHS[kind]
                    else:
                        raise Fault("未知 BinXML 字面量类型")
                    offset = self.pos
                    raw = self.take(size)
                    if target:
                        return None, number(raw, kind), offset
                else:
                    slot, kind = self.read(2), self.read(1)
                    if target:
                        return slot, kind, None
            elif token == 0:
                break
            else:
                raise Fault("不支持的 BinXML 节点")
        raise Fault("未定位 System/EventID")

    def event_id(self, templates):
        self.fragment()
        if self.chunk[self.pos:self.pos+1] != b"\x0c":
            slot, value, offset = self.selector(template=False)
            if slot is not None:
                raise Fault("缺少 BinXML 替换表")
            return value, offset
        _, _, ident, ref = struct.unpack("<BBII", self.take(10))
        if ref == self.pos:
            self.take(20)  # next definition offset and GUID
            length = self.read(4)
            start = self.pos
            self.take(length)
            selector = BinXML(self.chunk, start, start+length).selector()
            templates[ref] = (ident, selector)
        elif ref in templates and templates[ref][0] == ident:
            selector = templates[ref][1]
        else:
            raise Fault("BinXML 模板引用未解析")
        slot, expected, value_pos = selector
        if slot is None:
            return expected, value_pos
        count = self.read(4)
        if not slot < count <= MAX_SLOTS:
            raise Fault("BinXML 替换槽数量异常")
        descriptors = self.take(4*count)
        for index, (size, kind, _) in enumerate(struct.iter_unpack("<HBB", descriptors)):
            offset = self.pos
            raw = self.take(size)
            if index == slot:
                if kind != expected:
                    raise Fault("EventID 替换槽类型不匹配")
                value, value_pos = number(raw, kind), offset
        return value, value_pos


def records(chunk, base, check, budget):
    if len(chunk) != CHUNK or chunk[:8] != b"ElfChnk\0":
        raise Fault("EVTX 块签名或大小无效")
    header, last, free, checksum = struct.unpack_from("<4I", chunk, 40)
    if header != 128 or not 512 <= free <= CHUNK or free % 8:
        raise Fault("EVTX 块头或可用区越界")
    if zlib.crc32(chunk[:120]+chunk[128:512]) != int.from_bytes(chunk[124:128], "little"):
        raise Fault("EVTX 块头 CRC32 校验失败")
    if zlib.crc32(chunk[512:free]) != checksum:
        raise Fault("EVTX 记录区 CRC32 校验失败")
    pos, previous, rows, templates = 512, 0, [], {}
    while pos < free:
        if not len(rows) % 64:
            check()
        if len(rows) == budget:
            return rows, base+pos
        if pos+32 > free:
            raise Fault("EVTX 记录头截断")
        magic, length, record_id, ticks = struct.unpack_from("<IIQQ", chunk, pos)
        end = pos+length
        if (magic != 0x2a2a or length < 32 or length % 8 or end > free
                or int.from_bytes(chunk[end-4:end], "little") != length):
            raise Fault("EVTX 记录签名、边界或尾部长度无效")
        stamp = filetime_utc(ticks)
        row = {"event_id": None, "record_id": str(record_id), "timestamp_utc": stamp,
               "epoch": seconds((ticks-116444736000000000)*100) if stamp else None,
               "filetime": str(ticks), "size": length}
        try:
            value, value_pos = BinXML(chunk, pos+24, end-4).event_id(templates)
            row.update(event_id=value, event_id_offset=base+value_pos)
        except Fault as exc:
            # Preserve verified framing and FILETIME even for an unsupported provider template.
            row["id_status"] = str(exc)
        rows.append(("windows_event", row, base+pos))
        previous, pos = pos, end
    if previous != last and (rows or last not in (0, 512)):
        raise Fault("EVTX 最后一条记录偏移不符")
    return rows, None


def parse(stream, size, check):
    header = stream.read(BLOCK)
    if len(header) != BLOCK or header[:8] != b"ElfFile\0":
        raise Fault("EVTX 文件头截断或签名无效")
    length, minor, major, block, count = struct.unpack_from("<I4H", header, 32)
    flags, checksum = struct.unpack_from("<II", header, 120)
    if length != 128 or major != 3 or block != BLOCK or BLOCK+count*CHUNK > size:
        raise Fault("EVTX 版本、头尺寸或块数量异常")
    if zlib.crc32(header[:120]) != checksum:
        raise Fault("EVTX 文件头 CRC32 校验失败")
    rows, rejected, reasons, scanned, resume = [], 0, [], 0, None
    for i in range(count):
        check()
        offset = BLOCK+i*CHUNK
        if i >= MAX_CHUNKS or len(rows) >= MAX_RECORDS:
            resume = offset
            break
        scanned += 1
        try:
            chunk_rows, resume = records(stream.read(CHUNK), offset, check, MAX_RECORDS-len(rows))
        except Fault as exc:
            rejected += 1
            if len(reasons) < 8:
                reasons.append({"offset": offset, "reason": str(exc)})
            continue
        rows.extend(chunk_rows)
        if resume:
            break
    if rejected and rejected == scanned:
        raise Fault(reasons[0]["reason"])
    unresolved = sum(row["event_id"] is None for _, row, _ in rows)
    summary = {"format": "EVTX", "version": f"{major}.{minor}", "dirty": bool(flags & 1),
               "chunks": count, "checked": scanned, "invalid_chunks": rejected, "errors": reasons,
               "records": len(rows), "unresolved": unresolved,
               "partial": bool(rejected or resume or unresolved), "next_offset": resume,
               "unused_bytes": size-BLOCK-count*CHUNK}
    return summary, rows
