"""Telegram iOS Postbox. ValueBox keys are big endian, ReadBuffer fields are little endian.

Wire layouts follow Telegram-iOS submodules/Postbox/Sources/{Coding,MessageHistoryTable}.swift.
Never treat a tag index, a notification or an arbitrary printable BLOB as a chat message.
"""
from __future__ import annotations

import re
import sqlite3
import struct
from contextlib import closing
from dataclasses import dataclass
from itertools import count, islice

from .observations import blob, pick

LAYOUT = "Telegram iOS Postbox / 1"
TABLE = re.compile(r"t[0-9]+", re.ASCII | re.I)
HISTORY_KEY = struct.Struct(">qiii")
MAX_DEPTH = 8
MAX_NODES = 4096
MAX_ITEMS = 1024
MAX_NAMES = 65_536
NAME_BYTES = 8 * 1024**2
# Swift postboxEncodableTypeHash, MurmurHash3 x86_32 with seed -137723950.
REPLY_ATTRIBUTE = 0x1C7DC1FD
PEER_TYPES = {0x9E68A52B: "user", 0x66A17D51: "group", 0x636B11DA: "channel"}


def _history_key(key):
    if not isinstance(key, bytes) or len(key) not in (20, 21):
        return None
    peer, namespace, timestamp, mid = HISTORY_KEY.unpack_from(key)
    # Only regular history. Scheduled, quick-reply and ephemeral records need separate roles.
    if peer and namespace in (0, 1, 2) and timestamp > 0 and mid:
        return peer, namespace, timestamp, mid


def _peer_key(key):
    if type(key) is int:
        return key
    if isinstance(key, bytes) and len(key) == 8:
        return int.from_bytes(key, "big", signed=True)


def _key(row):
    value = pick(row, "key")
    return value if type(value) is int else blob(value)


def _sample(tables, table):
    """Look only at bounded keys. Probing must not advance Tables.rows coverage or checkpoints."""
    if not hasattr(tables, "db"):
        # Reconciliation supplies only the verified in-memory rows of this commit.
        return [_key(row) for _, row in islice(tables.rows(table), 8)]
    if not TABLE.fullmatch(table):
        return []
    tables.batch.check()
    try:
        cursor = tables.db.execute(f"""SELECT CASE WHEN typeof("key")='integer' OR
            (typeof("key")='blob' AND length("key") IN (8,20,21)) THEN "key" END
            FROM main."{table}" NOT INDEXED LIMIT 8""")
        return [value for value, in cursor]
    except (sqlite3.Error, UnicodeError) as exc:
        tables._issue(tables.names[table], getattr(exc, "sqlite_errorname", type(exc).__name__))
        return []


def routes(columns, fts, name, path, *, tables=None):
    targets = set()
    for table, cols in columns.items():
        if not TABLE.fullmatch(table) or table in fts or len(cols) != 2:
            continue
        # Python lower() can merge distinct SQLite identifiers (e.g. Key and key).
        # Check the physical names before sampling or reading a whole table.
        original = tables.columns(table) if tables is not None else cols
        if len(original) == 2 and {k.lower() for k in original if k.isascii()} == {"key", "value"}:
            targets.add(table)
    if len(targets) < 2:
        return set()
    logical = (str(path) + "/" + name).lower()
    if "postbox" in logical or "telegra" in logical:
        return targets
    if tables is not None:
        for table in sorted(targets, key=lambda t: (t != "t7", t))[:256]:
            if any(_history_key(k) for k in _sample(tables, table)):
                return targets
    return set()


def roles(tables, table):
    keys = _sample(tables, table)
    roles = []
    if table == "t2" or any(_peer_key(k) for k in keys):
        roles.append("peer")
    if table == "t7" or any(_history_key(k) for k in keys):
        roles.append("history")
    return roles


class _Invalid(ValueError):
    def __init__(self, reason, offset):
        super().__init__(reason)
        self.offset = offset


