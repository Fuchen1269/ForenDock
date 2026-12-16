"""Large original fields with following rows, byte-preserving extraction and snapshot linkage."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from forendock.protocol import Fault
from forendock.service import Service
from scripts.blind_collect import pages
from tests.s15_cases import identity


def huge(file, encoding="UTF-8"):
    body=("量"*87_380+"行ß🧭分块验证").ljust(1_420_000,"量")+"接缝前后齐全"
    body+="\0"+"0"*((-len(body.encode())-8)%(256*1024))+"(+86) 188-0022-1011 完"
    payload = bytes(range(256))*20_491+b"tail"
    with closing(sqlite3.connect(file)) as db,db:
        db.execute("PRAGMA encoding='"+encoding+"'")
        db.execute("CREATE TABLE messages_v2(mid INTEGER PRIMARY KEY, uid, body, memo, payload BLOB)")
        db.executemany("INSERT INTO messages_v2 VALUES (?,?,?,?,?)",[
            (-10,101,"前一行","",None),(-5,101,"有大附件","附件原行",payload),
            (7,101,body,"同一行其他字段",b"mini"),(80,101,"末行独有","完结",b"")])
    return body,payload


class SqlValues(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path=self.root/"source"
        self.body,self.payload=huge(self.path)
        self.before=identity(self.path)
        self.svc=Service(self.root/"case")
        self.addCleanup(self.svc.close)
        self.user=self.svc.engine.submit(self.path,wait=True)["data"]
        self.uri=self.svc.ws.register(self.path,kind="sqlite")["uri"]

    def call(self,method,**args):
        return self.svc.call(method,dict(uri=self.uri,**args))["data"]

    def test_rows_survive_oversized_values_and_retain_original_link(self):
        self.assertEqual(self.user["warnings"],0)
        items=self.svc.mobile.store.observations()
        self.assertEqual([i["msg_id"] for i in items],[-10,-5,7,80])
        self.assertEqual([i["locator"]["line"] for i in items],[1,2,3,4])
        self.assertEqual(items[2]["raw_fields"]["memo"],"同一行其他字段")
        self.assertEqual(items[1]["body_text"],"有大附件")
        self.assertEqual(items[-1]["body_text"],"末行独有")
        for i,key,raw in [(1,"payload",self.payload),(2,"body",self.body.encode())]:
            ref=items[i]["raw_fields"][key]["sqlite_ref"]
            self.assertEqual((ref["bytes"],ref["sha256"]),(len(raw),hashlib.sha256(raw).hexdigest()))
            self.assertEqual(ref["column"],key)
            where=self.call("sql.locate",table="messages_v2",line=i+1)
            self.assertEqual(where["physical_status"],"located")
        self.assertEqual(identity(self.path),self.before)

    def test_original_storage_bytes_are_derived_exactly(self):
        for line,column,expected,kind in [(2,"payload",self.payload,"blob"),(3,"body",self.body.encode(),"text"),
                                          (4,"payload",b"","blob"),(3,"memo","同一行其他字段".encode(),"text")]:
            with self.subTest(line=line,column=column):
                data=self.call("sql.extract",table="messages_v2",column=column,line=line)
                path=self.svc.ws.resolve(data["uri"])
                self.assertEqual((data["size"],data["storage"]),(len(expected),kind))
                self.assertEqual(path.read_bytes(),expected)
                self.assertEqual(data["sha256"],hashlib.sha256(expected).hexdigest())
                proof=json.loads(path.with_name(path.name+".provenance.json").read_text())
                self.assertEqual((proof["source"],proof["source_sha256"]),(self.uri,self.before[0]))
                self.assertEqual((proof["details"]["column"],proof["details"]["line"]),(column,line))
                self.assertEqual(proof["details"]["snapshot"]["commit_index"],0)
        for bad in (dict(line=1,column="payload"),dict(line=9,column="body"),dict(line=1,column_index=0),
                    dict(line=1,column_index=8),dict(line=1,column="absent"),dict(line=3,column="body",column_index=2)):
            with self.assertRaises(Fault):
                self.call("sql.extract",table_index=0,**bad)
        self.assertEqual(identity(self.path),self.before)

    def test_snapshot_column_by_number_and_utf16_storage(self):
        root=self.root/"second"
        root.mkdir()
        path=root/"renamed"
        writer=self.root/"writer"
        with closing(sqlite3.connect(writer)) as db:
            db.executescript("PRAGMA encoding='UTF-16be';CREATE TABLE t(id INTEGER PRIMARY KEY, value);"
                             "INSERT INTO t VALUES(-200,'初版');PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;")
            with db:
                db.execute("UPDATE t SET value=? WHERE id=-200",("复核\0通过😀",))
            path.write_bytes(writer.read_bytes())
            wal=Path(str(path)+"-wal")
            wal.write_bytes(Path(str(writer)+"-wal").read_bytes())
        before=identity(path),identity(wal)
        self.assertFalse(self.svc.engine.submit(root,wait=True)["data"]["warnings"])
        uri=self.svc.ws.register(path,kind="sqlite")["uri"]
        for commit,expected in [(0,"初版"),(1,"复核\0通过😀")]:
            receipt=self.svc.call("sql.extract",dict(uri=uri,table_index=0,column_index=1,line=1,commit=commit))["data"]
            output=self.svc.ws.resolve(receipt["uri"])
            self.assertEqual(output.read_bytes(),expected.encode("utf-16be"))
            info=json.loads(output.with_name(output.name+".provenance.json").read_text())["details"]
            self.assertEqual((info["rowid"],info["snapshot"]["commit_index"]),(-200,commit))
            self.assertEqual(info["snapshot"]["inputs"][1]["sha256"],before[1][0])
        self.assertEqual((identity(path),identity(wal)),before)
        wal.write_bytes(wal.read_bytes()[:-1])
        with self.assertRaises(Fault):
            self.svc.ws.resolve(receipt["uri"])

    def search(self,query,**kw):
        job=self.call("analysis.find",scope="database",query=query,wait=True,**kw)
        self.assertEqual(job["state"],"SUCCEEDED",job)
        hits=list(pages(self.svc,"analysis.found",dict(id=job["id"])))
        self.assertEqual(len(hits),job["hits"])
        return hits

    def test_match_with_exact_storage_coordinates(self):
        for query,match in [("行ss🧭分","行ß🧭分"),("接缝前后齐全","接缝前后齐全")]:
            with self.subTest(query=query):
                hit,=self.search(query,field="body")
                raw=self.body.encode()
                start=raw.index(match.encode())
                self.assertEqual(hit["field_byte_range"],[start,start+len(match.encode())])
                self.assertEqual((hit["line"],hit["rowid"],hit["column"],hit["value"]),(3,7,"body",match))
                self.assertTrue(hit["value_is_context"])
                self.assertEqual(hit["sqlite_ref"]["sha256"],hashlib.sha256(raw).hexdigest())
        self.assertEqual(self.search("sql.extract",field="body"),[])
        self.assertEqual(self.search("接缝前后齐全",field="body",mode="exact"),[])
        self.assertEqual(self.search("行ss🧭分",since="9999",time_field="uid"),[])
        self.assertEqual(identity(self.path),self.before)

    def test_large_blob_and_phone_on_chunk_boundaries(self):
        hit,=self.search("18800221011",mode="phone",field="body")
        self.assertEqual(self.body.encode()[slice(*hit["field_byte_range"])],b"188-0022-1011")
        hit,=self.search("FEFF7461696C",field="payload")
        self.assertEqual(hit["path"],["payload","hex"])
        self.assertEqual(hit["field_byte_range"],[len(self.payload)-6,len(self.payload)])
        self.assertEqual(hit["value"],"feff7461696c")
        digest=hashlib.sha256(self.payload).hexdigest()
        hit,=self.search(digest,field="payload",mode="hash")
        self.assertEqual((hit["value"],hit["match"]),(digest,"field_digest"))
        self.assertEqual(identity(self.path),self.before)
