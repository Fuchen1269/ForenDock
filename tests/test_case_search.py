"""Case search through actual registration, unknown schemas, split text, WAL and durable scans."""
from __future__ import annotations

import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from forendock.case_search import FileSearch
from forendock.protocol import Fault, encode
from forendock.service import Service
from scripts.blind_collect import pages
from scripts.verify_recovery import create
from tests.s15_cases import identity
from tests.test_large_sources import history_source


class CaseSearch(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.src = self.root/"input"
        self.ws = self.root/"case"
        self.svc = Service(self.ws)
        self.addCleanup(lambda:self.svc.close())

    def ingest(self):
        self.before = {p:identity(p) for p in self.src.rglob("*") if p.is_file()}
        self.svc.engine.submit(self.src,wait=True)
        self.uris = {row["name"]:row["uri"] for row in self.svc.ws.nodes()["data"]["items"]}

    def unchanged(self):
        self.assertEqual(self.before,{p:identity(p) for p in self.before})

    def job(self, query, **filters):
        outcome = self.svc.call("analysis.find",dict(query=query,wait=True,**filters))["data"]
        self.assertEqual(outcome["state"],"SUCCEEDED",outcome)
        return outcome

    def rows(self, query, **filters):
        job = self.job(query,**filters)
        rows = list(pages(self.svc,"analysis.found",dict(id=job["id"])))
        self.assertEqual(len(rows),job["hits"])
        return rows

    def test_unknown_db_path_hash_long_raw_and_typed_filters(self):
        odd = self.src/"母目录"/"改名无扩展"
        odd.parent.mkdir(parents=True)
        number = "0001100999888777666555444"
        raw = "①🧭"*700+"末尾"
        with closing(sqlite3.connect(odd)) as db, db:
            db.execute('CREATE TABLE "未知表"("账目编号" TEXT,号码,价款,记录时刻,"token",扩展)')
            db.execute('INSERT INTO "未知表" VALUES(?,?,?,?,?,?)',
                       (number,"+86 188-0000-7711","123400","1700000000.000000001",raw,b"\x00\xff"))
            db.execute('CREATE TABLE "空表"("额外列")')
            db.execute('CREATE TABLE "干扰"("号码")')
            db.execute('INSERT INTO "干扰" VALUES(13800000000)')
        self.ingest()
        self.assertEqual(self.rows("改名",mode="filename")[0]["value"],odd.name)
        self.assertEqual(self.rows("母目录/",mode="path")[0]["value"],"母目录/改名无扩展")
        node = self.svc.ws.node(self.uris[odd.name])
        self.assertEqual(self.rows(node["sha256"][5:18].upper(),mode="hash",scope="files")[0]["value"],node["sha256"])
        hit, = self.rows("末尾",field="token",scope="database")
        self.assertEqual((hit["line"],hit["column"],hit["value"],hit["table"]), (1,"token",raw,"未知表"))
        self.assertEqual(self.rows("额外列",scope="database")[0]["match"],"column")
        self.assertEqual(self.rows(number,mode="msg_id",field="账目编号")[0]["value"],number)
        self.assertFalse(self.rows(number.lstrip("0"),mode="msg_id",field="账目编号"))
        self.assertEqual(self.rows("18800007711",mode="phone",scope="database")[0]["value"],"+86 188-0000-7711")
        args = dict(mode="amount",unit="cents",field="价款",scope="database",time_field="记录时刻")
        self.assertEqual(self.rows("1234.00",since="1700000000.000000001",**args)[0]["cents"],"123400")
        self.assertFalse(self.rows("1234.00",until="1700000000",**args))
        self.assertEqual(self.rows("00ff",scope="database")[0]["path"],["扩展","hex"])
        for params in [dict(mode="amount",query="0.0001"),dict(query="",since="23",until="7"),
                       dict(query="x",scope="web"),dict(mode="hash",query="zzz")]:
            with self.assertRaises(Fault):
                self.svc.call("analysis.find",params)
        self.unchanged()

    def test_split_text_cache_identity_and_case(self):
        self.src.mkdir()
        raw = self.src/"正文.txt"
        raw.write_text("x"*(65536-3)+"ABC跨界值"+"y"*4096)
        self.ingest()
        hit, = self.rows("ABC跨界值",scope="text")
        self.assertEqual((hit["match"],hit["offset"],hit["next_offset"]),("boundary",0,65536))
        self.assertIn("ABC跨界值",hit["value"])
        job = self.job("ABC跨界值",scope="text")
        self.assertEqual(self.job("ABC跨界值",scope="text")["id"],job["id"])
        other = Service(self.root/"other")
        self.addCleanup(other.close)
        with self.assertRaises(Fault):
            other.call("analysis.found",{"id":job["id"]})
        self.unchanged()
        raw.write_text("changed")
        with self.assertRaises(Fault):
            self.svc.call("analysis.found",{"id":job["id"]})
        params = {"id":job["id"],"report_stale":True}
        with self.assertRaises(Fault):
            other.call("analysis.found",params)
        for section in ("hits","query","coverage"):
            expired = self.svc.call("analysis.found",dict(params,section=section))["data"]
            self.assertTrue(expired["stale"])
            self.assertFalse(expired["verified"])
            self.assertEqual((expired["items"],expired["next"],expired["hits"]),([],None,0))

    def test_report_attachment_current_history_and_residual(self):
        path, _ = history_source(self.root, 3)
        report = self.src/"desktop"/"result.json"
        report.parent.mkdir()
        report.write_bytes(encode(dict(id="a",messages=[dict(id=47,from_id="user004",text="同时",file="files/item.jpg")])))
        attachment = report.parent/"files/item.jpg"
        attachment.parent.mkdir()
        attachment.write_bytes(b"mock-attachment")
        _, _ = create(self.src/"recover.bin",4096,False)
        self.ingest()
        self.assertTrue(self.rows("user004",mode="user_id",scope="messages"))
        self.assertTrue(self.rows("47",mode="msg_id",scope="messages"))
        self.assertTrue(self.rows("版次2",scope="history",uri=self.uris[path.name]))
        self.assertFalse(self.rows("版次2",scope="database",uri=self.uris[path.name]))
        self.assertTrue(self.rows("版次3",scope="database",uri=self.uris[path.name]))
        self.assertTrue(self.rows("item.jpg",scope="attachments")[0]["mapped_uri"])
        self.assertTrue(self.rows(self.svc.ws.node(self.uris["item.jpg"])["sha256"],mode="hash",scope="attachments"))
        job = self.svc.call("sql.recover",dict(uri=self.uris["recover.bin"],wait=True))["data"]
        candidate = next(c for c in pages(self.svc,"sql.recovered",dict(id=job["id"])) if "values" in c)
        needle = next(v for v in candidate["values"] if isinstance(v,str) and len(v)>6)
        found = self.rows(needle,scope="residual")
        self.assertTrue(any(r.get("scan")==job["id"] and r["state"]==candidate["evidence_state"] for r in found))
        self.unchanged()

    def test_pause_resume_across_reopen_and_cancel(self):
        self.src.mkdir()
        for i in range(3):
            (self.src/f"test-{i}").write_text("共同文本")
        self.ingest()
        original = FileSearch.rows
        visited,go = threading.Event(),threading.Event()

        def waiting(obj):
            if obj.node["name"]=="test-1":
                visited.set()
                go.wait(5)
            yield from original(obj)

        with patch.object(FileSearch,"rows",waiting):
            ident = self.svc.call("analysis.find",dict(query="共同文本",scope="text"))["data"]["id"]
            try:
                self.assertTrue(visited.wait(5))
                self.svc.call("job.pause",dict(id=ident))
            finally:
                go.set()
        with self.svc.ws.lock:
            self.assertTrue(self.svc.ws.changed.wait_for(lambda:self.svc.ws.require("job",ident)["state"]=="PAUSED",5))
        partial = self.svc.call("analysis.found",dict(id=ident))["data"]
        self.assertFalse(partial["verified"])
        self.svc.call("job.cancel",dict(id=ident))
        self.svc.close()
        self.svc = Service(self.ws)
        job = self.svc.call("job.resume",dict(id=ident,wait=True))["data"]
        self.assertEqual((job["state"],job["hits"],job["attempts"]),("SUCCEEDED",3,2))
        hits = list(pages(self.svc,"analysis.found",{"id":ident}))
        self.assertEqual(len({r["uri"] for r in hits}),3)
        self.assertEqual(len(list(pages(self.svc,"analysis.found",{"id":ident,"section":"coverage"}))),3)
        self.unchanged()
