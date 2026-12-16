"""Stream ZIP worksheets and shared text. Each position names the specific uncompressed XML member."""
from __future__ import annotations

import hashlib
import re
import sqlite3
import struct
import zipfile
import zlib
from contextlib import ExitStack, closing, contextmanager

from ..native.archives import zip_preflight
from ..native.expansion import AUTO_BYTES
from ..protocol import Fault, encode
from .formats import (MAX_BYTES, _address, _column_name, _read, _rich_text, _xlsx_cell, _xlsx_members,
                      _xlsx_paths, safe_xml)
from .sheet_xml import MAX_ITEM, InvalidXML, Reader

PROJECTION_VERSION = "xlsx-source-2"
SUMMARY_BYTES = 4*1024**2
ZIP_ERRORS = (KeyError, EOFError, OSError, struct.error, RuntimeError, zipfile.BadZipFile, zlib.error)


class SharedStrings:
    """Disk-backed positional dictionary. Keep invalid entries at their declared ordinal."""
    def __init__(self, db, identity):
        self.db = db
        self.identity = identity
        self.count = 0
        self.position = self.gap = None
        self.remaining = MAX_ITEM
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA cache_size=-2048")
        db.execute("CREATE TABLE strings(id INTEGER PRIMARY KEY, value TEXT, size INTEGER, start INTEGER, end INTEGER, line INTEGER)")

    def add(self, item, loc):
        text = _rich_text(item) if item is not None else None
        self.db.execute("INSERT INTO strings VALUES(?,?,?,?,?,?)",
                        (self.count,text,len(text.encode()) if text else 0,*loc["member_range"],loc["member_line"]))
        self.count += 1

    def __len__(self):
        return self.count

    def __getitem__(self, index):
        text,left,right,line = self.db.execute("""
            SELECT CASE WHEN size<=? THEN value END,start,end,line FROM strings WHERE id=?
        """,(self.remaining,index)).fetchone()
        self.position = dict(self.identity,index=index,member_range=[left,right],member_line=line)
        if text is None:
            raise Fault("XLSX 共享字符串内容超过单项或行投影预算")
        return text


class Workbook:
    def __init__(self, archive, stream, ws, node, check):
        self.archive, self.ws, self.node, self.check = archive, ws, node, check
        names = _xlsx_members(archive,stream,AUTO_BYTES)
        self.ordinals = {e.filename:i for i,e in enumerate(archive.infolist(),1)}
        self.identities = {}
        self.remaining = SUMMARY_BYTES
        self.sheets, path = _xlsx_paths(self._metadata("xl/workbook.xml"), self._metadata("xl/_rels/workbook.xml.rels"))
        self.shared = path if path in names else None

    def _metadata(self,path):
        with self.archive.open(path) as member:
            raw = _read(member,MAX_BYTES)
        if self.archive.getinfo(path).file_size!=len(raw):
            raise Fault("XLSX 工作表目录截断")
        return safe_xml(raw)

    def identity(self, path):
        # Verify member length, CRC and digest before exposing even the first complete segment.
        if path in self.identities:
            return self.identities[path]
        if path not in self.ordinals:
            raise Fault("XLSX 工作表成员缺失")
        digest = hashlib.sha256()
        count = 0
        info = self.archive.getinfo(path)
        with self.archive.open(path) as member:
            while block := member.read(256*1024):
                self.check()
                count += len(block)
                digest.update(block)
        if count!=info.file_size:
            raise Fault("XLSX 工作表成员长度异常")
        ref = dict(member=path,entry=self.ordinals[path],member_sha256=digest.hexdigest(),
                   member_header=info.header_offset,member_bytes=count)
        if self.ws is not None:
            with self.ws.lock:
                rows = self.ws.db.execute("""SELECT uri FROM nodes WHERE source=? AND relative=?
                    AND sha256=? AND area='derived' AND is_current=1 LIMIT 2""",
                    (self.node["uri"],path,ref["member_sha256"])).fetchall()
                if len(rows)==1:
                    self.ws.resolve(rows[0][0])
                    ref["member_uri"] = rows[0][0]
        self.identities[path] = ref
        return ref

    def retain(self, batch, info, loc, value):
        size = len(encode(value))
        if self.remaining>=size:
            self.remaining -= size
            return True
        if not info.get("summary_deferred"):
            info.update(summary_deferred=True, status="PARTIAL")
            batch.summary["partial"] = True
            batch.unknown(dict(obs_id=None,locator=loc),queue="coverage_queue",error="deferred_xlsx_metadata",
                          reason="工作簿摘要超过内存预算，请复读该工作表的原始 XML")
        return False

    def load_shared(self, strings):
        if not self.shared:
            return
        strings.identity = self.identity(self.shared)
        reader = Reader("sst")
        with self.archive.open(self.shared) as member:
            try:
                for _,node,point,_ in reader.read(member,self.check):
                    strings.add(node,point)
            except InvalidXML as exc:
                # Prior entries are complete. The ZIP CRC and the entire member digest were checked first.
                tail = reader.tail(strings.identity["member_bytes"])
                strings.gap = (dict(strings.identity,member_range=tail,shared_index=len(strings)),str(exc))


