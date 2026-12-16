"""Read checked EVTX records and their bounded, chunk-local BinXML payloads."""
from __future__ import annotations

import math
import struct
import uuid
import zlib
from dataclasses import dataclass, field
from datetime import datetime

from ..protocol import Fault, encode
from .hive import filetime_utc
from .pcap import seconds

BLOCK = 4096
CHUNK = 65536
MAX_CHUNKS = 4096
MAX_RECORDS = 4096
MAX_SLOTS = 1024
# The token 0x0e is an optional substitution. In value descriptors 0x0e denotes
# bytes, while 0x21 denotes a nested BinXML fragment (MS-EVEN6, 2.2.12).
MAX_TOKENS = 8192
MAX_EXPANDED = 512 * 1024
MAX_OUTPUT = 16 * 1024**2
MAX_DEPTH = 32
MAX_FRAGMENTS = 8
WIDTHS = {3: 1, 4: 1, 5: 2, 6: 2, 7: 4, 8: 4, 9: 8, 10: 8, 11: 4, 12: 8, 13: 4,
          15: 16, 17: 8, 18: 16, 20: 4, 21: 8, 22: 8}
VALUE_TYPES = frozenset(WIDTHS) | {0, 1, 2, 14, 16, 19, 33}
CATEGORIES = {
    4624: "logon_success", 4625: "logon_failure", 4634: "logoff", 4647: "logoff",
    4648: "explicit_credentials", 1149: "rdp_authentication", 21: "rdp_logon", 22: "rdp_shell",
    24: "rdp_disconnect", 25: "rdp_reconnect", 4778: "rdp_reconnect", 4779: "rdp_disconnect",
    4672: "special_privileges", 4720: "account_created", 4722: "account_enabled",
    4724: "account_password_reset", 4726: "account_deleted", 4728: "group_member_added",
    4732: "group_member_added", 4756: "group_member_added", 4688: "process_creation",
    4698: "task_created", 4699: "task_deleted", 4702: "task_updated", 7045: "service_install",
    106: "task_registered", 200: "task_action", 4104: "powershell_script_block",
    1102: "audit_clear", 104: "audit_clear",
}
HIGHLIGHTS = {
    "LogonType": "logon_type", "TargetUserName": "target_user_name",
    "TargetDomainName": "target_domain_name", "TargetUserSid": "target_user_sid",
    "TargetSid": "target_sid", "TargetLogonId": "target_logon_id",
    "IpAddress": "ip_address", "IpPort": "ip_port", "WorkstationName": "workstation_name",
    "Status": "status", "SubStatus": "sub_status", "FailureReason": "failure_reason",
    "SubjectUserName": "subject_user_name", "SubjectDomainName": "subject_domain_name",
    "SubjectLogonId": "subject_logon_id", "SubjectUserSid": "subject_user_sid",
    "TargetServerName": "target_server_name", "AuthenticationPackageName": "authentication_package",
    "AccountName": "account_name", "AccountDomain": "account_domain", "SessionName": "session_name",
    "ClientName": "client_name", "ClientAddress": "client_address", "SessionID": "session_id",
    "LogonID": "logon_id", "MemberName": "member_name", "MemberSid": "member_sid",
    "PrivilegeList": "privilege_list", "NewProcessName": "new_process_name",
    "NewProcessId": "new_process_id", "CommandLine": "command_line", "ProcessName": "process_name",
    "ProcessId": "process_id", "ParentProcessName": "parent_process_name", "TaskName": "task_name",
    "TaskContent": "task_content", "TaskContentNew": "task_content_new", "ActionName": "action_name",
    "UserContext": "user_context", "UserName": "user_name", "ServiceName": "service_name",
    "ImagePath": "image_path", "ServiceType": "service_type", "StartType": "start_type",
    "ScriptBlockText": "script_block_text", "ScriptBlockId": "script_block_id",
    "MessageNumber": "message_number", "MessageTotal": "message_total", "Path": "path",
    "Channel": "channel", "BackupPath": "backup_path",
}


def number(raw, kind):
    if kind in (1, 2) and len(raw) <= 16:
        try:
            text = raw.decode("utf-16le" if kind == 1 else "ascii").removesuffix("\0")
        except UnicodeError as exc:
            raise Fault("EventID 编码无效") from exc
        if not text.isascii() or not text.isdigit():
            raise Fault("EventID 并非数字")
        value = int(text)
    elif (kind in (4, 6, 8, 20) and len(raw) == WIDTHS[kind]) or (kind == 21 and len(raw) == 4):
        value = int.from_bytes(raw, "little")
    else:
        raise Fault("未知 EventID 类型或宽度")
    if value > 65535:
        raise Fault("EventID 超出 UInt16 范围")
    return value