class _Reader:
    """An absolute, cell-relative cursor. Every child shares its parent's work budget."""

    def __init__(self, data, pos=0, end=None, nodes=None):
        self.data = data
        self.pos = pos
        self.end = len(data) if end is None else end
        self.nodes = count() if nodes is None else nodes

    def take(self, size):
        start = self.pos
        if size < 0 or size > self.end - start:
            raise _Invalid("字段长度越过所在区间", start)
        self.pos += size
        return self.data[start:self.pos]

    def number(self, size=4, *, signed=True):
        return int.from_bytes(self.take(size), "little", signed=signed)

    def byte(self):
        return self.take(1)[0]

    def block(self):
        size = self.number()
        start = self.pos
        if size < 0 or size > self.end - start:
            raise _Invalid("子对象长度越过父对象", start - 4)
        self.pos += size
        return _Reader(self.data, start, self.pos, self.nodes)

    def string(self):
        size = self.number()
        start = self.pos
        try:
            return self.take(size).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise _Invalid("字符串不是有效 UTF-8", start + exc.start) from None

    def items(self):
        n = self.number()
        if not 0 <= n <= MAX_ITEMS:
            raise _Invalid("数组元素数越界", self.pos - 4)
        for index in range(n):
            self.visit()
            yield index

    def visit(self):
        if next(self.nodes) >= MAX_NODES:
            raise _Invalid("Postbox 节点数超过预算", self.pos)


@dataclass
class _Object:
    type_id: int | None
    fields: dict


def _object(r, depth):
    if depth > MAX_DEPTH:
        raise _Invalid("Postbox 对象嵌套超过 8 层", r.pos)
    type_id = r.number(signed=False)
    child = r.block()
    child.visit()
    return _Object(type_id, _fields(child, depth))


def _value(r, tag, depth):
    if tag in (0, 1):
        return r.number(4 if tag == 0 else 8)
    if tag == 2:
        value = r.byte()
        if value > 1:
            raise _Invalid("无效的布尔值", r.pos - 1)
        return bool(value)
    if tag == 3:
        return struct.unpack("<d", r.take(8))[0]
    if tag == 4:
        return r.string()
    if tag == 5:
        return _object(r, depth + 1)
    if tag in (6, 7):
        return [r.number(4 if tag == 6 else 8) for _ in r.items()]
    if tag == 8:
        return [_object(r, depth + 1) for _ in r.items()]
    if tag == 9:
        return [(_object(r, depth + 1), _object(r, depth + 1)) for _ in r.items()]
    if tag == 10:
        return r.take(r.number())
    if tag == 11:
        return None
    if tag in (12, 13):
        return [r.string() if tag == 12 else r.take(r.number()) for _ in r.items()]
    raise _Invalid(f"未知 Postbox 字段类型 {tag}", r.pos - 1)


def _fields(r, depth):
    values = {}
    while r.pos < r.end:
        r.visit()
        key = r.take(r.byte())
        if not key or not all(32 <= b < 127 for b in key):
            raise _Invalid("无效的 Postbox 字段键", r.pos - len(key))
        name = key.decode("ascii")
        if name in values:
            raise _Invalid("Postbox 对象内存在重名键", r.pos - len(key))
        values[name] = _value(r, r.byte(), depth)
    return values


def _root(r):
    values = _fields(r, 0)
    if isinstance(values.get("_"), _Object):
        return values["_"]
    return _Object(None, values)


def _text(values, *names):
    return next((values[k] for k in names if isinstance(values.get(k), str) and values[k]), None)


def _issue(exc, end, segment):
    return dict(error="postbox_layout", segment=segment, reason=str(exc), offset=exc.offset,
                unread_range=[exc.offset, end])