@contextmanager
def opened(stream, ws, node, check):
    zip_preflight(stream)
    with ExitStack() as stack:
        try:
            archive = stack.enter_context(zipfile.ZipFile(stream))
            book = Workbook(archive,stream,ws,node,check)
        except Fault:
            raise
        except (*ZIP_ERRORS,ValueError) as exc:
            raise Fault("XLSX 成员、目录或内容格式无效") from exc
        with closing(sqlite3.connect("")) as db:
            yield book, SharedStrings(db,{})


def cell_value(name, ref, node, coord, strings, remaining):
    kind = node.get("t","n")
    formula = node.find("{*}f")
    pos = dict(coord,coordinate=f"{name}!{ref}",column=ref.rstrip("0123456789"),coordinates="xlsx_cell")
    strings.position = None
    strings.remaining = remaining
    try:
        cell = _xlsx_cell(name,ref,node,strings)
        if len(encode(cell))>remaining:
            raise Fault("单元格展开超过行投影预算")
    except Fault as exc:
        # Keep the unresolved source token, never publish it as a decoded shared string.
        raw = node.findtext("{*}v")
        if raw is not None and len(raw.encode())>remaining:
            raw = None
        pos["deferred"] = str(exc)
        cell = dict(coordinate=pos["coordinate"],column=pos["column"],type=kind,raw=raw,
                    display={"xlsx_ref":dict(raw=raw,member_range=coord["member_range"],reason=str(exc))},
                    formula=None,cached=None,precision_loss=False)
    if strings.position:
        pos["shared"] = strings.position
    pos["precision_loss"] = cell["precision_loss"]
    cell.update(attributes=dict(node.attrib), position=pos)
    if formula is not None:
        cell["formula_attributes"] = dict(formula.attrib)
    return cell


def row_data(name, node, marks, last, strings):
    first = node.find("c")
    if node.get("r") is not None:
        if not re.fullmatch("[1-9][0-9]{0,6}",node.get("r")):
            raise Fault("XLSX 行号格式无效")
        number = int(node.get("r"))
    elif first is not None and first.get("r"):
        number = _address(first.get("r"))[0]
    else:
        number = last+1
    if not last<number<=1048576:
        raise Fault("XLSX 行号顺序或范围无效")
    cells = []
    column, remaining = 0, MAX_ITEM
    for c,point in zip(node.iterfind("c"),marks,strict=True):
        ref = c.get("r") or f"{_column_name(column+1)}{number}"
        actual,index = _address(ref)
        if actual!=number or index<=column:
            raise Fault("XLSX 单元格与行号不符或列坐标重复")
        column = index
        cell = cell_value(name,ref,c,dict(point,row=number),strings,remaining)
        remaining = max(0,remaining-len(encode(cell)))
        cells.append(cell)
    return dict(row=number,cells=cells,attributes=dict(node.attrib))