def _scalar(raw, kind):
    size = len(raw)
    if kind == 0 and not size:
        return None
    if kind in (1, 2):
        return raw.decode("utf-16le" if kind == 1 else "cp1252").removesuffix("\0")
    if kind == 14:
        return raw.hex()
    if kind == 19 and size >= 8 and raw[0] == 1 and raw[1] <= 15 and size == 8+4*raw[1]:
        authority = int.from_bytes(raw[2:8], "big")
        return f"S-{raw[0]}-{authority}" + "".join(f"-{n}" for n, in struct.iter_unpack("<I", raw[8:]))
    if kind == 13 and size in (1, 4):
        return bool(int.from_bytes(raw, "little"))
    if kind == 16 and size in (4, 8):
        return int.from_bytes(raw, "little")
    if kind == 21 and size == 4:  # Older 32-bit EventID representation.
        return f"0x{int.from_bytes(raw, 'little'):08x}"
    if WIDTHS.get(kind) != size:
        raise ValueError
    if 3 <= kind <= 10:
        return int.from_bytes(raw, "little", signed=bool(kind % 2))
    if kind in (11, 12):
        value, = struct.unpack("<f" if size == 4 else "<d", raw)
        if math.isfinite(value):
            return value
    if kind == 15:
        return str(uuid.UUID(bytes_le=bytes(raw)))
    if kind == 17:
        if stamp := filetime_utc(int.from_bytes(raw, "little")):
            return stamp
    if kind == 18:
        y, m, _, d, h, minute, sec, ms = struct.unpack("<8H", raw)
        return datetime(y, m, d, h, minute, sec, ms*1000).isoformat(timespec="milliseconds")
    if kind in (20, 21, 22):
        return f"0x{int.from_bytes(raw, 'little'):0{size*2}x}"
    raise ValueError


def _decode(raw, kind):
    if not kind & 0x80:
        return _scalar(raw, kind)
    item = kind & 0x7f
    if item in (1, 2):
        text = _scalar(raw, item)
        if text.count("\0") < MAX_SLOTS:
            return text.split("\0") if raw else []
    elif (width := WIDTHS.get(item)) and len(raw) % width == 0 and len(raw)//width <= MAX_SLOTS:
        return [_scalar(raw[i:i+width], item) for i in range(0, len(raw), width)]
    raise ValueError


def _group(pairs):
    grouped = {}
    for key, value in pairs:
        grouped.setdefault(key, []).append(value)
    return {key: items[0] if len(items) == 1 else items for key, items in grouped.items()}


@dataclass(slots=True)
class _Value:
    data: object
    kind: int
    offset: int
    raw: bytes
    expected: int


@dataclass(slots=True)
class _Element:
    name: str
    attrs: dict = field(default_factory=dict)
    children: list = field(default_factory=list)

    @property
    def local(self):
        return self.name.rsplit(":", 1)[-1]

    def text(self):
        values = [v.data for v in self.children if isinstance(v, _Value)]
        if len(values) == 1:
            return values[0]
        return "".join(values) if all(isinstance(v, str) for v in values) else values

    def tree(self, *, attributes=True):
        result = {"@"+k: v for k, v in self.attrs.items()} if attributes else {}
        result.update(_group((n.name, n.tree()) for n in self.children if isinstance(n, _Element)))
        if not result:
            return self.text()
        if any(isinstance(v, _Value) for v in self.children):
            result["#text"] = self.text()
        return result

    def leaves(self):
        if any(isinstance(child, _Value) for child in self.children):
            yield self.local, self.text()
        for child in self.children:
            if isinstance(child, _Element):
                yield from child.leaves()


