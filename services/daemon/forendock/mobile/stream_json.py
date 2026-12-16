"""Read large static reports one JSON record at a time, even when chat metadata follows the array."""
from __future__ import annotations

import codecs
import json
import tempfile
from contextlib import contextmanager

from ..protocol import Fault, encode
from .formats import _json_preflight
from .json_ranges import DECODER, SPACE, fields, position, width
from .json_recovery import recover

PROJECTION_VERSION = "json-source-3"
RECORD_BYTES = 4*1024**2
METADATA_BYTES = 8*1024**2
BLOCK = 65536


class InvalidEncoding(Fault):
    pass


def encoding(stream,check):
    stream.seek(0)
    bom = stream.read(3) == codecs.BOM_UTF8
    for name in (("utf-8-sig",) if bom else ("utf-8","gb18030")):
        stream.seek(0)
        decoder = codecs.getincrementaldecoder(name)()
        try:
            while block := stream.read(BLOCK):
                check()
                decoder.decode(block)
            decoder.decode(b"",final=True)
            stream.seek(0)
            return name
        except UnicodeDecodeError:
            continue
    raise InvalidEncoding("无法按 UTF-8 或 GB18030 解码，请核对原件字符集")


class Records:
    """A bounded iterator over a contiguous array in a process-local temporary file."""
    def __init__(self, stream):
        self.stream = stream
        self.start = stream.tell()
        self.count = 0

    def append(self, row, loc, positions):
        raw = encode(row)
        coords = encode([loc, positions])
        if len(raw)>RECORD_BYTES or len(coords)>METADATA_BYTES:
            raise Fault("JSON 单条投影或定位超过分段预算")
        self.stream.write(raw+b"\n"+coords+b"\n")
        self.count += 1

    def located(self):
        self.stream.seek(self.start)
        for _ in range(self.count):
            data = self.stream.readline(RECORD_BYTES+2)
            coords = self.stream.readline(METADATA_BYTES+2)
            if not data.endswith(b"\n") or not coords.endswith(b"\n"):
                raise Fault("临时 JSON 分段不完整")
            loc, positions = json.loads(coords)
            yield json.loads(data), loc, positions

    def __iter__(self):
        for row, _, _ in self.located():
            yield row


class Container(dict):
    """Object coordinates are evidence metadata and never become user-supplied field names."""
    def __init__(self):
        super().__init__()
        self.positions = {}
        self.origin = {}


class BrokenChat:
    def __init__(self, value, origin):
        self.value, self.origin = value, origin


CHAT_GROUPS = ("chats","left_chats")
ADDRESS_BOOKS = ("contacts","frequent_contacts")


