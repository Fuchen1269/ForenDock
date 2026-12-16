"""Bounded USN_RECORD_V2/V3 reader for an NTFS $J stream, in logical stream order."""
from __future__ import annotations

import errno
import os
import struct

from ..protocol import Fault, encode
from .hive import filetime_utc
from .pcap import seconds

PAGE = 4096
MAX_RECORDS = 4096
MAX_READ = 64 * 1024**2
MAX_OUTPUT = 8 * 1024**2
MAX_ISSUES = 64
MAX_RUNS = 65536
REASONS = {
    0x1: "DATA_OVERWRITE", 0x2: "DATA_EXTEND", 0x4: "DATA_TRUNCATION",
    0x10: "NAMED_DATA_OVERWRITE", 0x20: "NAMED_DATA_EXTEND", 0x40: "NAMED_DATA_TRUNCATION",
    0x100: "FILE_CREATE", 0x200: "FILE_DELETE", 0x400: "EA_CHANGE", 0x800: "SECURITY_CHANGE",
    0x1000: "RENAME_OLD_NAME", 0x2000: "RENAME_NEW_NAME", 0x4000: "INDEXABLE_CHANGE",
    0x8000: "BASIC_INFO_CHANGE", 0x10000: "HARD_LINK_CHANGE", 0x20000: "COMPRESSION_CHANGE",
    0x40000: "ENCRYPTION_CHANGE", 0x80000: "OBJECT_ID_CHANGE", 0x100000: "REPARSE_POINT_CHANGE",
    0x200000: "STREAM_CHANGE", 0x400000: "TRANSACTED_CHANGE", 0x800000: "INTEGRITY_CHANGE",
    0x1000000: "DESIRED_STORAGE_CLASS_CHANGE", 0x80000000: "CLOSE",
}


def _reference(raw):
    # Only the low 64 bits have the NTFS record/sequence interpretation.
    # Preserve the complete, opaque FILE_ID_128 in on-disk byte order.
    low = int.from_bytes(raw[:8], "little")
    return dict(record=low & ((1 << 48)-1), sequence=low >> 48, raw_hex=raw.hex())


class Invalid(ValueError):
    """The first suspect field relative to this record, not to its containing page."""

    def __init__(self, offset, message):
        super().__init__(message)
        self.offset = offset


def _record(buf, start):
    remaining = len(buf)-start
    if remaining < 8:
        raise Invalid(0, "USN 记录头截断")
    length, major, minor = struct.unpack_from("<IHH", buf, start)
    if major not in (2, 3):
        raise Invalid(4, f"不支持 USN MajorVersion {major}")
    width = 8 if major == 2 else 16
    header = 44 + 2*width
    if length % 8 or length < header or length > remaining:
        raise Invalid(0, "USN RecordLength 未对齐、过短或越过页、已分配范围或文件尾")
    rec = buf[start:start+length]
    usn, ticks, mask, source, security, attributes, size, offset = struct.unpack_from(
        "<qQ4IHH", rec, 8+2*width)
    if offset < header or offset % 2 or offset >= length:
        raise Invalid(header-2, "USN FileNameOffset 越界或未对齐")
    if not 0 < size <= 510 or size % 2 or offset+size > length:
        raise Invalid(header-4, "USN FileNameLength 越界或未对齐")
    try:
        name = rec[offset:offset+size].decode("utf-16le")
    except UnicodeError as exc:
        raise Invalid(offset+exc.start, "USN 文件名不是有效的 UTF-16LE") from exc
    if "\0" in name:
        raise Invalid(offset, "USN 文件名含空字符")
    utc = filetime_utc(ticks)
    return dict(filename=name, usn=usn, timestamp_utc=utc,
                epoch=seconds((ticks-116444736000000000)*100) if utc else None,
                reason_mask=mask, reasons=[label for bit, label in REASONS.items() if mask & bit],
                file_ref=_reference(rec[8:8+width]), parent_ref=_reference(rec[8+width:8+2*width]),
                file_attributes=attributes, filetime=str(ticks), source_info=source, security_id=security,
                major_version=major, minor_version=minor, record_length=length,
                filename_offset=offset, filename_length=size)


def _file_runs(stream, size):
    """Use the registered descriptor only. Filesystems without SEEK_DATA get the same read cap."""
    pos = 0
    while pos < size and hasattr(os, "SEEK_DATA") and hasattr(os, "SEEK_HOLE"):
        try:
            start = stream.seek(pos, os.SEEK_DATA)
        except (OSError, ValueError) as exc:
            if getattr(exc, "errno", None) == errno.ENXIO:
                yield None, size-pos
                return
            break
        try:
            end = stream.seek(start, os.SEEK_HOLE)
        except (OSError, ValueError):
            break
        if not pos <= start < end <= size:
            break
        if start > pos:
            yield None, start-pos
        yield start, end-start
        pos = end
    if pos < size:
        yield pos, size-pos


