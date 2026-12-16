"""Recover independently framed JSON rows and keep unprojectable member bytes addressable."""
from __future__ import annotations

import re

from ..protocol import Fault, encode
from .formats import MAX_DEPTH, _json_preflight
from .json_ranges import DECODER, position

STRUCTURE = re.compile(r'[][{}",\\]')
CLOSE = {"{":"}", "[":"]"}


def boundary(reader, closer):
    """Find a delimiter outside strings with balanced nesting, never by guessing from a comma."""
    start, line = reader.tell(), reader.lineno
    stack = []
    quoted, escape = False, -1
    end = start
    while True:
        stop = len(reader.text)
        for match in STRUCTURE.finditer(reader.text, reader.pos):
            char = match[0]
            index = reader.base+match.start()
            if quoted:
                if index == escape:
                    continue
                if char == "\\":
                    escape = index+1
                elif char == '"':
                    quoted = False
            elif char == '"':
                quoted = True
            elif not stack and char in (",", closer):
                stop = match.start()
                break
            elif char in CLOSE:
                if len(stack) >= MAX_DEPTH:
                    raise Fault("JSON 损坏区间超过可复核的嵌套深度")
                stack.append(CLOSE[char])
            elif char in "]}":
                if not stack or stack.pop() != char:
                    raise Fault("JSON 损坏区间的括号不配对")
        block = reader.text[reader.pos:stop]
        reader.lineno += block.count("\n")
        reader.pos = stop
        current = reader.tell()
        stripped = block.rstrip(" \t\r\n")
        if stripped:
            end = current-(len(block)-len(stripped))
        if stop < len(reader.text):
            if end <= start:
                raise Fault("JSON 分隔符之前缺少有效区间")
            return position(start, end, line)
        if reader.end:
            raise Fault("JSON 记录缺少可核实的结束边界")
        reader.fetch()


def _field(reader, loc, budget):
    start, end = loc["byte_range"]
    if end-start > budget:
        return None, "JSON 字段超过本条投影剩余预算"
    saved = reader.stream.tell()
    try:
        reader.stream.seek(start)
        raw = reader.stream.read(end-start)
    finally:
        reader.stream.seek(saved)
    if len(raw) != end-start:
        raise Fault("JSON 字段无法完整读取")
    try:
        text = raw.decode("gb18030" if reader.codec=="gb18030" else "utf-8")
        _json_preflight(text)
        val = DECODER.decode(text)
        encode(val)
        return val, None
    except UnicodeError:
        return None, "JSON 字段存在无法转换的字符"
    except (RecursionError, ValueError) as exc:
        raise Fault("JSON 对象不能无损投影") from exc


def object_fields(reader, limit, metadata):
    """Re-read a structurally bounded object, never interpreting deferred values as application data."""
    reader.take("{")
    row, positions = {}, {}
    deferred = []
    while reader.peek() != "}":
        reader.check()
        key_start, key_line = reader.tell(), reader.lineno
        name = reader.value()
        key_end = reader.tell()
        if not isinstance(name, str) or name in row:
            raise Fault("JSON 键名无法唯一确定")
        reader.take(":")
        reader.peek()
        loc = boundary(reader, "}")
        loc.update(key_range=[key_start, key_end], key_line=key_line)
        val, reason = _field(reader, loc, limit)
        if reason:
            deferred.append(name)
            loc["deferred"] = reason
            val = dict(json_ref=dict(reason=reason, byte_range=loc["byte_range"], encoding=reader.codec))
        limit -= len(encode(name))+len(encode(val))+2
        metadata -= len(encode(loc))+len(encode(name))+2
        if metadata < 0 or limit < 0:
            raise Fault("JSON 已保留字段或定位超出单条投影预算")
        row[name], positions[name] = val, loc
        if reader.peek()=="}":
            break
        reader.take(",")
        if reader.peek()=="}":
            raise Fault("JSON 对象尾部多余逗号")
    reader.take("}")
    if not deferred:
        raise Fault("没有可独立隔离的 JSON 异常字段")
    return row, positions, deferred


def recover(reader, mark, limit, metadata, *, line=False):
    """A complete malformed middle slot is represented by a gap, preserving subsequent array indices."""
    start, lineno, _ = mark
    reader.seek(*mark)
    if reader.peek()=="{":
        try:
            row, positions, deferred = object_fields(reader, limit, metadata)
            loc = position(start, reader.tell(), lineno)
            loc.update(encoding=reader.codec, deferred_fields=deferred)
            if (line and reader.peek()=="") or (not line and reader.peek() in (",", "]")):
                return row, loc, positions
        except (Fault, UnicodeError):
            # No object projection is published. The enclosing range may still be verifiable.
            pass
    if not line:
        reader.seek(*mark)
        try:
            loc = boundary(reader, "]")
            if reader.peek()==",":
                return None, dict(loc, encoding=reader.codec), {}
        except Fault:
            reader.check()
    return None
