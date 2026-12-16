"""Storage-order reads where the incremental SQLite API cannot address a row by id."""
from __future__ import annotations

import struct
from array import array
from contextlib import contextmanager
from types import SimpleNamespace

from .mobile.pages import MAX_COLUMNS, _number
from .protocol import Fault
from .sqlite_cells import _traverse
from .workspace import reader


def quote(value):
    return '"'+value.replace('"','""')+'"'


def source(db,quoted):
    """SQLite may still choose a covering index for a WITHOUT ROWID table with NOT INDEXED."""
    name=quoted[1:-1].replace('""','"')
    without=next((r[4] for r in db.execute(f"PRAGMA main.table_list({quoted})") if r[1]==name),False)
    table=f"main.{quoted} AS t"
    if not without:
        return table+" NOT INDEXED"
    primary=next((r[1] for r in db.execute(f"PRAGMA main.index_list({quoted})") if r[3]=="pk"),None)
    if not primary:
        raise Fault("索引表未报告主键顺序")
    return table+" INDEXED BY "+quote(primary)


def _at(file,position,count):
    file.seek(position)
    raw=file.read(count)
    if len(raw)!=count:
        raise Fault("索引表溢出记录不完整")
    return raw


class _Record:
    """One compact page-number vector. Validate the final link before exposing any field."""
    def __init__(self,db,file,name,line,without,rowid):
        self.file=file
        self.width=db.execute("PRAGMA main.page_size").fetchone()[0]
        size=file.seek(0,2)
        if self.width<512 or self.width>65536 or size%self.width:
            raise Fault("工作快照页长不一致")
        root=db.execute("SELECT rootpage FROM main.sqlite_schema WHERE type='table' AND name=?",(name,)).fetchone()
        if not root:
            raise Fault("找不到索引表根页")
        group=SimpleNamespace(db=file,size=size,check=db.check,info={"page_size":self.width},index=0)
        slot,state=_traverse(group,{},root[0],rowid,line,without,slot=True)
        if state!="located":
            raise Fault("无法按主键存储顺序定位记录 "+state)
        number,payload,self.size,self.local,usable=slot
        self.first=(number-1)*self.width+payload
        self.pages=array("I")
        self.stride=usable-4
        if self.local==self.size:
            return
        link=self.first+self.local
        count=(self.size-self.local+self.stride-1)//self.stride
        if count>=size//self.width or count*self.pages.itemsize>20*1024**2:
            raise Fault("溢出页数与文件长度或 SQLite 记录长度不一致")
        # A repeated page leads to a cycle, hence can never terminate exactly at count.
        for _ in range(count):
            db.check()
            page=int.from_bytes(_at(file,link,4),"big")
            if not 1<page<=size//self.width or page==number:
                raise Fault("溢出链指针无效")
            self.pages.append(page)
            link=(page-1)*self.width
        if _at(file,link,4)!=bytes(4):
            raise Fault("溢出链未在声明长度处结束")

    def read(self,pos,length):
        if not 0<=pos<=pos+length<=self.size:
            raise Fault("字段越过所在记录")
        result=bytearray()
        if pos<self.local:
            n=min(self.local-pos,length)
            result.extend(_at(self.file,self.first+pos,n))
            pos+=n
            length-=n
        while length:
            i,offset=divmod(pos-self.local,self.stride)
            n=min(self.stride-offset,length)
            result.extend(_at(self.file,(self.pages[i]-1)*self.width+4+offset,n))
            pos+=n
            length-=n
        return bytes(result)

    def fields(self,names):
        try:
            length,pos=_number(self.read(0,min(self.size,9)),0)
            if not pos<length<=min(self.size,9*(MAX_COLUMNS+1)):
                raise ValueError
            raw=self.read(0,length)
            fields={}
            cursor=length
            while pos<length:
                index=len(fields)
                code,pos=_number(raw,pos)
                if code in (10,11) or index>=len(names) or pos>length:
                    raise ValueError
                width=(0,1,2,3,4,6,8,8,0,0)[code] if code<10 else (code-12)//2
                fields[names[index]]=(code,cursor,width)
                cursor+=width
            if cursor!=self.size:
                raise ValueError
            return fields
        except (IndexError,ValueError,struct.error) as exc:
            raise Fault("SQLite 字段头与记录长度不一致") from exc


class Column:
    def __init__(self,record,field,kind):
        if not field or field[0]<12 or ("text" if field[0]%2 else "blob")!=kind:
            raise Fault("该字段不在原始记录中或类型不一致")
        self.record=record
        _,self.start,self.length=field
        self.offset=0

    def __len__(self):
        return self.length

    def tell(self):
        return self.offset

    def seek(self,n):
        if not 0<=n<=self.length:
            raise Fault("字段偏移越界")
        self.offset=n

    def read(self,n):
        result=self.record.read(self.start+self.offset,min(n,self.length-self.offset))
        self.offset+=len(result)
        return result


@contextmanager
def indexed_record(db,name,line,rowid=None):
    if not hasattr(db,"snapshot_path"):
        raise Fault("索引记录需要已核验的本地工作快照")
    quoted=quote(name)
    without=next(row[4] for row in db.execute(f"PRAGMA main.table_list({quoted})") if row[1]==name)
    if without:
        primary=next(r[1] for r in db.execute(f"PRAGMA main.index_list({quoted})") if r[3]=="pk")
        names=[r[2] for r in db.execute(f"PRAGMA main.index_xinfo({quote(primary)})")]
    else:
        names=[r[1] for r in db.execute(f"PRAGMA main.table_xinfo({quoted})") if r[6] in (0,3)]
    with reader(db.snapshot_path) as stream:
        record=_Record(db,stream,name,line,without,rowid)
        fields=record.fields(names)
        yield lambda column,kind:Column(record,fields.get(column),kind)