def _peer(data, peer, canonical):
    """Short names are interpreted only in the peer object, never in its photo or nested profiles."""
    try:
        root = _root(_Reader(data))
    except _Invalid as exc:
        return {}, [_issue(exc, len(data), "peer")]
    if root.type_id is None and len(root.fields) == 1:
        name, inner = next(iter(root.fields.items()))
        if name in {"peer", "user", "group", "channel"} and isinstance(inner, _Object):
            root = inner
    values = root.fields
    kind = PEER_TYPES.get(root.type_id)
    if not canonical and not kind and not ({"firstName", "lastName", "username", "phone", "title",
                                            "fn", "ln", "un"} & values.keys() or values.get("i") == peer):
        return {}, []
    fields = dict(firstName=_text(values, "firstName", "fn"), lastName=_text(values, "lastName", "ln"),
                  username=_text(values, "username", "un"), phone=_text(values, "phone", "p"),
                  title=_text(values, "title", "t"))
    fields = {key: value for key, value in fields.items() if value is not None}
    if not fields:
        return {}, []
    if kind:
        fields["peer_type"] = kind
    if root.type_id is not None:
        fields["type_hash"] = root.type_id
    full = " ".join(fields[k] for k in ("firstName", "lastName") if k in fields)
    fields["display_name"] = fields.get("title") or full or fields.get("username") or fields.get("phone")
    stored = values.get("i", values.get("peerId"))
    if type(stored) is int and stored != peer:
        return fields, [dict(error="postbox_peer_mismatch", stored_peer_id=stored, peer_id=peer)]
    return fields, []


def _forward(r):
    mask = r.byte()
    if not mask:
        return None
    if not mask & 1 or mask & ~63:
        raise _Invalid("未知转发头布局", r.pos - 1)
    result = dict(mask=mask, author_peer_id=r.number(8) or None, date=r.number())
    if mask & 2:
        result["source_peer_id"] = r.number(8)
    if mask & 4:
        result["source_message"] = dict(peer_id=r.number(8), namespace=r.number(), msg_id=r.number())
    if mask & 8:
        result["author_signature"] = r.string()
    if mask & 16:
        result["psa_type"] = r.string()
    if mask & 32:
        result["flags"] = r.number()
    return result


def _reply(obj, offset):
    values = obj.fields
    if obj.type_id == REPLY_ATTRIBUTE:
        # SyncCore_ReplyMessageAttribute packs message id in the high 32 bits.
        combined, peer = values.get("i"), values.get("p")
        if type(combined) is not int or type(peer) is not int or not (combined >> 32) or not peer:
            raise _Invalid("回复引用缺少消息键或 Peer", offset)
        return dict(msg_id=combined >> 32, namespace=combined & 0xffffffff, peer_id=peer)
    mid = values.get("reply_to_msg_id", values.get("replyToMessageId"))
    if type(mid) is int:
        return dict(msg_id=mid)


def _media(obj, offset):
    values = obj.fields
    filename = _text(values, "filename", "fileName", "file_name", "fn")
    attrs = values.get("at")
    if isinstance(attrs, list):
        for attr in attrs:
            if isinstance(attr, _Object) and (name := _text(attr.fields, "fn", "fileName")):
                filename = name
                break
    mime = _text(values, "mt", "mimeType", "mime_type", "mime")
    media_id = values.get("i", values.get("mediaId", values.get("media_id")))
    info = {}
    if isinstance(media_id, bytes) and len(media_id) == 12:
        info["namespace"], info["media_id"] = struct.unpack("<iq", media_id)
    elif type(media_id) is int:
        info["media_id"] = media_id
    if filename:
        info["filename"] = filename
    if mime:
        info["mime_type"] = mime
    if not info:
        raise _Invalid("未识别的媒体对象", offset)
    if obj.type_id is not None:
        info["type_hash"] = obj.type_id
    return info


