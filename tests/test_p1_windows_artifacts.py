"""Dispatch 06. Byte-built Windows traces, case-local relations and bounded RPCs."""
import hashlib
import json
import struct

from forendock.analyzers.computer import link_data
from forendock.evidence import companions
from forendock.native import windows_artifacts as wa
from forendock.protocol import BUDGET, Fault, encode
from forendock.timeline import Timeline
from scripts.fixture_tracks import archive
from scripts.fixture_windows_artifacts import EXE, GUID1, GUID4, ORIGINAL, PATH, PAYLOAD, deleted, mam, samples, scca, shortcut
from scripts.gen_fixtures import enterprise_sqlite
from tests.test_host_server_p0 import CaseTests


def replace32(raw, at, value):
    return raw[:at] + struct.pack("<I", value) + raw[at+4:]


class PrefetchTests(CaseTests):
    def test_versions_hash_slots_volumes_timeline_and_cache(self):
        for version in (17, 23, 26, 30):
            self.write(f"v{version}/{EXE}-0AbCDe12.pf", scca(version))
        self.write("other-ffffffff.pf", mam(scca(30, variant=2)))
        self.write("crc.pf", mam(scca(30), crc=True))
        self.ingest()
        entries = self.values("prefetch_entry")
        self.assertEqual(len(entries), 6)
        self.assertEqual({e["format_version"] for e in entries if not e["compressed"]}, {17, 23, 26, 30})
        self.assertEqual(sum(e["compressed"] for e in entries), 2)
        self.assertEqual(sum(e.get("filename_hash_match") is True for e in entries), 4)
        self.assertEqual(sum(e.get("filename_hash_match") is False for e in entries), 1)
        for item in entries:
            self.assertEqual((item["run_count"], item["prefetch_hash"], item["executable_name"]), (43, "0abcde12", EXE))
            self.assertEqual(item["last_run_utc"], "2024-01-01T00:00:00.123456700Z")
            history = item["previous_runs_utc"]
            self.assertEqual(len(history), 7 if item["format_version"] >= 26 else 0)
            if history:
                self.assertEqual(history[-1], "2023-12-31T23:59:53.123456700Z")
            self.assertEqual(item["volumes"], [dict(volume_path=PATH, volume_serial_hex="12ab3405",
                                                     volume_created_utc="2023-12-31T23:59:59.123456700Z",
                                                     directory_count=1)])
            self.assertEqual(item["referenced_file_count"], 2)
            self.assertEqual(item["referenced_files"], [PATH + "\\" + EXE, PATH + r"\System32\kernel.dll"])
            self.assertEqual(item["referenced_directory_count"], 1)
            self.assertEqual(item["referenced_directories"], [PATH + r"\System32"])
        rows = self.pages("analysis.timeline", track="computer")
        self.assertEqual(len(rows), 6)
        for row in rows:
            data = row["data"]
            self.assertEqual((data["kind"], data["field"]), ("prefetch_entry", "last_run_utc"))
            self.assertEqual((data["epoch"], data["local"]), ("1704067200.1234567", "2024-01-01T08:00:00.1234567+08:00"))
        self.assertEqual(self.ingest()["cached"], 6)
        ws = self.service.ws
        ws.put("schema", "timeline", 6)
        ws.db.execute("DELETE FROM clock_events")
        Timeline(ws, self.service.settings)
        self.assertEqual(self.pages("analysis.timeline", track="computer"), rows)

    def test_multiple_blocks_full_list_proof_and_frame(self):
        paths = [PATH + r"\资料库" + f"\\{i:05}.dll" for i in range(1300)]
        raw = mam(scca(30, files=paths))
        self.assertGreater(len(raw), 2 * 65536)
        self.write("large.pf", raw)
        self.ingest()
        item, = self.values("prefetch_entry")
        self.assertLessEqual(len(encode(item)), BUDGET)
        self.assertTrue(item["referenced_files_truncated"])
        self.assertEqual(item["referenced_file_count"], len(paths))
        self.assertEqual(item["referenced_files"], paths[:len(item["referenced_files"])])
        result, = self.pages("analysis.search", kind="prefetch_entry")
        self.assertEqual(self.detail(result["id"])["data"], item)
        ws = self.service.ws
        path = ws.resolve(item["derived"])
        self.assertEqual(json.loads(path.read_bytes())["referenced_files"], paths)
        proof = json.loads(path.with_name(path.name + ".provenance.json").read_bytes())
        self.assertEqual((proof["source"], proof["source_sha256"]), (result["uri"], hashlib.sha256(raw).hexdigest()))

    def test_overlapping_matches_and_extended_lengths(self):
        # Canonical two-bit codes for a,b,c and symbol 287 (distance bits 1,
        # length 15). 00 01 10 11 1 is abc followed by a distance-3 match.
        codes = bytearray(256)
        for symbol in (97, 98, 99, 287):
            codes[symbol // 2] |= 2 << (4 * (symbol % 2))
        block = bytes(codes) + bytes.fromhex("801b0000")
        check = lambda: None
        self.assertEqual(wa._xpress(block + b"\0", 0, 21, check), b"abc" * 7)
        self.assertEqual(wa._xpress(block + b"\xff\x26\x01", 0, 300, check), b"abc" * 100)
        for malformed in (block, block + b"\xff", block + b"\xff\x01\0", block + b"\xff\xff\xff",
                          bytes(codes) + b"\0\xc0\0\0\0"):
            with self.assertRaises(Fault):
                wa._xpress(malformed, 0, 300, check)

        # One complete SCCA with 9-bit codes, a distance-1 zero run and EOF.
        raw = scca(30)
        begin = raw.index(bytes(18)) + 1
        symbols = [*raw[:begin], 270, *raw[begin+17:], 256]
        bits = "".join(f"{symbol:09b}" for symbol in symbols)
        bits += "0" * (-len(bits) % 16)
        stream = b"".join(struct.pack("<H", int(bits[i:i+16], 2)) for i in range(0, len(bits), 16))
        encoded = b"MAM\x04" + struct.pack("<I", len(raw)) + b"\x99" * 256 + stream + bytes(2)
        self.assertEqual(wa._mam(encoded, check), raw)
        with self.assertRaises(Fault):
            wa._mam(encoded[:-2], check)

    def test_damaged_streams_emit_explicit_warnings(self):
        pf = scca(30)
        crc = mam(pf, crc=True)
        volume = int.from_bytes(pf[108:112], "little")
        cases = [b"MAM\x04", mam(pf)[:-6], mam(pf)[:-2], crc[:8] + bytes(4) + crc[12:],
                 replace32(mam(pf), 4, wa.MAX_PREFETCH + 1),
                 mam(pf)[:8] + bytes(300), mam(pf)[:8] + b"\x11" * 300,
                 replace32(pf, 0, 99), pf[:-1], replace32(pf, 16, 0xd800), replace32(pf, 100, 0xffffffff),
                 replace32(pf, volume, 0xffff), replace32(pf, volume+28, 0xffff)]
        for i, malformed in enumerate(cases):
            self.write(f"bad{i}.pf", malformed)
        result = self.service.engine.submit(self.source, wait=True)["data"]
        self.assertEqual((result["state"], result["warnings"]), ("SUCCEEDED", len(cases)))
        self.assertFalse(self.pages("analysis.search", kind="prefetch_entry"))
        self.assertFalse(self.pages("analysis.timeline"))
        issues = self.pages("analysis.search", kind="warning")
        self.assertEqual(len(issues), len(cases))
        self.assertTrue(all(i["data"]["message"].startswith(("MAM", "Prefetch")) for i in issues))


class RecycleTests(CaseTests):
    def test_v1_orphan_v2_sibling_and_timeline(self):
        self.write("first/$Iabc.txt", deleted(1))
        self.write("second/$Rabc.txt", PAYLOAD)
        self.write("second/$I中文.txt", deleted(2))
        self.write("second/$R中文.txt", PAYLOAD)
        self.write("second/$Index", b"ordinary")
        self.ingest()
        self.assertEqual(len(self.values("recycle_bin_entry")), 2)
        entries = {entry["format_version"]: entry for entry in self.values("recycle_bin_entry")}
        self.assertFalse(entries[1]["payload_present"])
        self.assertNotIn("payload_uri", entries[1])
        self.assertTrue(entries[2]["payload_present"])
        self.assertEqual((entries[2]["recycle_id"], entries[2]["payload_sha256"]),
                         ("中文.txt", hashlib.sha256(PAYLOAD).hexdigest()))
        self.assertEqual(self.service.ws.resolve(entries[2]["payload_uri"]).read_bytes(), PAYLOAD)
        for entry in entries.values():
            self.assertEqual((entry["original_path"], entry["original_size"]), (ORIGINAL, len(PAYLOAD)))
            self.assertEqual(entry["deleted_utc"], "2024-01-01T00:00:00.123456700Z")
        times = self.pages("analysis.timeline", track="computer")
        self.assertEqual(len(times), 2)
        for row in times:
            self.assertEqual((row["data"]["field"], row["data"]["epoch"]), ("deleted_utc", "1704067200.1234567"))

    def test_original_file_suffix_does_not_route_index_as_workbook(self):
        self.write("$I123456.xlsx", deleted(2, r"C:\记录.xlsx"))
        self.ingest()
        entry, = self.values("recycle_bin_entry")
        self.assertEqual(entry["original_path"], r"C:\记录.xlsx")
        self.assertFalse(entry["payload_present"])

    def test_misnamed_database_payload_cannot_link_metadata_as_media(self):
        folder = "apps/com.tencent.wework/"
        files = {folder+"$Iitem.jpg": deleted(2), folder+"$Ritem.jpg": enterprise_sqlite()}
        for name, raw in files.items():
            self.write(name, raw)
        self.write("case.zip", archive(files))
        self.ingest()
        entries = self.values("recycle_bin_entry")
        self.assertEqual(len(entries), 2)
        self.assertTrue(all(item["payload_present"] for item in entries))
        self.assertEqual(len({item["payload_uri"] for item in entries}), 2)

    def test_late_import_replacement_and_answer_evidence(self):
        ws = self.service.ws
        metadata, payload = ws.imports/"$IABC.TXT", ws.imports/"$rabc.txt"
        metadata.write_bytes(deleted(2))
        payload.write_bytes(PAYLOAD)
        self.service.engine.submit(metadata, wait=True)
        before, = self.pages("analysis.search", kind="recycle_bin_entry")
        self.assertFalse(before["data"]["payload_present"])
        job = self.service.engine.submit(payload, wait=True)["data"]
        self.assertEqual((job["related"], job["dependencies"]), (1, 1))
        after, = self.pages("analysis.search", kind="recycle_bin_entry")
        self.assertNotEqual(after["id"], before["id"])
        old_uri = after["data"]["payload_uri"]
        self.assertEqual(companions(ws, ws.node(after["uri"]), after["id"]),
                         [{"role": "回收站载荷", "uri": old_uri, "sha256": hashlib.sha256(PAYLOAD).hexdigest()}])
        payload.write_bytes(b"new")
        self.service.engine.submit(payload, wait=True)
        replaced, = self.pages("analysis.search", kind="recycle_bin_entry")
        self.assertEqual(replaced["data"]["payload_sha256"], hashlib.sha256(b"new").hexdigest())
        self.assertFalse(replaced["data"]["payload_size_match"])
        with self.assertRaises(Fault):
            ws.resolve(old_uri)

    def test_zip_namespace_and_ambiguous_names(self):
        self.write("a.zip", archive({"path/$Itest": deleted(2), "path/$Rtest": PAYLOAD}))
        self.write("b.zip", archive({"path/$Itest": deleted(1)}))
        self.write("c.zip", archive({"path/$Itest": deleted(2), "path/$Rtest": PAYLOAD, "path/$RTEST": b"other"}))
        self.ingest()
        rows = self.pages("analysis.search", kind="recycle_bin_entry")
        ws = self.service.ws
        entries = {ws.node(ws.node(row["uri"])["source"])["name"]: row["data"] for row in rows}
        self.assertTrue(entries["a.zip"]["payload_present"])
        self.assertFalse(entries["b.zip"]["payload_present"])
        self.assertTrue(entries["c.zip"]["payload_ambiguous"])
        self.assertNotIn("payload_uri", entries["c.zip"])

    def test_path_bounds_and_utf16_units(self):
        long = "C:\\" + "原始目录📂" * 600
        self.write("$Ilong", deleted(2, long))
        self.ingest()
        entry, = self.values("recycle_bin_entry")
        self.assertLessEqual(len(encode(entry)), BUDGET)
        self.assertTrue(entry["original_path_truncated"])
        self.assertEqual(json.loads(self.service.ws.resolve(entry["derived"]).read_bytes())["original_path"], long)
        for raw in (deleted(1)[:-1], deleted(2)[:-1], deleted(2) + b"x", replace32(deleted(2), 24, 65536),
                    deleted(2, "a\0b"), deleted(2, ""), deleted(2)[:24]):
            with self.assertRaises(Fault):
                wa.recycle(raw, "$I123")


class ShortcutTests(CaseTests):
    def test_unicode_volume_share_tracker_environment_and_legacy_fields(self):
        for name, data in samples().items():
            self.write(name, data)
        self.ingest()
        entry, = self.values("shortcut")
        self.assertEqual((entry["drive_type"], entry["drive_type_code"], entry["drive_serial_hex"]),
                         ("DRIVE_FIXED", 3, "cafebabe"))
        self.assertEqual((entry["volume_label"], entry["network_share_name"], entry["device_name"]),
                         ("工作盘", r"\\HOST\资料", "Z:"))
        self.assertEqual((entry["relative_path"], entry["local_path"], entry["attributes"], entry["file_size"]),
                         (r"..\file.txt", r"C:\资料.txt", 32, 73))
        self.assertEqual(entry["environment_target"], r"%DOCS%\报表.txt")
        self.assertEqual((entry["machine_id"], entry["tracker_mac"]), ("LAB-HOST", "00:aa:bb:cc:dd:ee"))
        self.assertEqual([entry[k] for k in ("droid_volume_id", "droid_file_id", "birth_droid_volume_id",
                                             "birth_droid_file_id")], [GUID4, GUID1, GUID4, GUID4])
        self.assertEqual(len(self.pages("analysis.timeline", filter="演示.lnk")), 3)

    def test_ansi_birthday_and_no_non_v1_mac(self):
        item = link_data(shortcut(unicode=False, file_id=GUID4, birth_id=GUID1))
        self.assertEqual((item["volume_label"], item["network_share_name"], item["environment_target"]),
                         ("资料", r"\\HOST\share", r"%DOCS%\report.txt"))
        self.assertEqual(item["tracker_mac"], "00:aa:bb:cc:dd:ee")
        self.assertNotIn("tracker_mac", link_data(shortcut(file_id=GUID4)))
        self.assertNotIn("tracker_mac", link_data(shortcut(file_id=GUID1.replace("8899", "0899"))))

    def test_link_bounds(self):
        raw = shortcut()
        tracker = raw.index(struct.pack("<I", 0xa0000003)) - 4
        for bad in (raw[:80], replace32(raw, 88, 0xffffffff), replace32(raw, 96, len(raw)),
                    replace32(raw, 112 + 16, 0xffff), replace32(raw, tracker, 88), raw[:-9],
                    replace32(raw, tracker + 8, 90), replace32(raw, tracker + 12, 1),
                    replace32(raw, tracker, 5), replace32(raw[:76], 20, 1)):
            with self.assertRaises(Fault):
                link_data(bad)
