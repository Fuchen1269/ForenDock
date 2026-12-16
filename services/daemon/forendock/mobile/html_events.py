"""Static HTML events whose offsets refer to source bytes, even across decoder and parser boundaries."""
from __future__ import annotations

import re
from collections import deque

from ..protocol import Fault
from .formats import MAX_CELLS, MAX_NODES, _StaticReport

ITEM_BYTES = 4*1024**2
SURROGATE = re.compile(r"[\ud800-\udfff]")


class ReportReader(_StaticReport):
    """Reuse the bounded static grammar. Only the active table header and open elements stay live."""
    def __init__(self,codec,skip):
        super().__init__(MAX_NODES,visitor=Events())
        self.codec = codec
        self.errors = "surrogatepass" if codec.startswith("utf-16") else "surrogateescape"
        self.byte_pos = skip
        self.closing = False
        self.finish = []
        self.inert = None
        self.renew()

    def renew(self):
        if not self.active and not self.row:
            self.left = self.nodes = MAX_NODES
            self.cells = MAX_CELLS
            self.expansion = ITEM_BYTES

    def updatepos(self,i,j):
        # HTMLParser calls updatepos after delivering each tag. Use its exact end,
        # including quoted '>' and HTML's optional cell/row closing syntax.
        if j>i:
            self.byte_pos += len(self.rawdata[i:j].encode(self.codec,self.errors))
            for interval in self.finish:
                interval[1] = self.byte_pos
            self.finish.clear()
        return super().updatepos(i,j)

    def parse_endtag(self,i):
        self.closing = True
        try:
            return super().parse_endtag(i)
        finally:
            self.closing = False

    def position(self,kind):
        return dict(coordinates=kind,offset=self.byte_pos,byte_range=[self.byte_pos,None],
                    line=self.getpos()[0],encoding=self.codec)

    def complete(self,point,explicit):
        interval = point["byte_range"]
        if explicit and (self.closing or interval[0]==self.byte_pos):
            self.finish.append(interval)
        else:
            interval[1] = self.byte_pos

    def handle_starttag(self,tag,attrs):
        if not self.hidden:
            if tag in ("script","style"):
                self.inert = self.position("html_inert")
            if any(SURROGATE.search(k) or v and SURROGATE.search(v) for k,v in attrs):
                raise Fault("HTML 标签属性含无效编码")
        super().handle_starttag(tag,attrs)

    def handle_endtag(self,tag):
        if self.hidden and tag==self.hidden:
            self.complete(self.inert,True)
            self.visitor.pending.append(("inert",self.inert,tag))
            self.inert = None
        super().handle_endtag(tag)

    def boundary(self):
        starts = [self.byte_pos]
        if self.inert:
            starts.append(self.inert["offset"])
        if self.row and "point" in self.row:
            starts.append(self.row["point"]["offset"])
        starts.extend(r["point"]["offset"] for r in self.active if "point" in r)
        return min(starts)

    def consume(self,text,last):
        self.renew()
        self.feed(text)
        if len(self.rawdata)>ITEM_BYTES or self.byte_pos-self.boundary()>ITEM_BYTES:
            raise Fault("HTML 标记或未闭合内容超过单项工作预算")
        if last:
            self.close()
            if self.hidden:
                raise Fault("HTML 脚本或样式标签未闭合")
            while self.tags:
                self.handle_endtag(self.tags[-1][0])
            if self.finish or self.rawdata:
                raise Fault("HTML 尾部标记不完整")


class Events:
    def __init__(self):
        self.pending = deque()
        self.tables = self.rows = self.blocks = self.links = 0

    def start(self,p,tag,block):
        if tag=="table":
            self.tables += 1
            p.tables.clear()
            p.table.update(table_index=self.tables,physical_rows=0)
        elif tag=="tr" and p.row:
            self.rows += 1
            p.table["physical_rows"] += 1
            point = p.position("html_row")
            point.update(table_index=self.tables,row_index=p.table["physical_rows"])
            p.row.update(row_index=point["row_index"],point=point,positions=[])
        elif tag in ("td","th") and p.cell:
            point = p.position("html_cell")
            point.update(cell_index=len(p.row["positions"])+1)
            p.row["positions"].append(point)
        if block is not None:
            self.blocks += 1
            p.blocks.clear()
            point = p.position("html_block")
            point.update(block_index=self.blocks)
            opening = p.position("html_attribute")
            p.finish.append(opening["byte_range"])
            block.update(block_index=self.blocks,point=point,opening=opening)

    def reference(self,p,ref):
        self.links += 1
        point = p.position("html_attribute")
        point.update(attribute=ref["attribute"])
        p.finish.append(point["byte_range"])
        ref["position"] = point
        if not p.active and not p.row:
            self.pending.append(("reference",point,ref))

    def cell(self,p,explicit):
        p.complete(p.row["positions"][-1],explicit)

    def block(self,p,block,explicit):
        point = block.pop("point")
        p.complete(point,explicit)
        self.pending.append(("block",point,block))
        p.renew()

    def row(self,p,explicit):
        point = p.row.pop("point")
        p.complete(point,explicit)
        p.table["rows"].clear()
        self.pending.append(("row",point,p.row))
        if not p.active:
            p.expansion = ITEM_BYTES
            p.left = p.nodes = MAX_NODES
            p.cells = MAX_CELLS
