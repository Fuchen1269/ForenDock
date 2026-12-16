"""S3/S4/S11. Durable scans read source bytes independently of the import sample."""
from __future__ import annotations

import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from forendock.mobile.page_scan import HISTORY, UNVERIFIED
from forendock.protocol import Fault, encode
from forendock.service import Service
from scripts.blind_collect import pages
from scripts.verify_recovery import create, score
from tests.s15_cases import identity
from tests.test_sql_snapshots import four


class ActiveScan(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.path = self.root/"src/arbitrary.data"
        self.path.parent.mkdir()
        self.deleted, self.live = create(self.path, 4096, False)
        self.other = self.path.with_name("renamed.db")
        self.other.write_bytes(self.path.read_bytes())
        self.db = four(self.root)
        self.wal = self.db.with_suffix(".db-wal")
        self.svc = Service(self.root/"case")
        self.addCleanup(lambda: self.svc.close())

    def load(self):
        inputs = [p for p in (self.root/"src").rglob("*") if p.is_file()]
        self.before = {p: identity(p) for p in inputs}
        self.svc.engine.submit(self.root/"src", wait=True)
        self.uris = {n["name"]: n["uri"] for n in self.svc.ws.nodes()["data"]["items"]}

    def unchanged(self):
        self.assertEqual(self.before, {p: identity(p) for p in self.before})

    def run_scan(self, path=None, wait=True, **scope):
        job = self.svc.call("sql.recover", dict(uri=self.uris[(path or self.path).name], wait=wait, **scope))["data"]
        if wait:
            self.assertEqual(job["state"], "SUCCEEDED", job)
        return job

    def rows(self, job, section="candidates", **filters):
        return list(pages(self.svc, "sql.recovered", dict(id=job["id"], section=section, **filters)))

    def test_identical_bytes_s3_and_exact_page_scope(self):
        self.load()
        job = self.run_scan()
        self.assertEqual(job["id"], self.run_scan()["id"])
        renamed = self.run_scan(self.other)
        self.assertNotEqual(job["id"], renamed["id"])
        raw = self.rows(job)
        self.assertEqual(raw, self.rows(renamed))
        scores = score(dict(candidates=raw, page_size=4096, partial=job["partial"]), self.deleted, self.live)
        self.assertEqual(scores["live_identified"], 30)
        self.assertEqual(scores["distinct_deleted_keys"], 73)
        self.assertEqual(len(self.rows(job, state="LIVE_DUPLICATE")), 30)
        self.assertEqual(job["candidates"], len(raw))
        listing = self.rows(job, "coverage")
        self.assertEqual(listing[0]["page_count"], len(listing)-1)
        self.assertEqual({item["page"] for item in listing[1:]}, set(range(1,len(listing))))
        self.assertTrue(all(m.get("reason") for m in listing if m.get("skipped")))
        scope = dict(table="LedgerMemo", first_page=6, last_page=6, tiers=["freelist_record"])
        part = self.run_scan(**scope)
        subset = self.rows(part)
        self.assertGreater(len(subset), 0)
        self.assertEqual([r["physical_id"] for r in subset], [r["physical_id"] for r in raw
                         if r["page"] == 6 and r["tier"] == "freelist_record"])
        self.assertEqual(self.rows(part,"scope")[0]["scope"]["table"], "LedgerMemo")
        self.assertNotEqual(part["id"], self.run_scan(force=True, **scope)["id"])
        self.assertTrue(self.run_scan(table="absent")["partial"])
        self.unchanged()

    def test_commits_filtered_by_row_page_and_not_closing_frame(self):
        self.load()
        sub = self.run_scan(self.db, table="messages_v2", from_commit=3, to_commit=4, first_page=2, last_page=2)
        self.assertEqual(sub["counts"], dict(HISTORICAL=1, DISAPPEARED=1))
        events = self.rows(sub)
        self.assertEqual([e["event"] for e in events], ["updated", "deleted_in_later_commit"])
        self.assertEqual([e["row_commit"] for e in events], [3, 3])
        self.assertEqual(events[1]["row"]["body"], "保留")
        self.assertEqual([e["commit_page"] for e in events], [3, 3])
        self.assertTrue(all(e["chunks"][0]["page"] == 2 and e["chunks"][0]["written_at"] == 3 for e in events))
        self.assertEqual([m["from_commit"] for m in self.rows(sub, "boundaries")], [2,3])
        self.assertFalse(self.run_scan(self.db, tiers=[HISTORY], first_page=3, table="messages_v2")["candidates"])
        self.unchanged()

    def test_bad_tail_preserves_verified_and_unverified_sections(self):
        self.wal.write_bytes(self.wal.read_bytes()[:-1])
        self.load()
        job = self.run_scan(self.db)
        self.assertTrue(job["partial"])
        self.assertEqual(len(self.rows(job, "boundaries")), 3)
        self.assertGreater(self.rows(job, "coverage")[0]["tail_bytes"], 0)
        frames = self.rows(job, tier=UNVERIFIED)
        self.assertTrue(frames)
        self.assertTrue(all(not f["verified_commit"] and f["evidence_state"] == "UNKNOWN" for f in frames))
        self.assertNotIn("DISAPPEARED", job["counts"])
        self.unchanged()

    def test_pause_cancel_and_resume_after_reopen(self):
        self.load()
        self.assert_resume("job.pause", "PAUSED")
        self.assert_resume("job.cancel", "CANCELLED")
        self.unchanged()

    def assert_resume(self, method, state):
        saved, release = threading.Event(), threading.Event()
        engine = self.svc.engine
        original = engine.recovery._save

        def save(doc, *args):
            original(doc, *args)
            if doc["done"] == 7:
                saved.set()
                if not release.wait(10):
                    raise TimeoutError

        with patch.object(engine.recovery, "_save", save):
            job = self.run_scan(force=True, wait=False)
            args = dict(id=job["id"])
            try:
                self.assertTrue(saved.wait(10))
                self.svc.call(method, args)
            finally:
                release.set()
            engine.scheduler.submit(lambda: None).result(timeout=10)
        paused = self.svc.call("job.get", args)["data"]
        self.assertEqual((paused["state"],paused["done"],paused["verified"]), (state,7,False))
        first = self.rows(job)
        self.assertGreater(len(first), 0)
        self.svc.close()
        self.svc = Service(self.root/"case")
        resumed = self.svc.call("job.resume", dict(args, wait=True))["data"]
        self.assertEqual((resumed["state"], resumed["attempts"]), ("SUCCEEDED", 2))
        self.assertEqual(resumed["done"], resumed["units"])
        self.assertEqual(first, self.rows(resumed)[:len(first)])
        self.assertEqual(self.rows(resumed), self.rows(self.run_scan(self.other)))
        self.assertEqual(self.rows(resumed, "coverage"), self.rows(self.run_scan(self.other), "coverage"))

    def test_page_checkpoint_failure_and_stale_group(self):
        self.load()
        engine = self.svc.engine
        save = engine.recovery._save

        def broken(doc, section, coverage, rows, check):
            if doc["done"] == 7:
                def check():
                    raise Fault("中途失败")
            save(doc, section, coverage, rows, check)

        with patch.object(engine.recovery, "_save", broken):
            job = self.run_scan(wait=False)
            engine.scheduler.submit(lambda: None).result(timeout=10)
        args = dict(id=job["id"])
        stopped = self.svc.call("job.get",args)["data"]
        self.assertEqual((stopped["done"], stopped["state"]), (7, "FAILED"))
        self.assertEqual(len(self.rows(job)), stopped["candidates"])
        self.assertEqual(self.svc.call("job.resume",dict(args,wait=True))["data"]["candidates"],111)
        self.assertEqual(self.rows(job), self.rows(self.run_scan(self.other)))
        self.unchanged()
        with closing(Service(self.root/"second")) as other:
            with self.assertRaises(Fault):
                other.call("sql.recovered", args)
        extra = self.path.with_name(self.path.name+"-shm")
        extra.write_bytes(b"index")
        self.svc.engine.submit(extra, wait=True)
        with self.assertRaises(Fault):
            self.rows(job)

    def test_wide_overflow_survives_paging_and_invalid_scopes_fail(self):
        path = self.path.with_name("wide")
        with closing(sqlite3.connect(path)) as db:
            db.executescript("PRAGMA page_size=1024;PRAGMA secure_delete=OFF;CREATE TABLE t(i INTEGER PRIMARY KEY,v);")
            body = '树"\\'*2500
            with db:
                db.executemany("INSERT INTO t VALUES(?,?)", [(i,body) for i in range(18)])
            with db:
                db.execute("DELETE FROM t WHERE i<16")
        self.load()
        job = self.run_scan(path)
        self.assertTrue(any(r.get("overflow_pages") and r["values"][1] == body for r in self.rows(job)))
        result = self.svc.call("sql.recovered",dict(id=job["id"]))
        self.assertLessEqual(len(encode(result["data"])), 4000)
        for bad in (dict(first_page=0), dict(last_page=0), dict(tiers=[]), dict(tiers=["none"]),
                    dict(from_commit=2,to_commit=1), dict(tiers=["freelist_record"],from_commit=1)):
            with self.assertRaises(Fault):
                self.run_scan(**bad)
        self.unchanged()
