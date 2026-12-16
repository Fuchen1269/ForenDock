"""Bounded Windows execution, deletion and shortcut artifacts from registered files."""
from __future__ import annotations

import json
import math
import re
import struct
import uuid
import zlib
from pathlib import PurePosixPath

from ..protocol import BUDGET, Fault, encode
from . import cfbf
from .hive import filetime_utc
from .members import verified_stream

MAX_PREFETCH = 8 * 1024**2
MAX_PATH = 32768
MAX_REFERENCES = 65536
# SCCA file offsets for last run, slot count, run count and volume entry stride.
# See libscca, Windows Prefetch File format, File information / Volumes information.
LAYOUTS = {17: (120, 1, 144, 40), 23: (128, 1, 152, 104),
           26: (128, 8, 208, 104), 30: (128, 8, 208, 96)}
DRIVES = ("DRIVE_UNKNOWN", "DRIVE_NO_ROOT_DIR", "DRIVE_REMOVABLE", "DRIVE_FIXED",
          "DRIVE_REMOTE", "DRIVE_CDROM", "DRIVE_RAMDISK")


def _u32(buf, at):
    if at + 4 > len(buf):
        raise Fault("Windows 工件整数截断")
    return struct.unpack_from("<I", buf, at)[0]


def _codes(packed):
    # MS-XCA 2.2.4. The low nibble belongs to the even-numbered symbol.
    by_width = [[] for _ in range(16)]
    for i, value in enumerate(packed):
        by_width[value & 15].append(i * 2)
        by_width[value >> 4].append(i * 2 + 1)
    table = []
    for width in range(1, 16):
        size = 1 << (15 - width)
        if len(table) + size * len(by_width[width]) > 32768:
            raise Fault("MAM Huffman 码表过满")
        for symbol in by_width[width]:
            table.extend([(symbol, width)] * size)
    if len(table) != 32768:
        raise Fault("MAM Huffman 码表不完整")
    return table


class _Bits:
    """Little-endian words, high bit first. Length extensions follow the lookahead."""

    def __init__(self, raw, pos):
        self.raw, self.pos = raw, pos + 4
        first, second = struct.unpack_from("<HH", raw, pos)
        self.bits, self.left = (first << 16) | second, 32

    def consume(self, width):
        if width > self.left:
            raise Fault("MAM Huffman 位流截断")
        self.bits = (self.bits << width) & 0xffffffff
        self.left -= width
        if self.left < 16:
            if self.pos + 2 > len(self.raw):
                raise Fault("MAM Huffman 字截断")
            self.bits |= struct.unpack_from("<H", self.raw, self.pos)[0] << (16 - self.left)
            self.pos += 2
            self.left += 16

    def extended_length(self):
        if self.pos >= len(self.raw):
            raise Fault("MAM 匹配长度字节缺失")
        value = self.raw[self.pos]
        self.pos += 1
        if value != 255:
            return value + 15
        if self.pos + 2 > len(self.raw):
            raise Fault("MAM 扩展长度截断")
        value = struct.unpack_from("<H", self.raw, self.pos)[0]
        self.pos += 2
        if value < 15:
            raise Fault("MAM 扩展长度过短")
        return value


