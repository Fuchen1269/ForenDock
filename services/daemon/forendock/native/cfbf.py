"""Bounded MS-CFB v3/v4 reader for root-level streams in an immutable byte window."""
from __future__ import annotations

import struct

from ..protocol import Fault

MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
FREE, END, FAT, DIF = 0xffffffff, 0xfffffffe, 0xfffffffd, 0xfffffffc
MAX_BYTES = 64*1024**2
DIRECTORY = 2*1024**2
MAX_HOPS = 2*MAX_BYTES//64


class Compound:
    def __init__(self, raw, check):
        if not 512 <= len(raw) <= MAX_BYTES or raw[:8] != MAGIC:
            raise Fault("CFBF 文件大小或签名错误")
        self.raw, self.check = raw, check
        self.hops = 0
        self.version, order, shift, mini = struct.unpack_from("<4H", raw, 26)
        if (self.version, shift) not in ((3, 9), (4, 12)) or order != 0xfffe or mini != 6:
            raise Fault("CFBF 版本、端序或扇区大小不符")
        self.width = 1 << shift
        self.sectors = len(raw)//self.width-1
        if len(raw) % self.width or self.sectors < 2:
            raise Fault("CFBF 文件含截断扇区")
        dirs, count, first, _, cutoff, self.mini, self.nmini, ext, ne = struct.unpack_from("<9I", raw, 40)
        if cutoff != 4096 or dirs*self.width > DIRECTORY or (self.version == 3 and dirs):
            raise Fault("CFBF 目录或 MiniFAT 切换阈值无效")
        if not 1 <= count <= min(self.sectors, 2048) or ne > 32:
            raise Fault("CFBF FAT / DIFAT 数量超限")
        self.used, self.small_used = set(), set()
        numbers = list(struct.unpack_from("<109I", raw, 76))
        per = self.width//4
        for _ in range(ne):
            if ext in self.used:
                raise Fault("CFBF DIFAT 出现环路")
            self.used.add(ext)
            *slots, ext = struct.unpack(f"<{per}I", self.sector(ext))
            numbers.extend(slots)
        if ext not in ((END,) if ne else (END, FREE)):
            raise Fault("CFBF DIFAT 链未正确结束")
        sectors = [n for n in numbers if n != FREE]
        if len(sectors) != count or len(set(sectors)) != count or self.used.intersection(sectors):
            raise Fault("CFBF FAT 扇区数量不一致或存在重叠")
        self.fat = []
        for n in sectors:
            self.fat.extend(struct.unpack(f"<{per}I", self.sector(n)))
        if len(self.fat) < self.sectors or any(self.fat[n] != FAT for n in sectors) or any(
                self.fat[n] != DIF for n in self.used):
            raise Fault("CFBF FAT 未覆盖文件或元数据标记错误")
        self.used.update(sectors)
        chain = self._chain(first, self.fat, self.width, DIRECTORY, self.used,
                            dirs*self.width if self.version == 4 else None)
        directory = b"".join(self.sector(n) for n in chain)
        if not directory or directory[66] != 5:
            raise Fault("CFBF 缺少根存储目录")
        self.root = self._info(directory, 0)
        self.entries = {}
        self.small = None
        pending = [struct.unpack_from("<I", directory, 76)[0]]
        active = {0}
        while pending:
            check()
            idx = pending.pop()
            if idx == FREE:
                continue
            if idx in active or idx >= len(directory)//128:
                raise Fault("CFBF 目录树循环或越界")
            active.add(idx)
            pos = idx*128
            pending.extend(struct.unpack_from("<II", directory, pos+68))
            if directory[pos+66] != 2:
                continue
            length = struct.unpack_from("<H", directory, pos+64)[0]
            if not 4 <= length <= 64 or length % 2 or directory[pos+length-2:pos+length] != b"\0\0":
                raise Fault("CFBF 流名长度无效")
            try:
                name = directory[pos:pos+length-2].decode("utf-16le").casefold()
            except UnicodeError as exc:
                raise Fault("CFBF 流名编码异常") from exc
            if name in self.entries or "\0" in name:
                raise Fault("CFBF 流名重复或无效")
            self.entries[name] = self._info(directory, pos)

    def _info(self, data, pos):
        n, size = struct.unpack_from("<IQ", data, pos+116)
        return n, size & 0xffffffff if self.version == 3 else size

    def sector(self, n):
        if not 0 <= n < self.sectors:
            raise Fault("CFBF 扇区越界")
        at = (n+1)*self.width
        return self.raw[at:at+self.width]

    def _chain(self, n, table, unit, limit, used, size):
        if size is not None and not 0 <= size <= limit:
            raise Fault("CFBF 流超过读取预算")
        output, seen = [], set()
        maximum = ((size if size is not None else limit)+unit-1)//unit
        while n != END:
            self.hops += 1
            if self.hops > MAX_HOPS:
                raise Fault("CFBF 分配链累计读取预算耗尽")
            if n in seen or n in used:
                raise Fault("CFBF 分配链循环或扇区重用")
            if n >= len(table) or (unit != 64 and n >= self.sectors) or len(output) >= maximum:
                raise Fault("CFBF 分配链越界或长度超限")
            if not len(output) % 1024:
                self.check()
            seen.add(n)
            output.append(n)
            n = table[n]
        if size is not None and len(output) != maximum:
            raise Fault("CFBF 链提前结束")
        used.update(seen)
        return output

    def _small_table(self):
        if not self.nmini or self.nmini*self.width > 4*1024**2:
            raise Fault("CFBF MiniFAT 长度无效")
        chain = self._chain(self.mini, self.fat, self.width, 4*1024**2, self.used, self.nmini*self.width)
        table = []
        for sector in chain:
            table.extend(struct.unpack(f"<{self.width//4}I", self.sector(sector)))
        start, length = self.root
        self.root_sectors = self._chain(start, self.fat, self.width, MAX_BYTES, self.used, length)
        self.small = table

    def stream(self, name, limit):
        """Return source bytes and physical sector starts. Never confuse stream offsets with file offsets."""
        if name not in self.entries:
            raise Fault("CFBF 缺少关联流")
        start, size = self.entries[name]
        if not 0 < size <= limit:
            raise Fault("CFBF 流为空或超过预算")
        if size < 4096:
            if self.small is None:
                self._small_table()
            unit, offsets = 64, []
            for n in self._chain(start, self.small, unit, limit, self.small_used, size):
                if (n+1)*64 > self.root[1]:
                    raise Fault("CFBF 迷你扇区越过根流")
                idx, delta = divmod(n*64, self.width)
                offsets.append((self.root_sectors[idx]+1)*self.width+delta)
        else:
            unit = self.width
            offsets = [(n+1)*unit for n in self._chain(start, self.fat, unit, limit, self.used, size)]
        body = b"".join(self.raw[pos:pos+unit] for pos in offsets)[:size]

        def physical(index):
            sector, within = divmod(index, unit)
            if not 0 <= index < size:
                raise Fault("CFBF 流偏移越界")
            return offsets[sector]+within
        return body, physical
