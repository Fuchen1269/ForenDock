"""Bounded REGF reader for identity, execution, storage and device traces."""
from __future__ import annotations

import codecs
import re
import struct
import uuid
import zlib
from datetime import UTC, datetime, timedelta
from functools import reduce
from operator import xor

from ..protocol import Fault, encode

BLOCK = 4096
MAX_BINS = 512 * 1024**2
MAX_CELL = 1024**2
MAX_KEYS = 100_000
MAX_RECORDS = 4096
MAX_OUTPUT = 4 * 1024**2
MAX_CACHE_BYTES = 4 * 1024**2
SEGMENT = 16344
DRIVERS = ("viostor", "vioscsi", "stornvme", "iastorv", "lsi_sas", "pciide", "intelide", "storahci")
FILETIME_ORIGIN = datetime(1601, 1, 1, tzinfo=UTC)
VERSION = {"productname", "displayversion", "currentversion", "currentbuild", "currentbuildnumber",
           "currentmajorversionnumber", "currentminorversionnumber", "csdversion", "ubr", "releaseid",
           "editionid", "installationtype", "buildlab", "buildlabex", "installdate"}
ZONE = {"timezonekeyname", "standardname", "daylightname", "bias", "standardbias", "daylightbias",
        "activetimebias", "dynamicdaylighttimedisabled", "disableautodaylighttimeset",
        "standardstart", "daylightstart"}
USB = ("controlset", "enum", "usbstor")
ASSIST = ("microsoft", "windows", "currentversion", "explorer", "userassist")
EXPLORER = ASSIST[:-1]
RECENT = (*EXPLORER, "recentdocs")
BAGS = {(*branch, shell, "bagmru") for branch in (
    (), ("microsoft", "windows"), EXPLORER, ("local settings", "software", "microsoft", "windows"),
    ("classes", "local settings", "software", "microsoft", "windows")) for shell in ("shell", "shellnoroam")}
INVENTORY = {("inventoryapplicationfile",): "amcache_file", ("inventoryapplication",): "amcache_program"}
GROUPED = {"typed_path", "recent_doc", "shellbag_entry", "amcache_file", "amcache_program", "amcache_legacy"}
ACTIVITY = {("controlset", "services", service, *state, "usersettings"): service
            for service in ("bam", "dam") for state in (("state",), ())}
TRACE_TARGETS = {
    (*EXPLORER, "typedpaths"): "typed_path",
    RECENT: "recent_doc", (*RECENT, "category"): "recent_doc",
    **{path: "shellbag_entry" for path in BAGS},
    **{(*path, "item"): kind for path, kind in INVENTORY.items()},
    ("file", "volume"): "amcache_legacy",
    ("file", "volume", "item"): "amcache_legacy",
    (*USB, "class", "instance"): "usbstor",
    ("mounteddevices",): "mounted_device",
    (*ASSIST, "guid", "count"): "userassist",
    **{(*path, "sid"): service for path, service in ACTIVITY.items()},
    ("controlset", "control", "session manager", "appcompatcache"): "shimcache",
}
# Only follow structural paths needed for these summaries. The real root NK name may be a GUID.
TARGETS = {
    **TRACE_TARGETS,
    ("microsoft", "windows nt", "currentversion"): VERSION,
    ("microsoft", "windows", "currentversion", "run"): "startup",
    ("microsoft", "windows", "currentversion", "runonce"): "startup",
    ("controlset", "control", "computername", "computername"): {"computername"},
    ("controlset", "control", "computername", "activecomputername"): {"computername"},
    ("controlset", "control", "timezoneinformation"): ZONE,
    ("domains", "account", "users", "names", "user"): "rid",
    ("domains", "account", "users", "rid"): "sid_key",
}
BRANCHES = {path[:i] for path in TARGETS for i in range(len(path))}
TYPES = {1: "REG_SZ", 2: "REG_EXPAND_SZ", 3: "REG_BINARY", 4: "REG_DWORD"}
STARTUP = re.compile(r"""[\w .%()\\:/,+~@'"-]{1,2048}""")


