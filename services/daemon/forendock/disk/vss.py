"""Read the NTFS VSS catalog and store metadata only. Never reconstruct changed sectors."""
from __future__ import annotations

import struct
from uuid import UUID

from ..native.hive import filetime_utc
from ..protocol import Fault

OFFSET = 0x1e00
BLOCK = 0x4000
MAX_BLOCKS = 256
MAX_ENTRIES = 4096
# The volume identifier also occurs with the first DWORD in display order.
SIGNATURES = (bytes.fromhex("6b87083876c1484eb7ae04046e6cc752"),
              bytes.fromhex("3808876bc176484eb7ae04046e6cc752"))


def _guid(data, at):
    raw = data[at:at+16]
    return str(UUID(bytes_le=raw)) if any(raw) else None


def _q(data, at):
    return struct.unpack_from("<Q", data, at)[0]


def parse(read, base, size, check):
    """All pointers are relative to this partition, including on segmented images."""
    if size < OFFSET+16:
        return
    head = read(base+OFFSET, min(512, size-OFFSET))
    if head[:16] not in SIGNATURES:
        return
    summary = dict(offset=base+OFFSET, volume_offset=base, catalog_blocks=0, records=0,
                   partial=False, unverified_blocks=0, issues=[])
    failed = set()

    def issue(at, reason, *, containing_block=None):
        summary["partial"] = True
        failed.add(at if containing_block is None else containing_block)
        summary["unverified_blocks"] = len(failed)
        if len(summary["issues"]) < 16:
            summary["issues"].append(dict(volume_offset=at, reason=reason))

    def block(at, kind):
        check()
        if at % 512 or at < OFFSET+512 or at+BLOCK > size:
            raise Fault("VSS 块未对齐、截断或越出本卷")
        raw = read(base+at, BLOCK)
        if (len(raw) != BLOCK or raw[:16] != head[:16] or struct.unpack_from("<II", raw, 16) != (1, kind)
                or _q(raw, 32) != at):
            raise Fault("VSS 块签名、类型、版本或自身偏移不符")
        return raw

    if (len(head) < 100 or struct.unpack_from("<I", head, 16)[0] not in (1, 2)
            or struct.unpack_from("<IQ", head, 20) != (1, OFFSET)):
        issue(OFFSET, "VSS 卷头截断、版本或位置异常")
        return summary, []
    at = _q(head, 48)
    summary.update(catalog_offset=at, volume_guid=_guid(head, 64), storage_volume_guid=_guid(head, 80))
    seen, entries, ambiguous = set(), {}, set()
    while at:
        if at in seen or len(seen) >= MAX_BLOCKS:
            issue(at, "VSS Catalog 环路或块数超限")
            break
        try:
            data = block(at, 2)
        except Fault as exc:
            issue(at, str(exc))
            break
        seen.add(at)
        summary["catalog_blocks"] = len(seen)
        for pos in range(128, BLOCK, 128):
            kind = _q(data, pos)
            if kind in (0, 1):
                continue
            ident = _guid(data, pos+16)
            if kind not in (2, 3) or not ident:
                issue(at, "VSS 未识别的目录项或空存储标识")
                continue
            if (ident, kind) in entries:
                issue(at, "VSS 同一存储标识存在重复目录项")
                ambiguous.add(ident)
                continue
            if len(entries) >= MAX_ENTRIES:
                issue(at, "VSS 目录项数量超限")
                break
            entries[ident, kind] = (at+pos, data[pos:pos+128], at)
        else:
            at = _q(data, 40)
            continue
        break

    rows = []
    for ident in dict.fromkeys(k[0] for k in entries):
        check()
        pair = entries.get((ident, 2))
        desc = entries.get((ident, 3))
        if not pair or ident in ambiguous:
            issue((pair or desc)[0], "VSS 存储描述符无法唯一配对", containing_block=(pair or desc)[2])
            continue
        pos, raw, catalog_block = pair
        ticks = _q(raw, 48)
        row = dict(offset=base+pos, catalog_entry_offset=pos, store_guid=ident, volume_size=_q(raw, 8),
                   sequence=_q(raw, 32), flags=_q(raw, 40), creation_filetime=str(ticks),
                   creation_utc=filetime_utc(ticks), shadow_copy_guid=None, shadow_copy_set_guid=None,
                   partial=False)
        rows.append(row)
        if row["creation_utc"] is None:
            issue(pos, "VSS 创建 FILETIME 无效", containing_block=catalog_block)
            row["partial"] = True
        if not desc:
            issue(pos, "VSS 无对应的存储描述符", containing_block=catalog_block)
            row["partial"] = True
            continue
        where, raw, _ = desc
        start = _q(raw, 32)
        row.update(descriptor_offset=where, store_block_list_offset=_q(raw, 8), store_header_offset=start,
                   store_block_range_offset=_q(raw, 40), store_bitmap_offset=_q(raw, 48),
                   ntfs_file_reference=str(_q(raw, 56)), allocated_size=_q(raw, 64),
                   previous_bitmap_offset=_q(raw, 72))
        for ptr in (_q(raw, p) for p in (8, 40, 48, 72)):
            if ptr and (ptr % 512 or ptr < OFFSET+512 or ptr+BLOCK > size):
                issue(ptr, "VSS 存储范围指针越界")
                row["partial"] = True
        try:
            header = block(start, 4)
            if not 60 <= _q(header, 48) <= BLOCK-128 or not _guid(header, 144) or not _guid(header, 160):
                raise Fault("VSS 存储信息长度或卷影标识无效")
            row.update(shadow_copy_guid=_guid(header, 144), shadow_copy_set_guid=_guid(header, 160),
                       snapshot_context=struct.unpack_from("<I", header, 176)[0],
                       attribute_flags=struct.unpack_from("<I", header, 184)[0])
        except Fault as exc:
            issue(start, str(exc))
            row["partial"] = True
    summary["records"] = len(rows)
    return summary, rows


def scan(image, part, catalog, root_prefix=None):
    partition, base, size = part
    try:
        parsed = parse(image.at, base, size, catalog.check)
    except Fault as exc:
        catalog.issue(str(exc), scope="VSS", offset=base+OFFSET, unverified_blocks=1)
        return
    if parsed is None:
        return
    summary, rows = parsed
    for item in summary.pop("issues"):
        catalog.issue(item["reason"], scope="VSS", offset=base+item["volume_offset"])
    catalog.volume["vss"] = summary
    catalog.record("history", dict(summary, partition=partition, state="VSS_SUMMARY",
                                   path=(root_prefix or f"p{partition}")+"/$Boot"))
    for row in rows:
        catalog.record("history", dict(row, partition=partition, volume_offset=base, state="VSS_SNAPSHOT",
                                       catalog_partial=summary["partial"]))
