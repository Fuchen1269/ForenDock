"""Rows beyond a sample and high-change commits must remain locatable through all readers."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from forendock.mobile.sqlite_wal import replay_wal_history
from forendock.service import Service
from scripts.blind_collect import pages
from tests.s15_cases import identity


def many(root, base, additions, width=0):
    path = root/"source"/"evidence.object"
    path.parent.mkdir()
    wal = Path(str(path)+"-wal")
    builder = root/"writer"
    with closing(sqlite3.connect(builder)) as db:
        db.executescript("PRAGMA page_size=4096; CREATE TABLE notebooks (id INTEGER PRIMARY KEY, entry, raw BLOB);")
        with db:
            db.executemany("INSERT INTO notebooks VALUES(?,?,zeroblob(?))", ((i,f"原行{i}",width) for i in range(1,base+1)))
        db.executescript("PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;")
        with db:
            db.execute("UPDATE notebooks SET entry=? WHERE id=?",("修改末行",base))
            db.execute("DELETE FROM notebooks WHERE id=?", (base-1,))
            db.executemany("INSERT INTO notebooks VALUES(?,?,X'01FF')", ((i,f"新行{i}") for i in range(base+1,base+additions+1)))
        with db:
            db.execute("INSERT INTO notebooks VALUES(?,?,X'0000')", (base-1,"重新出现"))
            db.execute("DELETE FROM notebooks WHERE id=?", (base,))
        path.write_bytes(builder.read_bytes())
        wal.write_bytes(Path(str(builder)+"-wal").read_bytes())
    return path,wal


class HistoryStream(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_history_full_rows_across_both_old_budgets(self):
        n=50003
        path,wal = many(self.root,n,3,105)
        before = identity(path),identity(wal)
        history = replay_wal_history(path,wal)
        self.assertFalse(history["partial"])
        counts = [s["tables"]["notebooks"]["rows_read"] for s in history["snapshots"]]
        self.assertEqual(counts,[n,n+2,n+2])
        events = history["events"]
        self.assertEqual(len(events),7)
        update, = [e for e in events if e["event"]=="updated"]
        self.assertEqual(update["diff"],{"entry":{"before":f"原行{n}","after":"修改末行"}})
        self.assertEqual((update["line"],update["prior_line"],update["rowid"]), (n-1,n,n))
        missing = [(e["rowid"],e["missing_in_final"],e["visible_commits"]) for e in events if "missing_in_final" in e]
        self.assertEqual(missing,[(n-1,False,[0]),(n,True,[0,1])])
        self.assertEqual((identity(path),identity(wal)),before)

    def test_bulk_publication_and_adjacent_comparison(self):
        n,count = 9,10027
        path,wal = many(self.root,n,count)
        before = identity(path),identity(wal)
        svc=Service(self.root/"case")
        self.addCleanup(svc.close)
        job=svc.engine.submit(path.parent,wait=True)["data"]
        self.assertEqual((job["state"],job["warnings"]),("SUCCEEDED",0),job)
        run,=svc.mobile.store.runs()
        self.assertEqual(run["summary"]["events"],count+4)
        self.assertFalse(run["summary"]["events_truncated"])
        uri=run["source_uri"]
        self.assertEqual(svc.ws.db.execute("SELECT count(*) FROM mobile_observations WHERE run_id=? "
                         "AND json_extract(body,'$.source_kind')='wal_history'",(run["run_id"],)).fetchone()[0],count+4)
        job=svc.call("sql.recover",dict(uri=uri,table="notebooks",from_commit=1,to_commit=1,wait=True))["data"]
        self.assertEqual((job["state"],job["candidates"],job["partial"]),("SUCCEEDED",count+2,False),job)
        missing,=list(pages(svc,"sql.recovered",dict(id=job["id"],state="DISAPPEARED")))
        self.assertEqual((missing["rowid"],missing["row_commit"],missing["physical_status"]),(n-1,0,"located"))
        self.assertIsNone(missing["missing_in_final"])
        self.assertEqual((identity(path),identity(wal)),before)

    def test_reopen_between_slices_of_the_same_commit(self):
        from unittest.mock import patch
        path,wal = many(self.root,10,1041)
        before = identity(path),identity(wal)
        with closing(Service(self.root/"case")) as svc:
            svc.engine.submit(path.parent,wait=True)
            run,=svc.mobile.store.runs()
            uri=run["source_uri"]
            recovery=svc.engine.recovery
            save = recovery._save

            def pause(doc,*args):
                save(doc,*args)
                if doc.get("continuation"):
                    recovery.pause(doc["id"])

            with patch.object(recovery,"_save",pause):
                job = svc.call("sql.recover",dict(uri=uri,table="notebooks",from_commit=1,to_commit=2,wait=True))["data"]
            self.assertEqual((job["state"],job["done"],job["candidates"]),("PAUSED",1,512))
            args = dict(id=job["id"])
            self.assertFalse(svc.call("sql.recovered",args)["data"]["verified"])
            self.assertFalse(list(pages(svc,"sql.recovered",dict(args,section="boundaries"))))
        with closing(Service(self.root/"case")) as svc:
            job = svc.call("job.resume",dict(args,wait=True))["data"]
            self.assertEqual((job["state"],job["done"],job["candidates"]),("SUCCEEDED",3,1045))
            self.assertEqual(job["inspected"],1045)
            boundaries = list(pages(svc,"sql.recovered",dict(args,section="boundaries")))
            self.assertEqual([r["returned"] for r in boundaries],[1043,2])
            raw = svc.ws.db.execute("SELECT json_extract(body,'$.rowid') FROM recovery_results "
                    "WHERE job=? AND section='candidates' ORDER BY seq",(args["id"],))
            self.assertEqual([r[0] for r in raw],[*range(10,1052),9,9,10])
        self.assertEqual((identity(path),identity(wal)),before)

    def test_paged_catalog_stale_run_and_version_selection(self):
        from unittest.mock import patch
        from forendock.protocol import Fault
        from tests.test_large_sources import history_source

        path,wal = history_source(self.root,71)
        before=identity(path),identity(wal)
        with closing(Service(self.root/"case")) as svc:
            with patch("forendock.mobile.history_catalog.INLINE_BYTES",240):
                self.assertFalse(svc.engine.submit(path.parent,wait=True)["data"]["warnings"])
            run,=svc.mobile.store.runs()
            self.assertEqual(run["summary"]["snapshots"],[])
            self.assertEqual(run["summary"]["history_catalog"]["snapshots"]["total"],72)
            uri=run["source_uri"]

            def read(section,**kwargs):
                return list(pages(svc,"mobile.history",dict(uri=uri,section=section,**kwargs)))

            snaps = read("snapshots")
            self.assertTrue(all(row["selectable"] and row["source_uri"]==uri for row in snaps))
            self.assertEqual([row["commit_index"] for row in snaps],list(range(72)))
            self.assertEqual([row["commit_index"] for row in read("boundaries")],list(range(1,72)))
            self.assertEqual([row["start"] for row in read("windows")],list(range(0,72,16)))
            commits = svc.call("sql.commits",dict(uri=uri,cursor=65))["data"]
            self.assertTrue(commits["catalog_cached"])
            self.assertEqual([c["commit_index"] for c in commits["items"]],list(range(65,72)))
            self.assertTrue(commits["items"][-1]["current"])
            self.assertEqual([c["commit_index"] for c in pages(svc,"sql.commits",dict(uri=uri))],list(range(72)))
            with self.assertRaises(Fault):
                read("windows",table="other")
            with self.assertRaises(Fault):
                read("unknown")
            side=Path(str(path)+"-shm")
            side.write_bytes(b"companion")
            svc.engine.submit(side,wait=True)
            old=read("windows",run_id=run["run_id"])
            self.assertTrue(old and all(row["run_status"]=="STALE" and not row["selectable"] for row in old))
            self.assertTrue(all(r["run_status"]=="CURRENT" for r in read("windows")))
        self.assertEqual((identity(path),identity(wal)),before)

    def interrupted_import(self):
        import threading
        from unittest.mock import patch
        from forendock.mobile.wal_resume import ReplayCursor
        path = self.root/"src"/"wire"
        path.parent.mkdir()
        writer=self.root/"make"
        wal=path.with_name("wire-wal")
        with closing(sqlite3.connect(writer)) as db:
            db.executescript("CREATE TABLE calls(id INTEGER PRIMARY KEY,content);"
                             "INSERT INTO calls VALUES (30,'常驻');"
                             "PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;")
            for index in range(1,53):
                with db:
                    db.execute("INSERT INTO calls VALUES (?,?)",(index+100,f"版本 {index}"))
                    if index in (4,36):
                        db.execute("DELETE FROM calls WHERE id=?",(30 if index==4 else 102,))
                    if index==50:
                        db.execute("INSERT INTO calls VALUES (30,'重新出现')")
            path.write_bytes(writer.read_bytes())
            wal.write_bytes(Path(str(writer)+"-wal").read_bytes())
        stopped,release=threading.Event(),threading.Event()
        real=ReplayCursor.save

        def pause(stage,*args):
            real(stage,*args)
            if stage.saved["through"]==31:
                stopped.set()
                if not release.wait(15):
                    raise TimeoutError

        with closing(Service(self.root/"case")) as svc,patch.object(ReplayCursor,"save",pause):
            job=svc.engine.submit(path.parent)["data"]
            try:
                self.assertTrue(stopped.wait(10))
                uri=next(n["uri"] for n in svc.call("vfs.list",{})["data"]["items"] if n["name"]=="wire")
                status=svc.call("analysis.progress",dict(uri=uri))["data"]
                self.assertEqual((status["status"],status["wal_through"],status["wal_events"]),("STAGED",31,32))
                self.assertEqual(svc.mobile.store.runs(),[])
                self.assertEqual(svc.call("mobile.history",dict(uri=uri))["data"]["items"],[])
                svc.call("job.cancel",dict(id=job["id"]))
            finally:
                release.set()
            svc.engine.scheduler.submit(lambda:None).result(timeout=10)
            self.assertEqual(svc.engine.get(job["id"])["data"]["state"],"CANCELLED")
        return path,wal,uri,job["id"]

    def test_resume_automatic_comparison_preserves_first_visibility(self):
        from unittest.mock import patch
        from forendock.mobile.history import History
        path,wal,uri,job=self.interrupted_import()
        before=identity(path),identity(wal)
        captured=[]
        capture=History.capture

        def count(history,db,index):
            captured.append(index)
            return capture(history,db,index)

        with closing(Service(self.root/"case")) as svc, patch.object(History,"capture",count):
            again=svc.call("job.retry",dict(id=job))["data"]
            svc.engine.scheduler.submit(lambda:None).result(timeout=20)
            self.assertFalse(svc.engine.get(again["id"])["data"]["warnings"])
            self.assertEqual(captured,list(range(32,53)))
            run,=svc.mobile.store.runs()
            self.assertEqual(run["summary"]["resumed_through_commit"],31)
            self.assertEqual(svc.ws.db.execute("SELECT count(*) FROM wal_replay_stage").fetchone()[0],0)
            rows=list(pages(svc,"mobile.history",dict(uri=uri,tier="committed_wal_history")))
            self.assertEqual(len(rows),55)
            missing=[(r["rowid"],r["visible_commit_range"],r["missing_in_final"]) for r in rows if "missing_in_final" in r]
            self.assertEqual(missing,[(30,[0,3],False),(102,[2,35],True)])
        self.assertEqual((identity(path),identity(wal)),before)

    def test_mismatched_checkpoint_does_not_publish_any_versions(self):
        path,wal,uri,job=self.interrupted_import()
        before=identity(path),identity(wal)
        with closing(Service(self.root/"case")) as svc:
            with svc.ws.transaction():
                svc.ws.db.execute("UPDATE wal_replay_stage SET body=? WHERE section='events' AND seq=5",(b'{}',))
            again=svc.call("job.retry",dict(id=job))["data"]
            svc.engine.scheduler.submit(lambda:None).result(timeout=20)
            self.assertEqual(svc.engine.get(again["id"])["data"]["warnings"],1)
            self.assertFalse(svc.mobile.store.runs())
            self.assertIn("摘要",svc.ws.require("mobile_problem",uri)["reason"])
            retry=svc.call("job.retry",dict(id=again["id"]))["data"]
            svc.engine.scheduler.submit(lambda:None).result(timeout=20)
            self.assertEqual(svc.engine.get(retry["id"])["data"]["warnings"],0)
            run,=svc.mobile.store.runs()
            self.assertEqual(run["summary"]["events"],55)
            self.assertIsNone(run["summary"]["resumed_through_commit"])
            self.assertGreater(svc.ws.db.execute("SELECT count(*) FROM wal_replay_stage WHERE slot LIKE 'invalid-%'").fetchone()[0],0)
        self.assertEqual((identity(path),identity(wal)),before)