class _Record:
    def __init__(self, templates):
        self.templates = templates
        self.tokens = MAX_TOKENS
        self.depth = 0
        self.remaining = MAX_EXPANDED
        self.fields = {}
        self.unknown = {}
        self.issues = []
        self.root = None

    def charge(self, size=0):
        self.tokens -= 1
        self.remaining -= size
        if self.tokens < 0 or self.remaining < 0:
            raise Fault("BinXML 节点数或展开字节超过预算")

    def opaque(self, raw, kind, offset):
        if offset not in self.unknown:
            self.unknown[offset] = {"type_code": kind, "chunk_offset": offset, "raw_hex": raw.hex()}
        return self.unknown[offset]

    def project(self):
        row = self.fields
        root = self.root
        if not root or root.local != "Event":
            raise Fault(self.issues[0] if self.issues else "未定位 Event 元素")
        items, users, extras = [], [], []
        for section in root.children:
            if not isinstance(section, _Element):
                continue
            if section.local == "System":
                for node in section.children:
                    if not isinstance(node, _Element):
                        continue
                    if node.local == "EventID":
                        if "Qualifiers" in node.attrs:
                            row["qualifiers"] = node.attrs["Qualifiers"]
                    elif node.local == "Provider" and "Name" in node.attrs:
                        row["provider"] = node.attrs["Name"]
                    elif node.local == "Security" and "UserID" in node.attrs:
                        row["security_sid"] = node.attrs["UserID"]
                    elif node.local in ("Computer", "Channel"):
                        row[node.local.lower()] = node.text()
            elif section.local == "EventData":
                for node in section.children:
                    if isinstance(node, _Element) and node.local == "Data":
                        entry = {"name": node.attrs.get("Name"), "value": node.tree(attributes=False)}
                        if attributes := {k: v for k, v in node.attrs.items() if k != "Name"}:
                            entry["attributes"] = attributes
                        if len(node.children) == 1 and isinstance(node.children[0], _Value):
                            value = node.children[0]
                            entry.update(type_code=value.kind, chunk_offset=value.offset)
                        items.append(entry)
                    elif isinstance(node, _Element):
                        extras.append((node.name, node.tree()))
                    else:
                        extras.append(("#text", node.data))
            elif section.local == "UserData":
                users.append(section)
        data = _group((e["name"], e["value"]) for e in items if isinstance(e["name"], str))
        if items or extras:
            row.update(event_data=data, event_data_items=items,
                       event_data_unnamed=[e["value"] for e in items if e["name"] is None])
        if extras:
            row["event_data_extra"] = _group(extras)
        if users:
            trees = [u.tree() for u in users]
            row["user_data"] = trees[0] if len(trees) == 1 else trees
        if self.unknown:
            row["unknown_values"] = list(self.unknown.values())
        event_id = row.get("event_id")
        if event_id in CATEGORIES:
            names = dict(HIGHLIGHTS)
            if event_id == 1149:
                names.update(Param1="target_user_name", Param2="target_domain_name", Param3="ip_address")
            elif event_id in (21, 22, 24, 25):
                names.update(User="target_user_name", Address="ip_address")
            sources = list(data.items()) + [pair for user in users for pair in user.leaves()]
            row.update(category=CATEGORIES[event_id],
                       highlights=_group((names[k], v) for k, v in sources if k in names))
        return row