def merged(node):
    parts = node.get("ref","").split(":")
    if len(parts)!=2:
        raise Fault("合并范围格式无效")
    r1,c1 = _address(parts[0])
    r2,c2 = _address(parts[1])
    if r1>r2 or c1>c2:
        raise Fault("合并范围顺序错误")
    return node.get("ref")


def _gap(batch, info, loc, reason):
    info["status"] = "PARTIAL"
    batch.summary["partial"] = True
    item = batch.add(batch.context["app_family"],loc,{},event_type="unparsed_region",record_status="unparsed",
                     source_kind="unparsed",parse_error=dict(reason=reason,locator=loc))
    batch.unknown(item,queue="coverage_queue",error="invalid_xlsx_region",reason=reason)
    batch.step(loc)


def _project(batch, info, loc, row, headers):
    from .exports import report
    raw, positions, extras = {}, {}, {}
    deferred, unresolved = [], []
    for cell in row["cells"]:
        column = cell["column"]
        title = headers.get(column)
        key = title["display"] if title else None
        if not isinstance(key,str) or not key or key in raw:
            extras[column] = cell["display"]
            if cell["position"].get("deferred"):
                unresolved.append(cell["position"])
            continue
        raw[key] = cell["display"]
        point = positions[key] = dict(cell["position"],column_label=key)
        if title.get("position"):
            point["header"] = title["position"]
        if point.get("deferred"):
            deferred.append(key)
    if deferred:
        loc["deferred_fields"] = deferred
    if deferred or unresolved:
        batch.summary["partial"] = True
        info["status"] = "PARTIAL"
    extra = dict(cells=row["cells"],row_attributes=row["attributes"],extra_fields=extras,
                 precision_loss=any(c["precision_loss"] for c in row["cells"]))
    item = report(batch,raw,loc,positions=positions,extra=extra)
    for pos in unresolved:
        item["record_status"] = "partial"
        batch.unknown(item,queue="coverage_queue",error="deferred_xlsx_field",reason=pos["deferred"],
                      locator={**{k:v for k,v in loc.items() if k!="deferred_fields"},**pos})
    batch.step(loc)


def _worksheet(batch, book, strings, info, origin, stream):
    spec = getattr(batch,"spec",{})
    headers = None
    if not spec.get("header",True):
        headers = {_column_name(i):dict(display=key) for i,key in enumerate(spec.get("columns",[]),1)}
        info["headers"] = dict(columns=spec.get("columns",[]))
    last = 0
    reader = Reader("worksheet")
    events = reader.read(stream,batch.check)
    while True:
        try:
            tag,node,point,marks = next(events)
        except StopIteration:
            return
        except InvalidXML as exc:
            _gap(batch,info,dict(origin,member_range=reader.tail(origin["member_bytes"])),str(exc))
            return
        loc = dict(origin,**point)
        try:
            if node is None:
                raise Fault("工作表 XML 单项超出投影预算")
            if tag=="mergeCell":
                area = merged(node)
                info["merged_count"] += 1
                if book.retain(batch,info,loc,area):
                    info["merged_cells"].append(area)
                continue
            row = row_data(info["name"],node,marks,last,strings)
        except Fault as exc:
            _gap(batch,info,loc,str(exc))
            if tag=="row" and headers is None:
                headers = {}
            continue
        last = loc["row"] = row["row"]
        info["row_count"] += 1
        info["cell_count"] += len(row["cells"])
        if headers is None:
            info["headers_ref"] = loc
            if book.retain(batch,info,loc,row):
                info["headers"] = row
            headers = {c["column"]:c for c in row["cells"]}
            labels = [c["display"] for c in row["cells"]]
            if not all(isinstance(k,str) and k for k in labels) or len(set(labels))!=len(labels):
                info["status"] = "PARTIAL"
                batch.summary["partial"] = True
                batch.unknown(dict(obs_id=None,locator=loc),queue="coverage_queue",error="ambiguous_xlsx_header",
                              reason="空白、重复、非文本或解析不完整的表头按列坐标保留")
            continue
        _project(batch,info,loc,row,headers)


