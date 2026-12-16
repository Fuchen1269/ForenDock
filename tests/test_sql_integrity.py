"""Check structural health, source group, selected commit and relational errors separately."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from forendock.protocol import Fault
from forendock.service import Service
from scripts.blind_collect import pages
from tests.s15_cases import identity
from tests.test_sql_snapshots import four


class Integrity(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.src = self.root/"src"
        self.src.mkdir()
        self.svc = Service(self.root/"case")
        self.addCleanup(self.svc.close)

    def examine(self, path, *, source=None, full=True, **params):
        before = {p: identity(p) for p in self.src.rglob("*") if p.is_file()}
        self.svc.engine.submit(source or self.src, wait=True)
        uri = next(n["uri"] for n in self.svc.ws.nodes()["data"]["items"] if n["name"] == path.name)
        args = dict(uri=uri,full=full,**params)
        meta = self.svc.call("sql.integrity", args)["data"]
        rows = list(pages(self.svc, "sql.integrity", args))
        self.assertEqual(before, {p:identity(p) for p in before})
        return uri,meta,{k:[r for r in rows if r["section"]==k] for k in {r["section"] for r in rows}}

    def test_valid_pair_and_orphan_and_missing(self):
        path = four(self.root)
        wal = path.with_name(path.name+"-wal")
        main = self.src/"standalone.xyz"
        main.write_bytes(path.read_bytes())
        orphan = self.src/"unrelated"
        orphan.write_bytes(wal.read_bytes())
        _, meta, rows = self.examine(path,commit=3)
        self.assertEqual((meta["status"], meta["structural"], meta["commit_index"]), ("historical","ok",3))
        self.assertEqual(rows["wal"][0]["last_verified_frame"],8)
        _, meta, rows = self.examine(wal,full=False)
        self.assertEqual((meta["status"],meta["check"],meta["current_confirmed"]), ("checked","quick_check",True))
        _, meta, rows = self.examine(main)
        self.assertEqual((meta["status"], rows["wal"][0]["state"]), ("main_only","absent"))
        _, meta, rows = self.examine(orphan)
        self.assertEqual((meta["status"],rows["wal"][0]["unverified_frames"]), ("orphan_wal",8))

    def test_valid_shm_stale_and_truncated_index_are_not_data(self):
        src, writer = self.src/"random", self.root/"w"
        with closing(sqlite3.connect(writer)) as db:
            db.executescript("CREATE TABLE data(k); PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;"
                             "INSERT INTO data VALUES(91);")
            for ext in ("","-wal","-shm"):
                Path(str(src)+ext).write_bytes(Path(str(writer)+ext).read_bytes())
            db.execute("INSERT INTO data VALUES(92)")
            db.commit()
            stale = Path(str(writer)+"-shm").read_bytes()
        shm = Path(str(src)+"-shm")
        _, meta, rows = self.examine(src)
        self.assertEqual(rows["shm"][0]["state"],"consistent_header",rows)
        self.assertTrue(meta["current_confirmed"])
        for content, state in ((stale,"mismatch"),(stale[:42],"truncated")):
            shm.write_bytes(content)
            _, meta, rows = self.examine(src)
            self.assertEqual(rows["shm"][0]["state"],state)
            self.assertEqual((meta["structural"],meta["status"]),("ok","review_shm"))
            self.assertFalse(meta["current_confirmed"])

    def test_missing_page_bad_btree_and_partial_page(self):
        path = four(self.root)
        origin = path.read_bytes()
        other = self.src/"broken"
        for body, status in [(origin[:-1024],"missing_pages"), (origin[:-1],"partial_page"),
                             (origin[:16]+b"\x07\x01"+origin[18:],"invalid_page_size"),
                             (origin[:1024]+b"\0"*1024+origin[2048:],"damaged")]:
            other.write_bytes(body)
            _,meta,rows = self.examine(other)
            self.assertEqual(meta["status"],status)
            self.assertFalse(meta["current_confirmed"])
            if status=="missing_pages":
                self.assertEqual(rows["header"][0]["missing_range"],[3,3])

    def test_unregistered_then_truncated_and_nonempty_journal(self):
        path = four(self.root)
        wal = path.with_name(path.name+"-wal")
        wal.write_bytes(wal.read_bytes()[:-3])
        _,meta,_ = self.examine(path,source=path)
        self.assertEqual(meta["unregistered"], ["wal"])
        _,meta,rows = self.examine(path)
        self.assertEqual((meta["status"],meta["commit_index"]), ("verified_prefix_only",3))
        self.assertEqual(rows["wal"][0]["tail_bytes"],1045)
        path.with_name(path.name+"-journal").write_bytes(bytes.fromhex("d9d505f920a163d7")+bytes(40))
        uri,meta,rows = self.examine(path)
        self.assertEqual(meta["status"],"rollback_unresolved")
        self.assertEqual(meta["structural"], "not_run")
        self.assertTrue(rows["journal"][0]["readable_header"])
        with self.assertRaises(Fault):
            self.svc.call("sql.snapshot",dict(uri=uri))

    def test_referential_errors_are_separate_and_bounded(self):
        path = self.src/"other.dat"
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("CREATE TABLE parent(id INTEGER PRIMARY KEY); CREATE TABLE child(a REFERENCES parent);")
            db.executemany("INSERT INTO child VALUES(?)",[(i,) for i in range(101)])
        _,meta,rows = self.examine(path)
        self.assertEqual((meta["structural"],meta["foreign_keys"]),("ok","incomplete"))
        self.assertEqual(len(rows["foreign_key_check"]),101)
        self.assertTrue(rows["foreign_key_check"][-1]["more"])
        self.assertEqual(rows["foreign_key_check"][0]["parent"],"parent")
