"""Real SQLite index b-trees with secondary indexes, overflow and non-projection key order."""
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


def create(path):
    text="证"*1_401_001+"索引记录末尾"
    blob=b"alpha\0"*715_111+b"last-blob"
    with closing(sqlite3.connect(path)) as db,db:
        db.executescript('''PRAGMA page_size=1024;
            CREATE TABLE catalog(body TEXT, a INTEGER, payload BLOB, b TEXT, memo TEXT, price,
                                 PRIMARY KEY(b DESC,a)) WITHOUT ROWID;
            CREATE INDEX old ON catalog(a, memo);
            CREATE INDEX secondary ON catalog(price);''')
        db.executemany("INSERT INTO catalog VALUES(?,?,?,?,?,?)",[
            ("首条",10,b"ok","Z","说明",963),
            (text,-3,blob,"Y","同一行",450),
            ("后续行",21,b"","X","行后",75)])
        db.executemany("INSERT INTO catalog VALUES(?,?,?,?,?,?)",
                       (("第"+str(n)+"项",n,bytes([255,n%251])*77,"K","小记录",50) for n in range(1300)))
    return text,blob


class IndexCells(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path=self.root/"renamed"
        self.text,self.blob=create(self.path)
        self.before=identity(self.path)
        self.svc=Service(self.root/"case")
        self.addCleanup(self.svc.close)
        self.svc.engine.submit(self.path,wait=True)
        self.uri=self.svc.ws.register(self.path,kind="sqlite")["uri"]

    def call(self,method,**args):
        return self.svc.call(method,dict(uri=self.uri,**args))["data"]

    def test_large_values_follow_primary_btree_not_secondary(self):
        for query,field,line in [("索引记录末尾","body",2),("同一行","memo",2),
                                 ("后续行","body",3),("第1299项","body",1303)]:
            with self.subTest(query=query):
                job=self.call("analysis.find",query=query,field=field,scope="database",wait=True)
                self.assertEqual(job["state"],"SUCCEEDED")
                self.assertEqual(job["warnings"],0,job)
                row,=list(pages(self.svc,"analysis.found",dict(id=job["id"])))
                self.assertEqual((row["line"],row["column"],row["rowid"]),(line,field,None))
                if line==2:
                    self.assertEqual(row["key"],{"a":-3,"b":"Y"})
        proof=self.call("sql.locate",table="catalog",line=2)
        self.assertEqual((proof["physical_status"],proof["key"]),("located",{"a":-3,"b":"Y"}))
        self.assertEqual(identity(self.path),self.before)

    def test_physical_column_order_and_interior_cells(self):
        for line,column,expected in [(1,"memo","说明".encode()),(2,"body",self.text.encode()),
                                    (2,"payload",self.blob),(2,"b",b"Y"),(3,"payload",b""),
                                    (4,"body","第0项".encode()),(1303,"body","第1299项".encode())]:
            with self.subTest(column=column,line=line):
                result=self.call("sql.extract",line=line,table_index=0,column=column)
                path=self.svc.ws.resolve(result["uri"])
                self.assertEqual((result["size"],result["sha256"]),(len(expected),hashlib.sha256(expected).hexdigest()))
                self.assertEqual(path.read_bytes(),expected)
                meta=json.loads(path.with_name(path.name+".provenance.json").read_text())
                self.assertEqual(meta["details"]["line"],line)
                self.assertIsNone(meta["details"]["rowid"])
        with self.assertRaises(Fault):
            self.call("sql.extract",line=2,table_index=0,column="a")
        self.assertEqual(identity(self.path),self.before)

    def test_generated_column_and_combined_budget(self):
        from forendock.mobile.history import _catalog,records
        from forendock.sqlite_view import view
        other=self.root/"alternate"
        parts=[bytes([n])*1_300_000 for n in (21,22,23,24)]
        with closing(sqlite3.connect(other)) as db,db:
            db.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, extra AS (id+2), body, b1, b2, b3, b4, "
                       "stored TEXT AS ('行'||id) STORED)")
            db.execute("INSERT INTO t (id,body,b1,b2,b3,b4) VALUES(-88,?,?,?,?,?)",("同一行",*parts))
            db.execute("INSERT INTO t (id,body) VALUES(-80,?)",("文"*1_401_115+"末尾",))
            db.execute("INSERT INTO t (id,body) VALUES(1,'收尾')")
        before=identity(other)
        uri=self.svc.ws.register(other,kind="sqlite")["uri"]
        with view(self.svc.ws,self.svc.ws.node(uri)) as (group,_),group.connection() as db:
            raw=list(records(db,"t",_catalog(db)[0]["t"]))
        self.assertEqual([r.rowid for r in raw],[-88,-80,1])
        self.assertEqual(raw[0].values["extra"],-86)
        self.assertEqual(raw[0].values["stored"],"行-88")
        self.assertIn("sqlite_ref",raw[0].values["b4"])
        self.assertEqual(raw[1].values["body"]["sqlite_ref"]["storage"],"text")
        for line,column,raw in [(1,"body","同一行".encode()),(1,"b4",parts[-1]),
                                (1,"stored","行-88".encode()),(2,"body",("文"*1_401_115+"末尾").encode())]:
            value=self.svc.call("sql.extract",dict(uri=uri,line=line,table="t",column=column))["data"]
            self.assertEqual(self.svc.ws.resolve(value["uri"]).read_bytes(),raw)
        with self.assertRaises(Fault):
            self.svc.call("sql.extract",dict(uri=uri,line=1,table="t",column="extra"))
        self.assertEqual(identity(other),before)

    def test_interior_cell_and_corrupt_overflow_are_not_promoted(self):
        from forendock.sqlite_cells import locate
        from forendock.sqlite_view import view
        with view(self.svc.ws,self.svc.ws.node(self.uri)) as (group,snapshot),group.connection() as db:
            root=db.execute("SELECT rootpage FROM sqlite_schema WHERE name='catalog'").fetchone()[0]
            width=group.info["page_size"]
            chunks,status=locate(group,snapshot,root,None,2,True)
            self.assertEqual(status,"located")
            self.assertGreater(len(chunks),8000)
            for line in range(4,1304):
                item=locate(group,snapshot,root,None,line,True)[0][0]
                group.db.seek((item["page"]-1)*width)
                if group.db.read(1)==b"\x02":
                    break
            else:
                self.fail("missing known interior index cell")
        meta=self.call("sql.extract",line=line,column="body",table="catalog")
        self.assertEqual(self.svc.ws.resolve(meta["uri"]).read_text(),f"第{line-4}项")
        copy=self.root/"damaged"
        data=bytearray(self.path.read_bytes())
        offset=chunks[3]["page_byte_range"][0]
        data[offset:offset+4]=bytes(4)
        copy.write_bytes(data)
        before=identity(copy)
        uri=self.svc.ws.register(copy,kind="sqlite")["uri"]
        with self.assertRaises(Fault):
            self.svc.call("sql.extract",dict(uri=uri,line=2,table="catalog",column="body"))
        self.assertEqual(identity(copy),before)
        self.assertEqual(identity(self.path),self.before)

    def test_local_page_and_three_shadowed_aliases(self):
        from forendock.native.database import table_page
        local=table_page(self.path,"catalog",offset=1,limit=3)
        self.assertEqual(local["rows"][0][4],"同一行")
        self.assertEqual(local["rows"][0][0]["sqlite_ref"]["bytes"],len(self.text.encode()))
        self.assertEqual(local["rows"][0][2]["sqlite_ref"]["bytes"],len(self.blob))
        self.assertEqual(local["rows"][1][0],"后续行")
        other=self.root/"no-alias"
        with closing(sqlite3.connect(other)) as db:
            db.executescript("""CREATE TABLE t(ROWID, Oid, _rowid_, body);
                INSERT INTO t VALUES(1,1,1,'甲记载'),(1,1,1,'乙记载');""")
        before=identity(other)
        uri=self.svc.ws.register(other,kind="sqlite")["uri"]
        job=self.svc.call("analysis.find",dict(uri=uri,query="记载",scope="database",wait=True))["data"]
        self.assertTrue(job["partial"])
        hits=list(pages(self.svc,"analysis.found",dict(id=job["id"])))
        self.assertEqual([(r["key"],r["line"],r["value"]) for r in hits],[(None,1,"甲记载"),(None,2,"乙记载")])
        info=self.svc.call("sql.locate",dict(uri=uri,table="t",line=2))["data"]
        self.assertEqual(info["physical_status"],"located")
        self.assertIsNone(info["rowid"])
        file=self.svc.call("sql.extract",dict(uri=uri,table="t",line=2,column="body"))["data"]
        self.assertEqual(self.svc.ws.resolve(file["uri"]).read_text(),"乙记载")
        self.assertEqual(identity(other),before)
