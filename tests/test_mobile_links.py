"""G24. Scoped evidence edges. Names, equal bytes and thumbnail keys are not identities."""
from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path

from forendock.mobile.store import MobileStore
from forendock.protocol import Fault
from forendock.service import Service
from scripts.blind_collect import pages

ORIGINAL = b"synthetic image for attachment test"
DIGEST = hashlib.sha256(ORIGINAL).hexdigest()


def create(dbpath, query, values):
    dbpath.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(dbpath)) as db, db:
        db.execute("CREATE TABLE "+query)
        db.executemany("INSERT INTO "+query.split("(")[0]+" VALUES("+",".join("?"*len(values[0]))+")", values)


class ScopedLinks(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.src = root/"src"
        self.main = self.src/"phone01/data/user/10/com.tencent.mm/MicroMsg/account12"
        self.peer = self.src/"phone02/data/user/10/com.tencent.mm/MicroMsg/account12"
        create(self.main/"MicroMsg.db", "message(msgId PRIMARY KEY,talker,sender,content,imgPath,type,sha256)", [
            (1, "room@chatroom", "wx_a", "原图", "images/full.jpg", 3, DIGEST),
            (2, "room@chatroom", "wx_b", "同名", "copy.jpg", 3, None),
            (3, "room@chatroom", "wx_b", "路径缺失", "later.amr", 34, None),
            (4, "room@chatroom", "wx_b", "校验不符", "images/mismatch.jpg", 3, DIGEST),
            (5, "room@chatroom", "wx_b", "越界", "../other.jpg", 3, None),
            (6, "room@chatroom", "wx_b", "缩略", "thumbnails/face.jpg", 3, None)])
        create(self.main/"contacts.db", "rcontact(username,nickname)", [("wx_a", "小白"), ("wx_b", "小白")])
        create(self.peer/"contacts.db", "rcontact(username,nickname)", [("wx_a", "白")])
        for name, data in [("images/full.jpg", ORIGINAL), ("images/mismatch.jpg", b"wrong"),
                           ("images/copy.jpg", ORIGINAL), ("elsewhere/copy.jpg", b"other image"),
                           ("thumbnails/face.jpg", b"mini"), ("images/unused.jpg", b"loose")]:
            path = self.main/name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(data)
        (self.peer/"later.amr").write_bytes(b"other account")
        (self.main.parent/"other.jpg").write_bytes(b"outside")
        self.svc = Service(root/"case")
        self.addCleanup(self.svc.close)
        self.store = MobileStore(self.svc.ws)

    def load(self, source=None):
        job = self.svc.engine.submit(source or self.src, wait=True)["data"]
        self.assertEqual((job["state"], job["warnings"]), ("SUCCEEDED", 0), job)
        self.obs = {r["msg_id"]: r for r in self.store.observations() if r.get("msg_id") is not None}

    def links(self, **params):
        return list(pages(self.svc, "mobile.links", params))

    def decide(self, item, action, version=None):
        return self.svc.call("mobile.decide", dict(target_id=item["target_id"], action=action,
                             expected_version=self.store.version() if version is None else version,
                             reason="复核两端原始键与路径"))["data"]

    def test_attachments_and_reversible_choices(self):
        self.load()
        refs = {r["obs_id"]: r for r in self.store.attachments()}
        for mid in range(1, 7):
            self.assertIn(self.obs[mid]["obs_id"], refs)
        self.assertEqual(refs[self.obs[1]["obs_id"]]["sha256"], DIGEST)
        self.assertIsNone(refs[self.obs[4]["obs_id"]]["sha256"])
        self.assertEqual(self.svc.ws.resolve(refs[self.obs[1]["obs_id"]]["mapped_uri"]), self.main/"images/full.jpg")
        links = self.links(kind="attachment")
        groups = {i: [l for l in links if l["left"]["obs_id"] == row["obs_id"]] for i, row in self.obs.items()}
        self.assertEqual([r["status"] for r in groups[1]], ["MATCHED"])
        self.assertEqual([r["status"] for r in groups[2]], ["AMBIGUOUS"]*2)
        self.assertEqual([r["status"] for r in groups[3]], ["MISSING"])
        self.assertEqual([r["status"] for r in groups[4]], ["CONFLICT"])
        self.assertEqual([r["status"] for r in groups[5]], ["OUT_OF_SCOPE"])
        self.assertEqual(groups[6][0]["right"]["rendition"], "thumbnail")
        self.assertTrue(groups[4][0]["counterevidence"])
        self.assertIn("images/unused.jpg", [r["right"]["path"] for r in self.links(kind="orphan")])
        old = self.store.version()
        target = next(r for r in groups[2] if r["right"]["path"] == "images/copy.jpg")
        self.decide(target, "accept_link")
        with self.assertRaises(Fault):
            self.decide(target, "revert", old)
        selected, = self.links(kind="attachment", status="ACCEPTED")
        self.assertEqual(selected["target_id"], target["target_id"])
        self.assertEqual({r["msg_id"] for r in pages(self.svc, "mobile.messages", {"attachment_sha256": DIGEST})},
                         {1, 2})
        self.decide(target, "revert")
        self.assertEqual({r["msg_id"] for r in pages(self.svc, "mobile.messages", {"attachment_sha256": DIGEST})}, {1})
        self.assertEqual([r["action"] for r in self.store.decisions(target["target_id"])], ["accept_link", "revert"])
        with self.assertRaises(Fault):
            self.decide(groups[5][0], "accept_link")
        with self.assertRaises(Fault):
            self.decide(groups[4][0], "accept_link")
        self.decide(groups[1][0], "reject_link")
        self.assertFalse(list(pages(self.svc, "mobile.messages", {"attachment_sha256": DIGEST})))
        self.decide(groups[1][0], "revert")

    def test_names_and_devices(self):
        self.load()
        items = self.links(kind="identity")
        self.assertTrue(items)
        direct = next(r for r in items if r["left"]["value"] == r["right"]["value"] == "wx_a"
                      and r["left"]["device"] == r["right"]["device"])
        self.assertEqual(direct["status"], "SUPPORTED")
        self.assertEqual(direct["left"]["app_family"], "wechat")
        self.assertNotEqual(direct["left"]["source_uri"], direct["right"]["source_uri"])
        names = next(r for r in items if r["left"]["value"] != r["right"]["value"])
        self.assertEqual(names["status"], "CONFLICT")
        self.assertIn("nickname", names["basis"])
        cross = next(r for r in items if r["left"]["device"] != r["right"]["device"])
        self.assertEqual(cross["status"], "CANDIDATE")
        self.assertIn("device", cross["counterevidence"])
        self.decide(cross, "accept_link")
        self.assertEqual(len(self.links(kind="identity", status="ACCEPTED")), 1)
        self.decide(cross, "revert")
        self.assertEqual(len(self.links(kind="identity", status="ACCEPTED")), 0)
        self.assertEqual(len(list(pages(self.svc, "mobile.messages", {"layer": "primary"}))), 6)

    def test_late_file_republishes_only_local_root(self):
        self.load()
        old = {r["source_uri"]: r["run_id"] for r in self.store.runs()}
        path = self.main/"later.amr"
        path.write_bytes(b"local audio")
        version = self.store.version()
        self.load(path)
        self.assertGreater(self.store.version(), version)
        link, = self.links(kind="attachment", obs_id=self.obs[3]["obs_id"])
        self.assertEqual(link["status"], "MATCHED")
        self.assertEqual(self.svc.ws.resolve(link["right"]["source_uri"]), path)
        for current in self.store.runs():
            if current["context"]["device"] == "phone02":
                self.assertEqual(current["run_id"], old[current["source_uri"]])
        with self.assertRaises(Fault):
            self.links(expected_version=version)
        with self.assertRaises(Fault):
            self.links(kind="bad")

    def test_archive_siblings_have_their_own_paths(self):
        archive = self.src.parent/"wx.zip"
        with zipfile.ZipFile(archive, "w") as z:
            for p in self.main.rglob("*"):
                if p.is_file():
                    z.write(p, p.relative_to(self.src))
        self.load(archive)
        item, = self.links(kind="attachment", obs_id=self.obs[1]["obs_id"])
        self.assertEqual(item["right"]["sha256"], DIGEST)
        self.assertEqual(self.svc.ws.node(item["right"]["source_uri"])["source"],
                         self.svc.ws.node(self.obs[1]["source_uri"])["source"])
