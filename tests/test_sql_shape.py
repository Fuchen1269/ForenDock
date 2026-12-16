"""One SQLite layout must not disappear because of numerous unrelated tables or wide rows."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from forendock.mobile.sqlite_wal import replay_wal_history
from forendock.native.database import table_page
from forendock.service import Service
from scripts.blind_collect import pages
from tests.s15_cases import identity


def shape(path, n=1101, table="messages_v2", extra=0):
    quoted = '"'+table.replace('"','""')+'"'
    fields = ["mid INTEGER PRIMARY KEY","uid","body",*(f"x{i}" for i in range(n-4)),'"末尾 ""内容"']
    with closing(sqlite3.connect(path)) as db,db:
        db.execute(f"CREATE TABLE {quoted}("+",".join(fields)+")")
        db.execute(f'''INSERT INTO {quoted}(mid,uid,body,"末尾 ""内容") VALUES(-2,12,?,?)''',
                   ("课后练习","尾端原文"))
        for index in range(extra):
            db.execute(f"CREATE TABLE noise_{index:04}(mid,stat)")


class SqlShape(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path = self.root/"not_a_db"

    def test_wide_and_unrelated_tables(self):
        shape(self.path,extra=305)
        before = identity(self.path)
        with closing(Service(self.root/"case")) as svc:
            job=svc.engine.submit(self.path,wait=True)["data"]
            self.assertEqual(job["warnings"],0)
            uri=svc.ws.register(self.path,kind="sqlite")["uri"]
            messages=list(pages(svc,"mobile.messages",dict(view="raw_only")))
            self.assertEqual([r["body_text"] for r in messages],["课后练习"])
            info=list(pages(svc,"analysis.coverage",dict(level="table",uri=uri)))
            self.assertEqual(len(info),306)
            self.assertEqual(len(list(pages(svc,"sql.schema",dict(uri=uri)))),306)
            schema=svc.call("sql.schema",dict(uri=uri,table="messages_v2"))["data"]
            self.assertEqual(schema["columns"],1101)
            row,=svc.mobile.store.observations()
            self.assertEqual(row["raw_fields"]['末尾 "内容'],"尾端原文")
            self.assertEqual(row["locator"]["rowid"],-2)
        self.assertEqual(identity(self.path),before)

    def test_local_wide_projection(self):
        shape(self.path)
        before=identity(self.path)
        content=table_page(self.path,"messages_v2")
        self.assertEqual((content["columns"][-1],content["rows"][0][-1]),('末尾 "内容',"尾端原文"))
        self.assertEqual(identity(self.path),before)

    def test_host_max_columns_and_changed_value(self):
        with closing(sqlite3.connect(":memory:")) as probe:
            n=probe.getlimit(sqlite3.SQLITE_LIMIT_COLUMN)
        writer=self.root/"in_progress"
        shape(writer,n)
        self.path=self.root/"src"/"source"
        self.path.parent.mkdir()
        wal=Path(str(self.path)+"-wal")
        with closing(sqlite3.connect(writer)) as db:
            db.executescript("""PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;
                UPDATE messages_v2 SET "末尾 ""内容"='提交后';""")
            self.path.write_bytes(writer.read_bytes())
            wal.write_bytes(Path(str(writer)+"-wal").read_bytes())
        before=identity(self.path),identity(wal)
        history=replay_wal_history(self.path,wal)
        self.assertFalse(history["partial"])
        change,=history["events"]
        self.assertEqual(change["diff"],{'末尾 "内容':dict(before="尾端原文",after="提交后")})
        with closing(Service(self.root/"case")) as svc:
            self.assertFalse(svc.engine.submit(self.path.parent,wait=True)["data"]["warnings"])
            uri=svc.ws.register(self.path,kind="sqlite")["uri"]
            for commit in (0,1):
                query=dict(uri=uri,table="messages_v2",commit=commit,line=1)
                where=svc.call("sql.locate",query)["data"]
                self.assertEqual((where["rowid"],where["physical_status"]),(-2,"located"))
                self.assertEqual(where["items"][0].get("written_at",0),commit)
            run,=svc.mobile.store.runs()
            current,=[r for r in svc.mobile.store.observations(run_id=run["run_id"]) if r["source_kind"]=="primary_table"]
            self.assertEqual(current["raw_fields"]['末尾 "内容'],"提交后")
            self.assertEqual(len(current["raw_fields"]),n)
        self.assertEqual((identity(self.path),identity(wal)),before)

    def test_empty_quoted_and_oversized_identifiers_across_control_pages(self):
        from forendock.cli import parse
        from forendock.protocol import Fault,encode
        names=["", '页"\n'*2500, "普通表"]
        with closing(sqlite3.connect(self.path)) as db,db:
            for i,name in enumerate(names):
                quote='"'+name.replace('"','""')+'"'
                db.execute(f'CREATE TABLE {quote}("" TEXT,"值")')
                db.execute(f"INSERT INTO {quote} VALUES(?,?)",(name,i))
        before=identity(self.path)
        with closing(Service(self.root/"case")) as svc:
            uri=svc.ws.register(self.path,kind="sqlite")["uri"]
            self.assertEqual(list(pages(svc,"sql.schema",dict(uri=uri))),sorted(names))
            for i,name in enumerate(sorted(names)):
                cursor=0
                pieces=[]
                while cursor is not None:
                    data=svc.call("sql.schema",dict(uri=uri,table_index=i,cursor=cursor))["data"]
                    self.assertEqual((data["start"],data["table_index"],data["columns"]),(cursor,i,2))
                    self.assertLessEqual(len(encode(data)),4000)
                    pieces.append(data["table"])
                    cursor=data["next"]
                self.assertEqual("".join(pieces),name)
                proof=svc.call("sql.locate",dict(uri=uri,table_index=i,line=1))["data"]
                self.assertEqual((proof["table_index"],proof["physical_status"]),(i,"located"))
            for bad in (dict(table_index=3),dict(table_index=1,table="普通表")):
                with self.assertRaises(Fault):
                    svc.call("sql.schema",dict(uri=uri,**bad))
            self.assertEqual(parse(["sql","locate",uri,"普通表","1"])[1],dict(uri=uri,table="普通表",line=1))
            self.assertEqual(parse(["sql","locate",uri,"1","--table_index","2"])[1],dict(uri=uri,table_index=2,line=1))
        self.assertEqual(identity(self.path),before)

    def test_storage_revision_invalidates_only_database_results(self):
        from unittest.mock import patch
        shape(self.path,10)
        self.root.joinpath("text.txt").write_text("邻近文本")
        with tempfile.TemporaryDirectory() as tmp,closing(Service(Path(tmp).resolve()/"case")) as svc:
            def run():
                return svc.engine.submit(self.root,wait=True)["data"]["cached"]
            self.assertEqual(run(),0)
            self.assertEqual(run(),2)
            with patch("forendock.sqlite_values.STORAGE_VERSION","another"):
                self.assertEqual(run(),1)
                self.assertEqual(run(),2)
