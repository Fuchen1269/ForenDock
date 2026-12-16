"""The explicit ZIP operation publishes only verified, bounded case members."""
import hashlib
import io
import json
import stat
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from forendock.cli import parse
from forendock.mcp import catalogue
from forendock.native.archives import zip_members
from forendock.native.members import Member, publish
from forendock.project_hub import ProjectHub
from forendock.protocol import Fault, encode
from forendock.workspace import digest
from scripts.gen_fixtures import DEMO_ZIP_PASSWORD, SEALED
from tests.test_archives import zipped


class ArchiveIngest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.hub = ProjectHub(self.root/"cases", watch=False)
        self.addCleanup(self.hub.close)
        self.service = self.hub.services[self.hub.active]
        self.ws = self.service.ws
        self.source = self.root/"sealed.zip"
        self.source.write_bytes(SEALED)
        job = self.service.engine.submit(self.source, wait=True)["data"]
        self.assertEqual((job["state"], job["warnings"]), ("SUCCEEDED", 0))
        self.review, = self.service.board.reviews()["data"]["items"]
        self.uri = self.review["uri"]

    def unlock(self, password=DEMO_ZIP_PASSWORD):
        return self.hub.call("archive.unlock", {"uri": self.uri, "password": password, "wait": True})["data"]

    def test_single_zip_member_index_and_no_persisted_input(self):
        self.service.board.update(self.review["id"], "pending", "账单待核算")
        job = self.unlock()
        self.assertEqual((job["state"], job["done"], job["warnings"]), ("SUCCEEDED", 1, 0))
        child = self.ws.node(job["output_uri"])
        self.assertEqual((child["name"], child["source"], child["area"]), ("ledger.csv", self.uri, "derived"))
        output = self.ws.resolve(child["uri"])
        self.assertTrue(output.is_relative_to(self.ws.derived))
        proof = json.loads(output.with_name(output.name+".provenance.json").read_bytes())
        self.assertEqual((proof["source"], proof["source_sha256"], proof["sha256"]),
                         (self.uri, hashlib.sha256(SEALED).hexdigest(), digest(output)))
        self.assertEqual(proof["details"]["operation"], "zip-member")
        self.assertEqual(proof["details"]["member"], "ledger.csv")
        fact, = self.hub.call("analysis.search", {"kind": "ledger", "uri": child["uri"]})["data"]["items"]
        self.assertEqual((fact["data"]["rows"], fact["data"]["included"], fact["data"]["net"]), (4, 3, "101.25"))
        marked, = self.service.board.reviews()["data"]["items"]
        self.assertEqual((marked["status"], marked["extracted"], marked["note"]), ("reviewed", 1, "账单待核算"))
        again = self.unlock()
        self.assertEqual((again["cached"], again["output_uri"]), (1, child["uri"]))
        self.assertEqual(len(self.ws.nodes(area="derived")["data"]["items"]), 1)
        self.assertEqual(self.source.read_bytes(), SEALED)
        with self.assertRaises(Fault):
            self.service.engine.retry(job["id"])
        self.assertNotIn(DEMO_ZIP_PASSWORD, str(self.ws.poll()))
        for file in self.ws.root.rglob("*"):
            if file.is_file():
                self.assertNotIn(DEMO_ZIP_PASSWORD.encode(), file.read_bytes(), file.name)

    def test_bad_input_and_source_change_publish_nothing(self):
        failed = self.unlock("not-the-input")
        self.assertEqual(failed["state"], "FAILED")
        self.assertNotIn("not-the-input", str(failed))
        self.assertEqual(self.service.board.reviews()["data"]["items"][0]["status"], "pending")
        for invalid in ("", "A"*513):
            with self.assertRaises(Fault):
                self.unlock(invalid)
        def replaced(*args):
            self.source.write_bytes(SEALED+b"changed")
            return []
        with patch("forendock.engine.zip_members", side_effect=replaced):
            self.assertEqual(self.unlock()["state"], "FAILED")
        self.assertEqual(self.ws.nodes(area="derived")["data"]["items"], [])
        self.assertFalse(list(self.ws.derived.rglob("ledger.csv")))

    def test_one_case_only_and_no_argv_or_agent_password(self):
        self.assertEqual(parse(["unlock", self.uri]), ("archive.unlock", {"uri": self.uri}))
        self.assertEqual(self.service.agents.command("fdock archive unlock "+self.uri)["data"]["params"],
                         {"uri": self.uri})
        for args in (["--password", "unused"], ["unused"]):
            with self.assertRaises(Fault):
                parse(["archive", "unlock", self.uri, *args])
        for scoped in (False, True):
            tool, actions = catalogue(scoped)["fdock_archive"]
            self.assertEqual(actions, {"extract": "archive.extract"})
            self.assertNotIn("password", tool["inputSchema"]["properties"])
            self.assertNotIn("unlock", tool["inputSchema"]["properties"]["action"]["enum"])
        self.service.board.add("已取得文档说明", tag="key")
        self.assertFalse(self.service.engine.busy)
        self.assertEqual(self.ws.nodes(area="derived")["data"]["items"], [])
        clue = self.service.board.add(DEMO_ZIP_PASSWORD, tag="密码")["data"]
        self.assertEqual(len(clue["unlocked_jobs"]), 1)
        derived, = self.ws.nodes(area="derived")["data"]["items"]
        self.assertEqual(derived["name"], "ledger.csv")
        fact, = self.hub.call("analysis.search", {"kind": "ledger", "uri": derived["uri"]})["data"]["items"]
        self.assertEqual(fact["data"]["net"], "101.25")
        old = self.hub.active
        self.hub.create("另一案")
        with self.assertRaises(Fault):
            self.unlock()
        with self.assertRaises(Fault):
            self.hub.call("archive.unlock", {"uri": self.uri, "password": "fixture"}, project=old)

    def test_directory_limits_and_crc(self):
        link = zipfile.ZipInfo("link")
        link.external_attr = stat.S_IFLNK << 16
        bad = bytearray(SEALED)
        bad[65] ^= 0x10
        mismatched = bytearray(SEALED)
        struct.pack_into("<H", mismatched, len(mismatched)-12, 0)
        for content in [bad, mismatched, SEALED[:-4], zipped([("../note", "no")]),
                        zipped([("huge", bytes(500000))]), zipped([(link, "elsewhere")]),
                        zipped([("plain", "file")]), zipped([(str(i), "x") for i in range(129)])]:
            with self.assertRaises(Fault):
                zip_members(io.BytesIO(content), DEMO_ZIP_PASSWORD, lambda: None)

    def test_cancelled_batch_only_removes_files_created_by_that_batch(self):
        node = self.ws.node(self.uri)
        members = [Member(f"{letter}.txt", letter.encode(), {}) for letter in "abc"]
        first, = publish(self.ws, node, "fixture", members[:1], lambda: None)
        before = {p: (p.stat().st_ino, p.read_bytes()) for p in self.ws.derived.rglob("*") if p.is_file()}
        events = self.ws.poll()
        for limit in (3, 4):
            ticks = 0

            def interrupt():
                nonlocal ticks
                ticks += 1
                if ticks == limit:
                    raise InterruptedError

            with self.subTest(limit=limit), self.assertRaises(InterruptedError):
                publish(self.ws, node, "fixture", members, interrupt)
            self.assertEqual(self.ws.outputs(self.uri), [first["uri"]])
            self.assertEqual(self.ws.poll(), events)
            self.assertEqual(before, {p: (p.stat().st_ino, p.read_bytes())
                                      for p in self.ws.derived.rglob("*") if p.is_file()})
        self.assertEqual(len(publish(self.ws, node, "fixture", members, lambda: None)), 3)

    def test_failed_registration_and_external_replacement(self):
        node = self.ws.node(self.uri)
        members = [Member("x.txt", b"new", {})]
        with patch.object(self.ws, "register", side_effect=OSError("failed")), self.assertRaises(OSError):
            publish(self.ws, node, "fixture", members, lambda: None)
        self.assertFalse([p for p in self.ws.derived.rglob("*") if p.is_file()])
        self.assertEqual(self.ws.outputs(self.uri), [])

        def interrupt():
            if path := next(self.ws.derived.rglob("x.txt"), None):
                other = self.root/"separate.txt"
                other.write_bytes(b"unrelated")
                other.replace(path)
                raise InterruptedError

        with self.assertRaises(InterruptedError):
            publish(self.ws, node, "fixture", members, interrupt)
        new, = [p for p in self.ws.derived.rglob("*") if p.is_file()]
        self.assertEqual(new.read_bytes(), b"unrelated")
        with self.assertRaises(Fault):
            publish(self.ws, node, "fixture", members, lambda: None)
        self.assertEqual(new.read_bytes(), b"unrelated")
        self.assertEqual(self.ws.outputs(self.uri), [])

    def test_changed_proof_and_identical_replacement_rejected(self):
        node = self.ws.node(self.uri)
        for target in ("proof", "file"):
            with self.subTest(target=target):
                members = [Member(target+".txt", b"same", {})]
                row, = publish(self.ws, node, "fixture", members, lambda: None)
                path = Path(row["path"])
                victim = Path(str(path)+".provenance.json") if target == "proof" else path
                replacement = self.root/"new-entry"
                replacement.write_bytes(victim.read_bytes())
                replacement.replace(victim)
                with self.assertRaises(Fault):
                    self.ws.resolve(row["uri"])
                with self.assertRaises(Fault):
                    publish(self.ws, node, "fixture", members, lambda: None)

    def test_container_namespaces_and_control_plane_budget(self):
        node = self.ws.node(self.uri)
        members = [Member("a/demo.txt", b"A", {}), Member("b/demo.txt", b"B", {})]
        a, b = publish(self.ws, node, "fixture", members, lambda: None)
        self.assertNotEqual(a["uri"], b["uri"])
        for item, expected in ((a, b"A"), (b, b"B")):
            self.assertEqual(self.ws.resolve(item["uri"]).read_bytes(), expected)
        self.assertLess(len(encode(self.ws.nodes(area="derived")["data"])), 4000)
        with self.assertRaises(Fault):
            self.ws.derive(self.uri, "item", lambda f: f.write(b"x"), "text", namespace="../")