def _tail(r, fields, spans, issues):
    # Attribute and media payloads have independent lengths. One undecodable object
    # does not invalidate the next verified boundary or the message prefix.
    for segment in ("attributes", "embedded_media"):
        for index in r.items():
            child = r.block()
            start = child.pos
            try:
                root = _root(child)
                if segment == "embedded_media":
                    media = _media(root, start)
                    fields.setdefault("media", []).append(dict(media, byte_range=[start, child.end]))
                elif reply := _reply(root, start):
                    if "reply_to" in fields and fields["reply_to"] != reply:
                        raise _Invalid("同一消息有不同回复引用", start)
                    fields.update(reply_to=reply, reply_to_msg_id=reply["msg_id"])
                    spans["reply_to_msg_id"] = [start, child.end]
            except _Invalid as exc:
                issues.append(dict(_issue(exc, child.end, segment), index=index))
    for _ in r.items():
        start = r.pos
        namespace, media_id = r.number(), r.number(8)
        fields.setdefault("media", []).append(dict(namespace=namespace, media_id=media_id,
                                                    referenced=True, byte_range=[start, r.pos]))
    if r.pos < r.end:
        fields["custom_tag_ranges"] = []
        for _ in r.items():
            tag = r.block()
            fields["custom_tag_ranges"].append([tag.pos, tag.end])
    if r.pos != r.end:
        raise _Invalid("消息尾部有未解释字节", r.pos)


def _message(data):
    fields, spans, issues = {}, {}, []
    r = _Reader(data)
    segment = "header"
    try:
        if r.byte() != 0:
            raise _Invalid("未知 MessageHistory 记录类型", 0)
        fields["stable_id"] = r.number(signed=False)
        fields["stable_version"] = r.number(signed=False)
        mask = fields["data_flags"] = r.byte()
        if mask & ~63:
            raise _Invalid("未知 MessageDataFlags 位", r.pos - 1)
        optional = (("globally_unique_id", 8), ("global_tags", 4), ("grouping_key", 8),
                    ("group_stable_id", 4), ("local_tags", 4), ("thread_id", 8))
        for bit, (name, width) in enumerate(optional):
            if mask & (1 << bit):
                fields[name] = r.number(width, signed=width == 8)
        fields["flags"] = r.number(signed=False)
        spans["flags"] = [r.pos - 4, r.pos]
        fields["tags"] = r.number(signed=False)
        segment = "forward"
        start = r.pos
        if forward := _forward(r):
            fields["fwd_from"] = forward
            spans["fwd_from"] = [start, r.pos]
        segment = "author"
        has_author = r.byte()
        if has_author == 1:
            fields["author_peer_id"] = r.number(8)
            spans["author_peer_id"] = [r.pos - 8, r.pos]
        elif has_author:
            raise _Invalid("无效的作者标志", r.pos - 1)
        segment = "text"
        start = r.pos
        fields["text"] = r.string()
        spans["text"] = [start + 4, r.pos]
        segment = "tail"
        _tail(r, fields, spans, issues)
    except _Invalid as exc:
        issues.append(_issue(exc, len(data), segment))
    return fields, spans, issues


def _columns(row):
    return {key.lower(): key for key in row}


def _project_peer(batch, loc, row, peer, canonical, names, remaining):
    data = blob(pick(row, "value"))
    fields, issues = _peer(data or b"", peer, canonical)
    if not fields:
        if not canonical:
            return remaining
        if not issues:
            issues.append(dict(error="postbox_unknown_peer", segment="peer"))
    display = fields.get("display_name")
    if display and not issues:
        if peer in names:
            if names[peer] != display:
                names[peer] = None
                issues.append(dict(error="postbox_ambiguous_peer", peer_id=peer))
        else:
            size = len(display.encode())
            if size > min(remaining, 4096) or len(names) >= MAX_NAMES:
                issues.append(dict(error="postbox_name_budget", peer_id=peer))
            else:
                names[peer] = display
                remaining -= size
    cols = _columns(row)
    locations = {("fields", key): dict(column=cols["value"]) for key in fields}
    locations["fields", "peer_id"] = dict(column=cols["key"])
    item = batch.add("telegram", loc, row, fields=dict(fields, peer_id=peer, layout=LAYOUT), locations=locations,
                     chat_id=str(peer), chat_name=display, input_form="ios_postbox", platform="ios",
                     event_type=fields.get("peer_type", "peer"), source_kind="identity_table",
                     record_status="partial" if issues else "present")
    for issue in issues:
        batch.unknown(item, queue="layout_queue", column=cols["value"], **issue)
    return remaining