def _pages(read, runs, size, check, stats):
    """Gather a page across physical fragments but never bridge a sparse hole."""
    pos, buf, spans = 0, bytearray(), []
    for i, (at, count) in enumerate(runs):
        check()
        if i >= MAX_RUNS:
            raise Fault("USN 映射段数超过预算")
        if count <= 0 or pos+count > size or at is not None and at < 0:
            raise Fault("USN 映射越过逻辑流范围")
        if at is None:
            if buf:
                yield pos-len(buf), buf, spans
                buf, spans = bytearray(), []
            stats["sparse_bytes"] += count
            pos += count
            yield pos, b"", ()  # Advance the last confirmed boundary without a read.
            continue
        while count:
            check()
            take = min(count, PAGE-pos % PAGE)
            if stats["read_bytes"]+take > MAX_READ:
                raise Fault("USN 已分配字节读取超过预算")
            data = read(at, take)
            if len(data) != take:
                raise Fault("USN 已分配区域截断")
            spans.append((len(buf), at, take))
            buf.extend(data)
            pos, at, count = pos+take, at+take, count-take
            stats["read_bytes"] += take
            if pos % PAGE == 0:
                yield pos-len(buf), buf, spans
                buf, spans = bytearray(), []
    if buf:
        yield pos-len(buf), buf, spans
    if pos != size:
        raise Fault("USN 映射短于逻辑流长度")


def _locate(spans, start, length, locate):
    if not locate:
        return {}
    mapping = []
    for relative, source, count in spans:
        left = max(start, relative)
        n = min(start+length, relative+count)-left
        at = source+left-relative
        while n > 0:
            loc = locate(at, n)
            if not 0 < loc["length"] <= n or len(mapping) >= 128:
                raise Fault("USN 记录物理来源分段过多或长度无效")
            mapping.append(dict(image_offset=at, **loc))
            at += loc["length"]
            n -= loc["length"]
    # For compressed images physical is the encoded block. Keep codec and inner/within.
    first = mapping[0]
    return dict(image_offset=first["image_offset"], physical_offset=first.get("physical"), spans=mapping)


def scan(read, runs, size, check, *, locate=None):
    """Scan verified extents. Unread ranges are half-open offsets in the $J stream."""
    rows, issues = [], []
    summary = dict(format="$UsnJrnl:$J", bytes=size, sparse_bytes=0, read_bytes=0, issues=issues)
    consumed = cost = 0
    try:
        for base, buf, spans in _pages(read, runs, size, check, summary):
            consumed = base
            start = 0
            if buf.count(0) == len(buf):
                consumed += len(buf)
                continue
            while start < len(buf):
                if not any(buf[start:start+8]):
                    start += 8
                    continue
                check()
                consumed = base+start
                if len(rows) >= MAX_RECORDS:
                    raise Fault("USN 记录数超过预算")
                try:
                    if consumed % 8:
                        raise Invalid(0, "USN 记录起点未对齐")
                    row = _record(buf, start)
                except Invalid as exc:
                    if len(issues) >= MAX_ISSUES:
                        raise Fault("USN 损坏页数超过预算") from exc
                    issue = dict(reason=str(exc), offset=consumed, error_offset=consumed+exc.offset,
                                 unread_start=consumed, unread_end=base+len(buf))
                    issue.update(_locate(spans, start, 1, locate) if locate else dict(physical_offset=consumed))
                    issues.append(issue)
                    break  # Never resynchronize on bytes inside a damaged record.
                row.update(logical_offset=consumed, physical_offset=consumed)
                row.update(_locate(spans, start, row["record_length"], locate))
                cost += len(encode(row))
                if cost > MAX_OUTPUT:
                    raise Fault("USN 序列化结果超过预算")
                rows.append(("usn_record", row, consumed))
                start += row["record_length"]
            consumed = base+len(buf)
    except Fault as exc:
        issues.append(dict(reason=str(exc), offset=consumed, unread_start=consumed, unread_end=size))
        summary["next_offset"] = consumed
    summary.update(records=len(rows), partial=bool(issues))
    return summary, rows


def parse(stream, size, check):
    def read(at, n):
        stream.seek(at)
        return stream.read(n)

    return scan(read, _file_runs(stream, size), size, check)
