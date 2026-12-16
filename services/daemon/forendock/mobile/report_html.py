"""Publish static tables and messages as bounded, source-addressable observations, without a DOM."""
from __future__ import annotations

import codecs
import hashlib

from ..protocol import Fault, encode
from . import delimited
from .formats import _duplicates, _relative
from .html_events import ITEM_BYTES, SURROGATE, ReportReader

PROJECTION_VERSION = "html-source-1"
BLOCK = 65536


def _events(stream,codec,skip,check,summary):
    total = stream.seek(0,2)
    stream.seek(skip)
    reader = ReportReader(codec,skip)
    visitor = reader.visitor
    decode = codecs.getincrementaldecoder(codec)(errors=reader.errors)
    while True:
        check()
        block = stream.read(BLOCK)
        reason = None
        try:
            reader.consume(decode.decode(block,final=not block),not block)
        except (ValueError,AssertionError,TypeError) as exc:
            reason = str(exc) if isinstance(exc,Fault) else "HTML 标记或编码无效"
        while visitor.pending:
            kind,loc,data = visitor.pending.popleft()
            if loc["byte_range"][1] is None:
                reason = "HTML 标记未闭合"
                break
            yield kind,loc,data
        if reason:
            start = reader.boundary()
            yield "gap",dict(coordinates="html_region",offset=start,byte_range=[start,total],encoding=codec),reason
            break
        if not block:
            if reader.byte_pos!=total:
                raise Fault("HTML 字节位置与原文件长度不符")
            break
    summary.update(table_count=visitor.tables,row_count=visitor.rows,block_count=visitor.blocks,
                   reference_count=visitor.links)


def _value(text,point):
    if SURROGATE.search(text):
        point["deferred"] = "HTML 字段含无法解码的原始字节"
        return {"html_ref":dict(byte_range=point["byte_range"],reason=point["deferred"])}
    return text


def _row(loc,row,headers,labels):
    raw,extra,positions,other = {},{},{},{}
    for i,(value,point) in enumerate(zip(row["values"],row["positions"],strict=True)):
        key = headers[i] if i<len(headers) else None
        value = row["values"][i] = _value(value,point)
        if i<len(labels):
            point.update(key_range=labels[i]["byte_range"],key_line=labels[i]["line"])
        if isinstance(key,str):
            point["column"] = key
        if not isinstance(key,str) or key in raw:
            extra[str(i+1)] = value
            other[str(i+1)] = point
        else:
            raw[key] = value
            positions[key] = point
    info = dict(extra_fields=extra,values=row["values"],references=row.get("references",[]))
    if other:
        info["extra_positions"] = other
    if headers and len(headers)!=len(row["values"]):
        info["width_mismatch"] = dict(expected=len(headers),actual=len(row["values"]))
    return raw,positions,info


def _block(loc,data):
    opening = data.pop("opening")
    raw,positions = {},{}
    extras = {}
    for attr,value in data["attrs"].items():
        key = attr.removeprefix("data-").replace("-","_")
        if key=="text" or key in raw:
            extras[attr] = value
            continue
        raw[key] = value
        positions[key] = dict(opening,column=key,attribute=attr)
    point = positions["text"] = dict(loc,column="text",coordinates="html_text")
    data["text"] = raw["text"] = _value(data["text"],point)
    return raw,positions,dict(block=data,extra_fields=extras)


def _project(stream,codec,skip,spec,summary,check):
    headers,labels = [],[]
    metadata = ITEM_BYTES
    for kind,loc,data in _events(stream,codec,skip,check,summary):
        loc["bom_bytes"] = skip
        if kind=="inert":
            summary["inert_count"] = summary.get("inert_count",0)+1
            point = dict(loc,tag=data)
            metadata -= len(encode(point))
            if metadata>=0:
                summary.setdefault("inert_regions",[]).append(point)
            else:
                summary["inert_regions_deferred"] = True
            continue
        if kind=="gap":
            yield kind,loc,data
            continue
        if kind=="row":
            if loc["row_index"]==1:
                headers,labels = spec.get("columns",[]),[]
                if data["header"] or spec.get("header"):
                    labels = data["positions"]
                    headers = [_value(x,p) for x,p in zip(data["values"],labels,strict=True)]
                    ambiguous = any(not isinstance(k,str) or not k for k in headers) or _duplicates(headers)
                    if ambiguous:
                        yield "issue",loc,"表头为空、重复或解码不完整，额外列按序号保留"
                    for ref in data.get("references",[]):
                        yield "reference",ref["position"],ref
                    continue
            raw,positions,extra = _row(loc,data,headers,labels)
        elif kind=="block":
            raw,positions,extra = _block(loc,data)
        elif kind=="reference":
            yield kind,loc,data
            continue
        else:
            raise Fault("HTML 解析事件无效")
        deferred = [k for k,v in positions.items() if v.get("deferred")]
        if deferred:
            loc["deferred_fields"] = deferred
        yield kind,loc,(raw,positions,extra,data["relative_links"])