def _xpress(raw, pos, expected, check):
    if not 0 < expected <= MAX_PREFETCH or expected > (len(raw) - pos) * 512:
        raise Fault("MAM 声明长度或解压比超限")
    output = bytearray()
    while len(output) < expected:
        check()
        if pos + 260 > len(raw):
            raise Fault("MAM Huffman 块头截断")
        codes = _codes(raw[pos:pos+256])
        reader = _Bits(raw, pos + 256)
        end = min(len(output) + 65536, expected)
        while len(output) < end:
            symbol, width = codes[reader.bits >> 17]
            reader.consume(width)
            if symbol < 256:
                output.append(symbol)
                continue
            distance_bits, length = divmod(symbol - 256, 16)
            if length == 15:
                length = reader.extended_length()
            length += 3
            distance = (1 << distance_bits) + (reader.bits >> (32 - distance_bits))
            reader.consume(distance_bits)
            if distance > len(output) or len(output) + length > expected:
                raise Fault("MAM 回溯距离或长度越界")
            # Repeat only the required prefix, including overlaps such as distance=1.
            start = len(output) - distance
            pattern = output[start:start+min(length, distance)]
            output.extend((pattern * ((length + distance - 1) // distance))[:length])
        pos = reader.pos
    # MS-XCA 2.1.4.3. The optional EOF code can straddle the final
    # 16-bit boundary. Do not accept nonzero trailing words as padding.
    if reader.bits or pos < len(raw):
        symbol, width = codes[reader.bits >> 17]
        if symbol != 256:
            raise Fault("MAM 末块后存在多余数据")
        reader.consume(width)
        if reader.bits or reader.pos != len(raw):
            raise Fault("MAM 终止码或填充无效")
    return output


def _mam(raw, check):
    if raw[:4] not in (b"MAM\x04", b"MAM\x84") or len(raw) < 8:
        raise Fault("MAM 压缩类型无效或文件头截断")
    pos = 8
    if raw[3] == 0x84:
        if len(raw) < 12:
            raise Fault("MAM 校验头截断")
        pos = 12
        crc = zlib.crc32(memoryview(raw)[pos:], zlib.crc32(raw[:8] + bytes(4)))
        if crc != _u32(raw, 8):
            raise Fault("MAM CRC32 不匹配")
    return _xpress(raw, pos, _u32(raw, 4), check)


def _utf16(raw):
    try:
        return raw.decode("utf-16le")
    except UnicodeError as exc:
        raise Fault("Windows 工件 UTF-16LE 字符串损坏") from exc


def _timestamp(ticks):
    stamp = filetime_utc(ticks)
    if ticks and not stamp:
        raise Fault("Prefetch FILETIME 超出日历范围")
    return stamp


def _filenames(raw, start, size, check):
    paths = []
    if size % 2:
        raise Fault("Prefetch 文件名区未对齐")
    # Iterate NUL runs instead of allocating a list for every alignment byte.
    for match in re.finditer("[^\0]+", _utf16(raw[start:start+size])):
        if len(paths) % 1024 == 0:
            check()
        if len(paths) >= MAX_REFERENCES or match.end() - match.start() > MAX_PATH:
            raise Fault("Prefetch 文件名数量或长度超限")
        if match.end() == len(match.string):
            raise Fault("Prefetch 引用文件名缺少终止符")
        paths.append(match[0])
    return paths


def _volumes(raw, start, size, count, stride, check):
    volumes, directories = [], []
    table = count * stride
    if count > 128 or table > size:
        raise Fault("Prefetch 卷表截断或数量超限")
    # Reused ranges must not multiply a short source into unbounded output.
    remaining = MAX_PREFETCH
    for index in range(count):
        check()
        path, chars, ticks, serial, refs, length, at, entries = struct.unpack_from(
            "<IIQ5I", raw, start + index * stride)
        if chars > MAX_PATH or chars and (path < table or path + 2 * chars > size):
            raise Fault("Prefetch 卷路径越界")
        if length and (refs < table or refs + length > size):
            raise Fault("Prefetch 卷文件引用越界")
        if entries and (at < table or len(directories) + entries > MAX_REFERENCES):
            raise Fault("Prefetch 卷目录偏移或数量超限")
        remaining -= chars * 2
        if remaining < 0:
            raise Fault("Prefetch 卷路径展开超限")
        name = _utf16(raw[start+path:start+path+2*chars]).removesuffix("\0")
        volumes.append(dict(volume_path=name, volume_serial_hex=f"{serial:08x}",
                            volume_created_utc=_timestamp(ticks), directory_count=entries))
        for _ in range(entries):
            if at + 2 > size:
                raise Fault("Prefetch 目录长度截断")
            n = struct.unpack_from("<H", raw, start + at)[0]
            end = at + 4 + 2 * n
            remaining -= end - at
            if n > MAX_PATH or remaining < 0 or end > size or raw[start+end-2:start+end] != b"\0\0":
                raise Fault("Prefetch 目录越界或缺少终止符")
            directories.append(_utf16(raw[start+at+2:start+end-2]))
            at = end
    return volumes, directories


def prefetch(raw, filename, check):
    compressed = raw.startswith(b"MAM")
    if compressed:
        raw = _mam(raw, check)
    if len(raw) < 120 or len(raw) > MAX_PREFETCH or raw[4:8] != b"SCCA":
        raise Fault("Prefetch SCCA 文件头无效")
    version = _u32(raw, 0)
    if version not in LAYOUTS or _u32(raw, 12) != len(raw):
        raise Fault("Prefetch 版本不支持或文件长度不符")
    last, slots, run_at, stride = LAYOUTS[version]
    metrics, metric_count, trace, trace_count, names, size, volumes, count, volume_size = struct.unpack_from(
        "<9I", raw, 84)
    if version == 30 and metrics == 296:  # 212-byte file information, variant 2.
        run_at = 200
    end = {17: 152, 23: 240, 26: 304, 30: 296 if metrics == 296 else 304}[version]
    if end > len(raw):
        raise Fault("Prefetch 文件信息区截断")
    for offset, length in ((metrics, metric_count * (20 if version == 17 else 32)),
                           (trace, trace_count * (8 if version == 30 else 12)),
                           (names, size), (volumes, volume_size)):
        if length:
            if offset < end or offset + length > len(raw):
                raise Fault("Prefetch 数据区越界或重叠")
            end = offset + length
    # Padding past the first NUL may contain unrelated bytes from earlier runs.
    stop = next((at for at in range(16, 76, 2) if raw[at:at+2] == b"\0\0"), None)
    if stop is None or stop == 16:
        raise Fault("Prefetch 可执行文件名为空或未终止")
    try:
        exe = raw[16:stop].decode("utf-16le")
    except UnicodeError as exc:
        raise Fault("Prefetch 可执行文件名 UTF-16LE 损坏") from exc
    digest = f"{_u32(raw, 76):08x}"
    runs = [_timestamp(t) for t in struct.unpack_from(f"<{slots}Q", raw, last)]
    volume_list, directories = _volumes(raw, volumes, volume_size, count, stride, check)
    files = _filenames(raw, names, size, check)
    data = dict(format_version=version, compressed=compressed, executable_name=exe, prefetch_hash=digest,
                run_count=_u32(raw, run_at), last_run_utc=runs[0], previous_runs_utc=[t for t in runs[1:] if t],
                volume_count=count, referenced_file_count=len(files), referenced_directory_count=len(directories),
                volumes=volume_list, referenced_files=files, referenced_directories=directories)
    if match := re.search(r"(?i)-([0-9a-f]{8})\.pf\Z", filename):
        data["filename_hash_match"] = digest == match[1].lower()
    return data


def recycle(raw, filename):
    if len(raw) < 24:
        raise Fault("回收站 $I 元数据头截断")
    version, size, ticks = struct.unpack_from("<QQQ", raw)
    if version == 1:
        if len(raw) != 544:
            raise Fault("回收站 $I v1 文件长度应为 544")
        path = _utf16(raw[24:]).partition("\0")[0]
    elif version == 2:
        chars = _u32(raw, 24)
        if not 0 < chars <= MAX_PATH or 28 + chars * 2 != len(raw):
            raise Fault("回收站 $I v2 路径长度越界")
        path = _utf16(raw[28:]).removesuffix("\0")
    else:
        raise Fault("回收站 $I 版本无效")
    deleted = filetime_utc(ticks)
    if not path or "\0" in path or not deleted:
        raise Fault("回收站 $I 路径或删除时间无效")
    return dict(format_version=version, recycle_id=filename[2:], original_path=path, original_size=size,
                deleted_utc=deleted, payload_present=False)


def _link_string(raw, offset, minimum, wide=False):
    if not minimum <= offset < len(raw):
        raise Fault("LNK 字符串偏移越界")
    if wide:
        end = next((i for i in range(offset, min(len(raw)-1, offset+MAX_PATH*2), 2)
                    if raw[i:i+2] == b"\0\0"), None)
        if end is None:
            raise Fault("LNK Unicode 字符串截断或超限")
        return _utf16(raw[offset:end])
    end = raw.find(b"\0", offset, offset + MAX_PATH)
    if end < 0:
        raise Fault("LNK ANSI 字符串截断或超限")
    value = raw[offset:end]
    # The producer's ANSI code page is absent from LinkInfo. Prefer Unicode
    # offsets, then Chinese Windows ANSI when valid, with cp1252 fallback.
    try:
        return value.decode("gbk")
    except UnicodeDecodeError:
        return value.decode("cp1252", "replace")


def _link_section(block, at, minimum, header):
    length = _u32(block, at)
    if at < header or length < minimum or at + length > len(block):
        raise Fault("LNK LinkInfo 子块越界")
    return block[at:at+length]


def link_info(raw, pos, out):
    if pos + 28 > len(raw):
        raise Fault("LNK LinkInfo 头截断")
    size, header, flags, vol, base, net, _ = struct.unpack_from("<7I", raw, pos)
    if (header != 28 and header < 36) or header > size or pos + size > len(raw):
        raise Fault("LNK 路径块无效")
    block = raw[pos:pos+size]
    wide = _u32(block, 28) if header >= 36 else 0
    if header <= wide < size:
        out["local_path"] = _link_string(block, wide, header, True)[:320]
    elif base:
        # Preserve the original cp1252 LocalBasePath projection.
        if not header <= base < size:
            raise Fault("LNK 本地路径偏移越界")
        out["local_path"] = block[base:base+320].partition(b"\0")[0].decode("cp1252", "replace")
    if flags & 1:
        volume = _link_section(block, vol, 17, header)
        drive, serial, label = struct.unpack_from("<III", volume, 4)
        wide = label == 20
        if wide:
            label = _u32(volume, 16)
        out.update(drive_type=DRIVES[drive] if drive < len(DRIVES) else "DRIVE_UNKNOWN",
                   drive_type_code=drive, drive_serial_hex=f"{serial:08x}",
                   volume_label=_link_string(volume, label, 20 if wide else 16, wide))
    if flags & 2:
        network = _link_section(block, net, 20, header)
        _, share, device = struct.unpack_from("<III", network, 4)
        extended = share > 20
        minimum = 28 if extended else 20
        wshare = _u32(network, 20) if extended else 0
        wdevice = _u32(network, 24) if extended else 0
        out["network_share_name"] = _link_string(network, wshare or share, minimum, bool(wshare))
        if device or wdevice:
            out["device_name"] = _link_string(network, wdevice or device, minimum, bool(wdevice))
    return pos + size


def _tracker(block, out):
    # MS-SHLLINK 2.5.10: the inner Length excludes BlockSize and BlockSignature.
    if len(block) - 8 < 0x58:
        raise Fault("LNK TrackerDataBlock 截断")
    if _u32(block, 8) != 0x58 or _u32(block, 12) != 0:
        raise Fault("LNK TrackerDataBlock 长度或版本无效")
    out["machine_id"] = block[16:32].partition(b"\0")[0].decode("ascii", "replace")
    for i, field in enumerate(("droid_volume_id", "droid_file_id", "birth_droid_volume_id", "birth_droid_file_id")):
        ident = uuid.UUID(bytes_le=bytes(block[32+i*16:48+i*16]))
        out[field] = str(ident)
        if i in (1, 3) and ident.variant == uuid.RFC_4122 and ident.version == 1:
            out.setdefault("tracker_mac", ident.bytes[-6:].hex(":"))


def link_extra(raw, pos, out):
    count = 0
    while pos + 4 <= len(raw):
        size = _u32(raw, pos)
        if size < 4:
            return
        if size < 8 or pos + size > len(raw) or count >= 1024:
            raise Fault("LNK ExtraData 块越界或数量超限")
        signature = _u32(raw, pos + 4)
        if signature == 0xa0000003:
            _tracker(raw[pos:pos+size], out)
        elif signature == 0xa0000001:
            if size < 788:
                raise Fault("LNK EnvironmentVariableDataBlock 截断")
            block = raw[pos:pos+788]
            # Preserve target placeholders. Never resolve them against this host.
            out["environment_target"] = _link_string(block, 268, 268, True) or _link_string(block[:268], 8, 8)
        pos += size
        count += 1
    if pos != len(raw):
        raise Fault("LNK ExtraData 终止块截断")


def _pair(ctx, data):
    name = ("$R" + data["recycle_id"]).casefold()

    def parent(node):
        return PurePosixPath(node["relative"] if node["source"] else node["path"]).parent

    siblings = [item for item in ctx.files if item["source"] == ctx.node["source"] and
                parent(item) == parent(ctx.node) and PurePosixPath(item["relative"]).name.casefold() == name]
    if len(siblings) > 1:
        data["payload_ambiguous"] = True
        ctx.flag("回收站同目录存在多个同名 $R 候选，未配对")
    elif siblings:
        payload, = siblings
        with verified_stream(ctx.ws, payload, ctx.check):
            data.update(payload_present=True, payload_uri=payload["uri"], payload_sha256=payload["sha256"],
                        payload_size_match=payload["size"] == data["original_size"])


def _bounded(ctx, kind, data):
    """Publish full oversized details separately, preserving exact counts on the entry."""
    fields = ("volumes", "referenced_files", "referenced_directories")
    if kind == "prefetch_entry":
        summary = {key: value for key, value in data.items() if key not in fields}
        for field, limit in zip(fields, (900, 1250, 650), strict=True):
            samples = summary[field] = []
            for record in data[field][:16]:
                limit -= len(encode(record)) + 1
                if limit < 0:
                    break
                samples.append(record)
            if len(samples) < len(data[field]):
                summary[field + "_truncated"] = True
        if not any(key.endswith("_truncated") for key in summary) and len(encode(summary)) <= BUDGET:
            return data
    elif len(encode(data)) <= BUDGET:
        return data
    else:
        summary = dict(data)
    def write(stream):
        encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        for i, part in enumerate(encoder.iterencode(data)):
            if i % 1024 == 0:
                ctx.check()
            stream.write(part.encode("utf8"))

    output = ctx.ws.derive(ctx.node["uri"], kind + ".json", write, "json", metadata={"operation": kind})
    summary = dict(derived=output["uri"], **summary)
    # Retain a prefix even for unusually long or JSON-escaped path fields.
    while len(encode(summary)) > BUDGET:
        candidates = [k for k, v in summary.items() if k != "derived" and isinstance(v, (str, list)) and v]
        if not candidates:
            raise Fault("Windows 工件摘要超过预算")
        key = max(candidates, key=lambda k: len(encode(summary[k])))
        summary[key] = summary[key][:len(summary[key])//2]
        summary[key + "_truncated"] = True
    return summary


def is_recycle(ctx):
    name = PurePosixPath(ctx.node["relative"]).name
    return (len(name) > 2 and name[:2].lower() == "$i"
            and ctx.head[:8] in (struct.pack("<Q", 1), struct.pack("<Q", 2)))


def jumplist(raw, name, link_data, check):
    compound = cfbf.Compound(raw, check)
    data, physical = compound.stream("destlist", 8*1024**2)
    if len(data) < 32:
        raise Fault("JumpList DestList 头截断")
    version, count, pinned = struct.unpack_from("<III", data)
    if version not in (1, 3, 4):
        raise Fault("未支持的 JumpList DestList 版本")
    prefix = name.partition(".")[0]
    app_id = prefix.lower() if re.fullmatch("[0-9a-fA-F]{1,16}", prefix) else None
    header = 114 if version == 1 else 130
    summary = dict(app_id_hex=app_id, version=version, cfb_version=compound.version, declared_entries=count,
                   declared_pinned=pinned, partial=False, issues=[], issue_count=0)
    pos, cost = 32, 0
    rows, seen = [], set()

    def issue(at, message):
        summary["partial"] = True
        summary["issue_count"] += 1
        if len(summary["issues"]) < 16:
            summary["issues"].append(dict(destlist_offset=at, reason=message))

    for _ in range(min(count, 4096)):
        check()
        if pos+header > len(data):
            issue(pos, "DestList 条目头截断")
            break
        n = struct.unpack_from("<H", data, pos+header-2)[0]
        end = pos+header+n*2
        if end > len(data) or n > MAX_PATH:
            issue(pos, "DestList 目标路径越界")
            break
        number = _u32(data, pos+88)
        ticks, pin = struct.unpack_from("<QI", data, pos+100)
        counter = _u32(data, pos+(96 if version == 1 else 116))
        accesses = counter
        if version == 1:
            accesses = struct.unpack_from("<f", data, pos+96)[0]
            if not math.isfinite(accesses) or accesses < 0:
                accesses = None
                issue(pos, "DestList 浮点计数异常")
        try:
            path = data[pos+header:end].decode("utf-16le")
        except UnicodeError:
            issue(pos, "DestList 路径编码错误")
            path = None
        stream = f"{number:x}"
        body = dict(app_id_hex=app_id, version=version, entry_number=number, target_path=path,
                    hostname=data[pos+72:pos+88].split(b"\0", 1)[0].decode("cp1252", "replace"),
                    access_count=accesses, access_count_raw=counter,
                    access_count_basis="float32" if version == 1 else "uint32",
                    pinned=pin != 0xffffffff, pin_status=pin, last_modified_utc=filetime_utc(ticks),
                    last_modified_filetime=str(ticks), destlist_offset=pos, lnk_stream=stream, lnk=None)
        if ticks and not body["last_modified_utc"]:
            issue(pos, "DestList FILETIME 越界")
        for i, field in enumerate(("droid_volume_id", "droid_file_id", "birth_droid_volume_id", "birth_droid_file_id")):
            start = pos+8+i*16
            body[field] = str(uuid.UUID(bytes_le=data[start:start+16]))
        try:
            if number in seen:
                raise Fault("重复的 DestList 条目号")
            seen.add(number)
            payload, lnk_at = compound.stream(stream, 2*1024**2)
            body["lnk_offset"] = lnk_at(0)
            body["lnk"] = link_data(payload)
        except (ValueError, struct.error, OverflowError) as exc:
            body["lnk_warning"] = str(exc) if isinstance(exc, Fault) else "关联 LNK 结构损坏"
            issue(pos, body["lnk_warning"])
        cost += len(encode(body))
        if cost > 16*1024**2:
            issue(pos, "JumpList 结果字节数超限")
            break
        rows.append((body, physical(pos)))
        pos = end
        if version >= 3:
            if pos+4 > len(data):
                issue(pos, "DestList 尾部长度字段截断")
                break
            extra = _u32(data, pos)
            pos += 4
            if extra > len(data)-pos:
                issue(pos, "DestList 附加属性越界")
                break
            if extra:
                body["additional_bytes"] = extra
                pos += extra
    if count > 4096:
        issue(pos, "JumpList 条目数量超限")
    summary.update(records=len(rows), consumed=pos)
    return summary, rows


def analyze(ctx, link_data):
    name = PurePosixPath(ctx.node["relative"]).name
    lower = name.lower()
    if lower.endswith(".automaticdestinations-ms"):
        if ctx.node["size"] > cfbf.MAX_BYTES:
            raise Fault("JumpList 文件超出读取预算")
        with verified_stream(ctx.ws, ctx.node, ctx.check) as stream:
            summary, entries = jumplist(stream.read(cfbf.MAX_BYTES+1), name, link_data, ctx.check)
        ctx.add("computer", "jumplist_summary", summary)
        for body, offset in entries:
            ctx.add("computer", "jumplist_entry", body, offset=offset)
        if summary["partial"]:
            ctx.flag("JumpList 不完整，已保留可读取的 DestList 条目，请复核诊断与关联 LNK")
        return True
    if is_recycle(ctx):
        kind, limit = "recycle_bin_entry", 28 + 2 * MAX_PATH
    elif lower.endswith(".pf") or ctx.head[4:8] == b"SCCA" or ctx.head[:4] in (b"MAM\x04", b"MAM\x84"):
        kind, limit = "prefetch_entry", 2 * MAX_PREFETCH if ctx.head.startswith(b"MAM") else MAX_PREFETCH
    elif lower.endswith(".lnk"):
        kind, limit = "shortcut", 2 * 1024**2
    else:
        return False
    if ctx.node["size"] > limit:
        raise Fault(f"{kind} 文件长度超过读取预算")
    with verified_stream(ctx.ws, ctx.node, ctx.check) as stream:
        raw = stream.read(limit + 1)
    if kind == "prefetch_entry":
        data = prefetch(raw, name, ctx.check)
    elif kind == "recycle_bin_entry":
        data = recycle(raw, name)
        _pair(ctx, data)
    else:
        data = link_data(raw)
    ctx.add("computer", kind, _bounded(ctx, kind, data))
    return True
