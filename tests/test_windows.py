"""REGF cell boundaries, BinXML references and case-local Windows evidence locators."""
import hashlib
import io
import json
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from forendock.analyzers.computer import windows_registry
from forendock.engine import Cancelled
from forendock.microtools import clock
from forendock.native import evtx
from forendock.native.hive import Hive
from forendock.protocol import BUDGET, Fault, encode
from forendock.service import Service
from scripts import fixture_windows as fixture


def parse_hive(raw, check=lambda: None):
    return Hive(io.BytesIO(raw), len(raw), check).parse()


def parse_log(raw, check=lambda: None):
    return evtx.parse(io.BytesIO(raw), len(raw), check)


def cancel():
    raise Cancelled()


def corrupt(raw, offset, value):
    data = bytearray(raw)
    data[offset:offset+len(value)] = value
    return data


def recheck(raw):
    chunk = bytearray(raw[fixture.BLOCK:])
    fixture.chunk_crc(chunk)
    return bytes(raw[:fixture.BLOCK]+chunk)


def partly_damaged_log():
    raw = fixture.evtx()
    header = bytearray(raw[:fixture.BLOCK])
    struct.pack_into("<Q", header, 16, 1)
    struct.pack_into("<H", header, 42, 2)
    struct.pack_into("<I", header, 124, zlib.crc32(header[:120]))
    chunk = raw[fixture.BLOCK:]
    return bytes(header+corrupt(chunk, 520, b"x")+chunk)


