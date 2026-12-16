"""Android sparse v1. Index chunk descriptors only, never expand a disk on the host."""
from __future__ import annotations

import struct
import zlib

from ..protocol import Fault
from .source import WINDOW
from .virtual import Mapped

HEADER = struct.Struct("<I4H4I")
CHUNK = struct.Struct("<HHII")
TYPES = {0xCAC1: "RAW", 0xCAC2: "FILL", 0xCAC3: "DONT_CARE", 0xCAC4: "CRC32"}
MAX_CHUNKS = 1_000_000
MAX_CHECKS = 4096


def header(head, size):
    """Validate declarations common to import triage and the whole-file scanner."""
    if len(head) < HEADER.size:
        raise Fault("Android Sparse 文件头截断")
    magic, major, minor, fsize, csize, block, blocks, count, crc = HEADER.unpack_from(head)
    if magic != 0xED26FF3A or major != 1:
        raise Fault("Android Sparse 魔数或主版本无效")
    if not HEADER.size <= fsize <= size or csize < CHUNK.size:
        raise Fault("Android Sparse 文件头或块头长度无效")
    if not 4096 <= block <= WINDOW or block % 4096 or not blocks:
        raise Fault("Android Sparse 逻辑块大小或块数无效")
    if not 1 <= count <= MAX_CHUNKS or fsize + count * csize > size:
        raise Fault("Android Sparse 块头数量超限或越过文件尾")
    return dict(major_version=major, minor_version=minor, file_hdr_sz=fsize, chunk_hdr_sz=csize,
                blk_sz=block, total_blks=blocks, total_chunks=count, image_checksum=crc,
                capacity=blocks * block)


class AndroidSparse(Mapped):
    def __init__(self, source):
        size = source.parts[0]["size"]
        info = header(source.read(0, 0, min(size, HEADER.size)), size)
        super().__init__(source, info["capacity"], "Android Sparse")
        pos, width = info["file_hdr_sz"], info["chunk_hdr_sz"]
        counts = dict.fromkeys(TYPES.values(), 0)
        checks = []
        for index in range(info["total_chunks"]):
            source.check()
            if pos + width > size:
                raise Fault(f"Android Sparse 块头截断，偏移 {pos}")
            code, _, blocks, total = CHUNK.unpack(self.read_part(pos, CHUNK.size))
            kind = TYPES.get(code)
            if kind is None:
                raise Fault(f"Android Sparse 未知块类型 {code:#x}，偏移 {pos}")
            length = blocks * info["blk_sz"]
            stored = length if kind == "RAW" else 0 if kind == "DONT_CARE" else 4
            if total != width + stored or pos + total > size:
                raise Fault(f"Android Sparse {kind} 块长度错误或截断，偏移 {pos}")
            if (kind == "CRC32") != (blocks == 0) or self.cursor + length > self.size:
                raise Fault(f"Android Sparse {kind} 逻辑块数无效或越界，偏移 {pos}")
            counts[kind] += 1
            payload = pos + width
            record = dict(chunk_index=index, chunk_offset=pos, chunk_type=kind)
            if kind == "RAW":
                self.add(length, payload, **record)
            elif kind == "FILL":
                self.add(length, payload, "fill", stored=4, **record)
            elif kind == "DONT_CARE":
                self.add(length, **record)
            else:
                if len(checks) >= MAX_CHECKS:
                    raise Fault("Android Sparse CRC32 声明数量超限")
                crc = int.from_bytes(self.read_part(payload, 4), "little")
                checks.append(dict(logical_end=self.cursor, physical=payload, declared=crc, **record))
            pos += total
        if pos != size or self.cursor != self.size:
            raise Fault("Android Sparse 物理尾部或逻辑块总数与声明不符")
        self.finish(**info, chunk_counts=counts, crc32_chunks=checks)

    def piece(self, offset, length):
        loc = self.locate(offset, length)
        at, n = loc["physical"], loc["length"]
        if loc["codec"] == "zero":
            return bytes(n)
        if loc["codec"] == "raw":
            return self.read_part(at, n)
        word = self.read_part(at, 4)
        shift = loc["inner"] % 4
        return ((word[shift:] + word[:shift]) * ((n + 3) // 4))[:n]

    def _verify_blocks(self):
        # CRC chunks cover the cumulative logical prefix, including DONT_CARE zeros.
        # End each read window at a checkpoint to share a single pass with SHA-256.
        start = crc = 0
        for check in self.meta["crc32_chunks"]:
            end = check["logical_end"]
            for data in self.blocks(start, end - start):
                crc = zlib.crc32(data, crc)
                yield data
            if crc != check["declared"]:
                raise Fault(f"Android Sparse CRC32 与逻辑前缀不符，声明偏移 {check['physical']}")
            start = end
        for data in self.blocks(start, self.size - start):
            crc = zlib.crc32(data, crc)
            yield data
        if self.meta["image_checksum"] not in (0, crc):
            raise Fault("Android Sparse 文件头 CRC32 与逻辑镜像不符")
        self.meta.update(logical_crc32=crc, verified_crc32_chunks=len(self.meta["crc32_chunks"]))
