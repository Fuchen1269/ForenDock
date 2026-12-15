"""Bounded Android ABX translation and JPEG/TIFF metadata decoding."""
from __future__ import annotations

import base64
import io
import ipaddress
import re
import struct
from fractions import Fraction
from xml.sax.saxutils import escape, quoteattr

from ..protocol import Fault
from ..workspace import reader

SENSITIVE_NAME = re.compile(r"(?:passw|secret|token|cookie|auth[_-]?key|private[_-]?key|api[_-]?key|口令|密码|密钥)", re.I)
METRIC_NAME = re.compile(
    r"(?:tokenizer(?:[._-]model)?|(?:input_|output_|max_|total_)?tokens?(?:_count|_length|_limit)"
    r"|cookie_count|password_length|password_policy)", re.I)


def protected_name(name):
    return SENSITIVE_NAME.search(name) and not METRIC_NAME.fullmatch(name)


NAME = re.compile(r"(?:[^\W\d]|_)[\w.\-]*\Z")
LIMIT = 32 * 1024 * 1024


def exact(stream, length):
    data = stream.read(length)
    if len(data) != length:
        raise Fault("文件截断")
    return data


def android_utf(data):
    # Android FastDataOutput may encode a non-BMP character as two surrogate units.
    text = data.replace(b"\xc0\x80", b"\x00").decode("utf8", "surrogatepass")
    text = text.encode("utf-16le", "surrogatepass").decode("utf-16le", "replace")
    return re.sub("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "\ufffd", text)


class Abx:
    def __init__(self, stream):
        self.stream = stream
        self.pool = []
        self.count = 0
        self.masked = 0
        self.addresses = []

    def number(self, fmt):
        size = struct.calcsize(">" + fmt)
        return struct.unpack(">" + fmt, exact(self.stream, size))[0]

    def blob(self):
        return exact(self.stream, self.number("H"))

    def intern(self):
        idx = self.number("H")
        if idx == 0xffff:
            value = android_utf(self.blob())
            if len(self.pool) < 65535:
                self.pool.append(value)
            return value
        if idx >= len(self.pool):
            raise Fault("ABX 字符串索引越界")
        return self.pool[idx]

    def name(self):
        text = self.intern()
        if len(text) > 512 or not NAME.fullmatch(text):
            raise Fault("ABX 标签名无效")
        return text

    def value(self, typ):
        if typ == 1:
            return ""
        if typ == 2:
            return android_utf(self.blob())
        if typ == 3:
            return self.intern()
        if typ == 4:
            return self.blob().hex()
        if typ == 5:
            return base64.b64encode(self.blob()).decode("ascii")
        if 6 <= typ <= 11:
            val = self.number({6: "i", 7: "I", 8: "q", 9: "Q", 10: "f", 11: "d"}[typ])
            return format(val, "x") if typ in (7, 9) else str(val)
        if typ in (12, 13):
            return "true" if typ == 12 else "false"
        raise Fault("未知 ABX 数据类型")

    def translate(self, dest):
        if exact(self.stream, 4) != b"ABX\0":
            raise Fault("不支持的 ABX 版本")
        stack, attrs, started, closed, pending = [], {}, False, False, False

        def emit(text):
            data = text.encode()
            if dest.tell() + len(data) > LIMIT:
                raise Fault("ABX 派生件超出限制")
            dest.write(data)

        emit('<?xml version="1.0" encoding="UTF-8"?>\n')
        for _ in range(1_000_000):
            byte = self.number("B")
            token, typ = byte & 15, byte >> 4
            if token == 15:
                if not pending or len(attrs) >= 256:
                    raise Fault("ABX 属性位置错误")
                name = self.name()
                if name in attrs:
                    raise Fault("ABX 重复属性")
                attrs[name] = self.value(typ)
                continue
            if pending:
                sensitive = bool(protected_name(attrs.get("name", ""))) or stack[-1][1]
                stack[-1][1] = sensitive
                for k, value in attrs.items():
                    if (sensitive and k != "name") or protected_name(k):
                        value = "[已隐去]"
                        self.masked += 1
                    emit(" " + k + "=" + quoteattr(value))
                emit(">")
                pending = False
                attrs.clear()
            if token == 0 and typ == 1 and not started and not self.count:
                started = True
            elif token == 1 and typ == 1 and closed and not stack:
                if self.stream.read(1):
                    raise Fault("ABX 结束标记后存在多余数据")
                emit("\n")
                return {"elements": self.count, "redactions": self.masked}
            elif token == 2 and typ == 3 and not closed and len(stack) < 256:
                name = self.name()
                sensitive = bool(protected_name(name)) or bool(stack and stack[-1][1])
                stack.append([name, sensitive])
                self.count += 1
                pending = True
                emit("<" + name)
            elif token == 3 and typ == 3 and stack:
                name, _ = stack.pop()
                if name != self.name():
                    raise Fault("ABX 标签未配对")
                emit("</" + name + ">")
                closed = not stack
            elif token in (4, 5, 6, 7, 8, 9, 10):
                value = self.value(typ)
                if token in (8, 9, 10):
                    continue  # No processing instructions, comments or DTD in a derivative.
                if not stack and value.strip():
                    raise Fault("ABX 文本游离于根标签之外")
                if stack and stack[-1][1]:
                    value = "[已隐去]"
                    self.masked += 1
                if token == 6:
                    value = {"lt": "<", "gt": ">", "amp": "&", "quot": '"', "apos": "'"}.get(
                        value, "&" + value + ";")
                if len(self.addresses) < 16 and 2 <= len(value) <= 45 and "%" not in value:
                    try:
                        ipaddress.ip_address(value)
                    except ValueError:
                        pass
                    else:
                        if value not in self.addresses:
                            self.addresses.append(value)
                # XML 1.0 parsers normalize literal CR/CRLF, including inside text nodes.
                emit(escape(value, {"\r": "&#13;"}))
            else:
                raise Fault("ABX 结构或事件无效")
        raise Fault("ABX 事件过多")


def translate_abx(ws, uri):
    path = ws.resolve(uri)
    if path.stat().st_size > LIMIT:
        raise Fault("ABX 超过自动转译大小限制")
    with reader(path) as f:
        translator = Abx(f)
        info = {}

        def write(out):
            info.update(translator.translate(out))

        derived = ws.derive(uri, "decoded.xml", write, "xml")
        return dict(info, derived=derived["uri"], addresses=translator.addresses)


class Tiff:
    def __init__(self, data):
        self.buf = data
        self.order = {b"II": "<", b"MM": ">"}.get(data[:2])
        if not self.order or self.unpack("H", 2)[0] != 42:
            raise Fault("无效 TIFF 头")

    def unpack(self, fmt, pos):
        if pos < 0 or pos + struct.calcsize(self.order + fmt) > len(self.buf):
            raise Fault("EXIF 偏移越界")
        return struct.unpack_from(self.order + fmt, self.buf, pos)

    def directory(self, pos):
        n = self.unpack("H", pos)[0]
        if n > 2048:
            raise Fault("EXIF IFD 条目过多")
        tags = {}
        for index in range(n):
            start = pos + 2 + 12 * index
            tag, typ, count, pointer = self.unpack("HHII", start)
            if typ not in (1, 2, 3, 4, 5) or count > 1024 or not count:
                continue
            length = count * {1: 1, 2: 1, 3: 2, 4: 4, 5: 8}[typ]
            offset = start + 8 if length <= 4 else pointer
            if offset + length > len(self.buf):
                continue
            if typ == 2:
                tags[tag] = self.buf[offset:offset+length].split(b"\0")[0].decode("ascii", "replace")[:160]
            elif typ == 5 and count <= 3:
                pairs = [self.unpack("II", offset+i*8) for i in range(count)]
                if all(d for _, d in pairs):
                    tags[tag] = [Fraction(a, b) for a, b in pairs]
            elif typ in (1, 3, 4) and count == 1:
                tags[tag] = self.unpack({1: "B", 3: "H", 4: "I"}[typ], offset)[0]
        return tags

    def metadata(self):
        root = self.directory(self.unpack("I", 4)[0])
        info = {k: root[t] for t, k in ((271, "make"), (272, "model"), (306, "local_time"))
                if isinstance(root.get(t), str)}
        if isinstance(root.get(34665), int):
            exif = self.directory(root[34665])
            for t, k in ((36867, "original_time"), (36881, "utc_offset")):
                if isinstance(exif.get(t), str):
                    info[k] = exif[t]
        if not isinstance(root.get(34853), int):
            return info
        gps = self.directory(root[34853])
        coords = []
        for index, refs, maximum in ((2, ("N", "S"), 90), (4, ("E", "W"), 180)):
            ref, parts = gps.get(index-1), gps.get(index)
            if ref not in refs or not isinstance(parts, list) or len(parts) != 3:
                raise Fault("缺失或无效的 EXIF GPS 方向或分量")
            deg, minute, second = parts
            val = deg + minute / 60 + second / 3600
            if minute >= 60 or second >= 60 or val > maximum:
                raise Fault("无效 GPS 坐标")
            coords.append(round(float(val) * (-1 if ref == refs[1] else 1), 8))
        info.update(gps=coords)
        return info


def media_metadata(stream):
    start = exact(stream, 2)
    if start in (b"II", b"MM"):
        return Tiff(start + stream.read(2**20 - 2)).metadata()
    if start != b"\xff\xd8":
        raise Fault("无效 JPEG 文件头")
    for _ in range(512):
        if stream.tell() > 8 * 1024**2:
            break
        if exact(stream, 1) != b"\xff":
            raise Fault("JPEG 标记损坏")
        marker = exact(stream, 1)
        while marker == b"\xff":
            if stream.tell() > 8 * 1024**2:
                raise Fault("JPEG 填充过长")
            marker = exact(stream, 1)
        if marker in (b"\xda", b"\xd9"):
            break
        length = int.from_bytes(exact(stream, 2), "big")
        if length < 2:
            raise Fault("JPEG 段长度错误")
        if marker == b"\xe1":
            data = exact(stream, length-2)
            if data.startswith(b"Exif\0\0"):
                return Tiff(data[6:]).metadata()
        else:
            stream.seek(length-2, io.SEEK_CUR)
    return {}