def filetime_utc(ticks):
    if not ticks:
        return None
    seconds, digits = divmod(ticks, 10_000_000)
    try:
        moment = FILETIME_ORIGIN+timedelta(seconds=seconds)
    except OverflowError:
        return None
    return moment.strftime("%Y-%m-%dT%H:%M:%S")+f".{digits:07d}00Z"


def route(prefix, name):
    part = name.casefold()
    if not prefix:
        if part in {"hkey_local_machine", "hkey_current_user", "software", "system", "sam", "wow6432node", "root"}:
            return ()
        if re.fullmatch("controlset[0-9]{3}|currentcontrolset", part):
            part = "controlset"
    elif prefix in BAGS:
        return prefix if re.fullmatch("[0-9]{1,10}", part) else None
    elif prefix == RECENT:
        part = "category"
    elif prefix in INVENTORY or prefix == ("file", "volume"):
        part = "item"
    elif prefix == ("file",):
        part = "volume"
    elif prefix == ("domains", "account", "users"):
        if re.fullmatch("[0-9a-f]{8}", part):
            part = "rid"
        elif part != "names":
            return None
    elif prefix == ("domains", "account", "users", "names"):
        part = "user"
    elif prefix == USB:
        part = "class"
    elif prefix == (*USB, "class"):
        part = "instance"
    elif prefix == ASSIST:
        if not re.fullmatch(r"\{[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\}", part):
            return None
        part = "guid"
    elif prefix in ACTIVITY:
        if not re.fullmatch(r"s-1-[0-9]{1,15}(?:-[0-9]{1,10}){1,15}", part):
            return None
        part = "sid"
    path = (*prefix, part)
    return path if path in BRANCHES or path in TARGETS else None


def decoded(raw, compressed):
    if len(raw) > 2048:
        raise Fault("注册表名称过长")
    try:
        return raw.decode("latin1" if compressed else "utf-16le")
    except UnicodeError as exc:
        raise Fault("注册表名称编码无效") from exc


def usb_instance(path):
    device, instance = path[-2:]
    fields = {"device_class": device, "instance_id": instance, "serial": re.sub(r"&[0-9]+$", "", instance)}
    for part in device.split("&"):
        prefix, sep, value = part.partition("_")
        field = {"ven": "vendor", "prod": "product", "rev": "revision"}.get(prefix.casefold())
        if field and sep:
            fields[field] = value
    return fields


def mounted(row, raw):
    row.update(mount_point=row["name"], raw_hex=raw.hex())
    if row["reg_type"] == "REG_BINARY" and len(raw) == 12:
        signature, offset = struct.unpack("<IQ", raw)
        row.update(disk_signature=f"{signature:08x}", partition_offset=offset)
    elif len(raw) == 24 and raw.startswith(b"DMIO:ID:"):
        row["partition_guid"] = str(uuid.UUID(bytes_le=raw[8:]))
    else:
        try:
            path = raw.decode("utf-16le").removesuffix("\0")
        except UnicodeError:
            path = ""
        if path.startswith("\\") and "\0" not in path:
            row["device_path"] = path
        else:
            row["review"] = True


def timestamp(row, ticks, offset, field):
    row.update(filetime=str(ticks), filetime_offset=offset)
    if stamp := filetime_utc(ticks):
        row[field] = stamp
    elif ticks:
        row["review"] = True


def execution(target, row, raw):
    name = row["name"]
    if target == "userassist":
        row.update(guid=row["path"].split("\\")[-2], executable=codecs.decode(name, "rot_13"))
        if not name or row["executable"].upper() == "UEME_CTLSESSION":
            row["review"] = True
            return
        at = {16: 8, 72: 60}.get(len(raw))
        if at is not None:
            row.update(run_count=struct.unpack_from("<I", raw, 4)[0], run_count_offset=row["value_offset"]+4)
    else:
        row.update(sid=row["path"].rsplit("\\", 1)[1], executable=name)
        at = 0 if len(raw) >= 8 else None
    if at is None or "\0" in name:
        row["review"] = True
    else:
        ticks, = struct.unpack_from("<Q", raw, at)
        timestamp(row, ticks, row["value_offset"]+at, "last_execution_utc")


