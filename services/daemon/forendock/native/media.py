"""Bounded Android ABX translation and JPEG/TIFF metadata decoding."""
from __future__ import annotations

import base64
import io
import ipaddress
import re
import struct
import tempfile
from datetime import datetime
from fractions import Fraction
from xml.sax.saxutils import escape, quoteattr

from ..protocol import Fault, encode
from ..workspace import reader

NAME = re.compile(r"(?:[^\W\d]|_)[\w.\-]*\Z")
LIMIT = 32 * 1024 * 1024


def exact(stream, length):
    data = stream.read(length)
    if len(data) != length:
        raise Fault("文件截断")
    return data


def android_utf(data):
    # Valid modified UTF-8 uses surrogate pairs and an overlong encoding for NUL.
    text = data.replace(b"\xc0\x80", b"\x00").decode("utf8", "surrogatepass")
    return text.encode("utf-16le", "surrogatepass").decode("utf-16le", "surrogatepass")


XML_INVALID = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


class Abx:
    def __init__(self, stream, events=None):
        self.stream = stream
        self.pool = []
        self.count = 0
        self.events = events
        self.escaped = self.omitted = 0
        self.changes = []
        self.addresses = []

    def number(self, fmt):
        size = struct.calcsize(">" + fmt)
        return struct.unpack(">" + fmt, exact(self.stream, size))[0]

    def blob(self):
        return exact(self.stream, self.number("H"))

    def string(self):
        raw = self.blob()
        try:
            text = android_utf(raw)
        except UnicodeDecodeError:
            # XML has no invalid-byte representation. The event stream identifies the exact source interval.
            self.changes.append("invalid_mutf8")
            text = raw.decode("utf8", "backslashreplace")
        if XML_INVALID.search(text):
            self.changes.append("xml_forbidden")
            text = XML_INVALID.sub(lambda m: f"\\u{ord(m[0]):04x}", text)
        if self.changes:
            self.escaped += 1
        return text

    def intern(self):
        idx = self.number("H")
        if idx == 0xffff:
            value = self.string()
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
            return self.string()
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
        def record():
            if self.events is not None:
                self.events.write(encode({"offset": start, "end": self.stream.tell(), "token": token,
                                          "type": typ, "changes": self.changes}) + b"\n")

        for _ in range(1_000_000):
            start = self.stream.tell()
            self.changes = []
            byte = self.number("B")
            token, typ = byte & 15, byte >> 4
            if token == 15:
                if not pending or len(attrs) >= 256:
                    raise Fault("ABX 属性位置错误")
                name = self.name()
                if name in attrs:
                    raise Fault("ABX 重复属性")
                attrs[name] = self.value(typ)
                record()
                continue
            if pending:
                for k, value in attrs.items():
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
                record()
                return {"elements": self.count, "redactions": 0}
            elif token == 2 and typ == 3 and not closed and len(stack) < 256:
                name = self.name()
                stack.append(name)
                self.count += 1
                pending = True
                emit("<" + name)
            elif token == 3 and typ == 3 and stack:
                name = stack.pop()
                if name != self.name():
                    raise Fault("ABX 标签未配对")
                emit("</" + name + ">")
                closed = not stack
            elif token in (4, 5, 6, 7, 8, 9, 10):
                value = self.value(typ)
                if token in (8, 9, 10):
                    self.omitted += 1
                    self.changes.append("non_content_event")
                    record()
                    continue  # The original instruction/comment/DTD stays inert and addressable.
                if not stack and value.strip():
                    raise Fault("ABX 文本游离于根标签之外")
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
            record()
        raise Fault("ABX 事件过多")


