"""Read physical plaintext MMKV writes. No replay, repair or typed value inference."""
from __future__ import annotations

import math
import struct
import zlib
from collections import Counter

from .kvstore import BUDGET, MAX_ITEMS, Problem, varint


def _metadata(header, sidecar):
    """MMKVMetaInfo v0..4. Only v3+ declares a length after the 16-byte vector."""
    if sidecar is None:
        return "no_crc_sidecar", []
    header["sidecar_header_range"] = [0, min(len(sidecar), 32)]
    for name, offset in (("recorded_crc32", 0), ("version", 4)):
        if len(sidecar) >= offset + 4:
            header[name] = struct.unpack_from("<I", sidecar, offset)[0]
    version = header.get("version")
    if version is not None and version >= 1 and len(sidecar) >= 12:
        header["sequence"] = struct.unpack_from("<I", sidecar, 8)[0]
    if version is not None and version > 4:
        return "unsupported_version", [f"未支持的 MMKV .crc 版本 {version}，未按已知布局校验"]
    if version is None or len(sidecar) < (8, 12, 28, 32, 32)[version]:
        return "truncated_sidecar", ["MMKV .crc 校验头截断，无法核验"]
    if version >= 3:
        header["recorded_size"] = struct.unpack_from("<I", sidecar, 28)[0]
    # Keep both checks visible when they fail together. Never use the companion
    # to silently widen a stale main-file declaration into unallocated bytes.
    errors = []
    bad_size = (header["header_out_of_bounds"]
                or header.get("recorded_size", header["actual_size"]) != header["actual_size"])
    if bad_size:
        errors.append("MMKV 主头有效区越界或与 .crc 声明长度不一致")
    if not header["header_out_of_bounds"] and header["computed_crc32"] != header["recorded_crc32"]:
        errors.append("MMKV 主文件有效区 CRC32 与 .crc 记录不一致")
    if errors:
        return ("size_mismatch" if bad_size else "crc_mismatch"), errors
    return "verified", []


def _pair(data, start, limit):
    def field(pos, name):
        try:
            length, begin = varint(data, pos, len(data))
        except Problem as exc:
            if limit > len(data) and len(data) - pos < 5:
                raise Problem(f"{name}长度超出读取预算", pos) from exc
            raise Problem(f"{name}长度 {exc}", pos) from exc
        end = begin + length
        if end > limit:
            raise Problem(f"{name}长度 {length} 越过有效区末尾", pos)
        if end > len(data):
            raise Problem(f"{name}长度 {length} 超出读取预算", pos)
        return begin, end

    k, ke = field(start, "键")
    if k == ke:
        raise Problem("空键无法确定后续记录边界", start)
    v, end = field(ke, "值")
    return k, ke, v, end


def _prefix(data, limit, check):
    """Distinguish a MiniPBCoder size holder from a direct append stream.

    Older map sizes may point at an earlier write boundary. Modern holders
    are random four-byte varints. Never retry a new framing mid-stream.
    """
    try:
        value, p = varint(data, 4, len(data))
    except Problem:
        return None

    def probe(pos, boundary):
        matched = False
        for i in range(MAX_ITEMS):
            if i % 512 == 0:
                check()
            try:
                *_, pos = _pair(data, pos, limit)
            except Problem:
                return False, matched
            matched |= pos == boundary
            if pos == limit:
                return True, matched
        return False, matched

    if value == 0:
        kind = "zero"
    elif p == 8 and p < limit and p + value > limit:
        kind = "fixed_width"
    elif p + value == limit or (p == 8 and p + value > len(data)):
        # A complete leading pair is enough to retain a damaged map's prefix.
        try:
            _pair(data, p, limit)
        except Problem:
            return None
        kind = "encoded_size" if p + value == limit else "fixed_width"
    else:
        # A stale size is evidence only at a record boundary of a complete
        # alternate stream. An already valid direct layout takes precedence.
        if value > limit - p or value < 3:
            return None
        complete, boundary = probe(p, p + value)
        if not complete or (not boundary and p != 8) or probe(4, limit)[0]:
            return None
        kind = "prior_boundary" if boundary else "fixed_width"
    return dict(byte_range=[4, p], value=value, basis=kind)


def _problem(reason, offset, limit, **detail):
    return dict(issue=reason, loc=dict(offset=offset, unread_offset=offset, byte_range=[offset, limit], **detail))


def _entries(data, start, limit, crc_status, check):
    previous = {}
    index = 0
    while start < limit:
        check()
        if index >= MAX_ITEMS or start >= len(data):
            yield _problem("MMKV 条目数或累计读取字节超过预算", start, limit, complete_entries=index)
            return
        try:
            k, ke, v, end = _pair(data, start, limit)
        except Problem as exc:
            reason = str(exc)
            sample = data[start:start+4096]
            if len(sample) >= 256:
                entropy = math.log2(len(sample)) - sum(n * math.log2(n) for n in Counter(sample).values()) / len(sample)
                if entropy >= 7:
                    reason += "，高熵区无法按明文解释，压缩或加密状态未知"
            yield _problem(reason, exc.offset, limit, record_offset=start, complete_entries=index)
            return
        key = bytes(data[k:ke])
        fields = dict(format="mmkv", operation="put" if v < end else "delete", crc_status=crc_status,
                      write_index=index, previous_write_index=previous.get(key), value_len=end-v,
                      current_state_known=False)
        loc = dict(offset=start, byte_range=[start, end], key_range=[k, ke], value_range=[v, end], write_index=index)
        yield dict(fields=fields, loc=loc, key=key, value=bytes(data[v:end]))
        previous[key] = index
        index += 1
        start = end


def records(stream, size, check, *, sidecar=None):
    """Use only the registered main file's declared region, clipped at EOF.

    CRC covers all available declared bytes, even beyond the parsing budget.
    All coordinates and write ordinals are zero-based.
    """
    check()
    data = bytearray(stream.read(min(size, 4)))
    header = dict(format="mmkv", operation="header", actual_size=None, header_out_of_bounds=True,
                  computed_crc32=None, current_state_known=False)
    item = dict(fields=header, loc=dict(offset=0, byte_range=[0, len(data)]))
    if len(data) < 4:
        header["crc_status"], item["warnings"] = _metadata(header, sidecar)
        yield item
        yield _problem("MMKV 主文件头截断", 0, len(data))
        return
    actual = struct.unpack("<I", data)[0]
    declared_end = 4 + actual
    limit = min(size, declared_end)
    crc, cursor = 0, 4
    while cursor < limit:
        check()
        block = stream.read(min(1024**2, limit - cursor))
        if not block:
            limit = cursor
            break
        crc = zlib.crc32(block, crc)
        if len(data) < 4 + BUDGET:
            data.extend(block[:4 + BUDGET - len(data)])
        cursor += len(block)
    header.update(actual_size=actual, declared_range=[4, declared_end], readable_range=[4, limit],
                  padding_range=[min(declared_end, size), size], header_out_of_bounds=declared_end > limit,
                  computed_crc32=crc, crc_range=[4, limit])
    header["crc_status"], item["warnings"] = _metadata(header, sidecar)
    holder = _prefix(data, limit, check)
    if holder:
        header["map_size_holder"] = holder
    start = holder["byte_range"][1] if holder else 4
    yield item
    yield from _entries(data, start, limit, header["crc_status"], check)
    if declared_end > limit:
        yield _problem("MMKV 头声明有效区越界，缺少文件尾部", limit, limit, missing_range=[limit, declared_end])
