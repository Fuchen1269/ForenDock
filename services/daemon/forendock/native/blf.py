"""Read bounded Vector BLF recordings. Offsets refer to evidence, never inflated bytes."""
from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from typing import BinaryIO, Callable, Iterator

from ..protocol import Fault

FILE = struct.Struct("<4sI8BQQII8H8H")
OBJECT = struct.Struct("<4sHHII")
CONTAINER = struct.Struct("<H6xI4x")
CAN = struct.Struct("<HBBI8s")
CAN_MESSAGE, LOG_CONTAINER, CAN_MESSAGE2 = 1, 10, 86

MAX_FILE = 256 * 1024**2
MAX_CONTAINERS = 4096
MAX_CONTAINER = 8 * 1024**2
MAX_OBJECT = 4 * 1024**2
MAX_EXPANDED = 128 * 1024**2
MAX_RATIO = 256
MAX_OBJECTS = 500_000


@dataclass(frozen=True)
class Record:
    timestamp_ns: int
    channel: int
    identifier: int
    payload: bytes
    offset: int
    fields: dict


def _header(raw, *, outer=False):
    if len(raw) < OBJECT.size:
        raise Fault("BLF 对象头截断")
    magic, header, version, length, kind = OBJECT.unpack_from(raw)
    limit = MAX_CONTAINER + 32 if outer and kind == LOG_CONTAINER else MAX_OBJECT
    if magic != b"LOBJ" or not OBJECT.size <= header <= length <= limit:
        raise Fault("BLF 对象签名、头长或边界无效")
    return header, version, length, kind


def _inflate(payload, expected):
    if expected > len(payload) * MAX_RATIO:
        raise Fault("BLF 容器解压膨胀比超限")
    try:
        inflater = zlib.decompressobj()
        data = inflater.decompress(payload, expected + 1)
    except zlib.error as exc:
        raise Fault("BLF 容器 zlib 校验失败") from exc
    if (len(data) != expected or not inflater.eof or inflater.unused_data
            or inflater.unconsumed_tail):
        raise Fault("BLF 容器截断、长度不符或存在额外压缩流")
    return data