def shim_records(row, raw, starts):
    """Map logical cache offsets back to REGF cells, including split 10ts records."""
    def physical(index):
        segment, within = divmod(index, SEGMENT)
        return starts[segment] + within

    def ranges(cursor, end):
        while cursor < end:
            size = min(end-cursor, SEGMENT-cursor % SEGMENT)
            yield [physical(cursor), size]
            cursor += size

    # Never search unknown legacy layouts for coincidental 10ts strings.
    header = int.from_bytes(raw[:4], "little")
    if raw.startswith(b"10ts"):
        pos = 0
    elif header in (0x30, 0x34) and header < len(raw):
        pos = header
    else:
        for pos in (0x30, 0x34):
            if raw.startswith(bytes(pos)+b"10ts"):
                break
        else:
            yield dict(row, review=True, reason="unknown_header", record_offset=starts[0], header_hex=raw[:4].hex())
            return

    while pos < len(raw):
        item = dict(row, record_offset=physical(pos), cache_offset=pos)
        if len(raw)-pos < 12 or raw[pos:pos+4] != b"10ts":
            yield dict(item, review=True, reason="invalid_record_header")
            return
        crc, length = struct.unpack_from("<II", raw, pos+4)
        start, end = pos+12, pos+12+length
        if length < 12 or end > len(raw):
            yield dict(item, review=True, reason="invalid_record_length")
            return
        item.update(record_bytes=end-pos, crc32=f"{crc:08x}", crc_checked=bool(crc))
        if pos//SEGMENT != (end-1)//SEGMENT:
            item["record_ranges"] = list(ranges(pos, end))
        pos = end
        if crc and zlib.crc32(raw[start:end]) != crc:
            yield dict(item, review=True, reason="crc_mismatch")
            continue
        size, = struct.unpack_from("<H", raw, start)
        at = start+2+size
        if not size or size % 2 or at+8 > end:
            yield dict(item, review=True, reason="invalid_path_length")
            continue
        try:
            executable = raw[start+2:at].decode("utf-16le").removesuffix("\0")
        except UnicodeError:
            executable = ""
        if not executable or "\0" in executable:
            yield dict(item, review=True, reason="invalid_path")
            continue
        item["executable"] = executable
        timestamp(item, struct.unpack_from("<Q", raw, at)[0], physical(at), "modified_utc")
        if at//SEGMENT != (at+7)//SEGMENT:
            item["filetime_ranges"] = list(ranges(at, at+8))
        yield item


def _utf16_head(raw):
    end = next((i for i in range(0, len(raw)-1, 2) if raw[i:i+2] == b"\0\0"), None)
    if not end:
        raise Fault("缺少完整的 UTF-16LE 名称")
    return raw[:end].decode("utf-16le")


def _shell_item(raw):
    """Read only the first ITEMID. Extension offsets are relative to the block, not the hive."""
    size = int.from_bytes(raw[:2], "little")
    if not 4 <= size <= len(raw):
        raise Fault("Shell Item 长度无效")
    item, kind = raw[:size], raw[2]
    if kind == 0x2f:
        drive = item[3:].partition(b"\0")[0]
        if not re.fullmatch(rb"[A-Za-z]:\\", drive):
            raise Fault("Shell 驱动器名无效")
        return dict(item_type=kind, name=drive.decode(), name_source="drive")
    if kind not in (0x31, 0x32) or size < 15:
        raise Fault("未支持的 Shell Item 类型")
    stop = item.find(b"\0", 14)
    if stop < 14:
        raise Fault("Shell Item 短名称截断")
    short = item[14:stop]
    try:
        name = short.decode("gbk")
    except UnicodeError:
        name = short.decode("cp1252", "replace")
    result = dict(item_type=kind, short_name=name, name_source="primary")
    at = (stop+2) & ~1
    for _ in range(32):
        if at+2 > size:
            break
        length = int.from_bytes(item[at:at+2], "little")
        if not length:
            break
        if length < 8 or at+length > size:
            raise Fault("Shell Item 扩展块越界")
        version, signature = struct.unpack_from("<HI", item, at+2)
        if signature == 0xbeef0004:
            block = item[at:at+length]
            minimum = {3: 20, 7: 38, 8: 42, 9: 46}.get(version)
            offset = int.from_bytes(block[16:18], "little")
            if minimum is None or length < minimum or offset and (offset < minimum or offset % 2):
                raise Fault("Shell Item 长名称扩展版本或偏移无效")
            name = _utf16_head(block[offset or minimum:])
            result.update(name_source="0xbeef0004", extension_version=version, name_offset=at+(offset or minimum))
            break
        at += length
    else:
        raise Fault("Shell Item 扩展过多")
    if not name or name in (".", "..") or "\\" in name or "/" in name:
        raise Fault("Shell Item 含无效路径分量")
    return dict(result, name=name)