def publish(batch, stream):
    batch.context.update(source_role="vendor_report",platform="report")
    batch.summary.update(format="xlsx",sheets=[])
    with opened(stream,batch.ws,batch.node,batch.check) as (book,strings):
        try:
            book.load_shared(strings)
            if strings.gap:
                _gap(batch,batch.summary,*strings.gap)
        except (Fault,*ZIP_ERRORS) as exc:
            _gap(batch,batch.summary,dict(member=book.shared,shared_index=len(strings)),
                 str(exc) if isinstance(exc,Fault) else "共享字符串成员读取失败")
        batch.summary["shared_strings"] = len(strings)
        for name,path in book.sheets.items():
            batch.check()
            info = dict(name=name,status="PARSED",row_count=0,cell_count=0,merged_cells=[],merged_count=0)
            batch.summary["sheets"].append(info)
            try:
                identity = book.identity(path)
            except (Fault,*ZIP_ERRORS) as exc:
                _gap(batch,info,dict(sheet=name,member=path),
                     str(exc) if isinstance(exc,Fault) else "工作表成员读取失败")
                continue
            info.update(identity)
            origin = dict(identity,sheet=name,coordinates="xlsx_row")
            with book.archive.open(path) as member:
                _worksheet(batch,book,strings,info,origin,member)


def _receipt(book, identity, point):
    begin,end = point["member_range"]
    if not 0<=begin<end<=identity["member_bytes"] or end-begin>MAX_ITEM:
        raise Fault("XLSX 原始 XML 区间无效")
    with book.archive.open(identity["member"]) as stream:
        stream.seek(begin)
        raw = stream.read(end-begin)
    if len(raw)!=end-begin:
        raise Fault("XLSX 原始 XML 区间截断")
    answer = dict(identity,**point,sha256=hashlib.sha256(raw).hexdigest())
    if point.get("shared"):
        shared = point["shared"]
        answer["shared"] = _receipt(book,book.identity(shared["member"]),shared)
    return answer


def verify(ws,node,record,loc,expected,column=None,aspect="display"):
    """Replay the relationship, row, cell, shared text and header from the registered ZIP."""
    from ..native.members import verified_stream

    if loc.get("deferred"):
        raise Fault("未解析的工作表单元格不能作为已核实值")
    with verified_stream(ws,node,lambda:None) as source, opened(source,ws,node,lambda:None) as (book,strings):
        name = record["sheet"]
        if book.sheets.get(name)!=record["member"]:
            raise Fault("工作表与工作簿关系不一致")
        identity = book.identity(record["member"])
        if any(record.get(k)!=v or loc.get(k)!=v for k,v in identity.items()):
            raise Fault("工作表成员身份与原件不一致")
        book.load_shared(strings)
        left,right = record["member_range"]
        start,stop = loc["member_range"]
        if not left<start<stop<=right or loc.get("row")!=record["row"]:
            raise Fault("工作表单元格不在指定行")
        header = loc.get("header")
        title = None
        last = 0
        with book.archive.open(record["member"]) as stream:
            for tag,element,point,marks in Reader("worksheet").read(stream,book.check):
                if tag!="row" or element is None:
                    continue
                try:
                    row = row_data(name,element,marks,last,strings)
                except Fault:
                    continue
                last = row["row"]
                if point["member_range"]==record["member_range"]:
                    break
                if header and title is None:
                    title = next((c for c in row["cells"] if c["position"]==header),None)
            else:
                raise Fault("工作表原行范围与登记记录不符")
        if last!=record["row"]:
            raise Fault("工作表行号与登记记录不符")
        if header and (not title or title["column"]!=loc["column"] or title["display"]!=column):
            raise Fault("工作表表头与原列不一致")
        cell = next((c for c in row["cells"] if c["column"]==loc["column"]),None)
        if (not cell or any(loc.get(k)!=v for k,v in cell["position"].items())
                or aspect not in cell or encode(cell[aspect])!=encode(expected)):
            raise Fault("单元格原始位置或值不一致")
        receipt = _receipt(book,identity,cell["position"])
        receipt.update(sheet=name,row=last,aspect=aspect)
        if header:
            receipt.update(header=_receipt(book,identity,header),column_label=column)
        return receipt
