"""Tiny synthetic disks exercise the ordinary import and explicit member paths."""
import hashlib
import io
import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from forendock.cli import parse
from forendock.native import fat, headers
from forendock.project_hub import ProjectHub
from forendock.protocol import Fault
from forendock.workspace import digest, fingerprint
from scripts.fixture_disks import REPORT, TITLE, directory_image, extended_image, fat_image, fat12_image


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

    def ingest(self, raw=None, **kwargs):
        self.source.write_bytes(raw if raw is not None else fat_image(**kwargs))
        stamp = fingerprint(self.source.stat())
        job = self.service.engine.submit(self.source, wait=True)["data"]
        self.assertEqual(job["state"], "SUCCEEDED", job)
        self.assertEqual(fingerprint(self.source.stat()), stamp)
        self.uri = self.ws.nodes(area="raw_evidence")["data"]["items"][0]["uri"]
        return job

    def facts(self, kind, uri=None):
        items, cursor = [], 0
        while cursor is not None:
            data = self.hub.call("analysis.search", {"uri": uri or self.uri, "kind": kind, "cursor": cursor})["data"]
            items.extend(data["items"])
            cursor = data["next"]
        return items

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

    def test_fat12_packed_entry_across_cache_boundary_and_reverse_extents(self):
        self.assertEqual(self.ingest(fat12_image())["warnings"], 0)
        volume, = self.facts("filesystem")
        self.assertEqual((volume["data"]["format"], volume["data"]["clusters"]), ("FAT12", 2847))
        item = self.report()
        self.assertEqual(item["data"]["path"], "p0/"+TITLE)
        child = item["data"]["derived"]
        path = self.ws.resolve(child)
        self.assertEqual(path.read_bytes(), REPORT)
        proof = json.loads(path.with_name(path.name+".provenance.json").read_bytes())
        self.assertEqual(proof["details"]["extents"], [[2761*512, 512], [38*512, len(REPORT)-512]])
        self.assertEqual(self.facts("ledger", child)[0]["data"]["net"], "30.00")
        self.assertEqual(self.ingest(fat12_image(cycle=True))["warnings"], 1)
        self.assertFalse(self.facts("disk_entry"))

    def test_bad_lfn_checksum_uses_short_alias(self):
        self.assertEqual(self.ingest(flaw="checksum")["warnings"], 0)
        file = self.facts("disk_entry")[1]["data"]
        self.assertTrue(file["invalid_long_name"])
        self.assertEqual(file["path"], "p1/CASE/REPORT~1.CSV")
        self.assertEqual(self.ws.resolve(file["derived"]).read_bytes(), REPORT)

    def test_bare_volume_bootstrap_is_not_a_partition_table(self):
        raw = bytearray(fat_image(bare=True))
        raw[446:462] = b"DEMO FAT VOLUME!"
        self.assertEqual(headers.identify(raw[:65536], suffix=".ima").kind, "raw")
        self.assertEqual(self.ingest(raw)["warnings"], 0)
        layout = self.facts("disk")[0]["data"]
        self.assertEqual((layout["scheme"], layout["partitions"]), ("superfloppy", []))
        self.assertEqual(self.report()["data"]["path"], "p0/CASE/"+TITLE)

    def test_fragmented_long_name_and_raw_oem_alias(self):
        raw = directory_image(split=True, gbk=True)
        self.assertEqual(self.ingest(raw)["warnings"], 0)
        _, file, _, oem = (item["data"] for item in self.facts("disk_entry"))
        self.assertEqual(file["long_name_offsets"], [15328, 17920])
        self.assertEqual(file["offset"], 17952)
        self.assertEqual([raw[n] for n in file["long_name_offsets"]], [0x42, 1])
        self.assertEqual(file["path"], "p1/CASE/"+TITLE)
        self.assertEqual(self.ws.resolve(file["derived"]).read_bytes(), REPORT)
        alias = "报告".encode("gbk").ljust(8, b" ")+b"CSV"
        self.assertEqual((oem["short_name_hex"], oem["short_name_codepage"]), (alias.hex(), "cp437"))
        self.assertEqual(oem["short_name_gbk"], "报告.CSV")
        self.assertEqual(raw[oem["offset"]:oem["offset"]+11], alias)
        self.assertEqual(self.extract(file["offset"])["cached"], 1)

    def test_ebr_chain_positions_and_exact_extraction(self):
        raw = extended_image()
        self.assertEqual(self.ingest(raw)["warnings"], 0)
        layout = self.facts("disk")[0]["data"]
        self.assertEqual(layout["partitions"][0]["type"], "0x0f")
        logical = layout["logical_partitions"]
        self.assertEqual([p["index"] for p in logical], [5, 6, 7])
        self.assertEqual([p["offset"] for p in logical], [n["offset"] for n in self.facts("filesystem")])
        reports = [n["data"] for n in self.facts("disk_entry") if n["data"]["path"].endswith(TITLE)]
        self.assertEqual(len(reports), 3)
        for part, file in zip(logical, reports, strict=True):
            self.assertEqual(part["offset"], part["ebr_offset"]+4096)
            self.assertEqual(raw[part["offset"]:part["offset"]+3], b"\xeb\x58\x90")
            self.assertEqual(file["path"], f'p{part["index"]}/CASE/{TITLE}')
            self.assertEqual(raw[file["offset"]:file["offset"]+11], b"REPORT~1CSV")
            self.assertEqual(self.ws.resolve(file["derived"]).read_bytes(), REPORT)
        self.assertEqual(self.extract(reports[-1]["offset"])["cached"], 1)

    def test_ebr_rejects_link_errors_before_publishing_and_honors_cancellation(self):
        for flaw in ("cycle", "signature", "overlap", "outside", "link"):
            with self.subTest(flaw=flaw):
                self.assertEqual(self.ingest(extended_image(flaw))["warnings"], 1)
                self.assertIn("EBR", self.facts("warning")[0]["data"]["message"])
                self.assertFalse(self.facts("disk_entry"))
                self.assertFalse(self.ws.nodes(area="derived")["data"]["items"])
        raw = extended_image()
        layout = headers.disk_summary("raw", raw[:65536], b"", len(raw))
        with patch.object(fat, "MAX_PARTITIONS", 2), self.assertRaisesRegex(Fault, "EBR"):
            list(fat.partitions(io.BytesIO(raw), len(raw), layout))
        calls = 0

        def stop():
            nonlocal calls
            calls += 1
            if calls == 3:
                raise InterruptedError

        with self.assertRaises(InterruptedError):
            list(fat.partitions(io.BytesIO(raw), len(raw), layout, stop))
        self.assertNotIn("logical_partitions", layout)

    def test_ebr_metadata_waits_for_post_read_verification(self):
        raw = extended_image()
        self.source.write_bytes(raw)
        node = self.ws.register(self.source, kind="raw")
        layout = headers.disk_summary("raw", raw[:65536], b"", len(raw))
        verified = fat.verified_stream

        @contextmanager
        def fail_after_read(*args):
            with verified(*args) as stream:
                yield stream
            raise Fault("SHA-256 不一致")

        with patch.object(fat, "verified_stream", fail_after_read), self.assertRaisesRegex(Fault, "SHA-256"):
            fat.scan(self.ws, node, lambda: None, layout=layout)
        self.assertNotIn("logical_partitions", layout)
        self.assertEqual(self.ws.nodes(area="derived")["data"]["items"], [])

    def test_enumeration_limit_keeps_completed_members_only(self):
        with patch.object(fat, "MAX_ENTRIES", 2):
            self.assertEqual(self.ingest()["warnings"], 0)
            summary = self.facts("filesystem")[0]["data"]
            self.assertTrue(summary["partial"])
            self.assertIn("目录项", summary["reasons"][0])
            self.assertEqual(summary["limit_offset"], 15040)
            self.assertEqual(len(self.facts("disk_entry")), 2)
            self.assertEqual(self.ws.resolve(self.report()["data"]["derived"]).read_bytes(), REPORT)
            self.assertEqual(self.extract(self.report()["offset"])["cached"], 1)
        raw = directory_image(extra=2046)
        image = self.root/"large.raw"
        image.write_bytes(raw)
        state = fat.scan(self.ws, self.ws.register(image, kind="raw"), lambda: None)
        self.assertEqual((len(state.entries), len(state.members)), (2048, 128))
        self.assertTrue(state.partial)
        self.assertEqual(state.members[0].data, REPORT)
        stop = state.volumes[0]["limit_offset"]
        self.assertEqual(raw[stop:stop+11], b"00002045TXT")

    def test_budget_does_not_hide_damage_to_visited_chains(self):
        for flaw in ("directory", "cycle", "path"):
            with self.subTest(flaw=flaw), patch.object(fat, "MAX_ENTRIES", 2):
                self.assertEqual(self.ingest(flaw=flaw)["warnings"], 1)
                self.assertFalse(self.facts("disk_entry"))
                self.assertFalse(self.ws.nodes(area="derived")["data"]["items"])

    def test_directory_read_limit_ends_on_complete_slot_and_checks_file_chain(self):
        self.source.write_bytes(fat_image())
        node = self.ws.register(self.source, kind="raw")
        for trailing in (0, 1, 31):
            with self.subTest(trailing=trailing), patch.object(fat, "MAX_DIR_BYTES", 1024+5*32+trailing):
                state = fat.scan(self.ws, node, lambda: None)
                self.assertEqual(state.dir_bytes, 1024+5*32)
                self.assertEqual(state.volumes[0]["limit_offset"], 14976+32)
                self.assertTrue(state.partial)
                member, = state.members
                self.assertEqual(member.data, REPORT)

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
        for field, limit in (("MAX_CLUSTERS", 2), ("MAX_ENTRIES", 1), ("MAX_DIR_BYTES", 1024), ("MAX_DEPTH", 0)):
            with self.subTest(field=field), patch.object(fat, field, limit):
                state = fat.scan(self.ws, node, lambda: None)
                self.assertTrue(state.partial)
                volume, = state.volumes
                self.assertTrue(volume["partial"])
                self.assertTrue(volume["reasons"])
                self.assertGreaterEqual(volume["limit_offset"], volume["offset"])
                self.assertEqual(state.members, [])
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