class Reader:
    def __init__(self,stream,codec,cache,check,desktop=None):
        self.desktop = desktop
        self.stream, self.cache, self.check = stream, cache, check
        self.decoder = codecs.getincrementaldecoder(codec)(errors="surrogateescape")
        self.limit = None
        self.completed = 0
        self.codec = codec
        self.byte = len(codecs.BOM_UTF8) if codec == "utf-8-sig" else 0
        self.mark = self.raw_pos = 0
        self.gb = b"" if codec == "gb18030" else None
        self.text = ""
        self.pos = 0
        self.base = 0
        self.lineno = 1
        self.end = False
        self.remaining = METADATA_BYTES
        self.issue = None

    def seek(self, byte, line, char):
        self.stream.seek(byte)
        codec = "utf-8" if self.codec=="utf-8-sig" else self.codec
        self.decoder = codecs.getincrementaldecoder(codec)(errors="surrogateescape")
        self.gb = b"" if codec=="gb18030" else None
        self.mark = self.raw_pos = self.pos = 0
        self.byte, self.lineno, self.base = byte, line, char
        self.text, self.end = "", False

    def tell(self):
        if self.mark < self.pos:
            size = width(self.text[self.mark:self.pos], self.gb, self.raw_pos)
            self.byte += size
            self.raw_pos += size
            self.mark = self.pos
        return self.byte

    def fetch(self):
        self.check()
        self.tell()
        count = BLOCK if self.limit is None else max(0, min(BLOCK, self.limit-self.stream.tell()))
        block = self.stream.read(count)
        if self.gb is not None:
            # The incremental decoder can be holding a partial two- or four-byte character.
            self.gb = self.gb[self.raw_pos:] + block
        self.mark = self.raw_pos = 0
        self.end = not block
        self.text = self.text[self.pos:] + self.decoder.decode(block,final=self.end)
        self.base += self.pos
        self.pos = 0

    def peek(self):
        while True:
            stop = SPACE.match(self.text,self.pos).end()
            self.lineno += self.text.count("\n",self.pos,stop)
            self.pos = stop
            if stop<len(self.text):
                return self.text[stop]
            if self.end:
                return ""
            self.fetch()

    def take(self, char):
        if self.peek()!=char:
            raise Fault(f"JSON 第 {self.lineno} 行缺少 {char}")
        self.pos += 1

    def value(self):
        start = self.peek()
        if not start:
            raise Fault(f"JSON 第 {self.lineno} 行意外结束")
        while True:
            try:
                row, end = DECODER.raw_decode(self.text,self.pos)
            except (RecursionError,ValueError) as exc:
                if isinstance(exc,Fault):
                    raise
                if (not isinstance(exc,json.JSONDecodeError) or self.end or len(self.text)-self.pos>=RECORD_BYTES
                        or exc.pos+10 < len(self.text) and not exc.msg.startswith("Unterminated string")):
                    raise Fault(f"JSON 第 {self.lineno} 行值无效或超过单记录预算") from exc
            else:
                if self.end or end < len(self.text) and self.text[end] not in ".Ee+-0123456789":
                    raw = self.text[self.pos:end]
                    if len(raw.encode()) > RECORD_BYTES:
                        raise Fault(f"JSON 第 {self.lineno} 行超过单记录预算")
                    _json_preflight(raw)
                    self.lineno += raw.count("\n")
                    self.pos = end
                    return row
            if len(self.text)-self.pos>=RECORD_BYTES:
                raise Fault(f"JSON 第 {self.lineno} 行超过单记录预算")
            self.fetch()

    def array(self, path):
        self.take("[")
        rows = Records(self.cache)
        if self.peek()=="]":
            self.take("]")
            return rows
        while True:
            self.check()
            self.peek()
            mark = self.tell(), self.lineno, self.base+self.pos
            start, line, char = mark
            try:
                row = self.value()
                positions = fields(self.text[self.mark:self.pos], start, line, self.gb, self.raw_pos)
                loc = position(start, self.tell(), line)
                rows.append(row, dict(loc, encoding=self.codec), positions)
                self.completed += 1
            except (UnicodeError,Fault) as exc:
                partial = recover(self, mark, RECORD_BYTES, METADATA_BYTES)
                if not partial:
                    if not rows.count:
                        raise
                    self.issue = dict(json_pointer=path+"/"+str(rows.count), line=line, offset=start,
                                      char_offset=char, encoding=self.codec, reason=str(exc),
                                      complete_prefix=rows.count)
                    return rows
                row, loc, positions = partial
                if row is None:
                    loc["reason"] = str(exc)
                else:
                    self.completed += 1
                rows.append(row, loc, positions)
            if self.peek()=="]":
                self.take("]")
                break
            if self.peek()!=",":
                self.issue = dict(json_pointer=path+"/"+str(rows.count), line=self.lineno,
                                  offset=self.tell(), char_offset=self.base+self.pos, encoding=self.codec,
                                  reason="JSON 数组缺少分隔符或结束标记", complete_prefix=rows.count)
                break
            self.take(",")
        return rows

    def obj(self,path=""):
        self.peek()
        start, line = self.tell(), self.lineno
        self.take("{")
        obj = Container()
        try:
            self._members(obj, path)
        except (Fault, UnicodeError) as exc:
            if not self.completed:
                raise
            self.issue = dict(json_pointer=path, offset=self.tell(), line=self.lineno, reason=str(exc),
                              char_offset=self.base+self.pos, encoding=self.codec, complete_prefix=self.completed)
        obj.origin = dict(position(start, self.tell(), line), encoding=self.codec, json_pointer=path)
        return obj

    def _chats(self, obj, name, path):
        self.take("[")
        chats = obj[name] = []
        valid = False
        while self.peek()!="]":
            self.remaining -= 128
            if self.remaining < 0:
                raise Fault("会话元数据超过读取预算")
            base = f"{path}/list/{len(chats)}"
            if self.peek()=="{":
                chats.append(self.obj(base))
                valid = True
            else:
                start, line = self.tell(), self.lineno
                value = self.value()
                self.remaining -= len(encode(value))
                if self.remaining < 0:
                    raise Fault("会话元数据超过读取预算")
                loc = dict(position(start,self.tell(),line), encoding=self.codec, json_pointer=base)
                chats.append(BrokenChat(value, loc))
            if self.issue:
                return
            if self.peek()=="]":
                break
            self.take(",")
            if self.peek()=="]":
                raise Fault("会话列表尾部多余逗号")
        self.take("]")
        if chats and not valid and not self.completed and self.desktop is not True:
            raise Fault("会话列表没有有效会话")

    def _members(self, obj, path):
        while self.peek()!="}":
            key_start, key_line = self.tell(), self.lineno
            name = self.value()
            key_end = self.tell()
            if not isinstance(name,str) or name in obj:
                raise Fault("JSON 对象键重复或不是文本")
            self.take(":")
            token = self.peek()
            start, line = self.tell(), self.lineno
            self.remaining -= len(name.encode())+64
            if self.remaining < 0:
                raise Fault("JSON 容器元数据超过读取预算")
            if token=="[" and (not path and name in ("messages","records","rows")
                               or name=="messages" and path.startswith(("/chats/list/","/left_chats/list/"))
                               or self.desktop and (not path and name=="profile_pictures"
                                   or path in ("/contacts","/frequent_contacts") and name=="list")):
                obj[name] = self.array(path+"/"+name)
            elif not path and token=="{" and self.desktop is not False and name in CHAT_GROUPS:
                obj[name] = self.obj("/"+name)
                if "list" in obj[name]:
                    self.desktop = True
            elif not path and token=="{" and self.desktop and name in (*ADDRESS_BOOKS,"personal_information"):
                obj[name] = self.obj("/"+name)
            elif token=="[" and path in ("/chats","/left_chats") and name=="list":
                self._chats(obj,name,path)
            else:
                value = obj[name] = self.value()
                try:
                    self.remaining -= len(encode(value))
                except UnicodeError:
                    del obj[name]
                    raise
                if self.remaining < 0:
                    raise Fault("JSON 对象超出元数据预算")
            if self.issue:
                return obj
            obj.positions[name] = dict(position(start,self.tell(),line),
                                       key_range=[key_start,key_end],key_line=key_line)
            if self.peek()=="}":
                break
            self.take(",")
            if self.peek()=="}":
                raise Fault("JSON 对象尾部多余逗号")
        self.take("}")
        return obj

    def parse(self):
        char = self.peek()
        start, line = self.tell(), self.lineno
        if char=="[":
            doc = self.array("")
            rows = (dict(loc, json_pointer=f"/{i}", value=v, positions=coords)
                    for i, (v, loc, coords) in enumerate(doc.located()))
        else:
            doc = self.obj() if char=="{" else self.value()
            rows = [dict(position(start, self.tell(), line), json_pointer="", value=doc,
                         encoding=self.codec, positions=getattr(doc,"positions",{}))]
        if not self.issue and self.peek():
            if self.lineno>line:
                return None
            raise Fault(f"JSON 第 {self.lineno} 行尾部存在多余数据")
        return dict(document=doc,records=rows,format="json",issue=self.issue)


