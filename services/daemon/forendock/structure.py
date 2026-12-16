"""One replayable structural inspection in the active case. Offsets belong to the file or original BLOB."""
from __future__ import annotations

import hashlib

from .field_proof import _mobile
from .mobile.paging import indexed_page
from .native.members import verified_stream
from .native.objects import MAX_BYTES,decode
from .protocol import Fault,encode
from .sqlite_view import record


def _bytes(cell):
    if not isinstance(cell,dict) or type(cell.get("blob_bytes")) is not int or not isinstance(cell.get("hex"),str):
        raise Fault("字段不是可验证的原始 BLOB")
    try:
        value = bytes.fromhex(cell["hex"])
    except ValueError as exc:
        raise Fault("BLOB 字节编码无效") from exc
    if len(value)!=cell["blob_bytes"]:
        raise Fault("BLOB 大小与字节不符")
    return value


def _size(total,offset,length):
    if offset>total:
        raise Fault("所选范围起点越过末尾")
    size = min(total-offset,MAX_BYTES) if length is None else length
    if size>MAX_BYTES or size>total-offset:
        raise Fault("所选范围越界或超过单次 8 MiB 预算")
    return size


def _read(ws,node,offset,length,*,table=None,line=None,column=None,commit=None,run_id=None,obs_id=None):
    header = dict(uri=node["uri"],file_sha256=node["sha256"],relative=node["relative"],section="source")
    if run_id is not None or obs_id is not None:
        if not (run_id and obs_id and column is not None) or any(p is not None for p in (table,line,commit)):
            raise Fault("原始观察字节须同时指定运行、观察和原始列名")
        spec = dict(run_id=run_id,obs_id=obs_id,path=["raw_fields",column])
        cell,proof = _mobile(ws,node,spec)
        header.update(source="observation",proof=proof,column=column)
        raw = _bytes(cell)
    elif any(x is not None for x in (table,line,column,commit)):
        if table is None or line is None or column is None:
            raise Fault("数据库字节需指定表、行与列")
        proof,fields = record(ws,node,table,line,column,commit=commit)
        header.update(source="sqlite",proof=proof)
        raw = _bytes(fields[column])
    else:
        header.update(source="file",source_bytes=node["size"])
        n = _size(node["size"],offset,length)
        with verified_stream(ws,node,lambda:None) as stream:
            stream.seek(offset)
            data = stream.read(n)
            if len(data)!=n:
                raise Fault("读取期间文件发生变化")
        return header,data
    header.update(source_bytes=len(raw),blob_sha256=hashlib.sha256(raw).hexdigest())
    return header,raw[offset:offset+_size(len(raw),offset,length)]


class Inspection:
    def __init__(self,ws,store):
        self.ws,self.store = ws,store
        self.cache = None

    def read(self,uri,codec="auto",offset=0,length=None,layout=None,cursor=0,**fields):
        if codec=="layout" and not layout:
            raise Fault("请选择自定义布局")
        with self.store.read():
            version = self.store.version()+self.ws.get("coverage_meta","version",0)
            node = self.ws.node(uri)
            self.ws.resolve(node["uri"])
            key = encode([node["uri"],node["sha256"],node["stamp"],version,codec,offset,length,layout,sorted(fields.items())])
            if not self.cache or self.cache[0]!=key:
                header,data = _read(self.ws,node,offset,length,**fields)
                header.update(selection_sha256=hashlib.sha256(data).hexdigest(),layout=layout)
                parsed = decode(data,codec,base=offset,layout=layout)
                rows = [encode(header).decode()]
                rows.extend(encode(r).decode() for r in parsed.pop("nodes"))
                parsed.update(source_bytes=header["source_bytes"],selection_sha256=header["selection_sha256"],
                              whole_source=offset==0 and len(data)==header["source_bytes"],state_version=version)
                refs = list(header.get("proof",{}).get("snapshot",{}).get("inputs",[])) if header.get("source")=="sqlite" else []
                self.cache = key,parsed,rows,refs
            _,meta,items,refs = self.cache
            for ref in refs:
                self.ws.resolve(ref["uri"])

            def page(begin):
                for i in range(begin,min(begin+51,len(items))):
                    yield i,items[i]
            return indexed_page("结构字段与原始范围，结束位置不含在内",page,cursor,**meta)