class HiveTests(unittest.TestCase):
    def test_all_indexes_inline_external_and_unicode(self):
        summary, rows = parse_hive(fixture.hive("SYSTEM"))
        self.assertEqual((summary["format"], summary["bins"], summary["root_cell"]), ("hive", 2, 32))
        self.assertEqual(summary["last_write"], "2024-01-01T00:00:00.123456700Z")
        props = {row["name"]: row for kind, row, _ in rows if kind == "registry_value"}
        self.assertEqual(props["ComputerName"]["value"], "FD-LAB-17")
        self.assertEqual(props["TimeZoneKeyName"]["value"], "China Standard Time")
        self.assertEqual(props["Bias"]["value"], 4294966816)
        self.assertEqual(props["Bias"]["signed_minutes"], -480)
        self.assertEqual(props["StandardStart"]["value"], [0]*8)
        raw = fixture.hive("SOFTWARE")
        _, rows = parse_hive(raw)
        values = {row["name"]: row for _, row, _ in rows}
        self.assertEqual(values["ProductName"]["value"], "Windows 11 Pro")
        self.assertEqual(values["CurrentBuild"]["value"], "22631")
        self.assertEqual(values["DisplayVersion"]["value"], "23H2")
        self.assertEqual(values["CurrentMajorVersionNumber"]["value"], 10)
        self.assertEqual(values["UBR"]["value"], 2861)
        self.assertEqual(values["蓝桥时钟"]["value"], r'"C:\Program Files\Lab Clock\Clock.exe" /tray')
        self.assertEqual(values["Setup"]["reg_type"], "REG_EXPAND_SZ")
        self.assertEqual(values["Setup"]["value"], r"%SystemRoot%\Lab\Welcome.exe")
        for _, row, _ in rows:
            key, start = row["key_offset"], row["value_offset"]
            self.assertEqual(raw[key:key+2], b"nk")
            value = raw[start:start+row["value_bytes"]]
            decoded = (int.from_bytes(value, "little") if row["reg_type"] == "REG_DWORD"
                       else value.decode("utf-16le").removesuffix("\0"))
            self.assertEqual(row["value"], decoded)
        self.assertTrue(all(raw[pos:pos+2] == b"vk" for _, _, pos in rows))
        self.assertEqual(sum(kind == "registry_run" for kind, _, _ in rows), 2)
        raw = fixture.hive("SAM")
        _, rows = parse_hive(raw)
        self.assertEqual({row["rid"]: row["username"] for _, row, _ in rows}, {1001: "林晓", 500: None})
        user, = (row for _, row, _ in rows if row["username"])
        self.assertEqual(struct.unpack_from("<I", raw, user["rid_offset"])[0], 1001)

    def test_nonstandard_root_dirty_state_and_review_pointer(self):
        tree = {"Software": {"Wow6432Node": {"Microsoft": {"Windows": {
            "CurrentVersion": {"Run": {"Viewer": r"C:\Lab\Viewer.exe /open=a.txt",
                                       "Opaque": "bad\x07cmd"}}}}}}}
        raw = bytearray(fixture.hive("Live copy", tree))
        raw[4] += 1
        fixture.checksum(raw)
        summary, rows = parse_hive(raw)
        self.assertFalse(summary["synchronized"])
        by_name = {row["name"]: (kind, row, pos) for kind, row, pos in rows}
        self.assertEqual(by_name["Viewer"][0], "registry_run")
        self.assertEqual(raw[by_name["Viewer"][2]:by_name["Viewer"][2]+2], b"vk")
        self.assertEqual(by_name["Viewer"][1]["value"], r"C:\Lab\Viewer.exe /open=a.txt")
        self.assertNotIn("review", by_name["Viewer"][1])
        self.assertTrue(by_name["Opaque"][1]["review"])
        self.assertNotIn("value", by_name["Opaque"][1])

    def test_conflicting_control_sets_have_separate_provenance(self):
        tree = {f"ControlSet{n:03d}": {"Control": {"ComputerName": {"ComputerName": {
            "ComputerName": f"WORKSTATION-{n}"}}}} for n in (1, 2)}
        raw = fixture.hive("SYSTEM", tree)
        summary, rows = parse_hive(raw)
        self.assertEqual(summary, windows_registry(raw))
        self.assertEqual(summary["conflicting_fields"], ["ComputerName"])
        self.assertNotIn("ComputerName", summary["properties"])
        self.assertEqual([row["value"] for _, row, _ in rows], ["WORKSTATION-1", "WORKSTATION-2"])
        self.assertNotEqual(rows[0][2], rows[1][2])

    def test_invalid_header_bins_and_cell_boundaries(self):
        raw = fixture.hive("SYSTEM")
        for offset, value in ((0, b"BAD!"), (508, b"XXXX"), (4096, b"free"), (4100, b"\x04"),
                              (4104, bytes(4)), (4128, bytes(4)), (4128, b"\x01"), (4132, b"vk"),
                              (4132+72, b"\xff\xff"), (8192+4, bytes(4))):
            with self.subTest(offset=offset), self.assertRaises(Fault):
                parse_hive(corrupt(raw, offset, value))
        for rel in [0, 33, 40, 128, 4096, 8192, 0xffffffff]:
            data = corrupt(raw, 36, struct.pack("<I", rel))
            fixture.checksum(data)
            with self.subTest(root=rel), self.assertRaises(Fault):
                parse_hive(data)
        with self.assertRaises(Fault):
            parse_hive(raw[:-1])

    def test_invalid_indexes_values_and_budgets(self):
        raw = fixture.hive("SYSTEM")
        ri = raw.index(b"ri\x01\x00", 8192)
        vk = raw.index(b"vk", 8192)
        invalid = [(ri+4, ri-4100), (ri+4, 32), (ri+4, 0xffffffff),
                   (4132+20, 2), (4132+20, 0xffffffff), (4132+28, 40),
                   (vk+4, 0x80000005), (vk+4, 3), (vk+4, 17000), (vk+8, 40)]
        for offset, value in invalid:
            with self.subTest(offset=offset, value=value), self.assertRaises(Fault):
                parse_hive(corrupt(raw, offset, struct.pack("<I", value)))
        for cap in ("MAX_BINS", "MAX_KEYS", "MAX_OUTPUT", "MAX_RECORDS"):
            with self.subTest(cap=cap), patch("forendock.native.hive."+cap, 1), self.assertRaises(Fault):
                parse_hive(raw)
        with self.assertRaises(Cancelled):
            parse_hive(raw, cancel)


