"""Sample-based, typed suggestions. No file or table is assigned an identity by these heuristics."""
from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict

from ..protocol import Fault, encode
from .formats import decode_protobuf_wire, inspect_plist, parse_json_stream, safe_xml
from .observations import blob

NAMES = {"sender_id": {"actor", "sender", "from", "userid", "author", "uid", "senderid", "fromid", "authorid"},
         "sender_name": {"nick", "nickname", "displayname", "sendername", "username"},
         "body_text": {"content", "text", "body", "message", "caption", "msg", "description", "summary"},
         "chat_id": {"talker", "conversationid", "dialogid", "room", "roomid", "chatid", "channelid"},
         "msg_id": {"id", "mid", "msgid", "messageid", "seq", "localid"},
         "attachment_path": {"media", "file", "mediapath", "filepath", "localpath", "attachmentpath", "path"}}
MEDIA = re.compile(r"\.(?:png|jpe?g|heic|gif|webp|mov|mp4|mp3|wav|ogg|amr|pdf|opus|docx?|zip)$", re.I)
WIRE_PART = re.compile(r"([1-9][0-9]{0,8})(?:\[([0-9]{1,6})\])?")
UNITS = {"s": 1, "ms": 1000, "us": 10**6, "ns": 10**9}


def schema_id(info):
    return hashlib.sha256(encode([info[k] for k in ("columns", "column_types", "primary_key", "without_rowid")])).hexdigest()


def _layout(value):
    binary = blob(value)
    if binary is not None and len(binary) > 65536 or isinstance(value, str) and len(value) > 65536:
        return "sampling_limit"
    data = binary if binary is not None else value.encode() if isinstance(value, str) else b""
    if not data:
        return None
    if len(data) > 65536:
        return "sampling_limit"
    start = data.lstrip()
    try:
        if start.startswith((b"bplist", b"<plist")) or b"<plist" in start[:512] and start.startswith(b"<?xml"):
            inspect_plist(data, max_nodes=1024)
            return "plist"
        if start.startswith((b"{", b"[")):
            parse_json_stream(data)
            return "json"
        if start.startswith(b"<"):
            safe_xml(data, max_nodes=1024)
            return "xml"
        if binary and decode_protobuf_wire(data, max_depth=8, max_fields=512)["fields"]:
            return "protobuf_wire"
    except Fault:
        return "undecoded_blob" if binary else "invalid_structure"
    return None


def _storage(value):
    if value is None:
        return "null"
    if type(value) is int:
        return "integer"
    if type(value) is float:
        return "real"
    if isinstance(value, dict):
        return "blob" if "blob_bytes" in value else "tagged"
    return "text"


def _profile(info, column, declared):
    rows = info["rows"]
    values = [row.values[column] for row in rows]
    valid = [v for v in values if v is not None]
    formats, units = Counter(), Counter()
    for value in valid:
        if kind := _layout(value):
            formats[kind] += 1
        if type(value) is int or isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}", value):
            for unit, scale in UNITS.items():
                if 946684800*scale <= int(value) < 4102444800*scale:
                    units[unit] += 1
    keys = {encode(v) for v in valid}
    suggestions = defaultdict(list)
    for target, aliases in NAMES.items():
        if column.casefold().replace("_", "") in aliases:
            suggestions[target].append("column_name")
    if units:
        suggestions["sent_ts"].append("epoch_2000_2100")
    if info["primary_key"] == [column]:
        suggestions["key"].append("declared_primary_key")
    elif len(keys) == len(values) and len(keys) >= 2 and all(type(v) in (str, int) for v in valid):
        suggestions["key"].append("sample_unique_non_null")
    if any(isinstance(v, str) and MEDIA.search(v) for v in valid):
        suggestions["attachment_path"].append("media_extension")
    if any(isinstance(v, str) and len(v) >= 32 for v in valid):
        suggestions["body_text"].append("long_text")
    return dict(column=column, declared=declared, storage=dict(Counter(map(_storage, values))),
                non_null=len(valid), distinct=len(keys), formats=dict(formats),
                time_units=dict(units), suggestions=dict(suggestions))


def profiles(info, joins, partial):
    columns = [_profile(info, col, typ) for col, typ in zip(info["columns"], info["column_types"], strict=True)]
    return dict(schema_sha256=schema_id(info), inference_state="CANDIDATE", column_profiles=columns,
                join_candidates=joins, join_search_partial=partial)


def protobuf_path(path):
    parts = path.split("/")[1:]
    if (not path.startswith("/") or not 2 <= len(parts) <= 13 or parts[-1] not in {"value", "utf8", "hex"}
            or any(not (match := WIRE_PART.fullmatch(part)) or int(match[1]) >= 2**29 for part in parts[:-1])):
        raise Fault("Protobuf 路径应包含正字段号、可选的零基序号以及 value、hex 或 utf8")
    return parts


def wire_value(data, parts, location):
    fields = decode_protobuf_wire(data)["fields"]
    for part in parts[:-1]:
        match = WIRE_PART.fullmatch(part)
        found = [field for field in fields if field["field_number"] == int(match[1])]
        if len(found) > 1 and match[2] is None:
            raise Fault("Protobuf 字段重复，需指定序号")
        index = int(match[2] or "0")
        if index >= len(found):
            raise Fault("Protobuf 路径未命中")
        field = found[index]
        fields = field["nested"]
    location.update(byte_range=field["byte_range"], wire_type=field["wire_type"])
    if parts[-1] == "value":
        return field["value"]
    if field["wire_type"] != 2:
        raise Fault("此字段不是长度限定字节")
    if parts[-1] == "hex":
        return field["value"]
    try:
        return bytes.fromhex(field["value"]).decode()
    except UnicodeDecodeError as exc:
        raise Fault("Protobuf 字节不是有效 UTF-8") from exc