def translate_abx(ws, uri):
    path = ws.resolve(uri)
    if path.stat().st_size > LIMIT:
        raise Fault("ABX 超过自动转译大小限制")
    with reader(path) as f, tempfile.TemporaryFile(dir=ws.root) as events:
        translator = Abx(f, events)
        info = {}

        def write(out):
            info.update(translator.translate(out))

        derived = ws.derive(uri, "decoded.xml", write, "xml",
                            metadata={"operation": "abx_xml", "version": 2, "input": "Android modified UTF-8"})

        def copy_events(out):
            events.seek(0)
            while part := events.read(65536):
                out.write(part)

        index = ws.derive(uri, "abx-events.jsonl", copy_events, "jsonl",
                          metadata={"operation": "abx_event_index", "range": "[offset,end)",
                                    "xml_sha256": derived["sha256"]})
        return dict(info, derived=derived["uri"], addresses=translator.addresses, event_index=index["uri"],
                    escaped_values=translator.escaped, non_content_events=translator.omitted,
                    partial=bool(translator.escaped or translator.omitted))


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
                tags[tag] = self.buf[offset:offset+length].split(b"\0")[0].decode("ascii", "replace")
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
        if root.get(274) in range(1,9):
            info["orientation"]=root[274]
        if isinstance(root.get(34665), int):
            exif = self.directory(root[34665])
            for t,k in ((36867,"original_time"),(36881,"utc_offset"),(37521,"original_subsecond"),
                        (36868,"digitized_time"),(36882,"digitized_offset"),(36880,"local_offset")):
                if isinstance(exif.get(t), str):
                    info[k] = exif[t]
        for key,zone,sub in (("original_time","utc_offset","original_subsecond"),("local_time","local_offset",None),
                             ("digitized_time","digitized_offset",None)):
            if key not in info or zone not in info:
                continue
            tail=info.get(sub,"")
            try:
                date=datetime.strptime(info[key],"%Y:%m:%d %H:%M:%S")
                if not re.fullmatch(r"[+-](?:[01][0-9]|2[0-3]):[0-5][0-9]",info[zone]) or (tail and
                        not re.fullmatch(r"[0-9]{1,9}",tail)):
                    raise ValueError
                info[key+"_iso"]=date.isoformat()+("."+tail if tail else "")+info[zone]
            except ValueError:
                info[key+"_issue"]="原始时间、亚秒精度或时差无效，未换算"
        if not isinstance(root.get(34853), int):
            return info
        gps = self.directory(root[34853])
        if isinstance(gps.get(18),str):
            info["gps_datum"]=gps[18]
        if isinstance(gps.get(29),str):
            info["gps_date"]=gps[29]
        if isinstance(gps.get(7),list) and len(gps[7])==3:
            hour,minute,second = gps[7]
            info["gps_time"]=[[v.numerator,v.denominator] for v in gps[7]]
            try:
                day=datetime.strptime(info.get("gps_date",""),"%Y:%m:%d")
                if (hour.denominator!=1 or minute.denominator!=1 or hour>=24 or minute>=60
                        or second>=60 or (second*10**9).denominator!=1):
                    raise ValueError
                value=day.replace(hour=int(hour),minute=int(minute),second=int(second)).isoformat()
                nano=int(second*10**9)%10**9
                info["gps_utc"]=value+(f".{nano:09d}".rstrip("0") if nano else "")+"Z"
            except ValueError:
                info["gps_time_issue"]="缺少完整 UTC 日期或时间精度不能复算到纳秒"
        if gps.get(5) in (0,1) and isinstance(gps.get(6),list) and len(gps[6])==1:
            altitude=gps[6][0]*(-1 if gps[5] else 1)
            info["altitude_m"]=[altitude.numerator,altitude.denominator]
        if not {1,2,3,4}.intersection(gps):
            return info
        coords,exact = [],[]
        for index, refs, maximum in ((2, ("N", "S"), 90), (4, ("E", "W"), 180)):
            ref, parts = gps.get(index-1), gps.get(index)
            if ref not in refs or not isinstance(parts, list) or len(parts) != 3:
                raise Fault("缺失或无效的 EXIF GPS 方向或分量")
            deg, minute, second = parts
            val = deg + minute / 60 + second / 3600
            if minute >= 60 or second >= 60 or val > maximum:
                raise Fault("无效 GPS 坐标")
            signed = -val if ref==refs[1] else val
            exact.append(dict(direction=ref,degrees=[signed.numerator,signed.denominator],
                              dms=[[part.numerator,part.denominator] for part in parts]))
            coords.append(round(float(signed),8))
        info.update(gps=coords,gps_exact=exact)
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