class EventTests(unittest.TestCase):
    def test_reused_template_and_exact_record_times(self):
        raw = fixture.evtx()
        summary, rows = parse_log(raw)
        self.assertEqual((summary["chunks"], summary["records"], summary["unresolved"]), (1, 2, 0))
        self.assertFalse(summary["partial"])
        self.assertEqual([kind for kind, _, _ in rows], ["windows_event"]*2)
        self.assertEqual([row["event_id"] for _, row, _ in rows], [6005, 6006])
        self.assertEqual([row["record_id"] for _, row, _ in rows], ["11", "12"])
        self.assertEqual([row["epoch"] for _, row, _ in rows], ["1704067200.1234567", "1704067200.1234568"])
        for i, (_, row, offset) in enumerate(rows):
            self.assertEqual(row["filetime"], str(fixture.TICKS+i))
            self.assertEqual(raw[offset:offset+4], b"**\0\0")
            self.assertEqual(struct.unpack_from("<H", raw, row["event_id_offset"])[0], row["event_id"])
        self.assertEqual(rows[1][2], rows[0][2]+rows[0][1]["size"])

    def test_wide_record_id_pre_epoch_ticks_and_unrepresentable_calendar(self):
        raw = fixture.evtx((65535, 0))
        first = 4096+512
        length, = struct.unpack_from("<I", raw, first+4)
        changed = corrupt(raw, first+8, struct.pack("<QQ", 2**63+7, 116444735999999999))
        changed = corrupt(changed, first+length+16, b"\xff"*8)
        _, rows = parse_log(recheck(changed))
        early, late = (row for _, row, _ in rows)
        self.assertEqual((early["event_id"], early["record_id"]), (65535, str(2**63+7)))
        self.assertEqual(early["epoch"], "-0.0000001")
        self.assertEqual(early["timestamp_utc"], "1969-12-31T23:59:59.999999900Z")
        self.assertEqual(late["event_id"], 0)
        self.assertIsNone(late["epoch"])
        self.assertIsNone(late["timestamp_utc"])
        self.assertEqual(late["filetime"], str(2**64-1))

    def test_non_template_name_and_literal_offsets(self):
        data = bytearray(512)
        data.extend(b"\x0f\x01\x01\x00")
        positions = []
        for name in ("Event", "System", "EventID"):
            data.append(1)
            positions.append(len(data))
            data.extend(struct.pack("<IIIHH", 0, len(data)+8, 0, 0, len(name)))
            data.extend((name+"\0").encode("utf-16le")+b"\x02")
        data.extend(b"\x05\x01\x04\x00")
        offset = len(data)
        data.extend("6008".encode("utf-16le"))
        for start in reversed(positions):
            data.append(4)
            struct.pack_into("<I", data, start, len(data)-start-4)
        data.append(0)
        self.assertEqual(evtx.BinXML(data, 512, len(data)).event_id({}), (6008, offset))

    def test_literal_and_unknown_slot_never_infer_id_from_other_fields(self):
        raw = fixture.evtx()
        slot = raw.index(b"\x02\x0d\x01\x00\x06\x04")+1
        _, rows = parse_log(recheck(corrupt(raw, slot, b"\x05\x06\x78\x56")))
        self.assertEqual([row["event_id"] for _, row, _ in rows], [0x5678]*2)
        self.assertEqual({row["event_id_offset"] for _, row, _ in rows}, {slot+2})
        ref = 4096+512+24+4+6
        name = raw.index("EventID".encode("utf-16le"))
        for offset, value in ((slot+1, b"\x02"), (ref, b"\xff"*4), (name-12, b"\xff"*4),
                              (name, b"N"), (slot+3, b"\x07")):
            with self.subTest(offset=offset):
                summary, rows = parse_log(recheck(corrupt(raw, offset, value)))
                self.assertEqual(summary["unresolved"], 2)
                self.assertTrue(all(row["event_id"] is None and row["id_status"] for _, row, _ in rows))
                self.assertEqual(rows[0][1]["epoch"], "1704067200.1234567")

    def test_crc_length_signatures_and_independent_chunks(self):
        raw = fixture.evtx()
        for pos in [0, 32, 38, 42, 124, 4096, 4096+48, 4096+52, 4096+124, 4096+512, 4096+536]:
            with self.subTest(pos=pos), self.assertRaises(Fault):
                parse_log(corrupt(raw, pos, b"\xfe\xfe"))
        with self.assertRaises(Fault):
            parse_log(raw[:-1])
        first = fixture.BLOCK+512
        length, = struct.unpack_from("<I", raw, first+4)
        for pos in [4096+44, first, first+4, first+length-4]:
            with self.subTest(pos=pos), self.assertRaises(Fault):
                parse_log(recheck(corrupt(raw, pos, bytes(4))))
        summary, rows = parse_log(partly_damaged_log())
        self.assertEqual((summary["checked"], summary["invalid_chunks"]), (2, 1))
        self.assertEqual(summary["errors"][0]["offset"], 4096)
        self.assertTrue(summary["partial"])
        self.assertEqual(rows[0][2], 4096+65536+512)
        self.assertEqual(rows[0][1]["event_id"], 6005)

    def test_budget_and_cancellation(self):
        raw = fixture.evtx()
        with patch.object(evtx, "MAX_RECORDS", 1):
            summary, rows = parse_log(raw)
        self.assertTrue(summary["partial"])
        self.assertEqual(summary["next_offset"], rows[0][2]+rows[0][1]["size"])
        with self.assertRaises(Cancelled):
            parse_log(raw, cancel)


