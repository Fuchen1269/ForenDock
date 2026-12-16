"""Companion files often arrive separately via the watched imports directory."""
import json
import tempfile
import unittest
from pathlib import Path

from forendock.protocol import Fault
from forendock.service import Service
from scripts.gen_fixtures import OUTPUT


class IncrementalAnalysis(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s = Service(tmp.name)
        self.addCleanup(self.s.close)
        self.src = OUTPUT/"sample"
        self.folder = self.s.ws.imports

    def submit(self, path):
        doc = self.s.engine.submit(path, wait=True)["data"]
        self.assertEqual(doc["state"], "SUCCEEDED", doc)
        return doc

    def facts(self, kind):
        return self.s.engine.index.search(kind=kind)["data"]["items"]

    def test_matrix_after_log_isolated_and_replaced(self):
        log, matrix = self.folder/"drive.asc", self.folder/"lab.dbc"
        log.write_bytes((self.src/"vehicle/drive.asc").read_bytes())
        dbc = (self.src/"vehicle/lab.dbc").read_bytes()
        matrix.write_bytes(dbc)
        # Neither an unregistered sibling nor a matrix from another directory is a dependency.
        self.submit(self.src/"vehicle/lab.dbc")
        self.submit(log)
        self.assertTrue(self.facts("can_pending"))
        job = self.submit(matrix)
        self.assertEqual((job["files"], job["related"], job["dependencies"], job["layers"]), (2, 1, 1, 2))
        self.assertFalse(self.facts("can_pending"))
        self.assertEqual(self.facts("edr")[0]["data"]["signals"]["Speed"], "65.00")
        self.assertEqual(self.submit(log)["cached"], 1)
        previous = self.facts("edr")[0]["id"]
        matrix.write_bytes(dbc.replace(b"0.01,", b"0.02,"))
        self.submit(matrix)
        self.assertEqual(self.facts("edr")[0]["data"]["signals"]["Speed"], "130.00")
        self.assertNotEqual(self.facts("edr")[0]["id"], previous)
        matrix.write_bytes(dbc)
        self.submit(matrix)
        self.assertEqual(self.facts("edr")[0]["data"]["signals"]["Speed"], "65.00")
        second = self.folder/"second.dbc"
        second.write_bytes(dbc)
        self.submit(second)
        self.assertTrue(self.facts("can_pending"))
        self.assertFalse(self.facts("edr"))
        self.assertEqual(self.s.ws.nodes(area="derived")["data"]["items"], [])
        timed = json.loads(self.s.ws.db.execute(
            "SELECT body FROM events WHERE kind='JOB_PROGRESS' ORDER BY seq DESC LIMIT 1").fetchone()[0])
        self.assertIn("publish", timed["stages"])

    def test_late_ios_payload_and_replacement(self):
        root = self.src/"mobile/ios"
        manifest = self.folder/"Manifest.db"
        manifest.write_bytes((root/manifest.name).read_bytes())
        self.submit(manifest)
        info = self.facts("ios_file")[0]["data"]
        self.assertIsNone(info["mapped_uri"])
        payload = self.folder/info["file_id"][:2]/info["file_id"]
        payload.parent.mkdir()
        payload.write_bytes(b"A17")
        self.assertEqual(self.submit(payload)["related"], 1)
        uri = self.facts("ios_file")[0]["data"]["mapped_uri"]
        previous = self.facts("ios_file")[0]["data"]["logical_uri"]
        self.assertEqual(self.s.ws.resolve(previous).read_bytes(), b"A17")
        self.assertEqual(self.s.ws.resolve(uri), payload)
        payload.write_bytes(b"B24")
        self.submit(payload)
        self.assertNotEqual(self.facts("ios_file")[0]["data"]["mapped_uri"], uri)
        with self.assertRaises(Fault):
            self.s.ws.resolve(uri)
        self.assertEqual(self.s.ws.node(uri)["is_current"], 0)
        with self.assertRaises(Fault):
            self.s.ws.resolve(previous)
        current = self.facts("ios_file")[0]["data"]["logical_uri"]
        self.assertNotEqual(previous, current)
        self.assertEqual(self.s.ws.resolve(current).read_bytes(), b"B24")
        self.assertEqual(self.s.ws.status()["data"]["counts"], {"raw_evidence": 2, "derived": 1})
        self.assertEqual(len(self.s.engine.index.manifest()["data"]["items"]), 3)
        self.assertEqual(len(json.loads(self.s.engine.index.path.read_bytes())["items"]), 3)
        self.assertEqual(len(self.s.ws.nodes()["data"]["items"]), 3)
        self.assertEqual(len(self.facts("signature")), 3)

    def test_sidecar_appears_after_cache_and_disappears(self):
        db = self.folder/"ledger.sqlite"
        db.write_bytes((self.src/db.name).read_bytes())
        self.submit(db)
        self.assertEqual(self.submit(db)["cached"], 1)
        wal = self.folder/"ledger.sqlite-wal"
        wal.write_bytes(b"incomplete")
        self.assertEqual(self.submit(db)["warnings"], 1)
        self.assertFalse(self.facts("database"))
        self.assertIn("WAL", self.facts("warning")[0]["data"]["message"])
        self.assertEqual(self.submit(wal)["related"], 1)
        wal.write_bytes(b"")
        self.assertEqual(self.submit(wal)["warnings"], 0)
        self.assertFalse(self.facts("warning"))
        self.assertIn("transfers", self.facts("database")[0]["data"]["tables"])

    def test_derived_history_and_timezone(self):
        db = self.folder/"settings.abx"
        db.write_bytes((self.src/db.name).read_bytes())
        self.submit(db)
        child = self.s.ws.nodes(area="derived")["data"]["items"][0]
        db.write_bytes(b"ordinary unrelated data")
        self.submit(db)
        with self.assertRaises(Fault):
            self.s.ws.resolve(child["uri"])
        self.assertEqual(self.s.ws.nodes(area="derived")["data"]["items"], [])
        self.assertTrue(Path(self.s.ws.node(child["uri"])["path"]).is_file())
        self.s.settings.update({"timezone": "UTC+05:30"})
        self.assertEqual(self.s.call("case.status")["data"]["timezone"], "UTC+05:30")
