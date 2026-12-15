"""Bounded REGF reader for machine identity, startup entries and SAM name-to-RID links."""
from __future__ import annotations

import re
import struct
from datetime import UTC, datetime, timedelta
from functools import reduce
from operator import xor

from ..board import SENSITIVE
from ..protocol import Fault, encode

BLOCK = 4096
MAX_BINS = 512 * 1024**2
MAX_CELL = 1024**2
MAX_KEYS = 100_000
MAX_RECORDS = 4096
MAX_OUTPUT = 4 * 1024**2
FILETIME_ORIGIN = datetime(1601, 1, 1, tzinfo=UTC)
VERSION = {"productname", "displayversion", "currentversion", "currentbuild", "currentbuildnumber",
           "currentmajorversionnumber", "currentminorversionnumber", "csdversion", "ubr", "releaseid",
           "editionid", "installationtype", "buildlab", "buildlabex", "installdate"}
ZONE = {"timezonekeyname", "standardname", "daylightname", "bias", "standardbias", "daylightbias",
        "activetimebias", "dynamicdaylighttimedisabled", "disableautodaylighttimeset",
        "standardstart", "daylightstart"}
# Only follow structural paths needed for these summaries. The real root NK name may be a GUID.
TARGETS = {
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
        if part in {"hkey_local_machine", "hkey_current_user", "software", "system", "sam", "wow6432node"}:
            return ()
        if re.fullmatch("controlset[0-9]{3}|currentcontrolset", part):
            part = "controlset"
    elif prefix == ("domains", "account", "users"):
        if re.fullmatch("[0-9a-f]{8}", part):
            part = "rid"
        elif part != "names":
            return None
    elif prefix == ("domains", "account", "users", "names"):
        part = "user"
    path = (*prefix, part)
    return path if path in BRANCHES or path in TARGETS else None


def decoded(raw, compressed):
    if len(raw) > 2048:
        raise Fault("注册表名称过长")
    try:
        return raw.decode("latin1" if compressed else "utf-16le")
    except UnicodeError as exc:
        raise Fault("注册表名称编码无效") from exc


class Hive:
    def __init__(self, stream, size, check):
        self.stream, self.size, self.check = stream, size, check
        self.keys, self.indices, self.values = set(), set(), set()
        self.rows, self.cost = [], 0
        self.rid_keys, self.mapped = {}, set()
        self.allocated = bytearray()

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
        if target != "startup" and field not in target:
            return
        inline, length = size >> 31, size & 0x7fffffff
        if (inline and length > 4) or length > 16344:
            raise Fault("注册表 vk 数据长度异常或超过单值预算")
        row = {**key, "name": name, "reg_type": TYPES.get(kind, kind), "value_bytes": length}
        record = "registry_run" if target == "startup" else "registry_value"
        if inline:
            raw = data[8:8+length]
            row["value_offset"] = BLOCK+ref+4+8
        elif length:
            raw = self.cell(pointer, length, 65536)[:length]
            row["value_offset"] = BLOCK+pointer+4
        else:
            raw = b""
        if kind in (1, 2):
            try:
                value = raw.decode("utf-16le").removesuffix("\0")
            except UnicodeError as exc:
                raise Fault("注册表字符串编码无效") from exc
            if target == "startup" and (not STARTUP.fullmatch(value) or SENSITIVE.search(value)):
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

    def visit(self, rel, path=(), prefix=(), parent=None):
        if len(path) > 16 or rel in self.keys or len(self.keys) >= MAX_KEYS:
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
        prefix = route(prefix, name)
        if parent is None and prefix is None:
            prefix = ()
        if prefix is None:
            return
        path = (*path, name)
        key = {"path": "\\".join(path), "last_write": filetime_utc(modified), "key_offset": BLOCK+rel+4}
        target = TARGETS.get(prefix)
        if target == "sid_key":
            if len(self.rid_keys) >= MAX_RECORDS or int(name, 16) in self.rid_keys:
                raise Fault("SAM RID 条目重复或超出限制")
            self.rid_keys[int(name, 16)] = (key, rel)
        elif target and values:
            if values > MAX_KEYS:
                raise Fault("注册表值数量异常")
            data = self.cell(refs, values*4)
            for i, (ref,) in enumerate(struct.iter_unpack("<I", data[:values*4])):
                if not i % 256:
                    self.check()
                self.value(ref, key, target, name)
        if count and prefix in BRANCHES:
            if count > MAX_KEYS:
                raise Fault("注册表子键数量异常")
            found = 0
            for child in self.children(subkeys):
                found += 1
                if found > count:
                    break
                self.visit(child, path, prefix, rel)
            if count != found:
                raise Fault("注册表 nk 与子键索引数量不一致")

    def parse(self):
        head = self.read(0, BLOCK)
        magic, seq1, seq2, modified, major, minor, mode, fmt, root, span = struct.unpack_from("<4sIIQ6I", head)
        if magic != b"regf" or major != 1 or minor < 3 or mode != 0 or fmt != 1:
            raise Fault("未知 regf 格式或非主 Hive")
        checksum = reduce(xor, struct.unpack_from("<127I", head))
        checksum = {0: 1, 0xffffffff: 0xfffffffe}.get(checksum, checksum)
        if checksum != int.from_bytes(head[508:512], "little"):
            raise Fault("注册表 regf 头校验失败")
        bins = self.index(span)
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
        summary = {"format": "hive", "synchronized": seq1 == seq2, "last_write": filetime_utc(modified),
                   "root_cell": root, "name": head[48:112].decode("utf-16le", "replace").strip("\0"),
                   "properties": props, "conflicting_fields": sorted(conflicts),
                   "bins": bins, "keys_visited": len(self.keys), "entries": len(self.rows)}
        return summary, self.rows
