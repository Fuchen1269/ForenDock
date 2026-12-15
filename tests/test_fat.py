"""Tiny synthetic disks exercise the ordinary import and explicit member paths."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from forendock.cli import parse
from forendock.native import fat
from forendock.project_hub import ProjectHub
from forendock.protocol import Fault
from forendock.workspace import digest, fingerprint
from scripts.fixture_disks import REPORT, TITLE, fat_image


class DiskTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.hub = ProjectHub(self.root/"cases", watch=False)
        self.addCleanup(self.hub.close)
        self.service = self.hub.services[self.hub.active]
        self.ws = self.service.ws
        self.source = self.root/"volume.raw"

    def ingest(self, **kwargs):
        self.source.write_bytes(fat_image(**kwargs))
        stamp = fingerprint(self.source.stat())
        job = self.service.engine.submit(self.source, wait=True)["data"]
        self.assertEqual(job["state"], "SUCCEEDED", job)
        self.assertEqual(fingerprint(self.source.stat()), stamp)
        self.uri = self.ws.nodes(area="raw_evidence")["data"]["items"][0]["uri"]
        return job

    def facts(self, kind, uri=None):
        return self.hub.call("analysis.search", {"uri": uri or self.uri, "kind": kind})["data"]["items"]

    def report(self):
        return next(f for f in self.facts("disk_entry") if f["data"]["path"].endswith(TITLE))

    def extract(self, offset):
        return self.hub.call("disk.extract", {"uri": self.uri, "offset": offset, "wait": True})["data"]

    def test_fragmented_file_identity_and_downstream(self):
        self.assertEqual(self.ingest()["warnings"], 0)
        volume, = self.facts("filesystem")
        self.assertEqual((volume["data"]["format"], volume["offset"]), ("FAT16", 4096))
        entries = self.facts("disk_entry")
        self.assertEqual([e["data"]["path"] for e in entries],
                         ["p1/CASE", "p1/CASE/"+TITLE, "p1/CASE/NOFILE.TXT"])
        self.assertTrue(entries[0]["data"]["directory"])
        file = entries[1]
        self.assertEqual(file["data"]["short_name"], "REPORT~1.CSV")
        self.assertEqual(self.ws.resolve(entries[2]["data"]["derived"]).read_bytes(), b"")
        node = self.ws.node(file["data"]["derived"])
        dest = self.ws.resolve(node["uri"])
        self.assertEqual((node["relative"], node["source"], dest.read_bytes()), ("p1/CASE/"+TITLE, self.uri, REPORT))
        proof = json.loads(dest.with_name(dest.name+".provenance.json").read_bytes())
        self.assertEqual((proof["source"], proof["source_sha256"], proof["sha256"]),
                         (self.uri, digest(self.source), hashlib.sha256(REPORT).hexdigest()))
        details = proof["details"]
        self.assertEqual((details["operation"], details["offset"]), ("fat-member", file["offset"]))
        self.assertEqual(len(details["extents"]), 2)
        image = self.source.read_bytes()
        self.assertEqual(image[file["offset"]:file["offset"]+11], b"REPORT~1CSV")
        self.assertEqual(b"".join(image[a:a+n] for a, n in details["extents"]), REPORT)
        ledger, = self.facts("ledger", node["uri"])
        self.assertEqual((ledger["data"]["included"], ledger["data"]["net"]), (24, "30.00"))
        self.assertEqual(self.service.engine.submit(self.source, wait=True)["data"]["cached"], 1)
        self.assertEqual(self.extract(file["offset"])["cached"], 1)
        self.assertEqual(len(self.ws.nodes(area="derived")["data"]["items"]), 2)

    def test_outer_cache_checks_nested_provenance(self):
        document = json.dumps([{"id": "row", "text": "x"*600}]).encode()
        with patch("scripts.fixture_disks.TITLE", "docstore.json"), patch("scripts.fixture_disks.REPORT", document):
            self.assertEqual(self.ingest()["warnings"], 0)
        member = self.facts("disk_entry")[1]["data"]["derived"]
        nested, = self.ws.outputs(member)
        self.assertIn(nested, self.ws.outputs(self.uri))
        self.assertEqual(self.service.engine.submit(self.source, wait=True)["data"]["cached"], 1)
        proof = Path(str(self.ws.resolve(nested))+".provenance.json")
        proof.write_bytes(b"changed")
        job = self.service.engine.submit(self.source, wait=True)["data"]
        self.assertEqual((job["cached"], job["warnings"]), (0, 1))
        self.assertEqual(proof.read_bytes(), b"changed")
        self.assertTrue(self.facts("warning", member))

    def test_explicit_member_from_verified_inventory(self):
        with patch.object(fat, "AUTO_SIZE", 64):
            self.assertEqual(self.ingest()["warnings"], 0)
            item = self.report()
            self.assertTrue(item["data"]["on_demand"])
            self.assertNotIn("derived", item["data"])
            offset = item["offset"]
            self.assertEqual(parse(["disk", "extract", self.uri, str(offset)]),
                             ("disk.extract", {"uri": self.uri, "offset": offset}))
            for invalid in [self.facts("disk_entry")[0]["offset"], offset+1, 0, self.source.stat().st_size]:
                with self.assertRaises(Fault):
                    self.extract(invalid)
            job = self.extract(offset)
            self.assertEqual((job["state"], job["origin"], job["warnings"]), ("SUCCEEDED", "disk", 0), job)
            self.assertEqual(self.ws.resolve(job["output_uri"]).read_bytes(), REPORT)
            self.assertNotIn("on_demand", self.report()["data"])
            self.assertEqual(self.report()["data"]["derived"], job["output_uri"])
            self.assertEqual(self.facts("ledger", job["output_uri"])[0]["data"]["net"], "30.00")
            self.assertEqual(self.service.engine.submit(self.source, wait=True)["data"]["cached"], 1)
            self.assertEqual(self.report()["data"]["derived"], job["output_uri"])
            self.hub.create("隔离测试")
            with self.assertRaises(Fault):
                self.extract(offset)

    def test_gpt_fat32_and_bare_fat16(self):
        self.assertEqual(self.ingest(wide=True, gpt=True)["warnings"], 0)
        self.assertEqual(self.facts("disk")[0]["data"]["scheme"], "GPT")
        self.assertEqual(self.facts("filesystem")[0]["data"]["format"], "FAT32")
        self.assertEqual(self.ws.resolve(self.report()["data"]["derived"]).read_bytes(), REPORT)
        self.assertEqual(self.ingest(bare=True)["warnings"], 0)
        self.assertEqual(self.report()["data"]["path"], "p0/CASE/"+TITLE)

    def test_bad_lfn_checksum_uses_short_alias(self):
        self.assertEqual(self.ingest(flaw="checksum")["warnings"], 0)
        file = self.facts("disk_entry")[1]["data"]
        self.assertTrue(file["invalid_long_name"])
        self.assertEqual(file["path"], "p1/CASE/REPORT~1.CSV")
        self.assertEqual(self.ws.resolve(file["derived"]).read_bytes(), REPORT)

    def test_corrupt_structures_never_publish_members(self):
        for flaw in ("gpt", "geometry", "cycle", "short", "outside", "directory", "path"):
            with self.subTest(flaw=flaw):
                job = self.ingest(gpt=flaw=="gpt", flaw=flaw)
                self.assertEqual(job["warnings"], 1)
                self.assertTrue(self.facts("warning"))
                self.assertFalse(self.facts("disk_entry"))
                self.assertEqual(self.ws.nodes(area="derived")["data"]["items"], [])

    def test_budgets_cancellation_and_changed_input(self):
        self.source.write_bytes(fat_image())
        node = self.ws.register(self.source, kind="raw")
        for field, limit in (("MAX_CLUSTERS", 1), ("MAX_ENTRIES", 1), ("MAX_DIR_BYTES", 1024), ("MAX_DEPTH", 0)):
            with self.subTest(field=field), patch.object(fat, field, limit), self.assertRaises(Fault):
                fat.scan(self.ws, node, lambda: None)
        with self.assertRaisesRegex(Fault, "SHA-256"):
            fat.scan(self.ws, dict(node, sha256="a"*64), lambda: None)
        def stop():
            raise InterruptedError
        with self.assertRaises(InterruptedError):
            fat.scan(self.ws, node, stop)
        self.source.write_bytes(fat_image(bare=True))
        with self.assertRaises(Fault):
            fat.scan(self.ws, node, lambda: None)
        self.assertFalse(self.ws.nodes(area="derived")["data"]["items"])