class Parser:
    """Iterate once. Containers may end at any byte of an inner object, including its magic."""

    def __init__(self, stream: BinaryIO, size: int, check: Callable[[], None]):
        if not FILE.size <= size <= MAX_FILE:
            raise Fault("BLF 文件截断或超过 256 MiB，请分段处理")
        self.stream, self.size, self.check = stream, size, check
        self.stats = {"format": "BLF", "containers": 0, "zlib_containers": 0,
                      "objects": 0, "expanded_bytes": 0, "unsupported_objects": 0,
                      "remote_frames": 0, "split_objects": 0}
        self.number = 0
        self.pending = bytearray()
        self.pending_size = OBJECT.size
        self.origin = None
        self.padding = 0

    def _container(self, body: bytes, header: int):
        if header not in (16, 32) or len(body) < CONTAINER.size:
            raise Fault("BLF 容器头无效")
        method, length = CONTAINER.unpack_from(body)
        stats = self.stats
        stats["containers"] += 1
        stats["expanded_bytes"] += length
        if (stats["containers"] > MAX_CONTAINERS or length > MAX_CONTAINER
                or stats["expanded_bytes"] > MAX_EXPANDED):
            raise Fault("BLF 容器数量或展开大小超限")
        data = memoryview(body)[CONTAINER.size:]
        if method == 0:
            if len(data) != length:
                raise Fault("BLF 未压缩容器长度不符")
            return data, False
        if method == 2:
            stats["zlib_containers"] += 1
            return memoryview(_inflate(data, length)), True
        raise Fault("BLF 容器压缩方法暂不支持")

    def _record(self, obj, offset, location):
        stats = self.stats
        stats["objects"] += 1
        if stats["objects"] > MAX_OBJECTS:
            raise Fault("BLF 对象数超过 50 万，请分段处理")
        if stats["objects"] % 1000 == 0:
            self.check()
        header, version, length, kind = _header(obj)
        if kind == LOG_CONTAINER:
            raise Fault("BLF 不允许嵌套日志容器")
        if kind not in (CAN_MESSAGE, CAN_MESSAGE2):
            stats["unsupported_objects"] += 1
            return None
        if (version not in (1, 2) or header < (32 if version == 1 else 40)
                or length - header < CAN.size):
            raise Fault("BLF CAN 对象版本或数据长度无效")
        units, ticks = struct.unpack_from("<I4xQ", obj, OBJECT.size)
        scale = {1: 10_000, 2: 1}.get(units & 3)
        if scale is None:
            raise Fault("BLF CAN 时间单位无效")
        ns = ticks * scale
        channel, flags, dlc, ident, payload = CAN.unpack_from(obj, header)
        extended = bool(ident & 0x80000000)
        identifier = ident & 0x7fffffff
        if dlc > 8 or identifier > (0x1fffffff if extended else 0x7ff):
            raise Fault("BLF CAN 帧 DLC 或标识超出范围")
        self.number += 1
        # A remote transmission request has no data. Its padding must never trigger EDR.
        if flags & 0x80:
            stats["remote_frames"] += 1
            return None
        fields = {"frame": self.number, "payload_hex": payload[:dlc].hex(),
                  "timestamp_ns": str(ns), "time_base_ns": scale,
                  "object_type": kind, "extended": extended, "dlc": dlc, "flags": flags,
                  "direction": "Tx" if flags & 1 else "Rx", **location}
        return Record(ns, channel, identifier, payload[:dlc], offset, fields)

    def _feed(self, data: memoryview, container: int, compressed: bool):
        """Retain at most one partial object, even across many short containers."""
        cursor = 0
        while cursor < len(data):
            if not self.pending:
                if self.padding and data[cursor] == 0:
                    self.padding -= 1
                    cursor += 1
                    continue
                self.padding = 0
                self.origin = container, compressed, cursor
            n = min(self.pending_size - len(self.pending), len(data) - cursor)
            self.pending.extend(data[cursor:cursor+n])
            cursor += n
            if len(self.pending) < self.pending_size:
                return
            if self.pending_size == OBJECT.size:
                self.pending_size = _header(self.pending)[2]
                if len(self.pending) < self.pending_size:
                    continue
            start, packed, inner = self.origin
            location = {"container_offset": start, "uncompressed_offset": inner, "compressed": packed}
            if start != container:
                self.stats["split_objects"] += 1
                location["end_container_offset"] = container
            # Compressed data has no one-to-one address in the original file.
            physical = start if packed else start + OBJECT.size + CONTAINER.size + inner
            result = self._record(self.pending, physical, location)
            self.padding = 3 if self.pending_size % 4 else 0
            self.pending.clear()
            self.pending_size = OBJECT.size
            if result:
                yield result

    def __iter__(self) -> Iterator[Record]:
        self.check()
        head = self.stream.read(FILE.size)
        if len(head) != FILE.size:
            raise Fault("BLF 文件头截断")
        values = FILE.unpack(head)
        magic, position = values[:2]
        if magic != b"LOGG" or not FILE.size <= position <= min(65536, self.size):
            raise Fault("BLF 文件签名或头长无效")
        if values[10] not in (0, self.size):
            raise Fault("BLF 文件声明大小与检材不符")
        self.stats.update(declared_objects=values[12], start_systemtime=list(values[14:22]),
                          end_systemtime=list(values[22:30]))
        self.stream.seek(position)
        padding = 0
        while position < self.size:
            self.check()
            raw = self.stream.read(OBJECT.size)
            # Producers use either length % 4 or (-length) % 4 zero padding.
            skip = len(raw) - len(raw.lstrip(b"\0"))
            if skip:
                if skip > padding:
                    raise Fault("BLF 对象间填充越界")
                position += skip
                if position == self.size:
                    break
                raw = raw[skip:] + self.stream.read(skip)
            header, _, length, kind = _header(raw, outer=True)
            if position + length > self.size:
                raise Fault("BLF 对象越过文件末尾")
            body = self.stream.read(length - OBJECT.size)
            if len(body) != length - OBJECT.size:
                raise Fault("BLF 对象内容截断")
            if kind == LOG_CONTAINER:
                data, packed = self._container(body, header)
                yield from self._feed(data, position, packed)
            elif record := self._record(raw + body, position, {}):
                yield record
            position += length
            padding = 3 if length % 4 else 0
        if self.pending:
            raise Fault("BLF 跨容器对象截断")