class WindowsIntegration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root/"windows"
        self.source.mkdir()
        self.service = Service(self.root/"case")
        self.addCleanup(self.service.close)

    def ingest(self):
        response = self.service.engine.submit(self.source, wait=True)
        self.assertEqual(response["data"]["state"], "SUCCEEDED")
        return response["data"], json.loads(Path(response["artifact_path"]).read_bytes())["items"]

    def test_verifiable_sources_search_time_and_cache(self):
        blobs = {Path(path).name: body for path, body in fixture.files().items()}
        for name, body in blobs.items():
            (self.source/name).write_bytes(body)
        job, items = self.ingest()
        self.assertEqual((job["warnings"], len(items)), (0, 4))
        for item in items:
            raw = blobs[item["name"]]
            self.assertEqual(item["sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(self.service.ws.resolve(item["uri"]).read_bytes(), raw)
        found = self.service.call("analysis.search", {"kind": "sam_rid", "filter": "林晓"})["data"]
        self.assertLessEqual(len(encode(found)), BUDGET)
        user, = found["items"]
        self.assertEqual(user["data"]["rid"], 1001)
        events = self.service.call("analysis.search", {"kind": "windows_event"})["data"]["items"]
        self.assertEqual([f["data"]["event_id"] for f in events], [6005, 6006])
        self.assertEqual([clock(f["data"]["epoch"], zone="UTC+08:00") for f in events],
                         ["2024-01-01T08:00:00.1234567+08:00", "2024-01-01T08:00:00.1234568+08:00"])
        cached, repeated = self.ingest()
        self.assertEqual(cached["cached"], 4)
        self.assertEqual(items, repeated)

    def test_invalid_inputs_marked_and_other_chunks_retained(self):
        (self.source/"system.bin").write_bytes(fixture.hive("SYSTEM")[:-1])
        (self.source/"mixed.evtx").write_bytes(partly_damaged_log())
        job, items = self.ingest()
        self.assertEqual(job["warnings"], 2)
        self.assertTrue(all("warning" in item["badges"] for item in items))
        events = self.service.call("analysis.search", {"kind": "windows_event"})["data"]["items"]
        self.assertEqual([f["data"]["event_id"] for f in events], [6005, 6006])
        self.assertFalse(self.service.call("analysis.search", {"kind": "registry_value"})["data"]["items"])