def publish(batch,stream):
    from .exports import report

    spec = getattr(batch,"spec",{})
    name = delimited.encoding(stream,spec.get("encoding"),batch.check)
    codec,skip = delimited._codec(stream,name)
    batch.context.update(source_role="vendor_report",platform="report")
    batch.summary.update(format="html",encoding=name,conversion="静态文本、HTML 字符引用及 br 换行")
    for kind,loc,data in _project(stream,codec,skip,spec,batch.summary,batch.check):
        if kind=="gap":
            item = batch.add(batch.context["app_family"],loc,{},event_type="unparsed_region",source_kind="unparsed",
                             record_status="unparsed",parse_error=dict(reason=data,locator=loc))
            batch.unknown(item,queue="coverage_queue",error="invalid_html_region",reason=data)
            batch.summary["partial"] = True
        elif kind=="issue":
            batch.unknown(dict(obs_id=None,locator=loc),queue="coverage_queue",error="ambiguous_html_header",reason=data)
            batch.summary["partial"] = True
        elif kind=="reference":
            attr,value = data["attribute"],data["value"]
            item = batch.add(batch.context["app_family"],loc,{attr:value},event_type="report_reference",
                             source_kind="html_link",locations={attr:loc})
            if _relative(value):
                batch.attach(item,value,"relative_link")
        else:
            raw,positions,extra,links = data
            item = report(batch,raw,loc,positions=positions,extra=extra,links=links)
            if gap := extra.get("width_mismatch"):
                batch.unknown(item,queue="coverage_queue",error="html_width_mismatch",**gap)
                batch.summary["partial"] = True
            for pos in extra.get("extra_positions",{}).values():
                if "deferred" in pos:
                    item["record_status"] = "partial"
                    batch.summary["partial"] = True
                    batch.unknown(item,queue="coverage_queue",error="deferred_html_field",reason=pos["deferred"],locator=pos)
        batch.step(loc)
    if not batch.ordinal:
        loc = dict(offset=0,byte_range=[0,batch.node["size"]],coordinates="html_region",encoding=codec)
        batch.unknown(dict(obs_id=None,locator=loc),queue="coverage_queue",error="no_html_records",
                      reason="未识别消息、卡片或表格数据行，需查阅 HTML 原文")
        batch.summary["partial"] = True


def _replayed(kind,data,loc):
    token = loc["coordinates"]
    column = loc.get("column")
    if kind=="reference":
        return data["position"],data["value"]
    raw,positions,extra,_ = data
    if token=="html_cell" and kind=="row":
        index = loc["cell_index"]
        if "key_range" in loc and positions.get(column,{}).get("cell_index")==index:
            return positions[column],raw[column]
        # A repeated title still has its own header range and a distinct ordinal.
        pos = extra.get("extra_positions",{}).get(str(index))
        if pos and 0<index<=len(extra["values"]):
            return pos,extra["values"][index-1]
    elif token in ("html_attribute","html_text") and column in positions:
        return positions[column],raw[column]
    elif token=="html_attribute":
        refs = extra.get("references",extra.get("block",{}).get("references",[]))
        for ref in refs:
            if ref["attribute"]==loc["attribute"] and ref["position"]["byte_range"]==loc["byte_range"]:
                return ref["position"],ref["value"]
    raise Fault("HTML 原始行、列或标签与引用不符")


def verify(ws,node,record,loc,expected):
    """Replay from the start to distinguish repeated rows, omitted end tags and nested blocks."""
    from ..native.members import verified_stream

    left,right = loc["byte_range"]
    begin,end = record["byte_range"]
    codec,skip = record["encoding"],record.get("bom_bytes",0)
    if loc.get("deferred") or codec not in delimited.ENCODINGS-{"utf-16","utf-8-sig"}:
        raise Fault("HTML 字段未解码，不能作为已核实值")
    if not 0<=skip<=begin<=left<right<=end<=node["size"] or left!=loc["offset"] or right-left>ITEM_BYTES:
        raise Fault("HTML 字段超出原始记录范围")
    spec = {"header":"key_range" in loc}
    with verified_stream(ws,node,lambda:None) as stream:
        for kind,point,data in _project(stream,codec,skip,spec,{},lambda:None):
            if kind not in ("row","block","reference") or point["byte_range"]!=record["byte_range"]:
                continue
            if any(point.get(k)!=record.get(k) for k in ("table_index","row_index","block_index","line","offset")):
                raise Fault("HTML 原始行或块序号不一致")
            saved,value = _replayed(kind,data,loc)
            if any(loc.get(k)!=v for k,v in saved.items()) or encode(expected)!=encode(value):
                raise Fault("HTML 字段位置或值与原文不符")
            break
        else:
            raise Fault("未能从原文件复现指定 HTML 记录")
        stream.seek(left)
        raw = stream.read(right-left)
        if len(raw)!=right-left:
            raise Fault("HTML 原始字段读取不完整")
        proof = dict(loc,sha256=hashlib.sha256(raw).hexdigest(),record_range=record["byte_range"])
        if "key_range" in loc:
            start,stop = loc["key_range"]
            if not skip<=start<stop<=begin or stop-start>ITEM_BYTES:
                raise Fault("HTML 表头位置越界")
            stream.seek(start)
            proof["key_sha256"] = hashlib.sha256(stream.read(stop-start)).hexdigest()
        return proof