class BinXML:
    """All offsets are relative to one validated chunk. Never resolve templates across chunks."""
    def __init__(self, chunk, pos, end, state=None, nesting=0):
        if not 0 <= pos <= end <= len(chunk) or nesting > MAX_FRAGMENTS:
            raise Fault("BinXML 片段越界或嵌套过深")
        self.chunk, self.pos, self.end = chunk, pos, end
        self.state, self.nesting = state, nesting
        self.slots = None

    def take(self, count):
        start = self.pos
        if count < 0 or start+count > self.end:
            raise Fault("BinXML 片段越界")
        self.pos += count
        return self.chunk[start:self.pos]

    def read(self, count):
        return int.from_bytes(self.take(count), "little")

    def peek(self):
        return self.chunk[self.pos] if self.pos < self.end else None

    def name(self):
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
        self.state.charge(length*2)
        try:
            return self.chunk[offset+8:end-2].decode("utf-16le")
        except UnicodeError as exc:
            raise Fault("BinXML 名称编码无效") from exc

    def fragment(self):
        if self.peek() == 15 and self.take(4) != b"\x0f\x01\x01\x00":
            raise Fault("未知 BinXML 片段版本")

    def instance(self):
        _, _, ident, ref = struct.unpack("<BBII", self.take(10))
        templates = self.state.templates
        if ref == self.pos:
            self.take(20)
            length = self.read(4)
            start = self.pos
            self.take(length)
            templates[ref] = (ident, start, self.pos)
        elif ref not in templates or templates[ref][0] != ident or templates[ref][2] > self.pos:
            raise Fault("BinXML 模板引用未解析")
        _, start, end = templates[ref]
        body = BinXML(self.chunk, start, end, self.state, self.nesting)
        count = self.read(4)
        if count > MAX_SLOTS:
            raise Fault("BinXML 替换槽数量异常")
        descriptors = self.take(4*count)
        body.slots = []
        for size, kind, _ in struct.iter_unpack("<HBB", descriptors):
            offset = self.pos
            raw = self.take(size)
            body.slots.append((kind, offset, raw))
            if (kind & 0x7f) not in VALUE_TYPES:
                self.state.charge(size)
                self.state.opaque(raw, kind, offset)
        body.fragment()
        return body

    def value(self, *, attribute=False):
        token = self.read(1) & ~0x40
        if token in (13, 14):
            index, expected = self.read(2), self.read(1)
            if self.slots is None or index >= len(self.slots):
                raise Fault("BinXML 替换槽越界")
            kind, offset, raw = self.slots[index]
            if token == 14 and kind == 0:
                self.state.charge()
                return None
        elif token in (5, 7, 8):
            kind = expected = self.read(1) if token == 5 else 1
            if token == 8:
                size = 2
            elif kind in (1, 2, 14):
                size = self.read(2)*(2 if kind == 1 else 1)
            elif kind == 19 and self.pos+2 <= self.end:
                size = 8+4*self.chunk[self.pos+1]
            elif kind == 13 and self.end-self.pos == (1 if attribute else 2):
                size = 1
            elif kind == 21 and not attribute and self.end-self.pos == 5 and self.chunk[self.end-1] == 4:
                # Preserve the old four-byte literal form only at a checked element end.
                size = 4
            elif kind in WIDTHS:
                size = WIDTHS[kind]
            else:
                # An opaque literal has no descriptor. Only its enclosing checked
                # boundary is available, so do not scan for more tokens in its bytes.
                size = self.end-self.pos-int(not attribute)
            offset = self.pos
            raw = self.take(size)
        elif token == 9:
            name = self.name()
            data = {"amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'"}.get(name, f"&{name};")
            return _Value(data, 1, self.pos, b"", 1)
        else:
            raise Fault("不支持的 BinXML 值节点")
        self.state.charge(len(raw)+8)
        # A binary value can carry a fragment. A leading byte alone is not
        # sufficient evidence: require a complete bounded header or element.
        binary_xml = kind == 14 and (
            raw.startswith((b"\x0f\x01\x01\0", b"\x0c\x01")) or
            (len(raw) > 9 and raw[0] in (1, 0x41) and int.from_bytes(raw[1:5], "little") in (len(raw)-5, len(raw)-6)))
        if not attribute and (kind == 33 or binary_xml):
            before = self.state.templates.copy()
            try:
                nested = BinXML(self.chunk, offset, offset+len(raw), self.state, self.nesting+1)
                node = nested.document()
                if nested.pos < nested.end and any(nested.chunk[nested.pos:nested.end]):
                    raise Fault("BinXML 子片段尾部数据异常")
                return node
            except Fault as exc:
                # A malformed candidate cannot seed template references in later records.
                self.state.templates.clear()
                self.state.templates.update(before)
                if kind == 33:
                    self.state.issues.append(str(exc))
        try:
            data = _decode(raw, kind)
        except (ValueError, OverflowError):
            data = self.state.opaque(raw, kind, offset)
        return _Value(data, kind, offset, raw, expected)

    def attributes(self):
        size = self.read(4)
        end = self.pos+size
        if end > self.end:
            raise Fault("BinXML 属性长度越界")
        outer, self.end = self.end, end
        attrs = {}
        while self.pos < end:
            if self.read(1) not in (6, 0x46):
                raise Fault("BinXML 属性节点无效")
            name = self.name()
            if name in attrs:
                raise Fault("BinXML 属性重名")
            parts = _Element(name)
            omit = False
            while self.pos < end and self.peek() not in (6, 0x46):
                value = self.value(attribute=True)
                if value is None:
                    omit = True
                else:
                    parts.children.append(value)
            if not omit:
                attrs[name] = parts.text()
        self.end = outer
        return attrs

    def element(self, path):
        # A fragment starts a new path for selection, but shares the enclosing
        # record's depth and expansion budgets.
        if self.state.depth >= MAX_DEPTH:
            raise Fault("BinXML 元素层级无效")
        self.state.depth += 1
        try:
            return self._element(path)
        finally:
            self.state.depth -= 1

    def _element(self, path):
        tag = self.read(1)
        if tag not in (1, 0x41):
            raise Fault("BinXML 起始元素无效")
        dep = self.read(2) if self.slots is not None else 0xffff
        length = self.read(4)
        outer = self.end
        if length > outer-self.pos:
            raise Fault("BinXML 元素长度越界")
        self.end = self.pos + length
        if dep != 0xffff:
            if dep >= len(self.slots):
                raise Fault("BinXML 依赖槽越界")
            if self.slots[dep][0] == 0:
                self.state.charge()
                self.pos, self.end = self.end, outer
                return None
        node = _Element(self.name())
        if not path and not self.nesting:
            self.state.root = node
        path = (*path, node.local)
        if tag & 0x40:
            node.attrs = self.attributes()
        close = self.read(1)
        omit = False
        if close == 2:
            while self.peek() != 4:
                if self.peek() in (1, 0x41):
                    child = self.element(path)
                else:
                    child = self.value()
                    if child is None:
                        omit = True
                if child is not None:
                    node.children.append(child)
            self.take(1)
        elif close != 3:
            raise Fault("BinXML 元素开标签未闭合")
        if self.pos != self.end:
            raise Fault("BinXML 元素长度不匹配")
        self.end = outer
        if omit:
            return None
        # Only an exact, direct System child can supply the record's event ID.
        if not self.nesting and path == ("Event", "System", "EventID"):
            try:
                if len(node.children) != 1 or not isinstance(node.children[0], _Value):
                    raise Fault("EventID 非单个值")
                value = node.children[0]
                if value.expected != value.kind:
                    raise Fault("EventID 替换槽类型不匹配")
                if "event_id" in self.state.fields:
                    raise Fault("EventID 重复")
                self.state.fields.update(event_id=number(value.raw, value.kind), event_id_offset=value.offset)
            except Fault as exc:
                self.state.fields.update(event_id=None, id_status=str(exc))
                self.state.fields.pop("event_id_offset", None)
        return node

    def document(self):
        self.fragment()
        body = self.instance() if self.peek() == 12 else self
        node = body.element(())
        if body is not self and body.pos != body.end and any(body.chunk[body.pos:body.end]):
            raise Fault("BinXML 模板尾部数据异常")
        if node is None:
            raise Fault("BinXML 根元素缺失")
        return node

    def event(self, templates):
        self.state = state = _Record(templates)
        try:
            self.document()
        except Fault as exc:
            state.issues.append(str(exc))
        fields = state.project()
        if fields.get("event_id") is None:
            fields.setdefault("id_status", state.issues[0] if state.issues else "未定位 System/EventID")
        if state.issues:
            fields["payload_status"] = state.issues[0]
        return fields

    def event_id(self, templates):
        fields = self.event(templates)
        if "id_status" in fields:
            raise Fault(fields["id_status"])
        return fields["event_id"], fields["event_id_offset"]