def _unmapped_key(batch, loc, row):
    """Keep malformed keys and non-chat namespaces reviewable outside the primary layer."""
    key = _key(row)
    fields = dict(layout=LAYOUT, semantic_mapping=False)
    if isinstance(key, bytes):
        fields["key_bytes"] = len(key)
        if len(key) in (20, 21):
            fields["namespace"] = HISTORY_KEY.unpack_from(key)[1]
    item = batch.add("telegram", loc, row, fields=fields, source_kind="structure", platform="ios",
                     event_type="postbox_unmapped_key", record_status="unparsed",
                     evidence_state="STRUCTURE_ONLY", input_form="ios_postbox")
    batch.unknown(item, queue="layout_queue", error="postbox_key", column=_columns(row)["key"],
                  reason="键不是已支持的 Peer 或常规消息历史键，未推定为聊天记录")


def _project_message(batch, loc, row, key, parts, names):
    peer, namespace, timestamp, mid = parts
    data = blob(pick(row, "value"))
    if data is None:
        fields, spans = {}, {}
        issues = [dict(error="postbox_value_unavailable", reason="未取得可读的 MessageHistory 二进制值")]
    else:
        fields, spans, issues = _message(data)
    # Another Postbox index can share a history key, but carries no message value.
    if loc["table"].lower() != "t7" and ("text" not in fields or not any(
            fields.get(k) for k in ("text", "author_peer_id", "stable_id", "media"))):
        return None
    author = fields.get("author_peer_id")
    direction = "UNKNOWN"
    if "flags" in fields:
        direction = "RECEIVED" if fields["flags"] & 4 else "SENT"
    cols = _columns(row)
    key_ranges = dict(peer_id=[0, 8], namespace=[8, 12], timestamp=[12, 16], msg_id=[16, 20])
    fields.update(peer_id=peer, namespace=namespace, timestamp=timestamp, msg_id=mid, layout=LAYOUT)
    if len(key) == 21:
        fields["key_suffix"] = key[20]
        key_ranges["key_suffix"] = [20, 21]
    locations = {("fields", name): dict(column=cols["key"], byte_range=span)
                 for name, span in key_ranges.items()}
    # Keep text once at the standard body_text path. The common search reader then
    # resolves the literal hit through source_fields, including its cell-relative range.
    body = fields.pop("text", None)
    for name in fields:
        if name in key_ranges or name == "layout":
            continue
        pos = locations["fields", name] = dict(column=cols["value"])
        if name in spans:
            pos["byte_range"] = spans[name]
    sources = {target: dict(locations["fields", name], origin="Postbox", path=["fields", name])
               for target, name in (("chat_id", "peer_id"), ("msg_id", "msg_id"), ("sent_ts", "timestamp"),
                                    ("sender_id", "author_peer_id"), ("direction", "flags"),
                                    ("reply_to_msg_id", "reply_to_msg_id")) if name in fields}
    if body is not None:
        sources["body_text"] = dict(column=cols["value"], byte_range=spans["text"],
                                    origin="Postbox", path=["body_text"])
    item = batch.add("telegram", loc, row, fields=fields, locations=locations, source_fields=sources,
                     input_form="ios_postbox", platform="ios", im_scope=f"postbox:{namespace}",
                     chat_id=str(peer), chat_name=names.get(peer), msg_id=mid, sent_ts=timestamp,
                     sender_id=str(author) if author is not None else None, sender_name=names.get(author),
                     body_text=body, event_type="message", source_kind="primary_table",
                     direction=direction, parent_msg_id=fields.get("reply_to_msg_id"),
                     reply_to_msg_id=fields.get("reply_to_msg_id"),
                     record_status="partial" if issues else "present")
    for issue in issues:
        batch.unknown(item, queue="layout_queue", column=cols["value"], **issue)
    if forward := fields.get("fwd_from"):
        batch.relation(item, "forward_from", forward=forward, evidence=cols["value"])
    for media in fields.get("media", ()):
        batch.relation(item, "media_reference", media=media)
        if filename := media.get("filename"):
            batch.attach(item, filename, "file", media_id=media.get("media_id"), mime_type=media.get("mime_type"))
    return item


