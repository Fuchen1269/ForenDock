"""Physical coordinates for JSON values. All ends are exclusive and offsets include a file BOM."""
from __future__ import annotations

import json
import re

from ..protocol import Fault
from .formats import _invalid_number, _json_integer, _object

SPACE = re.compile(r"[ \r\n\t]*")
DECODER = json.JSONDecoder(object_pairs_hook=_object, parse_int=_json_integer, parse_float=str,
                           parse_constant=_invalid_number)


def width(text, raw=None, cursor=0):
    """Only consume complete, already decoded characters. GB18030 need not round-trip by re-encoding."""
    if raw is None:
        return len(text.encode("utf-8", errors="surrogateescape"))
    end = cursor
    for char in text:
        if raw[end] < 128 or "\udc80" <= char <= "\udcff":
            end += 1
        elif 48 <= raw[end+1] <= 57:
            end += 4
        else:
            end += 2
    return end-cursor


def position(begin, end, line):
    return dict(offset=begin, byte_range=[begin, end], line=line)


def _walk(text, begin, line, raw, cursor, *, nested):
    """Visit validated JSON once, in the order used by the record matcher."""
    if not text or text[0] not in "{[":
        return
    last, offset = 0, begin

    def seek(index):
        nonlocal last, offset, line
        offset += width(text[last:index], raw, cursor+offset-begin)
        line += text.count("\n", last, index)
        last = index
        return offset

    def scan(index, parent):
        obj = text[index] == "{"
        ordinal = 0
        index = SPACE.match(text, index+1).end()
        while text[index] not in "]}":
            if obj:
                key, right = DECODER.raw_decode(text, index)
                left = seek(index)
                key_line = line
                coord = dict(key_range=[left, seek(right)], key_line=key_line)
                index = SPACE.match(text, SPACE.match(text, right).end()+1).end()
            else:
                key, coord = ordinal, {}
            path = (*parent, key)
            if nested and obj:
                yield path, "key", key, {**coord, **position(*coord["key_range"], key_line)}
            if nested and text[index] in "{[":
                end = yield from scan(index, path)
            else:
                start = seek(index)
                value_line = line
                value, end = DECODER.raw_decode(text, index)
                yield path, "value", value, {**coord, **position(start, seek(end), value_line)}
            ordinal += 1
            index = SPACE.match(text, end).end()
            if text[index] == ",":
                index = SPACE.match(text, index+1).end()
        return index+1

    yield from scan(0, ())


def members(text, begin, line, raw=None, cursor=0):
    """Walk direct members of a validated object or array, retaining key lexemes too."""
    for path, _, value, part in _walk(text, begin, line, raw, cursor, nested=False):
        yield path[0], value, part


def fields(text, begin, line, raw=None, cursor=0):
    if text.startswith("{"):
        return {key: loc for key, _, loc in members(text, begin, line, raw, cursor)}
    return {}


def child(raw, loc, key):
    """Refine an independently read, validated container to a particular child without text search."""
    gb = loc["encoding"] == "gb18030"
    text = raw.decode("gb18030" if gb else "utf-8")
    for name, value, part in members(text, loc["offset"], loc["line"], raw if gb else None):
        if type(name) is type(key) and name == key:
            return value, part
    raise Fault("JSON 原始位置中没有指定的成员")


def verify(ws, node, record, field, column, path, expected):
    """Read the indexed field from the registered file again, then narrow it to the requested leaf."""
    import hashlib

    from ..native.members import verified_stream
    from ..protocol import encode
    from .formats import _json_preflight
    from .observations import pointer
    from .stream_json import RECORD_BYTES

    codec = field.get("encoding")
    if codec not in {"utf-8", "utf-8-sig", "gb18030"}:
        raise Fault("缺少可复读的 JSON 编码")
    start, end = field["byte_range"]
    parent, stop = record["byte_range"]
    if not (0 <= parent <= start < end <= stop <= node["size"] and start == field["offset"]
            and end-start <= 2*RECORD_BYTES):
        raise Fault("JSON 字段不属于指定的原始记录")
    key = "" if field.get("synthetic_column") else "/"+pointer(column)
    if field["json_pointer"] != record["json_pointer"]+key:
        raise Fault("JSON 记录路径与引用的字段不一致")
    loc = {k:field[k] for k in ("byte_range", "line", "offset", "json_pointer", "encoding")}
    with verified_stream(ws, node, lambda: None) as stream:
        stream.seek(start)
        raw = stream.read(end-start)
        text = raw.decode("gb18030" if codec=="gb18030" else "utf-8")
        _json_preflight(text)
        value = DECODER.decode(text)
        if "key_range" in field:
            left, right = field["key_range"]
            if not parent <= left < right <= start or right-left > 2*RECORD_BYTES:
                raise Fault("JSON 键名位置无效")
            stream.seek(left)
            name = stream.read(right-left).decode("gb18030" if codec=="gb18030" else "utf-8")
            if DECODER.decode(name) != column:
                raise Fault("JSON 键名与原件不一致")
        for token in path:
            if not isinstance(value, (dict, list)):
                raise Fault("JSON 字段没有可复读的子项")
            value, part = child(raw, loc, token)
            left, right = part["byte_range"]
            raw = raw[left-loc["offset"]:right-loc["offset"]]
            loc.update(part, json_pointer=loc["json_pointer"]+"/"+pointer(token))
        if field.get("transformation")=="telegram_rich_text":
            from .desktop_json import rich_text
            value = rich_text(value)
            loc["transformation"] = field["transformation"]
        if encode(value) != encode(expected):
            raise Fault("JSON 原始字节与引用的解析值不一致")
    return dict(loc, sha256=hashlib.sha256(raw).hexdigest())


class NestedPositions:
    """Keep one source field and a forward cursor, never a map of every leaf of a large record."""

    def __init__(self, stream, check):
        self.stream = stream
        self.check = check
        self.current = None

    def locate(self, loc, path, kind, expected):
        from ..protocol import encode
        from .formats import _json_preflight
        from .stream_json import RECORD_BYTES

        start, end = loc["byte_range"]
        if not 0 <= start < end or end-start > 2*RECORD_BYTES:
            raise Fault("JSON 嵌套范围不合法")
        key = (start, end, loc["encoding"], loc["line"])
        if self.current != key:
            self.check()
            self.stream.seek(start)
            raw = self.stream.read(end-start)
            gb = loc["encoding"]=="gb18030"
            text = raw.decode("gb18030" if gb else "utf-8")
            _json_preflight(text)
            DECODER.decode(text)
            self.items = _walk(text, start, loc["line"], raw if gb else None, 0, nested=True)
            self.current = key
        target = tuple(path)
        for i, (tokens, role, value, part) in enumerate(self.items):
            if i % 512 == 0:
                self.check()
            if role==kind and tokens==target:
                if encode(value)!=encode(expected):
                    raise Fault("JSON 嵌套命中与原始字节不一致")
                point = {k:v for k,v in loc.items() if k not in ("key_range","key_line")}
                point.update(part, coordinates="json_"+role)
                return point
        raise Fault("JSON 原始位置中没有指定的嵌套命中")