def records(chunk, base, check, budget, output_budget=MAX_OUTPUT):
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
               "filetime": str(ticks), "size": length,
               # The event clock comes from the record header, independently of provider fields.
               "clock_source": {"utc": stamp, "byte_range": [base+pos+16, base+pos+24]}}
        try:
            fields = BinXML(chunk, pos+24, end-4).event(templates)
            if "event_id_offset" in fields:
                fields["event_id_offset"] += base
            row.update(fields)
        except Fault as exc:
            # Preserve verified framing and FILETIME even for an unsupported provider template.
            row["id_status"] = str(exc)
        output_budget -= len(encode(row))
        if output_budget < 0:
            return rows, base+pos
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
    remaining = MAX_OUTPUT
    for i in range(count):
        check()
        offset = BLOCK+i*CHUNK
        if i >= MAX_CHUNKS or len(rows) >= MAX_RECORDS:
            resume = offset
            break
        scanned += 1
        try:
            chunk_rows, resume = records(stream.read(CHUNK), offset, check, MAX_RECORDS-len(rows), remaining)
        except Fault as exc:
            rejected += 1
            if len(reasons) < 8:
                reasons.append({"offset": offset, "reason": str(exc)})
            continue
        rows.extend(chunk_rows)
        remaining -= sum(len(encode(row)) for _, row, _ in chunk_rows)
        if resume:
            break
    if rejected and rejected == scanned:
        raise Fault(reasons[0]["reason"])
    unresolved = sum(row["event_id"] is None for _, row, _ in rows)
    incomplete = sum("payload_status" in row or "unknown_values" in row for _, row, _ in rows)
    summary = {"format": "EVTX", "version": f"{major}.{minor}", "dirty": bool(flags & 1),
               "chunks": count, "checked": scanned, "invalid_chunks": rejected, "errors": reasons,
               "records": len(rows), "unresolved": unresolved,
               "incomplete_payloads": incomplete,
               "partial": bool(rejected or resume or unresolved or incomplete), "next_offset": resume,
               "unused_bytes": size-BLOCK-count*CHUNK}
    return summary, rows