def _history(batch, tables, selected, names, refs):
    # Like im.Keys, use a temporary SQLite index scoped to this snapshot. Only
    # integer keys and observation IDs enter the index, never payloads or names.
    refs.execute("""CREATE TABLE messages(peer, ns, mid, target, PRIMARY KEY(peer, ns, mid)) WITHOUT ROWID""")
    refs.execute("CREATE TABLE replies(source, peer, ns, mid)")
    messages = partial = unmapped = 0
    for table, kinds in selected.items():
        if "history" not in kinds:
            continue
        for loc, row in tables.rows(table):
            key = _key(row)
            if parts := _history_key(key):
                record = _project_message(batch, loc, row, key, parts, names)
                if not record:
                    continue
                messages += 1
                partial += record["record_status"] == "partial"
                peer, ns, _, mid = parts
                refs.execute("""INSERT INTO messages VALUES(?,?,?,?)
                                ON CONFLICT(peer, ns, mid) DO UPDATE SET target=NULL""",
                             (peer, ns, mid, record["obs_id"]))
                if reply := record["fields"].get("reply_to"):
                    refs.execute("INSERT INTO replies VALUES(?,?,?,?)",
                                 (record["obs_id"], reply.get("peer_id", peer),
                                  reply.get("namespace", ns), reply["msg_id"]))
            elif table == "t7" and not _peer_key(key):
                _unmapped_key(batch, loc, row)
                unmapped += 1
    # Physical order need not be chronological. A local reply may target the cloud
    # namespace even when the very same message number also exists locally.
    links = refs.execute("""SELECT r.source,r.peer,r.ns,r.mid,m.target,m.mid IS NOT NULL
                            FROM replies r LEFT JOIN messages m USING(peer, ns, mid) ORDER BY r.rowid""")
    for index, (source, peer, ns, mid, target, found) in enumerate(links, 1):
        batch.check()
        # The generic resolver uses chat_id + msg_id in the source namespace.
        # Only expose a joinable chat_id when the full typed target is unique.
        edge = dict(peer_id=peer, namespace=ns, msg_id=mid, key_type="reply_to_msg_id",
                    chat_id=str(peer) if target else None, scope="same_snapshot",
                    resolution="RESOLVED" if target else "AMBIGUOUS" if found else "MISSING")
        if target:
            edge["target_obs_id"] = target
        batch.relation(dict(obs_id=source), "reply_to", **edge)
        if hasattr(batch, "step"):
            batch.step(dict(phase="postbox_replies", edge=index))
    return messages, partial, unmapped


def parse(batch, tables):
    """Resolve labels solely inside this snapshot, independently of SQLite schema ordering."""
    batch.context.update(platform="ios", app_family="telegram")
    names, remaining = {}, NAME_BYTES
    selected = {t: batch.routes[original]["roles"] for t, original in tables.names.items()}
    start = batch.ordinal
    unmapped = 0
    for table, kinds in selected.items():
        if "peer" not in kinds:
            continue
        for loc, row in tables.rows(table):
            key = _key(row)
            if peer := _peer_key(key):
                remaining = _project_peer(batch, loc, row, peer, table == "t2", names, remaining)
            elif table == "t2" and not _history_key(key):
                _unmapped_key(batch, loc, row)
                unmapped += 1
    peers = batch.ordinal - start - unmapped
    with closing(sqlite3.connect("")) as refs:
        messages, partial, other_keys = _history(batch, tables, selected, names, refs)
    summary = dict(input_form="ios_postbox", layout=LAYOUT, peers=peers,
                   messages=messages, partial_messages=partial, unmapped_keys=unmapped + other_keys)
    batch.summary["telegram_postbox"] = summary
    batch.summary.setdefault("telegram", summary)