def _line_gap(stream, codec, check, start, stop, line, reason):
    reader = Reader(stream, codec, None, check)
    reader.limit = stop
    try:
        reader.seek(start if start or codec!="utf-8-sig" else len(codecs.BOM_UTF8), line, 0)
        reader.peek()
        part = recover(reader, (reader.tell(),line,reader.base+reader.pos), RECORD_BYTES, METADATA_BYTES, line=True)
        if part:
            row, loc, positions = part
            return dict(loc, json_pointer="", value=row, positions=positions)
    finally:
        stream.seek(stop)
    return dict(json_pointer="", line=line, offset=start, encoding=codec, byte_range=[start,stop], reason=reason)


def _lines(stream,codec,check):
    line = 0
    while True:
        check()
        start = stream.tell()
        raw = stream.readline(RECORD_BYTES+1)
        if not raw:
            break
        line += 1
        if len(raw)>RECORD_BYTES:
            while raw and not raw.endswith(b"\n"):
                check()
                raw = stream.readline(BLOCK)
            yield _line_gap(stream,codec,check,start,stream.tell(),line,"JSONL 单行超出处理预算")
            continue
        payload = raw.removeprefix(codecs.BOM_UTF8) if not start and codec=="utf-8-sig" else raw
        payload = payload.lstrip(b" \t\r\n")
        begin = start+len(raw)-len(payload)
        payload = payload.rstrip(b" \t\r\n")
        if not payload:
            continue
        try:
            text = payload.decode("utf-8" if codec=="utf-8-sig" else codec)
            _json_preflight(text)
            value = DECODER.decode(text)
            encode(value)
            positions = fields(text, begin, line, payload if codec=="gb18030" else None)
        except (RecursionError,ValueError,UnicodeError) as exc:
            yield _line_gap(stream,codec,check,start,stream.tell(),line,str(exc))
        else:
            yield dict(position(begin,begin+len(payload),line), json_pointer="", encoding=codec,
                       value=value, positions=positions)


@contextmanager
def read_json(stream,check,*,lines=False,desktop=None):
    try:
        codec = encoding(stream,check)
    except InvalidEncoding:
        # Keep the framing bytes. Surrogates never enter the store as text, only as original ranges.
        stream.seek(0)
        codec = "utf-8-sig" if stream.read(3)==codecs.BOM_UTF8 else "utf-8"
        stream.seek(0)
    with tempfile.TemporaryFile() as cache:
        reader = Reader(stream,codec,cache,check,desktop)
        doc = None if lines else reader.parse()
        if doc is None:
            stream.seek(0)
            doc = dict(document=None,format="jsonl",records=_lines(stream,codec,check))
        yield dict(doc,encoding=codec)
