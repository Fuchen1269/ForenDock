"""Bounded reads of oversized SQLite TEXT/BLOB values without converting their storage bytes."""
from __future__ import annotations

import hashlib
import sqlite3
from contextlib import contextmanager

from .protocol import Fault, encode, result
from .sqlite_index_cell import indexed_record, quote, source as ordered_source

STORAGE_VERSION="sqlite-storage-3"


@contextmanager
def open_field(db,name,column,rid,line,kind):
    if rid is not None:
        try:
            value=db.blobopen(name,column,rid,readonly=True)
        except sqlite3.OperationalError:
            # SQLite can reject every column of a table containing a generated field.
            if not any(f[6] in (2,3) for f in db.execute(f"PRAGMA main.table_xinfo({quote(name)})")):
                raise
        else:
            with value:
                yield value
            return
    with indexed_record(db,name,line,rid) as accessor:
        yield accessor(column,kind)


def stream(blob, check):
    blob.seek(0)
    while blob.tell()<len(blob):
        check()
        chunk=blob.read(256*1024)
        if not chunk:
            raise Fault("SQLite 字段提前结束")
        yield chunk


def _encoding(db, kind):
    return db.execute("PRAGMA main.encoding").fetchone()[0] if kind=="text" else None


def descriptor(db, name, column, kind, blob):
    digest=hashlib.sha256()
    for chunk in stream(blob,getattr(db,"check",lambda:None)):
        digest.update(chunk)
    return {"sqlite_ref":dict(table=name,column=column,storage=kind,encoding=_encoding(db,kind),
                              bytes=len(blob),sha256=digest.hexdigest(),reader="sql.extract")}


def too_big(error):
    return getattr(error,"sqlite_errorcode",None)==sqlite3.SQLITE_TOOBIG


def _usage(value):
    if isinstance(value,bytes):
        return len(value)
    if isinstance(value,str):
        return len(value.encode())
    if isinstance(value,dict):
        return len(encode(value))
    return 0


def read_one(db,quoted,alias,line,*,after=None):
    """Read columns independently after a failed prefetch. One large field cannot skip a row."""
    table=ordered_source(db,quoted)
    rid=None
    if alias:
        query=f"SELECT t.{alias} FROM {table}"
        if after is not None:
            selected=db.execute(query+f" WHERE t.{alias}>? LIMIT 1",(after,)).fetchone()
        else:
            selected=db.execute(query+" LIMIT 1 OFFSET ?",(line-1,)).fetchone()
        if not selected:
            raise Fault("找不到未读行的物理记录号")
        rid=selected[0]
        tail,args=f" FROM {table} WHERE t.{alias}=?",(rid,)
    else:
        tail,args=f" FROM {table} LIMIT 1 OFFSET ?",(line-1,)
    name=quoted[1:-1].replace('""','"')
    row=[rid] if alias else []
    remaining=4*1024**2
    fields=list(db.execute(f"PRAGMA main.table_xinfo({quoted})"))
    for field in fields:
        if field[6]==1:
            continue
        column=field[1]
        key="t."+quote(column)
        try:
            value=db.execute("SELECT "+key+tail,args).fetchone()
            if value is None:
                raise Fault("找不到未读字段所在的记录")
            length=_usage(value[0])
            if length<=remaining:
                row.append(value[0])
                remaining-=length
                continue
        except sqlite3.DataError as exc:
            if not too_big(exc):
                raise
        if field[6]==2:
            row.append({"sqlite_error":{"column":column,"reason":"generated_value_over_budget"}})
            continue
        kind=db.execute("SELECT typeof("+key+")"+tail,args).fetchone()[0]
        if kind not in ("text","blob"):
            raise Fault("无法按存储字节复读该字段")
        with open_field(db,name,column,rid,line,kind) as blob:
            row.append(descriptor(db,name,column,kind,blob))
    return tuple(row)


def extract(ws,uri,line,table=None,column=None,table_index=None,column_index=None,commit=None):
    from .native.database import ordinary_tables
    from .sqlite_view import view
    if type(line) is not int or line<1 or (table is None)==(table_index is None) or (column is None)==(column_index is None):
        raise Fault("请用原始行号、表名或表序号、字段名或列序号定位一个字段")
    ws.resolve(uri)
    if selected:=ws.get("db_snapshot",uri):
        if commit is not None and commit!=selected["commit_index"]:
            raise Fault("与指定快照版本不符")
        uri,commit=selected["source_uri"],selected["commit_index"]
    source=ws.node(uri)
    with ws.transaction(),view(ws,source,commit=commit) as (group,snapshot),group.connection() as db:
        tables=ordinary_tables(db,"main")
        if table_index is not None and 0<=table_index<len(tables):
            table=tables[table_index]
        if table not in tables:
            raise Fault("提交中找不到该普通表")
        quoted=quote(table)
        fields=[f for f in db.execute(f"PRAGMA main.table_xinfo({quoted})") if f[6]!=1]
        columns=[f[1] for f in fields]
        if column_index is not None and 0<=column_index<len(columns):
            column=columns[column_index]
        if column not in columns or fields[columns.index(column)][6]==2:
            raise Fault("找不到物理字段或指定列为虚拟生成列")
        alias=next((k for k in ("rowid","_rowid_","oid") if k not in {c.lower() for c in columns}),None)
        without=next(row[4] for row in db.execute("PRAGMA main.table_list") if row[1]==table)
        location=f"t.{alias}" if alias and not without else "NULL"
        row=db.execute(f"SELECT {location},typeof(t.{quote(column)}) FROM {ordered_source(db,quoted)} "
                       "LIMIT 1 OFFSET ?",(line-1,)).fetchone()
        if not row or row[1] not in ("text","blob"):
            raise Fault("需要存在的 TEXT 或 BLOB 字段")
        rid,kind=row
        metadata=dict(operation="sqlite_field",snapshot=snapshot,table=table,line=line,column=column,
                      rowid=rid,storage=kind,encoding=_encoding(db,kind),conversion="none")
        namespace=hashlib.sha256(encode(metadata)).hexdigest()[:32]
        with open_field(db,table,column,rid,line,kind) as blob:
            metadata["bytes"]=len(blob)

            def write(output):
                for chunk in stream(blob,group.check):
                    output.write(chunk)

            name="field.txt" if kind=="text" else "field.bin"
            node=ws.derive(uri,name,write,None,metadata=metadata,namespace=namespace)
            if node["size"]!=len(blob):
                raise Fault("派生字段长度不一致")
        ws.bind_inputs(node["uri"],[(row["uri"].rsplit("-",1)[-1],ws.node(row["uri"])) for row in snapshot["inputs"][1:]])
    return result("按 SQLite 原存储字节派生字段",dict(uri=node["uri"],sha256=node["sha256"],size=node["size"],
                  source_uri=uri,commit_index=snapshot["commit_index"],storage=kind,encoding=metadata["encoding"]))
