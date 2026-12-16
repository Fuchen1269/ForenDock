"""Bounded template scans. Left joins use a private typed lookup, never caller-provided SQL."""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

from ..protocol import Fault, encode
from ..sqlite_values import STORAGE_VERSION
from .history import MAX_SCHEMA_BYTES, _catalog, _Row, describe_table, records
from .streaming import StreamBatch
from .wal_index import TemporaryIndex


def catalog(db, select):
    tables,complete=_catalog(db)
    if not complete:
        raise Fault("模板读取的普通表清单不完整")
    result={}
    budget=MAX_SCHEMA_BYTES
    for name in sorted(tables):
        if select(name):
            info=tables[name]
            describe_table(db,name,info)
            budget-=len(encode([name,info]))
            if budget<0:
                raise Fault("所选模板结构超出目录预算")
            result[name]=info
    return result


def rows(db,name,info,check,position=None):
    position=position or {}
    stream=records(db,name,info,offset=position.get("line",0),after=position.get("rowid"))
    try:
        while True:
            check()
            try:
                row=next(stream)
            except StopIteration as end:
                if end.value:
                    raise Fault(f"模板读取不完整，未发布结果 ({end.value})")
                return
            yield row
    finally:
        stream.close()


def record_coverage(db, batch, bases, targets):
    from .app_tables import Tables
    all_tables = Tables(db, batch)
    catalog = all_tables.coverage()
    for entry in catalog["tables"]:
        name = entry["table"]
        if name in bases or name in targets:
            entry.update(visited=True, read=entry["rows"] or 0, template_role="base" if name in bases else "join")
    catalog["snapshot"] = batch.context.get("wal_snapshot")
    batch.summary["template_catalog"] = catalog


class Matches:
    def __init__(self,count,one,two):
        self.count=count
        self.examples=[]
        for raw in (one,two):
            if raw is not None:
                self.examples.append(_Row(*json.loads(raw)))

    def __len__(self):
        return self.count

    def __getitem__(self,index):
        return self.examples[index]


class Lookup:
    """Keep only the first two counterexamples per key, but count every occurrence."""
    def __init__(self):
        self.file=TemporaryIndex("""CREATE TABLE linked(
            k BLOB PRIMARY KEY, n INTEGER, first BLOB, second BLOB) WITHOUT ROWID;""")

    def add(self,value,row):
        if value is None:
            return
        payload=encode([row.key,row.values,row.first_seen,row.line,row.rowid])
        self.file.db.execute("""INSERT INTO linked VALUES(?,1,?,NULL)
            ON CONFLICT(k) DO UPDATE SET n=n+1,second=CASE WHEN n=1 THEN excluded.first ELSE second END""",
            (value,payload))

    def get(self,value,default):
        if value is None:
            return default
        result=self.file.db.execute("SELECT n,first,second FROM linked WHERE k=?",(value,)).fetchone()
        return Matches(*result) if result else default


class TemplateBatch(StreamBatch):
    def __init__(self,store,main,companions,revision,check,generation,sides):
        # Bind every possible attachment lookup when the template asks for a file.
        relevant=companions if "attachment_path" in revision["rule"]["columns"] else sides
        scope=sorted((n["uri"],n["sha256"]) for n in relevant)
        self.digest=hashlib.sha256(encode(["custom-4",STORAGE_VERSION,main["uri"],main["sha256"],
                                           scope,revision["version"],revision["rule"]])).hexdigest()
        super().__init__(SimpleNamespace(node=main,files=companions,check=check,ws=store.ws,
                                         generation=generation,parse_key=self.digest))
        self.store=store

    def references(self,output):
        if "prepared" in output:
            with self.ws.lock:
                return {r[0] for r in self.ws.db.execute("""SELECT DISTINCT json_extract(body,'$.mapped_uri')
                    FROM mobile_attachments WHERE run_id=? AND json_extract(body,'$.mapped_uri') IS NOT NULL""",
                    (self.slot,))}
        return {r["mapped_uri"] for r in output["attachments"] if r["mapped_uri"]}


class Counters:
    """Single-base templates resume at the next row after reconstructing all target indexes."""
    fields=("base_count","joined_count","projected_count","orphan_count","orphan_fks","_remaining")
    def __init__(self,result):
        self.result=result

    def summary(self):
        return {k:self.result[k] for k in self.fields}

    def restore(self,saved):
        for k in self.fields:
            self.result[k]=saved[k]
