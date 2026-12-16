"""Bounded, non-resolving XLSX XML events. Offsets always belong to the uncompressed member."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from collections import deque
from xml.parsers import expat

from ..protocol import Fault
from .formats import MAX_COLUMNS, MAX_DEPTH, MAX_NODES

BLOCK = 65536
MAX_ITEM = 4*1024**2
TARGETS = {("sst","si"), ("worksheet","sheetData","row"), ("worksheet","mergeCells","mergeCell")}
CELL = ("worksheet","sheetData","row","c")


class InvalidXML(Fault):
    """Only an XML error, never a cancellation or a failed evidence read."""


class Reader:
    def __init__(self, root):
        self.root = root
        self.pending = deque()
        self.stack = []
        self.builder = None
        self.active = 0
        self.parser = p = expat.ParserCreate()
        p.StartElementHandler = self.start
        p.EndElementHandler = self.end
        p.CharacterDataHandler = self.data
        p.StartDoctypeDeclHandler = p.EntityDeclHandler = p.ExternalEntityRefHandler = self.forbid
        p.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)

    @staticmethod
    def forbid(*args):
        raise Fault("工作簿 XML 禁止 DTD 和外部实体")

    def position(self):
        p = self.parser
        return dict(member_range=[p.CurrentByteIndex,None],member_line=p.CurrentLineNumber)

    def after(self, name):
        """An empty element's end event already points past '/>'. Non-empty ends point to '</'."""
        pos = self.parser.CurrentByteIndex
        context = self.parser.GetInputContext() or b""
        marker = ("</"+name).encode(self.codec)
        if context.startswith(marker):
            close = ">".encode(self.codec)
            stop = context.find(close,len(marker))
            if stop<0:
                raise Fault("单元格 XML 关闭标记不完整")
            return pos+stop+len(close)
        return pos

    def start(self, tag, attrs):
        name = tag.rsplit(":",1)[-1]
        if not self.stack and name!=self.root:
            raise Fault("工作簿成员与 XML 根元素不一致")
        if len(self.stack)>=MAX_DEPTH or len(attrs)>1024:
            raise Fault("工作簿 XML 嵌套或属性超过预算")
        self.stack.append(name)
        path = tuple(self.stack)
        if path in TARGETS:
            self.active = len(path)
            self.builder = ET.TreeBuilder()
            self.origin = self.position()
            self.cells = []
            self.nodes = 0
        if self.builder is not None:
            self.nodes += 1
            if path==CELL:
                self.cells.append(self.position())
            if (self.nodes>MAX_NODES or len(self.cells)>MAX_COLUMNS
                    or self.parser.CurrentByteIndex-self.origin["member_range"][0]>MAX_ITEM):
                self.builder = None
                return
            self.builder.start(name,attrs)

    def data(self, text):
        if self.builder is not None:
            if self.parser.CurrentByteIndex-self.origin["member_range"][0]>MAX_ITEM:
                self.builder = None
            else:
                self.builder.data(text)

    def end(self, tag):
        name = self.stack[-1]
        if self.builder is not None:
            self.builder.end(name)
            if tuple(self.stack)==CELL:
                self.cells[-1]["member_range"][1] = self.after(tag)
        if self.active==len(self.stack):
            point = self.origin
            point["member_range"][1] = self.after(tag)
            node = None
            if self.builder is not None and point["member_range"][1]-point["member_range"][0]<=MAX_ITEM:
                node = self.builder.close()
            self.pending.append((name,node,point,self.cells))
            self.builder = None
            self.active = 0
        self.stack.pop()

    def tail(self, size):
        start = self.origin["member_range"][0] if self.active else self.parser.CurrentByteIndex
        return [min(size,max(0,start)),size]

    def read(self, stream, check):
        fed = 0
        try:
            while True:
                check()
                chunk = stream.read(BLOCK)
                if not fed:
                    self.codec = ("utf-16-le" if chunk.startswith((b"\xff\xfe",b"<\0")) else
                                  "utf-16-be" if chunk.startswith((b"\xfe\xff",b"\0<")) else "utf-8")
                fed += len(chunk)
                try:
                    self.parser.Parse(chunk,not chunk)
                    if fed-self.parser.CurrentByteIndex>MAX_ITEM:
                        raise Fault("工作簿 XML 单个标记过长")
                except (Fault,expat.ExpatError,LookupError,ValueError) as exc:
                    while self.pending:
                        yield self.pending.popleft()
                    reason = str(exc) if isinstance(exc,Fault) else "工作簿 XML 结构或编码无效"
                    raise InvalidXML(reason) from exc
                while self.pending:
                    yield self.pending.popleft()
                if not chunk:
                    break
        finally:
            self.parser.StartElementHandler = self.parser.EndElementHandler = None
            self.parser.CharacterDataHandler = None
            self.builder = None
            self.pending.clear()
