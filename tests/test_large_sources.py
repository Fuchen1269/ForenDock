"""S2, S14, X2 and version 65 checks with real commits, late faults and process reopen."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from forendock.mobile import app_tables
from forendock.mobile.streaming import CHUNK_SIZE, StreamBatch
from forendock.protocol import Fault
from forendock.service import Service
from scripts.blind_collect import pages
from tests.s15_cases import identity
from tests.test_telegram_fields import CLOCK, packet


def history_source(root, count, cut=0, schema=False):
    path = root/"input/rename"
    path.parent.mkdir(parents=True)
    writer = root/"builder"
    with closing(sqlite3.connect(writer)) as db:
        db.executescript("PRAGMA page_size=1024;CREATE TABLE messages_v2(mid INTEGER PRIMARY KEY,uid,date,body,cents);"
                         "PRAGMA journal_mode=WAL;PRAGMA wal_autocheckpoint=0;")
        for i in range(1,count+1):
            with db:
                if schema and i == 65:
                    db.execute("ALTER TABLE messages_v2 ADD COLUMN flag")
                db.execute("INSERT OR REPLACE INTO messages_v2(mid,uid,date,body,cents) VALUES (17,12,?,?,?)",
                           (CLOCK+i,f"版次{i}",i*13))
        path.write_bytes(writer.read_bytes())
        wal = Path(str(path)+"-wal")
        log = Path(str(writer)+"-wal").read_bytes()
        wal.write_bytes(log[:len(log)-cut])
    return path,wal


def single(path, n):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE messages_v2(mid INTEGER PRIMARY KEY,uid,date,data BLOB,body)")
        db.executemany("INSERT INTO messages_v2 VALUES(?,?,?,?,?)",
                       ((i-5,-77,CLOCK,packet(i-5) if i==9 else None,
                         "末段独有作业" if i==n else f"作业案卷{i}") for i in range(1,n+1)))


class LargeSources(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.svc = Service(self.root/"case")
        self.addCleanup(lambda: self.svc.close())

    def restart(self):
        self.svc.close()
        self.svc = Service(self.root/"case")

    def job(self, job):
        self.svc.engine.scheduler.submit(lambda:None).result(timeout=30)
        return self.svc.engine.get(job["id"])["data"]

    def call(self,method,**params):
        return self.svc.call(method,params)["data"]

    def test_cancel_between_chunks_and_seek_after_restart(self):
        path = self.root/"example"
        n = 2*CHUNK_SIZE+17
        single(path,n)
        before = identity(path)
        saved, release = threading.Event(), threading.Event()
        flush = StreamBatch.flush

        def block(batch,*args,**kwargs):
            flush(batch,*args,**kwargs)
            if batch.blocks == 1:
                saved.set()
                if not release.wait(10):
                    raise TimeoutError

        with patch.object(StreamBatch,"flush",block):
            job = self.svc.engine.submit(path)["data"]
            try:
                self.assertTrue(saved.wait(10))
                uri = self.call("vfs.list")["items"][0]["uri"]
                status = self.call("analysis.progress",uri=uri)
                self.assertEqual((status["status"],status["observations"]),("STAGED",CHUNK_SIZE))
                for method in ("mobile.inventory","mobile.messages","mobile.history"):
                    self.assertEqual(self.call(method)["items"],[])
                self.call("job.cancel",id=job["id"])
            finally:
                release.set()
            self.assertEqual(self.job(job)["state"],"CANCELLED")
        self.restart()
        self.assertEqual(self.call("mobile.messages",msg_id="4")["items"],[])
        old, starts = app_tables.records, []

        def reader(*args,**kwargs):
            starts.append(kwargs)
            return old(*args,**kwargs)

        with patch.object(app_tables,"records", reader):
            resumed = self.job(self.call("job.retry",id=job["id"]))
        self.assertEqual((resumed["state"],resumed["warnings"]),("SUCCEEDED",0))
        self.assertEqual(starts,[dict(after=CHUNK_SIZE-5,offset=CHUNK_SIZE)])
        progress = self.call("analysis.progress", uri=uri)
        self.assertEqual((progress["status"],progress["segments"],progress["resumed"]),("PUBLISHED",3,1))
        self.assertEqual([r["through"] for r in progress["items"]], [CHUNK_SIZE,CHUNK_SIZE*2,n])
        run, = self.svc.mobile.store.runs()
        self.assertEqual((run["counts"]["observations"],run["summary"]["telegram"]["conflicting_rows"]),(n,1))
        self.assertEqual(self.call("analysis.coverage",level="table",uri=uri)["items"][0]["read"],n)
        self.assertEqual(self.svc.mobile.store.observations(query="末段独有作业")[0]["locator"]["line"],n)
        again = self.job(self.call("job.retry",id=resumed["id"]))
        self.assertEqual(again["warnings"],0)
        self.assertEqual(tuple(self.svc.ws.db.execute(
            "SELECT count(*),count(DISTINCT obs_id),count(DISTINCT ordinal) FROM mobile_observations").fetchone()),(n,n,n))
        self.assertEqual(self.svc.mobile.store.version(),1)
        self.assertEqual(identity(path),before)

    def test_failed_late_chunk_is_not_a_published_prefix(self):
        path = self.root/"source"
        single(path,CHUNK_SIZE*3+1)
        flush = StreamBatch.flush

        def failing(batch, *args,**kwargs):
            if batch.blocks == 2:
                raise Fault("后段读入失败")
            return flush(batch,*args,**kwargs)
        with patch.object(StreamBatch,"flush",failing):
            job = self.job(self.svc.engine.submit(path)["data"])
        self.assertEqual(job["warnings"],1)
        uri = self.call("vfs.list")["items"][0]["uri"]
        self.assertEqual(self.call("analysis.progress",uri=uri)["observations"],CHUNK_SIZE*2)
        self.assertEqual(self.svc.mobile.store.observations(),[])
        self.assertEqual(self.call("analysis.coverage",level="file")["items"][0]["state"],"FAILED")
        self.restart()
        self.assertEqual(self.job(self.call("job.retry",id=job["id"]))["warnings"],0)
        self.assertEqual(self.call("analysis.progress",uri=uri)["resumed"],2)
        self.assertEqual(len(self.svc.mobile.store.observations()),CHUNK_SIZE*3+1)

    def test_s14_history_boundaries_and_x6_commit_65(self):
        for count,cut in ((63,0),(64,0),(65,0),(70,0),(70,3)):
            with self.subTest(count=count,cut=cut):
                path,wal = history_source(self.root/f"test{count}_{cut}",count,cut)
                before = identity(path),identity(wal)
                self.assertFalse(self.job(self.svc.engine.submit(path.parent)["data"])["warnings"])
                uri = self.svc.ws.register(path,kind="sqlite")["uri"]
                run, = self.svc.mobile.store.runs(source_uri=uri)
                summary = run["summary"]
                verified = count - bool(cut)
                self.assertEqual((summary["replayed_commits"],summary["unreplayed"],summary["events"]),
                                 (verified,0,verified))
                self.assertEqual([n for w in summary["windows"] for n in range(w["start"],w["end"]+1)],
                                 list(range(verified+1)))
                rows = list(pages(self.svc,"mobile.history",dict(uri=uri)))
                self.assertEqual([r["commit_index"] for r in rows],list(range(1,verified+1)))
                if cut:
                    self.assertTrue(summary["partial"])
                    self.assertTrue(summary["snapshot_error"])
                    with self.assertRaises(Fault):
                        self.call("sql.snapshot",uri=uri)
                else:
                    data = self.call("sql.query",uri=uri,sql="SELECT max(body) FROM messages_v2")
                    self.assertEqual(data["rows"],[[f"版次{count}"]])
                if count==70:
                    finance = self.call("sql.finance",uri=uri,commit=65,table="messages_v2",column="cents")
                    self.assertEqual(finance["net_cents"],str(65*13))
                    where = self.call("sql.locate",uri=uri,commit=65,table="messages_v2",line=1)
                    self.assertEqual(where["items"][0]["written_at"],65)
                    self.assertEqual(rows[64]["row"]["body"],"版次65")
                self.assertEqual((identity(path),identity(wal)),before)

    def test_schema_break_at_65_does_not_invent_a_deletion(self):
        path,_ = history_source(self.root,70,schema=True)
        job = self.job(self.svc.engine.submit(path.parent)["data"])
        self.assertFalse(job["warnings"])
        run, = self.svc.mobile.store.runs()
        snap = run["summary"]["snapshots"][65]
        self.assertEqual(snap["tables"]["messages_v2"]["comparison"],"schema_changed")
        self.assertTrue(snap["partial"])
        events = list(pages(self.svc,"mobile.history",dict(uri=run["source_uri"])))
        self.assertNotIn(65, [e["commit_index"] for e in events])
        self.assertFalse(any(e["evidence_state"]=="DISAPPEARED" for e in events))
        self.assertEqual(events[-1]["row"]["body"],"版次70")
