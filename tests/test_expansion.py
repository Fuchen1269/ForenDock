"""S9. Exercise real jobs on loose bytes, containers, and dependent SQLite inputs."""
from __future__ import annotations

import gzip
import io
import json
import sqlite3
import stat
import tarfile
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path
from unittest.mock import patch

from forendock.cli import parse
from forendock.engine import Cancelled
from forendock.mcp import catalogue
from forendock.protocol import Fault
from forendock.service import Service
from forendock.workspace import digest
from scripts.blind_collect import pages
from tests.s15_cases import NAME, generate, identity

CHAT = "data/user/10/com.tencent.mm/databases/classroom"


def pack(*pairs, tar=False, compressed=True):
    buf = io.BytesIO()
    if tar:
        with tarfile.open(fileobj=buf, mode="w") as archive:
            for name, body in pairs:
                item = tarfile.TarInfo(name)
                item.size = len(body)
                archive.addfile(item, io.BytesIO(body))
    else:
        with zipfile.ZipFile(buf, "w", compression=8 if compressed else 0) as archive:
            for name, body in pairs:
                archive.writestr(name, body)
    return buf.getvalue()


class ExpansionTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.device = self.root/"device"
        self.device.mkdir()
        db = sqlite3.connect(self.root/"classroom")
        with db:
            db.executescript("""CREATE TABLE message(msgId TEXT PRIMARY KEY, talker, content, createTime);
                  INSERT INTO message VALUES('0007','wx_100','作业完成',1770000000000);""")
        db.close()
        self.body = (self.root/"classroom").read_bytes()
        self.svc = Service(self.root/"case")
        self.addCleanup(self.svc.close)
        self.ws = self.svc.ws

    def write(self, name, data):
        path = self.device/name
        path.write_bytes(data)
        return path

    def rows(self, method="mobile.messages", **params):
        return list(pages(self.svc, method, params))

    def run_job(self):
        def originals():
            return {p: identity(p) for p in self.device.iterdir()}
        before = originals()
        job = self.svc.engine.submit(self.device, wait=True)["data"]
        self.assertEqual(originals(), before)
        self.assertEqual(job["state"], "SUCCEEDED", job)
        return job

    def test_seven_sources_real_bytes_nested_chain_renamed_and_cached(self):
        z, t = pack((CHAT, self.body)), pack((CHAT, self.body), tar=True)
        for name, data in (("original.db", self.body), ("renamed", self.body), ("archive.zip", z),
                           ("nested", pack(("unknown", z))), ("set", t), ("backup", gzip.compress(t, mtime=0)),
                           ("one.gz", gzip.compress(self.body, mtime=0))):
            self.write(name, data)
        self.assertEqual(self.run_job()["warnings"], 0)
        rows = self.rows(view="raw_only", text="作业完成")
        self.assertEqual(len(rows), 7)
        depths = {}
        for row in rows:
            self.assertEqual((row["msg_id"], row["body_text"]), ("0007", "作业完成"))
            depth, node = 0, self.ws.node(row["source_uri"])
            self.assertEqual(node["sha256"], digest(self.root/"classroom"))
            while node["source"]:
                parent = self.ws.node(node["source"])
                path = self.ws.resolve(node["uri"])
                proof = json.loads(Path(str(path)+".provenance.json").read_text())
                self.assertEqual((proof["source"], proof["source_sha256"], proof["sha256"]),
                                 (parent["uri"], parent["sha256"], digest(path)))
                self.assertEqual(proof["details"]["member"], node["relative"])
                self.assertEqual(proof["details"]["entry"], 1)
                self.assertEqual(proof["details"]["bytes"], node["size"])
                node, depth = parent, depth+1
            depths[node["name"]] = depth
        self.assertEqual(depths, {"original.db": 0, "renamed": 0, "archive.zip": 1, "nested": 2,
                                  "set": 1, "backup": 2, "one.gz": 1})
        catalog = self.rows("analysis.coverage", level="archive_member")
        self.assertEqual(len(catalog), 7)
        self.assertTrue(all(r["child_uri"] and r["read"] == r["size"] for r in catalog))
        self.assertEqual(self.run_job()["cached"], 7)
        self.assertEqual(self.rows(view="raw_only", text="作业完成"), rows)
        (self.device/"nested").write_bytes(b"changed")
        self.assertEqual(len(self.rows(view="raw_only", text="作业完成")), 6)

    def test_companions_are_registered_before_mobile_publication(self):
        generate(self.root/"wal")
        main = self.root/"wal"/"01-wal"/NAME
        side = Path(str(main)+"-wal").read_bytes()
        for order, inputs in enumerate([((NAME, main.read_bytes()), (NAME+"-wal", side)),
                                        ((NAME+"-wal", side), (NAME, main.read_bytes()))]):
            self.write(str(order), pack(*inputs))
        self.assertEqual(self.run_job()["warnings"], 0)
        self.assertEqual([r["body_text"] for r in self.rows(view="raw_only")], ["updated", "updated"])
        self.assertEqual(len(self.rows("mobile.inventory", scope="runs")), 2)

    def test_bad_path_duplicate_name_symlink_crc_and_incomplete_volume(self):
        link = zipfile.ZipInfo("shortcut")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            z = pack(("../escape", b"outside"), (link, b"/no"), ("x", b"one"), ("x", b"two"),
                     ("bad", b"checksum"), (CHAT, self.body), compressed=False)
        self.write("damaged", z.replace(b"checksum", b"Checksum"))
        self.write("incomplete", z[:-9])
        self.write("vol", z[:-18]+b"\1\0"+z[-16:])
        self.run_job()
        rows = self.rows("analysis.coverage", level="archive_member")
        self.assertEqual(len(rows), 6)
        self.assertEqual([r["state"] for r in rows[:5]], ["REVIEW"]*4 + ["FAILED"])
        self.assertEqual({self.ws.resolve(r["child_uri"]).read_bytes() for r in rows[2:4]}, {b"one", b"two"})
        self.assertNotIn("child_uri", rows[4])
        self.assertFalse((self.root/"escape").exists())
        self.assertEqual(self.rows()[0]["body_text"], "作业完成")
        errors = {r["relative"]: r["reason"] for r in self.rows("analysis.coverage", level="file")}
        self.assertIn("分卷", errors["vol"])
        self.assertIn("目录", errors["incomplete"])
        self.assertIsNone(self.svc.call("analysis.coverage", {"level": "archive_member"})["data"]["total"])

    def test_expansion_cap_manual_continuation_and_unsupported_compression(self):
        self.write("budget", pack(("small", b"123"), (CHAT, self.body), ("bomb", bytes(300000))))
        with patch("forendock.native.expansion.AUTO_BYTES", len(self.body)):
            self.run_job()
        rows = self.rows("analysis.coverage", level="archive_member")
        self.assertEqual(rows[1]["state"], "PARTIAL")
        self.assertEqual(rows[2]["state"], "REVIEW")
        self.assertFalse(self.rows())
        uri = rows[1]["source_uri"]
        self.assertEqual(parse(["archive", "extract", uri, "--entry", "2"]),
                         ("archive.extract", {"uri": uri, "entry": 2}))
        for scoped in (True, False):
            self.assertEqual(catalogue(scoped)["fdock_archive"][1], {"extract": "archive.extract"})
        with self.assertRaises(Fault):
            self.svc.call("archive.extract", {"uri": uri, "entry": 3})
        job = self.svc.call("archive.extract", {"uri": uri, "entry": 2, "wait": True})["data"]
        self.assertEqual(job["state"], "SUCCEEDED", job)
        self.assertEqual(self.rows()[0]["body_text"], "作业完成")
        member = self.rows("analysis.coverage", level="archive_member")[1]
        self.assertEqual(member["child_uri"], job["output_uri"])
        self.assertTrue(self.ws.resolve(member["child_uri"]).is_file())

    def test_malformed_inert_program_members_preserve_errors_and_other_observations(self):
        old_dex = b"dex\n035\x00" + bytes(104) + b"https://billing.example.test/v1\0"
        old_elf = b"\x7fELF\x02\x01" + bytes(32) + b"192.0.2.12\0"
        self.write("lesson.apk", pack(("classes.dex", old_dex), ("lib/arm64-v8a/libdemo.so", old_elf),
                                      (CHAT, self.body)))
        self.assertEqual(self.run_job()["warnings"], 1)
        rows = self.rows("analysis.coverage", level="archive_member")
        self.assertEqual([r["state"] for r in rows[:2]], ["FAILED", "FAILED"])
        self.assertIn("DEX", rows[0]["reason"])
        self.assertIn("越界", rows[1]["reason"])
        self.assertEqual(self.rows()[0]["body_text"], "作业完成")

    def test_bad_wal_and_journal_do_not_fall_back_to_the_primary(self):
        generate(self.root/"inputs")
        main = self.root/"inputs"/"01-wal"/NAME
        wal = Path(str(main)+"-wal").read_bytes()
        z = pack((NAME, main.read_bytes()), (NAME+"-wal", wal), compressed=False)
        self.write("badcrc", z.replace(wal, wal[:16]+bytes([wal[16] ^ 1])+wal[17:]))
        self.write("ambiguous", pack((NAME, main.read_bytes()), (NAME+"-journal", b"nonempty")))
        self.run_job()
        self.assertFalse(self.rows())
        states = {r["state"] for r in self.rows("analysis.coverage", level="database")}
        self.assertEqual(states, {"REVIEW", "FAILED"})

    def test_partial_depth_and_cancel_during_expansion(self):
        body = self.body
        for n in range(4):
            body = pack((str(n), body))
        self.write("deep", body)
        with patch("forendock.native.expansion.MAX_DEPTH", 2):
            self.run_job()
        entries = self.rows("analysis.coverage", level="archive_member")
        self.assertEqual(len(entries), 3)
        self.assertEqual(entries[-1]["state"], "PARTIAL")
        self.assertIn("深度", entries[-1]["reason"])
        path = self.write("stopped", pack(("one", self.body), ("two", self.body)))
        original = self.ws.derive
        def interrupt(*args, **kwargs):
            original(*args, **kwargs)
            raise Cancelled
        with patch.object(self.ws, "derive", side_effect=interrupt):
            job = self.svc.engine.submit(path, wait=True)["data"]
        self.assertEqual(job["state"], "CANCELLED")
        self.assertFalse(self.rows())
        self.assertFalse(any(p.name in ("one", "two") for p in self.ws.derived.rglob("*")))