def _inventory(target, key, values):
    raw_values, locations = {}, {}
    for name, (row, raw, kind) in values.items():
        if kind in (1, 2):
            value = raw.decode("utf-16le").removesuffix("\0")
        elif kind in (4, 11) and len(raw) == (4 if kind == 4 else 8):
            value = int.from_bytes(raw, "little")
        else:
            value = dict(hex=raw.hex(), type=kind)
        raw_values[row["name"]] = value
        locations[row["name"]] = row.get("value_offset")
    lookup = {k.casefold(): v for k, v in raw_values.items()}

    def first(*names):
        return next((lookup[k] for k in names if k in lookup), None)

    legacy = target == "amcache_legacy"
    body = dict(key, raw_values=raw_values, value_offsets=locations,
                name=first("name", "0"), publisher=first("publisher", "1"),
                version=first("version", "binfileversion", "fileversion", "productversion", "2", "5"),
                program_id=first("programid", "100"), key_time_semantics="registry_key_last_write",
                execution_proven=False)
    if target == "amcache_program":
        return dict(body, install_date=first("installdate"), root_dir_path=first("rootdirpath"),
                    program_source=first("source"), uninstall_string=first("uninstallstring"))
    file_id = first("fileid", "101")
    body.update(raw_file_id=file_id, lower_case_long_path=first("lowercaselongpath", "15"),
                binary_type=first("binarytype"), size=first("size", "6"), link_date=first("linkdate", "f", "0f"),
                layout="Root\\File" if legacy else "Root\\InventoryApplicationFile")
    if isinstance(file_id, str) and re.fullmatch(r"0000[0-9a-fA-F]{40}", file_id):
        body["sha1"] = file_id[4:].lower()
    return body


def _mru(values):
    ranks, valid = {}, False
    if "mrulistex" in values:
        _, data, kind = values["mrulistex"]
        if kind == 3 and len(data) % 4 == 0:
            for i, (number,) in enumerate(struct.iter_unpack("<I", data)):
                if number == 0xffffffff:
                    valid = i*4+4 == len(data)
                    break
                if str(number) in ranks or str(number) not in values:
                    break
                ranks[str(number)] = i
    return ranks, valid


