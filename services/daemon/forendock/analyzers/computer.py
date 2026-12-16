"""Host artifacts, structured document properties and local inference model headers."""
from __future__ import annotations

import hashlib
import io
import json
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
from datetime import UTC, datetime, timedelta

from ..dependencies import check_sqlite_inputs, sqlite_companions
from ..microtools import scan
from ..mobile.formats import _json_preflight, _pointer
from ..native import (desktop_browser, desktop_mail, ese, evtx, macos_linux, remote_control, usnjrnl,
                      windows_artifacts, wxapkg)
from ..native.archives import safe_path, zip_preflight
from ..native.configs import port, safe_name
from ..native.hive import Hive
from ..native.media import exact
from ..native.members import verified_stream
from ..protocol import Fault, encode
from ..timeline import time_columns

TRACK = "computer"
CONNECTION_BYTES = 2**20
CONNECTION_FIELDS = 16384
LNK_CLSID = bytes.fromhex("0114020000000000c000000000000046")
MODEL_TYPES = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?",
               10: "Q", 11: "q", 12: "d"}
MODEL_FIELDS = {"general.name", "general.architecture", "general.file_type", "general.size_label",
                "general.author", "general.quantization_version", "general.license", "tokenizer.ggml.model"}


def xml_root(raw):
    if len(raw) > 2**20 or re.search(rb"<!\s*(?:DOCTYPE|ENTITY)\b", raw.replace(b"\0", b""), re.I):
        raise Fault("文档 XML 太大或包含 DTD")
    try:
        return ET.fromstring(raw)
    except ET.ParseError as exc:
        raise Fault("文档 XML 解析失败") from exc


def local(tag):
    return tag.rsplit("}", 1)[-1]


