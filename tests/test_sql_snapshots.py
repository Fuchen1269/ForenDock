"""S4. Compare four real commits, the corresponding readable images and physical leaf cells."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from forendock.native.database import table_page
from forendock.protocol import Fault
from forendock.service import Service
from forendock.workspace import digest
from scripts.blind_collect import pages
from tests.s15_cases import identity


def four(root):
    path = root/"src/phone01/data/user/0/org.telegram.messenger/cache4.db"
    path.parent.mkdir(parents=True)
    writer = root/"build.db"
    with closing(sqlite3.connect(writer)) as db:
        db.executescript("""PRAGMA page_size=1024;
            CREATE TABLE messages_v2(mid INTEGER PRIMARY KEY,uid,body,date,cents);
            CREATE TABLE changes(seq INTEGER PRIMARY KEY);
            PRAGMA journal_mode=WAL;
            PRAGMA wal_autocheckpoint=0;""")
        for i, sql in enumerate(["INSERT INTO messages_v2 VALUES(17,12,'初稿',1700000000,130)",
                                 "INSERT INTO messages_v2 VALUES(33,12,'保留',1700000001,270)",
                                 "UPDATE messages_v2 SET body='修改版', cents=125 WHERE mid=17",
                                 "DELETE FROM messages_v2 WHERE mid=33"], 1):
            with db:
                db.execute(sql)
                db.execute("INSERT INTO changes VALUES(?)", (i,))
        path.write_bytes(writer.read_bytes())
        path.with_suffix(".db-wal").write_bytes(writer.with_suffix(".db-wal").read_bytes())
    return path


class SqlSnapshots(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.db = four(self.root)
        self.wal = self.db.with_suffix(".db-wal")
        self.svc = Service(self.root/"case")
        self.ws = self.svc.ws
        self.addCleanup(self.svc.close)

    def load(self):
        self.before = [identity(self.db), identity(self.wal)]
        self.svc.engine.submit(self.root/"src", wait=True)
        self.uri = next(n["uri"] for n in self.ws.nodes()["data"]["items"] if n["name"] == self.db.name)

    def call(self, method, **args):
        return self.svc.call("sql."+method, dict(uri=self.uri, **args))["data"]

    def test_s4_selected_commit_reused_across_readers(self):
        self.load()
        commits = self.call("commits")
        self.assertEqual([s["commit_index"] for s in commits["items"]], [0, 1, 2, 3, 4])
        self.assertTrue(all(s["selectable"] for s in commits["items"]))
        self.assertEqual(self.call("schema")["items"], ["changes", "messages_v2"])
        snapshots = []
        for index, count, cents, text in [(0, 0, 0, ""), (1, 1, 130, "初稿"), (2, 2, 400, "初稿"),
                                           (3, 2, 395, "修改版"), (4, 1, 125, "修改版")]:
            snapshot = self.call("snapshot", commit=index)
            snapshots.append(snapshot)
            self.assertEqual(snapshot["commit_index"], index)
            self.assertEqual(snapshot["current"], index == 4)
            node = self.ws.node(snapshot["data_uri"])
            self.assertEqual((node["area"], node["source"], node["kind"]), ("derived", self.uri, "sqlite"))
            path = self.ws.resolve(node["uri"])
            self.assertEqual(digest(path), node["sha256"])
            proof = json.loads(path.with_name(path.name+".provenance.json").read_bytes())
            self.assertEqual(proof["details"]["commit_index"], index)
            self.assertEqual(proof["details"]["inputs"][1]["sha256"], digest(self.wal))
            native = table_page(path, "messages_v2")
            self.assertEqual(len(native["rows"]), count)
            if count:
                self.assertEqual(native["rows"][0][2], text)
            data = self.call("query", sql="SELECT COUNT(*) FROM messages_v2", commit=index)
            self.assertEqual(data["rows"], [[count]])
            self.assertEqual(data["snapshot"]["commit_index"], index)
            self.assertEqual(self.call("finance", table="messages_v2", column="cents", commit=index)["net_cents"],
                             str(cents))
            self.assertEqual(self.call("snapshot", commit=index)["data_uri"], snapshot["data_uri"])
        self.assertEqual(self.call("snapshot")["data_uri"], snapshots[-1]["data_uri"])
        self.assertEqual([identity(self.db), identity(self.wal)], self.before)
        self.assertEqual(len({s["data_uri"] for s in snapshots}), 5)
        for invalid in (-1, 5, True):
            with self.assertRaises(Fault):
                self.call("snapshot", commit=invalid)

    def test_locate_uses_row_page_instead_of_closing_frame(self):
        self.load()
        for index, text in ((1, "初稿"), (2, "初稿"), (3, "修改版"), (4, "修改版")):
            page = self.call("locate", table="messages_v2", line=1, commit=index)
            self.assertEqual(page["rowid"], 17)
            self.assertEqual(page["key"], {"mid": 17})
            phys = page["items"][0]
            self.assertEqual(phys["kind"], "cell")
            self.assertEqual(phys["page"], 2)
            self.assertNotEqual(phys["page"], page["commit_page"])
            self.assertLess(phys["frame"], page["commit_frame"])
            self.assertEqual(self.ws.resolve(phys["uri"]), self.wal)
            start, end = phys["byte_range"]
            self.assertIn(text.encode(), self.wal.read_bytes()[start:end])
        rows = list(pages(self.svc, "mobile.messages", {"include_history": True}))
        history = {row["body_text"]: (row["locator"]["row_commit"], row["locator"]["line"])
                   for row in rows if row["version_tag"] != "current"}
        self.assertEqual(history, {"初稿": (2, 1), "保留": (3, 2)})
        for bad in (0, -1, 2):
            with self.assertRaises(Fault):
                self.call("locate", table="messages_v2", line=bad, commit=4)

    def test_historical_proof_and_late_sidecar(self):
        self.load()
        item = self.call("snapshot", commit=1)
        answer = dict(qid="Q1", uri=self.uri, value="初稿", table="messages_v2", line=1,
                      command="sql.snapshot --commit 1", evidence={"kind": "cell", "column": "body", "commit": 1})
        self.svc.call("questions.import", {"text": "Q1 第一版消息"})
        proof = self.svc.call("answer.submit", answer)["data"]
        self.assertTrue(proof["accepted"])
        self.assertEqual(proof["verification"]["level"], "SOURCE_MATCH")
        invalid = dict(answer, evidence=dict(answer["evidence"], commit=4))
        with self.assertRaises(Fault):
            self.svc.call("answer.submit", invalid)
        side = self.db.with_name(self.db.name+"-journal")
        side.write_bytes(b"journal")
        self.svc.engine.submit(side, wait=True)
        with self.assertRaises(Fault):
            self.ws.resolve(item["data_uri"])
        self.assertEqual(self.svc.call("questions.list")["data"]["items"][0]["state"], "STALE")
        with self.assertRaises(Fault):
            self.call("snapshot")

    def test_partial_wal_never_promoted_to_current(self):
        self.wal.write_bytes(self.wal.read_bytes()[:-32])
        self.load()
        for method, params in (("schema", {}), ("snapshot", {}), ("query", {"sql": "SELECT count(*) FROM changes"})):
            with self.assertRaises(Fault):
                self.call(method, **params)
        prefix = self.call("snapshot", commit=2)
        self.assertFalse(prefix["current"])
        self.assertTrue(prefix["partial"])
        self.assertEqual(self.call("commits")["verified_commits"], 3)
        self.assertEqual([identity(self.db), identity(self.wal)], self.before)

    def test_btree_signed_rowids_overflow_and_without_rowid(self):
        other = self.root/"many.sqlite"
        with closing(sqlite3.connect(other)) as db, db:
            db.executescript("PRAGMA page_size=512; CREATE TABLE t(id INTEGER PRIMARY KEY,v);"
                             "CREATE TABLE w(k TEXT PRIMARY KEY,v) WITHOUT ROWID; INSERT INTO w VALUES('A',44);")
            db.executemany("INSERT INTO t VALUES(?,?)", [(i, "文"*700 if i == -8 else "X"*40) for i in range(-80, 500)])
        original = identity(other)
        self.svc.engine.submit(other, wait=True)
        self.uri = self.ws.nodes()["data"]["items"][0]["uri"]
        page = self.call("locate", table="t", line=73)
        self.assertEqual(page["rowid"], -8)
        self.assertGreater(len(page["items"]), 3)
        self.assertTrue(all(r["uri"] == self.uri and r.get("frame") is None for r in page["items"]))
        self.assertEqual({r["kind"] for r in page["items"]}, {"cell", "overflow"})
        self.assertEqual(self.call("locate", table="w", line=1)["key"], {"k": "A"})
        self.assertEqual(self.call("snapshot")["data_uri"], self.uri)
        self.assertEqual(identity(other), original)