class Hive:
    targets = TARGETS
    branches = BRANCHES

    def __init__(self, stream, size, check):
        self.stream, self.size, self.check = stream, size, check
        self.keys, self.indices, self.values = set(), set(), set()
        self.rows, self.cost = [], 0
        self.rid_keys, self.mapped = {}, set()
        self.allocated = bytearray()
        self.traces, self.trace_cost, self.trace_partial = [], 0, None
        self.cache_bytes = 0
        self.activity_bytes = 0

    def route(self, path, prefix, name):
        return route(prefix, name)

    def read(self, pos, size):
        if pos < 0 or size < 0 or pos+size > self.size:
            raise Fault("注册表偏移越界")
        self.stream.seek(pos)
        data = self.stream.read(size)
        if len(data) != size:
            raise Fault("注册表数据截断")
        return data

    def index(self, span):
        """One bit per aligned cell position, so links cannot target slack or free cells."""
        if span < BLOCK or span % BLOCK or span > MAX_BINS or BLOCK+span > self.size:
            raise Fault("注册表 hbin 范围或容量无效")
        self.allocated = bytearray(span//64)
        base = total = bins = 0
        while base < span:
            self.check()
            magic, offset, size = struct.unpack("<4sII", self.read(BLOCK+base, 12))
            if (magic != b"hbin" or offset != base or not BLOCK <= size <= 16*1024**2
                    or size % BLOCK or base+size > span):
                raise Fault("注册表 hbin 头或长度无效")
            block = self.read(BLOCK+base, size)
            pos = 32
            while pos < size:
                total += 1
                if total > 8_000_000:
                    raise Fault("注册表 cell 数量超出限制")
                if not total % 4096:
                    self.check()
                length, = struct.unpack_from("<i", block, pos)
                if not length or length % 8 or pos+abs(length) > size:
                    raise Fault("注册表 cell 长度越界或未对齐")
                if length < 0:
                    self.allocated[(base+pos)//64] |= 1 << (pos//8 % 8)
                pos += abs(length)
            base += size
            bins += 1
        return bins

    def cell(self, rel, minimum, cap=MAX_CELL):
        if (rel % 8 or not 0 <= rel//64 < len(self.allocated)
                or not self.allocated[rel//64] & (1 << (rel//8 % 8))):
            raise Fault("注册表指针未指向已分配 cell 起点")
        pos = BLOCK+rel
        length = -struct.unpack("<i", self.read(pos, 4))[0]-4
        if not minimum <= length <= cap:
            raise Fault("注册表 cell 截断或超过读取预算")
        return self.read(pos+4, length)

    def children(self, rel, depth=0):
        if rel in self.indices or depth > 8 or len(self.indices) >= MAX_KEYS:
            raise Fault("注册表子键索引循环或层级异常")
        self.indices.add(rel)
        data = self.cell(rel, 4)
        mode, count = struct.unpack_from("<2sH", data)
        width = 8 if mode in (b"lf", b"lh") else 4
        if mode not in (b"ri", b"li", b"lf", b"lh") or not count or 4+count*width > len(data):
            raise Fault("注册表子键索引签名或数量异常")
        for pos in range(4, 4+count*width, width):
            ref, = struct.unpack_from("<I", data, pos)
            if mode == b"ri":
                yield from self.children(ref, depth+1)
            else:
                yield ref

    def record(self, kind, body, rel):
        self.cost += len(encode(body))
        if self.cost > MAX_OUTPUT or len(self.rows) >= MAX_RECORDS:
            raise Fault("注册表提取结果超出预算")
        self.rows.append((kind, body, BLOCK+rel+4))

    def trace(self, kind, row, offset):
        # Keep the original identity/startup rows first even when the cache fills the budget.
        size = len(encode(row))
        if len(self.traces) >= MAX_RECORDS or self.trace_cost+size > MAX_OUTPUT:
            self.trace_partial = {"kind": kind, "offset": offset}
            return
        self.traces.append((kind, row, offset, size))
        self.trace_cost += size

    def big_value(self, pointer, length):
        magic, count, refs = struct.unpack_from("<2sHI", self.cell(pointer, 8, 64))
        if magic != b"db" or count != (length+SEGMENT-1)//SEGMENT or refs == pointer:
            raise Fault("注册表大值分段目录无效")
        offsets = struct.unpack_from(f"<{count}I", self.cell(refs, count*4, 65536))
        if len(set(offsets)) != count or {pointer, refs}.intersection(offsets):
            raise Fault("注册表大值分段重复或循环")
        data = bytearray()
        for rel in offsets:
            self.check()
            take = min(SEGMENT, length-len(data))
            data.extend(self.cell(rel, take, 65536)[:take])
        return data, [BLOCK+rel+4 for rel in offsets]

    def value(self, ref, key, target, username):
        if ref in self.values or len(self.values) >= MAX_KEYS:
            raise Fault("注册表值列表重复或过长")
        self.values.add(ref)
        data = self.cell(ref, 20, 65536)
        magic, n, size, pointer, kind, flags = struct.unpack_from("<2sHIIIH", data)
        if magic != b"vk" or len(data) < 20+n:
            raise Fault("注册表 vk 头或名称无效")
        name = decoded(data[20:20+n], flags & 1)
        if target == "rid":
            # SAM stores the RID in the *type* of the unnamed zero-length value.
            if name == "" and size in (0, 0x80000000) and kind:
                self.mapped.add(kind)
                self.record("sam_rid", {**key, "username": username, "rid": kind,
                                        "rid_offset": BLOCK+ref+4+12}, ref)
            return
        field = name.casefold()
        if isinstance(target, set) and field not in target:
            return
        if target == "usbstor" and field != "friendlyname":
            return
        if target == "shimcache" and field != "appcompatcache":
            return
        if target in ("bam", "dam") and not re.match(r"^(?:[A-Za-z]:)?\\", name):
            return
        inline, length = size >> 31, size & 0x7fffffff
        grouped = isinstance(target, str) and target in GROUPED
        if grouped:
            if target == "typed_path" and not re.fullmatch("url[1-9][0-9]{0,8}", field):
                return
            if target in ("recent_doc", "shellbag_entry") and not (
                    field == "mrulistex" or re.fullmatch("[0-9]{1,10}", field)):
                return
            self.activity_bytes += length+n+32
            if self.activity_bytes > 16*1024**2 or length > SEGMENT:
                self.trace_partial = dict(kind=target, offset=BLOCK+ref+4)
                return
        if inline and length > 4:
            raise Fault("注册表 vk 数据长度异常或超过单值预算")
        row = {**key, "name": name, "reg_type": TYPES.get(kind, kind), "value_bytes": length}
        offset = BLOCK+ref+4
        record = "registry_run" if target == "startup" else "registry_value"
        if target == "shimcache":
            if length > MAX_CELL or (length > SEGMENT and self.minor < 5):
                self.trace(target, dict(row, review=True, reason="unsupported_large_value"), offset)
                return
            if self.cache_bytes + length > MAX_CACHE_BYTES:
                self.trace_partial = {"kind": target, "offset": offset}
                return
            self.cache_bytes += length
        if length > SEGMENT:
            if target != "shimcache":
                raise Fault("注册表 vk 数据长度异常或超过单值预算")
            raw, starts = self.big_value(pointer, length)
            row.update(value_offset=starts[0], segment_count=len(starts))
        elif inline:
            raw = data[8:8+length]
            row["value_offset"] = offset+8
        elif length:
            raw = self.cell(pointer, length, 65536)[:length]
            row["value_offset"] = BLOCK+pointer+4
        else:
            raw = b""
        if grouped:
            row["vk_offset"] = offset
            return row, raw, kind
        if isinstance(target, str) and target != "startup":
            row["vk_offset"] = offset
            if target == "mounted_device" and kind in (1, 2, 3):
                mounted(row, raw)
            elif target == "usbstor" and kind in (1, 2):
                try:
                    row["friendly_name"] = raw.decode("utf-16le").removesuffix("\0")
                except UnicodeError:
                    row["review"] = True
            elif target == "shimcache" and kind == 3 and length:
                if length <= SEGMENT:
                    starts = [row["value_offset"]]
                for entry in shim_records(row, raw, starts):
                    self.check()
                    self.trace(target, entry, entry["record_offset"])
                    if self.trace_partial:
                        break
                return
            elif target in ("userassist", "bam", "dam") and kind == 3:
                execution(target, row, raw)
            else:
                row["review"] = True
            self.trace(target, row, offset)
            return
        if kind in (1, 2):
            try:
                value = raw.decode("utf-16le").removesuffix("\0")
            except UnicodeError as exc:
                raise Fault("注册表字符串编码无效") from exc
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in value) or len(value) > 2048:
                row["review"] = True
            else:
                row["value"] = value
        elif kind == 4 and length == 4 and target != "startup":
            row["value"] = int.from_bytes(raw, "little")
            if field in ("bias", "standardbias", "daylightbias", "activetimebias"):
                row["signed_minutes"] = int.from_bytes(raw, "little", signed=True)
        elif kind == 3 and field in ("standardstart", "daylightstart") and length == 16 and target != "startup":
            row["value"] = list(struct.unpack("<8H", raw))
        else:
            row["review"] = True
        self.record(record, row, ref)

    def activity(self, key, target, items, folder):
        folders = {}
        key = dict(key, key_modified_utc=key["last_write"])
        if target.startswith("amcache_"):
            try:
                body = _inventory(target, key, items)
            except UnicodeError:
                self.trace("registry_activity_issue", dict(key, reason="Amcache 字符串编码错误"), key["key_offset"])
            else:
                kind = "amcache_file" if target == "amcache_legacy" else target
                self.trace(kind, body, key["key_offset"])
            return folders
        ranks, valid = _mru(items)
        typed = target == "typed_path"
        names = [name for name in items if name != "mrulistex"]
        names.sort(key=lambda n: (int(n[3:]),) if typed else (ranks.get(n, MAX_KEYS), int(n)))
        for name in names:
            self.check()
            row, raw, kind = items[name]
            body = dict(key, value_name=row["name"], vk_offset=row["vk_offset"], value_offset=row.get("value_offset"))
            if not typed:
                body.update(mru_index=ranks.get(name), order_verified=valid and name in ranks)
            try:
                if typed and kind in (1, 2):
                    body.update(sequence=int(name[3:]), target_path=raw.decode("utf-16le").removesuffix("\0"))
                elif target == "recent_doc" and kind == 3:
                    body.update(target_name=_utf16_head(raw))
                elif target == "shellbag_entry" and kind == 3:
                    info = _shell_item(raw)
                    part = info["name"]
                    path = part if info["item_type"] == 0x2f or not folder else folder.rstrip("\\")+"\\"+part
                    if len(path) > 32768:
                        raise Fault("ShellBag 路径过长")
                    folders[name] = path
                    body.update(info, folder_path=path, path_complete=bool(re.match(r"^[A-Za-z]:\\", path)))
                else:
                    raise Fault("未识别的活动值类型")
            except (Fault, UnicodeError) as exc:
                self.trace("registry_activity_issue", dict(body, reason=str(exc), target=target), row["vk_offset"])
            else:
                self.trace(target, body, row["vk_offset"])
            if self.trace_partial:
                break
        return folders

    def visit(self, rel, path=(), prefix=(), parent=None, folders=None):
        if len(path) > (48 if prefix in BAGS else 16) or rel in self.keys or len(self.keys) >= MAX_KEYS:
            raise Fault("注册表 nk 循环或键数量、深度超过限制")
        self.keys.add(rel)
        if not len(self.keys) % 256:
            self.check()
        data = self.cell(rel, 76, 65536)
        magic, flags, modified = struct.unpack_from("<2sHQ", data)
        n, = struct.unpack_from("<H", data, 72)
        if magic != b"nk" or not n or 76+n > len(data):
            raise Fault("注册表 nk 头或名称无效")
        name = decoded(data[76:76+n], flags & 0x20)
        if "\\" in name or "\0" in name:
            raise Fault("注册表键名含无效字符")
        back, count, _, subkeys, _, values, refs = struct.unpack_from("<7I", data, 16)
        if parent is not None and back != parent:
            raise Fault("注册表 nk 父键不匹配")
        prefix = self.route(path, prefix, name)
        if parent is None and prefix is None:
            prefix = ()
        if prefix is None:
            return
        path = (*path, name)
        key = {"path": "\\".join(path), "last_write": filetime_utc(modified), "key_offset": BLOCK+rel+4}
        target = self.targets.get(prefix)
        folder = (folders or {}).get(name)
        subfolders = {}
        if prefix in TRACE_TARGETS and self.trace_partial:
            return
        if target == "usbstor":
            key.update(usb_instance(path))
        before = len(self.traces)
        if target == "sid_key":
            if len(self.rid_keys) >= MAX_RECORDS or int(name, 16) in self.rid_keys:
                raise Fault("SAM RID 条目重复或超出限制")
            self.rid_keys[int(name, 16)] = (key, rel)
        elif target and values:
            if values > MAX_KEYS:
                raise Fault("注册表值数量异常")
            data = self.cell(refs, values*4)
            items = {}
            for i, (ref,) in enumerate(struct.iter_unpack("<I", data[:values*4])):
                if not i % 256:
                    self.check()
                if item := self.value(ref, key, target, name):
                    field = item[0]["name"].casefold()
                    if field in items:
                        raise Fault("注册表活动值名称重复")
                    items[field] = item
                if self.trace_partial and prefix in TRACE_TARGETS:
                    break
            if items and not self.trace_partial:
                subfolders = self.activity(key, target, items, folder)
        if target == "usbstor" and before == len(self.traces) and not self.trace_partial:
            self.trace(target, key, key["key_offset"])
        if count and (prefix in self.branches or prefix in BAGS and target == "shellbag_entry"):
            if count > MAX_KEYS:
                raise Fault("注册表子键数量异常")
            found = 0
            for child in self.children(subkeys):
                found += 1
                if found > count:
                    break
                self.visit(child, path, prefix, rel, subfolders)
            if count != found:
                raise Fault("注册表 nk 与子键索引数量不一致")

    def header(self):
        head = self.read(0, BLOCK)
        magic, seq1, seq2, modified, major, minor, mode, fmt, root, span = struct.unpack_from("<4sIIQ6I", head)
        if magic != b"regf" or major != 1 or minor < 3 or mode != 0 or fmt != 1:
            raise Fault("未知 regf 格式或非主 Hive")
        checksum = reduce(xor, struct.unpack_from("<127I", head))
        checksum = {0: 1, 0xffffffff: 0xfffffffe}.get(checksum, checksum)
        if checksum != int.from_bytes(head[508:512], "little"):
            raise Fault("注册表 regf 头校验失败")
        self.minor = minor
        bins = self.index(span)
        return head, seq1 == seq2, modified, root, bins

    def parse(self):
        head, synchronized, modified, root, bins = self.header()
        self.visit(root)
        for rid, (key, rel) in self.rid_keys.items():
            if rid not in self.mapped:
                self.record("sam_rid", {**key, "username": None, "rid": rid}, rel)
        # Different control sets can disagree. Do not promote an ambiguous value to hive scope.
        props, conflicts = {}, set()
        for kind, body, _ in self.rows:
            if kind == "registry_value" and "value" in body:
                name = body["name"]
                if props.setdefault(name, body["value"]) != body["value"]:
                    conflicts.add(name)
        for name in conflicts:
            props.pop(name)
        for kind, row, offset, size in self.traces:
            if len(self.rows) >= MAX_RECORDS or self.cost+size > MAX_OUTPUT:
                self.trace_partial = {"kind": kind, "offset": offset}
                break
            self.cost += size
            self.rows.append((kind, row, offset))
        summary = {"format": "hive", "synchronized": synchronized, "last_write": filetime_utc(modified),
                   "root_cell": root, "name": head[48:112].decode("utf-16le", "replace").strip("\0"),
                   "properties": props, "conflicting_fields": sorted(conflicts),
                   "bins": bins, "keys_visited": len(self.keys), "entries": len(self.rows)}
        if self.trace_partial:
            summary.update(partial=True, trace_partial=self.trace_partial)
        return summary, self.rows


class _StorageHive(Hive):
    """Resolve Select first. Do not inspect services in any unselected control set."""

    def route(self, path, prefix, name):
        if not path:
            return ()
        branch = (*prefix, name.lower())
        if branch in self.targets or branch in self.branches:
            if branch in self.seen:
                raise Fault("注册表启动驱动路由存在重复键")
            self.seen.add(branch)
            return branch
        return None

    def lookup(self, root, targets):
        self.targets, self.seen = targets, set()
        self.branches = {path[:i] for path in targets for i in range(len(path))}
        self.keys.clear()
        self.indices.clear()
        self.values.clear()
        self.rows.clear()
        self.visit(root)
        result = {}
        for _, row, _ in self.rows:
            key = row["path"].rsplit("\\", 1)[-1].lower()
            if key in result or row["reg_type"] != "REG_DWORD" or "value" not in row:
                raise Fault("注册表启动驱动配置重复或类型无效")
            result[key] = row["value"]
        return result


def storage_drivers(stream, size, check) -> tuple[int | None, dict[str, int]]:
    hive = _StorageHive(stream, size, check)
    _, synchronized, _, root, _ = hive.header()
    if not synchronized:
        raise Fault("SYSTEM 序号不一致，无法确认当前控制集")
    current = hive.lookup(root, {("select",): {"current"}}).get("select")
    if current is None or not 1 <= current <= 999:
        return None, {}
    drivers = hive.lookup(root, {(f"controlset{current:03d}", "services", name): {"start"} for name in DRIVERS})
    return current, drivers