def windows_time(ticks):
    if not ticks:
        return None
    try:
        return (datetime(1601, 1, 1, tzinfo=UTC) + timedelta(microseconds=ticks//10)).isoformat()
    except OverflowError:
        return None


def link_data(raw):
    if len(raw) < 76 or raw[:4] != b"L\0\0\0" or raw[4:20] != LNK_CLSID:
        raise Fault("不是有效 Shell Link")
    flags, attrs, created, accessed, modified, size = struct.unpack_from("<IIQQQI", raw, 20)
    out = {"created_utc": windows_time(created), "accessed_utc": windows_time(accessed),
           "modified_utc": windows_time(modified), "file_size": size, "attributes": attrs}
    pos = 76
    if flags & 1:
        if pos + 2 > len(raw):
            raise Fault("LNK IDList 长度缺失")
        pos += 2 + struct.unpack_from("<H", raw, pos)[0]
        if pos > len(raw):
            raise Fault("LNK IDList 截断")
    if flags & 2:
        pos = windows_artifacts.link_info(raw, pos, out)
    for i, name in enumerate(("description", "relative_path", "working_directory", None, "icon")):
        if flags & (4 << i):
            if pos+2 > len(raw):
                raise Fault("LNK 文本长度缺失")
            length = int.from_bytes(raw[pos:pos+2], "little") * (2 if flags & 128 else 1)
            pos += 2
            if pos+length > len(raw):
                raise Fault("LNK 文本截断")
            if name:
                out[name] = raw[pos:pos+length].decode("utf-16le" if flags & 128 else "cp1252", "replace")[:300]
            pos += length
    windows_artifacts.link_extra(raw, pos, out)
    return out


def windows_registry(raw):
    if raw.startswith(b"regf"):
        return Hive(io.BytesIO(raw), len(raw), lambda: None).parse()[0]
    text = raw.decode("utf-16" if raw.startswith(b"\xff\xfe") else "utf8", "replace")
    if not text.lstrip("\ufeff").startswith(("Windows Registry Editor Version", "REGEDIT4")):
        raise Fault("未识别注册表导出版本")
    keys = re.findall(r"^\[([^]\n]{1,240})\]", text, re.M)
    info = {}
    for name, value in re.findall(r'^"(\w+)"="([^"\r\n]{1,180})"', text, re.M):
        if name in {"ProductName", "DisplayVersion", "CurrentBuild", "ComputerName", "InstallDate"}:
            info[name] = value
    return {"format": "reg", "keys": keys[:32], "properties": info}


def windows_binary(ctx):
    # Publish findings only after verifying the entire stream against the case identity.
    size = ctx.node["size"]
    with verified_stream(ctx.ws, ctx.node, ctx.check) as stream:
        if ctx.head.startswith(b"regf"):
            kind = "registry"
            summary, rows = Hive(stream, size, ctx.check).parse()
        else:
            kind = "evtx"
            summary, rows = evtx.parse(stream, size, ctx.check)
    ctx.add(TRACK, kind, summary)
    for fact, body, offset in rows:
        ctx.add(TRACK, fact, body, offset=offset)
    if summary.get("synchronized") is False:
        ctx.flag("注册表头序号不一致，未重放事务日志")
    if partial := summary.get("trace_partial"):
        ctx.flag(f"注册表深层痕迹达到预算，请从 {partial['kind']} 偏移 {partial['offset']} 复核")
    if summary.get("next_offset") is not None:
        ctx.flag("EVTX 达到解析预算，剩余记录请按摘要偏移复核")
    if summary.get("invalid_chunks"):
        raise Fault("EVTX 存在校验失败的块，仅收录通过校验的记录")


def os_release(raw):
    values = {}
    for line in raw.decode("utf8", "replace").splitlines():
        k, _, v = line.partition("=")
        if k in {"NAME", "VERSION", "ID", "VERSION_ID", "PRETTY_NAME", "BUILD_ID", "ID_LIKE"}:
            values[k] = v.strip().strip("\"'")[:160]
    summary = " ".join(values.values()).lower()
    family = ("UOS" if "uos" in summary or "uniontech" in summary else
              "Kylin" if "kylin" in summary or "麒麟" in summary else values.get("ID", "Linux"))
    return {"family": family, "properties": values}


def _xsh_sections(text):
    sections, occurrences = {}, []
    section, repeated = None, False
    for line, raw in enumerate(io.StringIO(text, newline=""), 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        if header := re.fullmatch(r"\[(.+)\]\s*(?:[;#].*)?", stripped):
            section = header[1]
            sections.setdefault(section, {})
            if len(sections) > CONNECTION_FIELDS:
                raise Fault(f"会话配置第 {line} 行超过节数量预算")
            continue
        key, sep, value = raw.rstrip("\r\n").partition("=")
        key = key.strip()
        if section is None or not sep or not key:
            raise Fault(f"会话配置第 {line} 行缺少节名或键值分隔符")
        if len(occurrences) >= CONNECTION_FIELDS:
            raise Fault(f"会话配置第 {line} 行超过键值数量预算")
        occurrences.append({"section": section, "key": key, "value": value, "line": line})
        if key in sections[section]:
            repeated = True
        else:
            sections[section][key] = value
    return sections, occurrences if repeated else None


class _RepeatedObject(list):
    """Distinguish an ordered JSON object with repeated keys from a JSON array."""


def _json_members(node, segments=()):
    # Build a full pointer only for emitted fields, never for every array element.
    if isinstance(node, (dict, _RepeatedObject)):
        pairs = node.items() if isinstance(node, dict) else node
        for key, value in pairs:
            path = (*segments, _pointer(key))
            entry = {"json_pointer": "".join(path), "key": key, "value": value}
            if isinstance(value, _RepeatedObject):
                entry["value_format"] = "object_pairs"
            yield entry
            yield from _json_members(value, path)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _json_members(value, (*segments, _pointer(index)))


def _json_connections(text):
    repeated = False
    count = 0

    def collect(pairs):
        nonlocal repeated, count
        count += len(pairs)
        if count > CONNECTION_FIELDS:
            raise Fault("连接配置 JSON 超过键值数量预算")
        if len({k for k, _ in pairs}) != len(pairs):
            repeated = True
            return _RepeatedObject(pairs)
        return dict(pairs)

    _json_preflight(text)
    try:
        data = json.loads(text, object_pairs_hook=collect)
        encode(data)  # Reject non-finite numbers and unpaired surrogates before indexing.
    except Fault:
        raise
    except (RecursionError, ValueError) as exc:
        raise Fault("连接配置 JSON 无效或超限") from exc
    return data, _json_members(data) if repeated else None


def _duplicate_connection(entries):
    # A long section name or JSON path may otherwise be multiplied by every child.
    remaining, occurrences = 8 * CONNECTION_BYTES, []
    for item in entries:
        remaining -= len(encode(item)) + 1
        if remaining < 0:
            raise Fault("连接配置重复键明细超过展开预算")
        occurrences.append(item)
    return [{"position": 1, "duplicate_keys": True, "occurrences": occurrences,
             "partial": True, "reason": "连接配置包含重复键，按来源顺序保留，未选定端点"}]


def connections(name, raw):
    """Read topology, account labels and connection modes from static exports."""
    if len(raw) > CONNECTION_BYTES:
        raise Fault("连接配置超过 1 MiB 读取预算")
    if not name.endswith(".ncx"):
        try:
            text = raw.decode("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
        except UnicodeDecodeError as exc:
            raise Fault("连接配置不是有效 UTF-8 或带 BOM 的 UTF-16 文本") from exc
    rows = []
    raw_sections = {}
    if name.endswith(".ncx"):
        records = [n.attrib for n in xml_root(raw).iter() if local(n.tag).lower() == "connection"]
    elif name.endswith(".xsh"):
        raw_sections, entries = _xsh_sections(text)
        if entries is not None:
            return _duplicate_connection(entries)
        records = [{k.casefold(): v.strip() for k, v in row.items()} for row in raw_sections.values()]
        # Xshell stores the account label in a separate section of a single-session file.
        sessions = [r for r in records if "host" in r or "hostname" in r]
        if len(sessions) == 1:
            for section, row in zip(raw_sections, records, strict=True):
                if section.casefold() in ("connection:authentication", "authentication"):
                    for key, value in row.items():
                        sessions[0].setdefault(key, value)
        records = sessions or [{}]
    else:
        data, entries = _json_connections(text)
        if entries is not None:
            return _duplicate_connection(entries)
        if not isinstance(data, dict):
            return []
        records = list(data["connections"].values()) if isinstance(data.get("connections"), dict) else [data]
    for position, record in enumerate(records, 1):
        if not isinstance(record, dict):
            continue
        entry = {"position": position, "properties": raw_sections if position == 1 and raw_sections else record}
        if raw_sections and position != 1:
            entry["sections_position"] = 1
        if isinstance(record.get("configuration"), dict):
            record = {**record, **record["configuration"]}
        lower = {k.lower(): v for k, v in record.items()}
        host = safe_name(lower.get("host", lower.get("hostname")), r"[\w.:-]{1,180}")
        if host:
            entry.update(host=host, port=port(lower.get("port")),
                         protocol=safe_name(lower.get("protocol", lower.get("conntype"))))
            for field in ("user", "username", "database", "schema", "charset", "provider", "driver"):
                if label := safe_name(lower.get(field), r"[\w .@\\\-]{1,160}"):
                    entry[field] = label
            for field in ("authtype", "authmethod", "authentication"):
                if mode := safe_name(lower.get(field), r"(?i)password|publickey|agent|integrated|kerberos|none|sspi"):
                    entry[field] = mode
            for field in ("password", "pwd", "encrypted_password", "passphrase", "savepassword", "secret", "token"):
                val = lower.get(field)
                if isinstance(val, str) and 0 < len(val) <= 512 and all(c.isprintable() for c in val):
                    entry[field] = val
        else:
            entry.update(partial=True, reason="未识别主机，保留来源属性供复核")
        rows.append(entry)
    return rows


CHAT_PARENTS = ("conversations", "chats", "chat", "conversation", "chat_sessions", "sessions", "topics")
CHAT_MESSAGES = ("messages", "chat_messages", "chat_message", "message", "conversation_messages")
CALL_TABLES = ("tool_calls", "toolcalls", "message_tool_calls")
CHAT_LIMIT = 2048
CHAT_BYTES = 8*1024**2
CALL_LIMIT = 2048
ROLES = {"system", "user", "assistant", "tool", "developer", "function"}
RELATED = ("conversation_id", "chat_id", "session_id", "topic_id")
MESSAGE_TIMES = ("timestamp", "created_at", "created_time", "create_time", "sent_at", "created", "time",
                 "timestamp_ms", "created_at_ms", "created_utc", "timestamp_utc", "epoch", "epoch_ms", "ts")


def _fields(row):
    return {key.lower().replace("_", ""): value for key, value in row.items()}


def _pick(fields, *names):
    for name in names:
        value = fields.get(name.replace("_", ""))
        if value is not None:
            return value
    return None


def _link_id(value):
    return str(value) if type(value) in (int, str) and str(value).strip() else None


def _json_source(text):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("重复键")
        return result

    _json_preflight(text)
    # Preserve fractional timestamp digits and argument lexemes before any binary rounding.
    value = json.loads(text, object_pairs_hook=unique, parse_float=str)
    encode(value)
    return value


def _call(item):
    if not isinstance(item, dict):
        return {"raw": item}
    fields = _fields(item)
    ident = _pick(fields, "tool_call_id", "call_id", "id")
    if isinstance(fields.get("function"), dict):
        fields.update(_fields(fields["function"]))
    call = {"id": ident,
            "name": _pick(fields, "function_name", "tool_name", "name"),
            "arguments": _pick(fields, "function_arguments", "arguments", "args", "input", "parameters")}
    if (result := _pick(fields, "function_result", "tool_result", "result", "output")) is not None:
        call["result"] = result
    return call


def _message(row, parent, location, fallback_id=None):
    fields = _fields(row)
    role = _pick(fields, "role", "sender_role", "author_role")
    if not isinstance(role, str) or role.lower() not in ROLES:
        return None
    raw = _pick(fields, "tool_calls", "function_call")
    text = _pick(fields, "content", "text", "body", "message", "body_text")
    if text is None and raw is None and not any(key in fields for key in ("content", "text", "toolresult")):
        return None
    ident = _pick(fields, "message_id", "id", "msg_id")
    conversation = _pick(fields, *RELATED)
    model = _pick(fields, "model_name", "model", "model_id")
    title = _pick(fields, "conversation_title", "chat_title", "session_title", "title")
    data = dict(location, conversation_id=conversation if conversation is not None else parent.get("id"),
                title=title if title is not None else parent.get("title"),
                message_id=ident if ident is not None else fallback_id,
                role=role, model=model if model is not None else parent.get("model"), text=text, tool_calls=[])
    if "table" in parent:
        data.update(conversation_table=parent["table"], conversation_line=parent["line"])
    if raw is not None:
        data["tool_calls_raw"] = raw
        try:
            calls = _json_source(raw) if isinstance(raw, str) else raw
        except (ValueError, RecursionError):
            calls = raw
            data["tool_calls_unparsed"] = True
        calls = calls if isinstance(calls, list) else [calls]
        if len(calls) > CALL_LIMIT:
            data["tool_calls_partial"] = True
        data["tool_calls"] = [_call(item) for item in calls[:CALL_LIMIT]]
    for key in ("tool_call_id", "tool_result", "thinking", "parent_id"):
        if (value := _pick(fields, key)) is not None:
            data[key] = value
    data.update(time_columns(row, MESSAGE_TIMES))
    data["row"] = row
    return data


def _embedded(doc, column):
    """Yield all branches. Only coalesce identical ID+body copies in two views of one JSON object."""
    history = doc.get("history") if isinstance(doc, dict) else None
    sources = []
    if isinstance(history, dict):
        sources.append(("/history/messages", history.get("messages")))
    if isinstance(doc, dict) and ("messages" in doc or column == "chat"):
        sources.append(("/messages", doc.get("messages")))
    else:
        sources.append(("", doc))
    seen = {}
    for prefix, messages in sources:
        if not isinstance(messages, (dict, list)):
            continue
        entries = messages.items() if isinstance(messages, dict) else enumerate(messages)
        for key, row in entries:
            if not isinstance(row, dict):
                continue
            pointer = prefix+_pointer(key)
            fallback = key if isinstance(messages, dict) else None
            ident = _link_id(row.get("id", fallback))
            if prefix == "/history/messages" and ident:
                seen[ident] = row
            elif ident in seen and row == seen[ident]:
                continue
            yield pointer, row, fallback


def _parent(row, table, line):
    fields = _fields(row)
    return dict(table=table, line=line, id=_pick(fields, "id", *RELATED),
                title=_pick(fields, "title", "name", "subject"), model=_pick(fields, "model_name", "model", "model_id"))


class _ChatIndex:
    def __init__(self, source):
        self.source = source
        self.parents = {}
        self.messages = []
        self.standalone = []
        self.remaining = CHAT_BYTES

    def add(self, data):
        if not data:
            return True
        if self.source.snapshot:
            data["wal_snapshot"] = self.source.snapshot
        self.remaining -= len(encode(data))
        if self.remaining < 0 or len(self.messages) >= CHAT_LIMIT:
            self.source.issues.append({"table": data["table"], "next_line": data["line"],
                                       "reason": "消息行数或展开字节超限"})
            return False
        self.messages.append(data)
        return True

    def conversations(self, name):
        table = self.source.names[name]
        for line, row in self.source.rows(name, CHAT_LIMIT, CHAT_BYTES):
            parent = _parent(row, table, line)
            for column, raw in row.items():
                if column.lower() not in ("chat", "messages", "history") or not isinstance(raw, str):
                    continue
                try:
                    doc = _json_source(raw)
                except (ValueError, RecursionError):
                    self.source.issues.append({"table": table, "line": line, "column": column,
                                               "reason": "会话 JSON 无效、重复键或超限"})
                    continue
                if isinstance(doc, dict):
                    for key in ("title", "model", "id"):
                        if parent.get(key) is None:
                            parent[key] = doc.get(key)
                    models = doc.get("models")
                    if parent.get("model") is None and isinstance(models, list) and len(models) == 1:
                        parent["model"] = models[0]
                for pointer, message, fallback in _embedded(doc, column.lower()):
                    locator = dict(table=table, line=line, column=column, json_pointer=pointer)
                    if not self.add(_message(message, parent, locator, fallback)):
                        return
            if (ident := _link_id(parent["id"])) is not None:
                # A duplicated session key is insufficient evidence to assign a title.
                self.parents[ident] = parent if ident not in self.parents else {}

    def records(self, name):
        table = self.source.names[name]
        for line, row in self.source.rows(name, CHAT_LIMIT, CHAT_BYTES):
            parent = self.parents.get(_link_id(_pick(_fields(row), *RELATED)), {})
            if not self.add(_message(row, parent, dict(table=table, line=line))):
                return

    def calls(self, names):
        # ID-only joins are unsafe when two conversations reuse a message number.
        by_id = {}
        # A truncated scan cannot establish uniqueness in the unobserved suffix.
        for msg in self.messages if not self.source.issues else ():
            if (mid := _link_id(msg["message_id"])) is None:
                continue
            for cid in {None, _link_id(msg["conversation_id"])}:
                key = (cid, mid)
                by_id[key] = None if key in by_id else msg
        for name in names:
            table = self.source.names[name]
            for line, row in self.source.rows(name, CALL_LIMIT, CHAT_BYTES):
                values = _fields(row)
                mid, cid = _pick(values, "message_id", "msg_id"), _pick(values, *RELATED)
                call = dict(_call(row), table=table, line=line, row=row)
                self.remaining -= len(encode(call))
                if self.remaining < 0 or len(self.standalone) >= CALL_LIMIT:
                    self.source.issues.append({"table": table, "next_line": line, "reason": "工具调用超限"})
                    return
                msg = by_id.get((_link_id(cid), _link_id(mid))) if cid is None or _link_id(cid) else None
                if msg is not None:
                    msg["tool_calls"].append(call)
                else:
                    if self.source.snapshot:
                        call["wal_snapshot"] = self.source.snapshot
                    self.standalone.append(dict(call, message_id=mid, conversation_id=cid, linked=False))

    def publish(self, ctx):
        # The existing compact()/analysis.detail path pages indexed messages. Also
        # supply a single provenance-backed JSONL for long messages and call bodies.
        long = [r for r in self.messages if len(encode(r)) > 2100]
        if long:
            def write(out):
                for item in long:
                    ctx.check()
                    out.write(encode(item)+b"\n")
            # A later committed WAL may change the chat while leaving the main
            # database byte-for-byte identical. Pin the registered inputs together.
            with ctx.ws.transaction():
                check_sqlite_inputs(ctx.ws, ctx.node, ctx.files)
                sides = sqlite_companions(ctx.ws, ctx.node)
                inputs = [{k: ref[k] for k in ("uri", "sha256", "stamp")} for ref in [ctx.node, *sides]]
                metadata = dict(operation="ai_chat_message", records=len(long), inputs=inputs,
                                wal_snapshot=self.source.snapshot)
                namespace = hashlib.sha256(encode(metadata)).hexdigest()[:32]
                derived = ctx.ws.derive(ctx.node["uri"], "ai-chat-long.jsonl", write, "jsonl",
                                        metadata=metadata, namespace=namespace)
                ctx.ws.bind_inputs(derived["uri"], [(s["name"].rsplit("-", 1)[-1], s) for s in sides])
            for line, item in enumerate(long, 1):
                # Place the pointer before any long values when compacting a search result.
                full = item.copy()
                item.clear()
                item.update(derived=derived["uri"], derived_line=line, **full)
        for data in self.messages:
            ctx.add(TRACK, "ai_chat_message", data, line=data["line"])
        for call in self.standalone:
            ctx.add(TRACK, "ai_tool_call", call, line=call["line"])
        if self.source.issues:
            ctx.add(TRACK, "ai_chat_partial", {"partial": True, "issue_count": len(self.source.issues),
                                              "issues": self.source.issues[:64]})


def local_chats(ctx, source):
    """Use the same immutable connection as the server inventory, never open an adjacent DB."""
    tables = source.names
    name = ctx.node["name"].casefold()
    old = "chat" in name or "conversation" in name
    hint = old or name == "webui.db" or any(p in ctx.node["relative"].casefold()
                                            for p in ("ollama", "cherry studio", "cherrystudio", "chatbox"))
    parents = [n for n in CHAT_PARENTS if n in tables]
    calls = [n for n in CALL_TABLES if n in tables]
    messages = []
    for key in CHAT_MESSAGES:
        if key not in tables:
            continue
        fields = {c.replace("_", "") for c in source.columns(key)}
        shape = fields.intersection(("role", "senderrole", "authorrole")) and fields.intersection(
            ("content", "text", "body", "message", "bodytext", "toolcalls"))
        if shape and (hint or calls or fields.intersection(("model", "modelname", "modelid", "toolcalls")) or
                      (parents and fields.intersection(k.replace("_", "") for k in RELATED))):
            messages.append(key)
    if not messages:
        parents = [n for n in parents if (hint or n in ("chats", "conversations", "chat")) and
                   source.columns(n).intersection(("chat", "messages", "history"))]
    summary = [n for n in ("messages", "conversations", "chat") if old and n in tables]
    if not (summary or parents or messages):
        return
    index = _ChatIndex(source)
    with verified_stream(ctx.ws, ctx.node, ctx.check):
        totals = [{"table": tables[n], "rows": count}
                  for n in dict.fromkeys([*summary, *messages, *parents]) if (count := source.count(n)) is not None]
        for key in parents:
            index.conversations(key)
        if source.issues:
            index.parents.clear()
        for key in messages:
            index.records(key)
        if calls and (messages or index.messages):
            index.calls(calls)
    for data in totals:
        ctx.add(TRACK, "local_chat", data)
    index.publish(ctx)


def gguf(raw):
    stream = io.BytesIO(raw)
    if exact(stream, 4) != b"GGUF":
        raise Fault("GGUF 头无效")
    version, tensors, count = struct.unpack("<IQQ", exact(stream, 20))
    if version not in (2, 3) or count > 100000:
        raise Fault("不支持的 GGUF 版本或条目数")

    def val(kind, array=False):
        if kind == 8:
            n = int.from_bytes(exact(stream, 8), "little")
            if n > len(raw)-stream.tell():
                raise EOFError
            value = exact(stream, min(n, 512)).decode("utf8", "replace")
            stream.seek(max(0, n-512), 1)
            return value
        if kind == 9 and not array:
            item, n = struct.unpack("<IQ", exact(stream, 12))
            if item in MODEL_TYPES:
                stream.seek(n*struct.calcsize("<"+MODEL_TYPES[item]), 1)
            elif item == 8 and n <= 500000:
                for _ in range(n):
                    val(item, True)
            else:
                raise EOFError
            return {"items": n}
        if kind not in MODEL_TYPES:
            raise Fault("未知 GGUF 参数类型")
        fmt = "<" + MODEL_TYPES[kind]
        return struct.unpack(fmt, exact(stream, struct.calcsize(fmt)))[0]

    props, partial = {}, False
    for _ in range(min(count, 8192)):
        try:
            name = val(8)
            value = val(4)
            value = val(value)
        except (EOFError, Fault, OverflowError):
            partial = True
            break
        if name in MODEL_FIELDS or name.endswith((".context_length", ".block_count", ".embedding_length")):
            props[name] = value
    return {"format": "GGUF", "version": version, "tensors": tensors, "metadata_count": count,
            "metadata": props, "partial": partial or count > 8192}


def safetensors(raw, size):
    length = int.from_bytes(raw[:8], "little")
    if not 2 <= length <= len(raw)-8:
        raise Fault("Safetensors 头超出采样范围")
    data = json.loads(raw[8:8+length])
    if not isinstance(data, dict):
        raise Fault("模型头无效")
    meta = data.pop("__metadata__", {})
    dtypes, params = set(), 0
    for tensor in data.values():
        if not isinstance(tensor, dict):
            raise Fault("张量结构不完整")
        offsets, shape = tensor.get("data_offsets"), tensor.get("shape")
        if (not isinstance(offsets, list) or len(offsets) != 2 or
                any(type(n) is not int for n in offsets) or not 0 <= offsets[0] <= offsets[1] <= size-length-8):
            raise Fault("张量数据偏移越界")
        if not isinstance(shape, list) or len(shape) > 16:
            raise Fault("张量维度异常")
        product = 1
        for dim in shape:
            if type(dim) is not int or not 0 <= dim <= 2**40:
                raise Fault("张量形状异常")
            product *= dim
        params += product
        dtypes.add(str(tensor.get("dtype"))[:32])
    return {"format": "Safetensors", "tensors": len(data), "parameters": params,
            "dtypes": sorted(dtypes)[:32], "metadata": {k: str(v)[:160] for k, v in meta.items()
                                                       if k in ("format", "architecture", "model_name")}}


def office(ctx):
    uri = ctx.node["uri"]
    media = []
    with verified_stream(ctx.ws, ctx.node, ctx.check) as f:
        zip_preflight(f)
        with zipfile.ZipFile(f) as z:
            props, comments = {}, []
            total = 0
            for item in z.infolist():
                name = item.filename
                if not safe_path(name) or item.flag_bits & 1 or item.file_size > 2**20:
                    continue
                if total+item.file_size > 8*1024**2:
                    break
                if name in ("docProps/core.xml", "docProps/app.xml"):
                    total += item.file_size
                    root = xml_root(z.read(item))
                    for child in root:
                        k = local(child.tag)
                        if k in {"creator", "lastModifiedBy", "created", "modified", "revision",
                                 "title", "Application", "Company", "Pages", "TotalTime"}:
                            props[k] = (child.text or "")[:240]
                elif re.fullmatch(r"(?:word|xl|ppt)/comments/?(?:comment)?\d*\.xml", name):
                    total += item.file_size
                    root = xml_root(z.read(item))
                    for child in root.iter():
                        if local(child.tag) in ("comment", "cm") and len(comments) < 20:
                            comments.append({"author": next((v[:80] for k, v in child.attrib.items()
                                                             if local(k) == "author"), None),
                                             "text": "".join(child.itertext())[:360]})
                elif name.startswith(("word/media/", "xl/media/", "ppt/media/")) and len(media) < 12:
                    total += item.file_size
                    blob = z.read(item)
                    if not blob.startswith((b"\xff\xd8\xff", b"\x89PNG", b"GIF8")):
                        continue
                    ext = "jpg" if blob.startswith(b"\xff") else "png" if blob.startswith(b"\x89") else "gif"
                    item = ctx.ws.derive(uri, f"office-{len(media)}.{ext}", lambda o: o.write(blob),
                                         "jpeg" if ext == "jpg" else ext, metadata={"member": name})
                    media.append({"name": name, "derived": item["uri"]})
    ctx.add(TRACK, "office", {"properties": props, "comments": comments, "media": media})


def ole_summary(raw):
    """Read OLE compound-file directory and SummaryInformation streams within sample."""
    if len(raw) < 512:
        raise Fault("OLE 复合文件过短")
    shift, mini_shift = struct.unpack_from("<HH", raw, 30)
    if shift not in (9, 12) or mini_shift != 6:
        raise Fault("OLE 扇区大小异常")
    width = 1 << shift

    def sector(n):
        if (n+2)*width > len(raw):
            raise Fault("OLE 扇区超出窗口")
        return raw[(n+1)*width:(n+2)*width]

    count, first = struct.unpack_from("<II", raw, 44)
    cutoff, mini, nmini = struct.unpack_from("<III", raw, 56)
    if count > 109 or nmini > 2048:
        raise Fault("OLE 扩展 FAT 需专用查看器")
    fat = []
    for idx in struct.unpack_from(f"<{count}I", raw, 76):
        fat.extend(struct.unpack(f"<{width//4}I", sector(idx)))

    def chain(n, table, fetch, limit=2**20):
        data, seen = bytearray(), set()
        while n < 0xfffffffa and len(data) < limit:
            if n in seen or n >= len(table):
                raise Fault("OLE 分配链异常")
            seen.add(n)
            data.extend(fetch(n))
            n = table[n]
        return data[:limit]

    directory = chain(first, fat, sector)
    entries = {}
    for pos in range(0, len(directory)-127, 128):
        n = struct.unpack_from("<H", directory, pos+64)[0]
        if not 2 <= n <= 64:
            continue
        title = directory[pos:pos+n-2].decode("utf-16le", "replace")
        entries[title] = struct.unpack_from("<IQ", directory, pos+116)
    out = {"streams": list(entries)[:48], "properties": {}}
    if "\x05SummaryInformation" not in entries:
        return out
    start, length = entries["\x05SummaryInformation"]
    if length < cutoff and "Root Entry" in entries:
        table = chain(mini, fat, sector, min(2**20, nmini*width))
        root = chain(entries["Root Entry"][0], fat, sector)
        info = chain(start, struct.unpack(f"<{len(table)//4}I", table),
                     lambda i: root[i*64:(i+1)*64], length)
    else:
        info = chain(start, fat, sector, min(length, 2**20))
    if len(info) < 48:
        return out
    section = struct.unpack_from("<I", info, 44)[0]
    size, count = struct.unpack_from("<II", info, section)
    if section+size > len(info) or 8+count*8 > size:
        raise Fault("OLE 属性表截断")
    names = {2: "title", 4: "creator", 8: "lastModifiedBy", 9: "revision", 12: "created", 13: "modified"}
    for i in range(min(count, 256)):
        ident, relative = struct.unpack_from("<II", info, section+8+8*i)
        pos = section + relative
        if ident not in names or pos+8 > len(info):
            continue
        typ, n = struct.unpack_from("<II", info, pos)
        if typ in (30, 31) and n < 512:
            value = info[pos+8:pos+8+n*(2 if typ == 31 else 1)]
            out["properties"][names[ident]] = value.decode("utf-16le" if typ == 31 else "cp1252",
                                                            "replace").strip("\0")
        elif typ == 64 and pos+12 <= len(info):
            out["properties"][names[ident]] = windows_time(struct.unpack_from("<Q", info, pos+4)[0])
    return out


def pdf_properties(raw):
    props = {}
    for name, value in re.findall(rb"/(Author|Title|Creator|ModDate|CreationDate|Producer)\s*\(([^)]{1,500})\)", raw):
        encoding = "utf-16" if value.startswith((b"\xfe\xff", b"\xff\xfe")) else "utf8"
        props[name.decode()] = value.decode(encoding, "replace")
    return props


def analyze(ctx):
    name = ctx.node["name"].lower()
    rel = ctx.node["relative"].lower()
    kind = ctx.node["kind"]
    ext = ctx.path.suffix.lower()
    head = ctx.head
    if head[4:8] == ese.MAGIC:
        with verified_stream(ctx.ws, ctx.node, ctx.check) as stream:
            summary, rows = ese.parse(stream, ctx.node["size"], ctx.check)
        ctx.add(TRACK, "ese_summary", summary)
        for fact, body, offset in rows:
            ctx.add(TRACK, fact, body, offset=offset)
        if summary["partial"]:
            ctx.flag("ESE 存在未核验页、受损记录或不支持的结构，请按摘要偏移复核，未重放事务日志")
        return
    if wxapkg.matches(ctx):
        return  # The binary_program operator validates and publishes this package once.
    if windows_artifacts.analyze(ctx, link_data):
        return
    if desktop_mail.analyze(ctx) or macos_linux.analyze(ctx):
        return
    desktop_browser.analyze(ctx)
    remote_control.analyze(ctx)
    if kind == "zip" and ext in (".docx", ".xlsx", ".pptx", ".docm", ".xlsm", ".pptm"):
        office(ctx)
    if kind == "pdf":
        ctx.add(TRACK, "pdf", {"properties": pdf_properties(head+ctx.tail)})
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        ctx.add(TRACK, "ole", ole_summary(ctx.read(4*1024**2)))
    if name in ("os-release", "lsb-release", "uos-release", "kylin-release"):
        ctx.add(TRACK, "os", os_release(head))
    elif name in ("$j", "$usnjrnl", "$usnjrnl:$j", "$usnjrnl:$j:$data"):
        with verified_stream(ctx.ws, ctx.node, ctx.check) as stream:
            summary, rows = usnjrnl.parse(stream, ctx.node["size"], ctx.check)
        ctx.add(TRACK, "usnjrnl", summary)
        for fact, body, offset in rows:
            ctx.add(TRACK, fact, body, offset=offset)
        if summary["partial"]:
            ctx.flag("USN 变更日志未完整解析，请按摘要中的流偏移与未读区间复核")
    elif head.startswith((b"regf", b"ElfFile\0")) or name.endswith(".evtx"):
        windows_binary(ctx)
    elif name.endswith(".reg"):
        ctx.add(TRACK, "registry", windows_registry(head))
    elif name in ("syslog", "messages", "boot.log", "kern.log"):
        lines = head.decode("utf8", "replace").splitlines()
        hits = [{"line": i, "prefix": line[:24]} for i, line in enumerate(lines, 1)
                if re.search(r"Linux version|systemd\[1\]: (?:Starting|Started)|reboot", line)]
        ctx.add(TRACK, "boot_log", {"count": len(hits), "events": hits[:20], "sampled": len(head)})
    elif name.endswith((".xsh", ".ncx", "_connect_config.json")) or name == "data-sources.json":
        for info in connections(name, ctx.read(CONNECTION_BYTES+1)):
            ctx.add(TRACK, "connection", info)
    if head[:4] == b"GGUF":
        ctx.add(TRACK, "model", gguf(ctx.read(4*1024**2)))
    elif ext == ".safetensors":
        ctx.add(TRACK, "model", safetensors(ctx.read(4*1024**2), ctx.node["size"]))
    elif name == "modelfile":
        fields = [line.split(None, 1) for line in head.decode("utf8", "replace").splitlines() if line.strip()]
        ctx.add(TRACK, "ollama", {"base": next((v[1][:160] for v in fields
                                                if len(v) > 1 and v[0].upper() == "FROM"), None),
                                   "directives": [v[0] for v in fields[:50] if v[0].isupper()]})
    elif "manifests/" in rel and head.lstrip().startswith(b"{"):
        doc = json.loads(ctx.read(2**20))
        if isinstance(doc.get("layers"), list):
            layers = [{"digest": v.get("digest"), "size": v.get("size")}
                      for v in doc["layers"][:64] if isinstance(v, dict)]
            ctx.add(TRACK, "model_manifest", {"name": name, "layers": layers})
    if kind in ("jpeg", "png", "gif", "bmp", "pdf", "unknown") and ctx.node["size"] >= 32:
        with io.BytesIO(ctx.read(4*1024**2)) as stream:
            hits = [item for item in scan(stream, max_bytes=4*1024**2) if item["offset"] > 0]
        for item in hits[:20]:
            ctx.add(TRACK, "embedded_signature", item, offset=item["offset"])
