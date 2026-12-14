"""A bounded structural inspector for JUMBF/C2PA. No trust or signature assertions."""
from __future__ import annotations

import hashlib
import io
import json
import struct
import uuid

from ..protocol import Fault
from .media import exact

STORE = "63327061-0011-0010-8000-00aa00389b71"


class CborReader:
    def __init__(self, raw):
        self.stream, self.remaining = io.BytesIO(raw), 16384

    def read(self, depth=0):
        self.remaining -= 1
        if self.remaining < 0 or depth > 24:
            raise Fault("CBOR 嵌套或元素数超限")
        token = exact(self.stream, 1)[0]
        major, param = token >> 5, token & 31
        if param < 24:
            n = param
        elif param < 28:
            n = int.from_bytes(exact(self.stream, 1 << (param-24)), "big")
        else:
            raise Fault("未支持的不定长 CBOR 项")
        if major == 0:
            return n
        if major == 1:
            return -1-n
        if major in (2, 3):
            if n > 2**20:
                raise Fault("CBOR 字符串过长")
            data = exact(self.stream, n)
            return data.decode("utf8") if major == 3 else {"bytes": len(data)}
        if major == 4:
            return [self.read(depth+1) for _ in range(n)]
        if major == 5:
            data = {}
            for _ in range(n):
                key = self.read(depth+1)
                if type(key) not in (int, str):
                    raise Fault("CBOR 键类型无效")
                data[str(key)] = self.read(depth+1)
            return data
        if major == 6:
            return self.read(depth+1)
        return {20: False, 21: True, 22: None}.get(n)


def boxes(data):
    pos = 0
    while pos < len(data):
        if pos+8 > len(data):
            raise Fault("JUMBF 子框截断")
        length, typ = struct.unpack_from(">I4s", data, pos)
        header = 8
        if length == 1:
            if pos+16 > len(data):
                raise Fault("JUMBF 长度字段截断")
            length, header = int.from_bytes(data[pos+8:pos+16], "big"), 16
        if length == 0:
            length = len(data)-pos
        if length < header or pos+length > len(data):
            raise Fault("JUMBF 框长度越界")
        yield typ, data[pos+header:pos+length]
        pos += length


def describe(data):
    if len(data) < 17:
        raise Fault("JUMBF 描述框不完整")
    code, flags = str(uuid.UUID(bytes=data[:16])), data[16]
    label = data[17:].split(b"\0", 1)[0].decode("utf8", "replace") if flags & 2 else ""
    return code, label[:160]


def _facts(value, output, depth=0):
    if depth > 16:
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if key in ("action", "digitalSourceType", "relationship", "when", "instanceID", "dc:title",
                       "claim_generator", "softwareAgent", "url", "name", "version") and isinstance(item, str):
                if len(output) < 96:
                    output.append({"field": key, "value": item.split("?", 1)[0][:260]})
            else:
                _facts(item, output, depth+1)
    elif isinstance(value, list):
        for v in value[:256]:
            _facts(v, output, depth+1)


def jumbf(raw):
    nodes, facts, warnings = [], [], []
    if len(raw) > 4*1024**2:
        raise Fault("来源声明超过自动读取限制")
    count = 0

    def visit(data, depth, parent):
        nonlocal count
        if depth > 12:
            raise Fault("JUMBF 嵌套超限")
        current = parent
        for typ, body in boxes(data):
            count += 1
            if count > 1024:
                raise Fault("JUMBF 子框过多")
            if typ == b"jumb":
                visit(body, depth+1, current)
            elif typ == b"jumd":
                code, label = describe(body)
                current = len(nodes)
                nodes.append({"index": current, "parent": parent, "label": label, "uuid": code})
            elif typ in (b"json", b"cbor"):
                try:
                    value = json.loads(body) if typ == b"json" else CborReader(body).read()
                    _facts(value, facts)
                except (ValueError, RecursionError):
                    warnings.append("存在未解析的声明内容")
    visit(raw, 0, None)
    if not any(n["uuid"] == STORE and n["label"] == "c2pa" for n in nodes):
        raise Fault("没有符合标识的 C2PA 清单容器")
    return {"sha256": hashlib.sha256(raw).hexdigest(), "boxes": nodes[:128], "claims": facts,
            "actions": [v["value"] for v in facts if v["field"] == "action"],
            "signature": "not_verified", "warnings": warnings[:4]}


def iptc(raw):
    """Locate IPTC IIM datasets inside Photoshop APP13 metadata."""
    names = {5: "title", 25: "keyword", 55: "date", 60: "time", 80: "byline",
             90: "city", 101: "country", 105: "headline", 110: "credit", 116: "copyright",
             120: "caption"}
    values = {}
    pos = 0
    while (pos := raw.find(b"\x1c\x02", pos)) >= 0 and pos+5 <= len(raw):
        label = names.get(raw[pos+2])
        n = int.from_bytes(raw[pos+3:pos+5], "big")
        pos += 5
        if pos+n > len(raw):
            break
        if label and n <= 2048:
            values.setdefault(label, []).append(raw[pos:pos+n].decode("utf8", "replace")[:300])
        pos += n
    return values
