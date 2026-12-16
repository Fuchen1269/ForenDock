"""Synthetic bounded REGF execution, device mapping and selected boot-driver cases."""
import io
import struct
import unittest
import uuid
import zlib
from unittest.mock import patch

from forendock.native import hive
from forendock.protocol import Fault
from forendock.timeline import Timeline, events
from scripts.fixture_windows import TICKS, checksum, hive as regf
from tests.test_host_server_p0 import CaseTests

GUID = "{CEBFF5CD-ACE2-4F4F-9178-9926F41749EA}"
SID = "S-1-5-21-10-20-30-1001"
DEVICE = "Disk&Ven_FD_Lab&Prod_Mini_USB&Rev_2.1"
PROGRAM = r"\Device\HarddiskVolume2\Tools\工具.exe"
ROT13 = r"P:\Gbbyf\检测.yax"
SEGMENT_BYTES = 16344


def count_tree(values, guid=GUID):
    explorer = {"UserAssist": {guid: {"Count": values}}}
    return {"Software": {"Microsoft": {"Windows": {"CurrentVersion": {"Explorer": explorer}}}}}


def shim(path, ticks, data=b""):
    name = path.encode("utf-16le")
    payload = struct.pack("<H", len(name))+name+struct.pack("<QI", ticks, len(data))+data
    return struct.pack("<4sII", b"10ts", zlib.crc32(payload), len(payload))+payload


def cache_header(length=0x34):
    return struct.pack("<I", length)+bytes(length-4)


def cache_tree(value):
    return {"Control": {"Session Manager": {"AppCompatCache": {"AppCompatCache": value}}}}


def registry_samples():
    control = cache_tree(cache_header()+shim(r"C:\审计\view.exe", TICKS+4))
    control["Services"] = {
        "bam": {"State": {"UserSettings": {SID: {PROGRAM: struct.pack("<Q16x", TICKS+2), "Version": 1}}}},
        "DAM": {"State": {"UserSettings": {SID: {r"C:\tools\reader.exe": struct.pack("<Q", TICKS+3)}}}},
    }
    control["Enum"] = {"USBSTOR": {DEVICE: {"LAB17&0": {"FriendlyName": "归档 U 盘"}}}}
    mapping = (r"\??\USBSTOR#"+DEVICE+"#LAB17&0#"+GUID).encode("utf-16le")
    system = regf("SYSTEM", {"ControlSet001": control, "MountedDevices": {r"\DosDevices\E:": mapping}})
    user = regf("NTUSER.DAT", count_tree({ROT13: struct.pack("<II52xQ4x", 3, 17, TICKS+1)}))
    return {"SYSTEM": system, "NTUSER.DAT": user}


def parse(raw, check=lambda: None):
    return hive.Hive(io.BytesIO(raw), len(raw), check).parse()


def parse_cache(data):
    raw = regf("SYSTEM", {"ControlSet001": cache_tree(data)})
    return raw, parse(raw)[1]


def split_cache(data):
    # Append an independent bin with a db block, segment list and noncontiguous cells.
    base = regf("SYSTEM", {"ControlSet001": cache_tree(b"initial")})
    raw = bytearray(base+bytes(24576))
    struct.pack_into("<4sII", raw, len(base), b"hbin", len(base)-4096, len(raw)-len(base))
    struct.pack_into("<I", raw, 40, len(raw)-4096)
    pos = len(base)+32

    def cell(body):
        nonlocal pos
        rel = pos-4096
        size = (len(body)+11) & ~7
        struct.pack_into("<i", raw, pos, -size)
        raw[pos+4:pos+4+len(body)] = body
        pos += size
        return rel

    second = cell(data[SEGMENT_BYTES:])
    first = cell(data[:SEGMENT_BYTES])
    refs = cell(struct.pack("<II", first, second))
    pointer = cell(struct.pack("<2sHI", b"db", 2, refs))
    struct.pack_into("<i", raw, pos, len(raw)-pos)
    vk = raw.index(b"vk", 8192)
    struct.pack_into("<II", raw, vk+4, len(data), pointer)
    checksum(raw)
    return raw, refs+4100


class RegistryTests(unittest.TestCase):
    def test_usb_class_instance_and_mount_values_retain_original_bytes(self):
        raw = registry_samples()["SYSTEM"]
        summary, facts = parse(raw)
        self.assertEqual(summary["properties"], {})
        fields = {kind: body for kind, body, _ in facts}
        usb = fields["usbstor"]
        self.assertEqual((usb["instance_id"], usb["serial"], usb["device_class"]), ("LAB17&0", "LAB17", DEVICE))
        self.assertEqual((usb["vendor"], usb["product"], usb["revision"]), ("FD_Lab", "Mini_USB", "2.1"))
        self.assertEqual((usb["name"], usb["friendly_name"]), ("FriendlyName", "归档 U 盘"))
        self.assertEqual(usb["last_write"], "2024-01-01T00:00:00.123456700Z")
        volume = fields["mounted_device"]
        self.assertEqual(volume["name"], r"\DosDevices\E:")
        self.assertIn("#LAB17&0#", volume["device_path"])
        pos = volume["value_offset"]
        self.assertEqual(volume["raw_hex"], raw[pos:pos+volume["value_bytes"]].hex())
        for kind, row, where in facts:
            self.assertEqual(raw[row["key_offset"]:row["key_offset"]+2], b"nk")
            self.assertEqual(raw[row["vk_offset"]:row["vk_offset"]+2], b"vk")
            self.assertEqual(where, row["record_offset"] if kind == "shimcache" else row["vk_offset"])

    def test_usb_instance_without_friendlyname_and_gpt_mbr_opaque_mappings(self):
        mounted = {r"\DosDevices\F:": b"DMIO:ID:"+uuid.UUID(GUID).bytes_le,
                   r"\DosDevices\G:": struct.pack("<IQ", 0x89abcdef, 2**40),
                   r"\??\Volume{X}": b"\x01\x02\x83"}
        control = {"Enum": {"USBSTOR": {DEVICE: {"P001": {"DeviceDesc": "disk"}}}}}
        raw = regf("SYSTEM", {"MountedDevices": mounted, "CurrentControlSet": control})
        _, rows = parse(raw)
        gpt, mbr, unknown, usb = (row for _, row, _ in rows)
        self.assertEqual(gpt["partition_guid"], str(uuid.UUID(GUID)))
        self.assertEqual((mbr["disk_signature"], mbr["partition_offset"]), ("89abcdef", 2**40))
        self.assertTrue(unknown["review"])
        self.assertEqual(unknown["raw_hex"], "010283")
        self.assertNotIn("friendly_name", usb)
        self.assertEqual(usb["serial"], "P001")
        self.assertEqual(rows[-1][2], usb["key_offset"])

    def test_rot13_v5_v3_early_filetime_and_bam_sid(self):
        user = registry_samples()["NTUSER.DAT"]
        _, [(kind, item, _)] = parse(user)
        self.assertEqual(kind, "userassist")
        self.assertEqual((item["name"], item["executable"], item["guid"]), (ROT13, r"C:\Tools\检测.lnk", GUID))
        self.assertEqual(item["run_count"], 17)
        self.assertEqual(item["last_execution_utc"], "2024-01-01T00:00:00.123456800Z")
        self.assertEqual(struct.unpack_from("<I", user, item["run_count_offset"])[0], 17)
        _, [(_, short, _)] = parse(regf("NTUSER.DAT", count_tree({
            r"P:\Ivrj.rkr": struct.pack("<IIQ", 0, 12, 116444735999999999)})))
        self.assertEqual(short["run_count"], 12)
        self.assertEqual(short["executable"], r"C:\View.exe")
        self.assertEqual(short["last_execution_utc"], "1969-12-31T23:59:59.999999900Z")
        _, rows = parse(registry_samples()["SYSTEM"])
        execs = {kind: body for kind, body, _ in rows if kind in ("bam", "dam")}
        self.assertEqual((execs["bam"]["sid"], execs["bam"]["executable"]), (SID, PROGRAM))
        self.assertEqual(execs["dam"]["last_execution_utc"], "2024-01-01T00:00:00.123457000Z")

    def test_zero_truncated_nonbinary_and_out_of_calendar_do_not_make_execution_times(self):
        assist = count_tree({"zero": bytes(72), "huge": bytes(8)+b"\xff"*8, "short": bytes(71),
                             "wrong": "not binary", "HRZR_PGYFRFFVBA": struct.pack("<IIQ", 1, 2, TICKS)})
        bam = {"UserSettings": {SID: {PROGRAM: bytes(7), r"C:\d.exe": bytes(8), "Version": 9, "SequenceNumber": 1}}}
        _, entries = parse(regf("test", {**assist, "ControlSet001": {"Services": {"bam": bam}}}))
        self.assertEqual(len(entries), 7)
        for kind, body, _ in entries:
            self.assertNotIn("last_execution_utc", body)
            self.assertFalse(list(events("e", "u", {"type": kind, "data": body, "track": "computer"})))
        self.assertEqual(sum(bool(body.get("review")) for _, body, _ in entries), 5)

    def test_false_positives_outside_targets(self):
        data = struct.pack("<IIQ", 1, 2, TICKS)
        control = {"Services": {"bam": {"State": {"UserSettings": {"bad-sid": {PROGRAM: data}}}},
                                "dam": {"Other": {"UserSettings": {SID: {PROGRAM: data}}}}}}
        tree = {**count_tree({ROT13: data}, "bad-guid"), "ControlSet001": control,
                "NotSystem": {"MountedDevices": {"x": data}}}
        self.assertEqual(parse(regf("NTUSER.DAT", tree))[1], [])

    def test_shimcache_offsets_both_headers_unknown_legacy_and_truncated_tail(self):
        first = shim(r"\??\C:\Lab.exe", TICKS)
        second = shim("D:\\保留.exe", 0)
        for size in (0x30, 0x34):
            value = cache_header(size)+first+second+first[:9]
            raw, rows = parse_cache(value)
            self.assertEqual([k for k, _, _ in rows], ["shimcache"]*3)
            a, b, tail = (body for _, body, _ in rows)
            self.assertEqual(a["record_offset"], raw.index(value)+size)
            self.assertEqual(b["record_offset"], a["record_offset"]+len(first))
            self.assertEqual(a["modified_utc"], "2024-01-01T00:00:00.123456700Z")
            self.assertNotIn("modified_utc", b)
            self.assertTrue(tail["review"])
            self.assertEqual(tail["cache_offset"], size+len(first)+len(second))
        unknown = struct.pack("<I44x", 0xbadc0fee)+first
        raw, [(_, row, where)] = parse_cache(unknown)
        self.assertTrue(row["review"])
        self.assertEqual(where, raw.index(unknown))
        self.assertNotIn("executable", row)
        self.assertNotIn("modified_utc", row)

    def test_shimcache_corrupt_crc_path_and_entry_length(self):
        item = shim("C:\\a.exe", TICKS)
        for bad, reason in [(item[:4]+bytes.fromhex("bad0face")+item[8:], "crc_mismatch"),
                            (item[:4]+bytes(4)+item[8:12]+b"\x03\x00"+item[14:], "invalid_path_length"),
                            (item[:8]+bytes.fromhex("ffffffff")+item[12:], "invalid_record_length"),
                            (item[:4]+bytes(4)+item[8:14]+b"\x00\xd8"+item[16:], "invalid_path")]:
            _, rows = parse_cache(cache_header()+item+bad+item)
            self.assertEqual(rows[1][1]["reason"], reason)
            self.assertNotIn("modified_utc", rows[1][1])
            self.assertEqual(rows[0][1]["executable"], "C:\\a.exe")
            if reason != "invalid_record_length":
                self.assertEqual(rows[-1][1]["executable"], "C:\\a.exe")

    def test_shimcache_split_big_value_and_db_cycle(self):
        first = shim(r"C:\A.exe", TICKS)
        pad = SEGMENT_BYTES-2-len(cache_header())-len(first)
        first = shim(r"C:\A.exe", TICKS, bytes(pad))
        second = shim(r"C:\B.exe", TICKS+1)
        raw, refs = split_cache(cache_header()+first+second)
        _, rows = parse(raw)
        item = rows[-1][1]
        self.assertEqual(item["executable"], r"C:\B.exe")
        self.assertEqual(item["record_offset"], rows[-1][2])
        self.assertEqual(b"".join(raw[p:p+n] for p, n in item["record_ranges"]), second)
        self.assertEqual(struct.unpack_from("<Q", raw, item["filetime_offset"])[0], TICKS+1)
        raw[refs+4:refs+8] = raw[refs:refs+4]
        with self.assertRaises(Fault):
            parse(raw)

    def test_split_clock_needs_two_regions_and_cache_reads_are_budgeted(self):
        name = r"C:\split.exe"
        second = shim(name, TICKS)
        position = SEGMENT_BYTES-3-second.index(struct.pack("<Q", TICKS))
        pad = position-len(cache_header())-len(shim("abc", TICKS))
        payload = cache_header()+shim("abc", TICKS, bytes(pad))+second
        raw, _ = split_cache(payload)
        _, rows = parse(raw)
        clock = rows[-1][1]["filetime_ranges"]
        self.assertEqual([length for _, length in clock], [3, 5])
        self.assertEqual(b"".join(raw[start:start+n] for start, n in clock), struct.pack("<Q", TICKS))
        with patch.object(hive, "MAX_CACHE_BYTES", len(payload)-1):
            summary, rows = parse(raw)
        self.assertEqual(rows, [])
        self.assertEqual(summary["trace_partial"], {"kind": "shimcache", "offset": raw.index(b"vk", 8192)})

    def test_shimcache_padded_or_direct_streams_check_zero_crc_and_iteration_cancellation(self):
        item = shim("C:\\a.exe", TICKS)
        unverified = item[:4]+bytes(4)+item[8:]
        for header in (b"", bytes(0x30), bytes(0x34)):
            raw, [(_, body, where)] = parse_cache(header+unverified)
            self.assertEqual(where, raw.index(unverified))
            self.assertFalse(body["crc_checked"])
            self.assertEqual(body["modified_utc"], "2024-01-01T00:00:00.123456700Z")
        raw, _ = parse_cache(cache_header()+item*8)
        calls = 0

        def cancel():
            nonlocal calls
            calls += 1
            if calls == 7:
                raise InterruptedError()

        with self.assertRaises(InterruptedError):
            parse(raw, cancel)

    def test_trace_budget_preserves_legacy_rows_and_reports_first_unpublished_offset(self):
        data = cache_tree(cache_header()+shim("a.exe", TICKS)+shim("b.exe", TICKS))
        data["Control"]["ComputerName"] = {"ComputerName": {"ComputerName": "LAB"}}
        raw = regf("SYSTEM", {"ControlSet001": data})
        with patch.object(hive, "MAX_RECORDS", 2):
            summary, rows = parse(raw)
        self.assertEqual([kind for kind, _, _ in rows], ["registry_value", "shimcache"])
        self.assertEqual(summary["properties"], {"ComputerName": "LAB"})
        self.assertTrue(summary["partial"])
        self.assertEqual(summary["trace_partial"]["offset"], raw.index(shim("b.exe", TICKS)))


class StorageTests(unittest.TestCase):
    @staticmethod
    def drivers(tree):
        raw = regf("SYSTEM", tree)
        return hive.storage_drivers(io.BytesIO(raw), len(raw), lambda: None)

    def test_select_only_uses_current_services_and_preserves_start_zero(self):
        services = {name: {"Start": i % 5} for i, name in enumerate(
            ("viostor", "vioscsi", "stornvme", "iaStorV", "LSI_SAS", "pciide", "intelide", "storahci"))}
        tree = {"ControlSet001": {"Services": {"viostor": {"Start": "bad"}}},
                "ControlSet003": {"services": {**services, "irrelevant": {"Start": 0}}}, "Select": {"CURRENT": 3}}
        self.assertEqual(self.drivers(tree), (3, {name.lower(): value["Start"] for name, value in services.items()}))
        tree["Select"] = {"Default": 3}
        self.assertEqual(self.drivers(tree), (None, {}))
        tree["Select"] = {"Current": 2}
        self.assertEqual(self.drivers(tree), (2, {}))

    def test_ambiguous_or_dirty_hives_do_not_yield_storage_claims(self):
        for tree in ({"Select": {"Current": 1, "CURRENT": 2}},
                     {"Select": {"Current": 1}, "ControlSet001": {"Services": {"viostor": {"Start": bytes(4)}}}},
                     {"Select": {"Current": 1}, "ControlSet001": {}, "CONTROLSET001": {}}):
            with self.assertRaises(Fault):
                self.drivers(tree)
        raw = bytearray(regf("SYSTEM", {"Select": {"Current": 1}}))
        raw[4] += 1
        checksum(raw)
        with self.assertRaises(Fault):
            hive.storage_drivers(io.BytesIO(raw), len(raw), lambda: None)


class RegistryTimelineTests(CaseTests):
    def test_timeline_to_absolute_offsets_with_index_rebuild_and_cache(self):
        samples = registry_samples()
        for name, raw in samples.items():
            self.write(name, raw)
        self.ingest()
        all_events = self.pages("analysis.timeline", track="computer")
        traces = [row for row in all_events if row["data"]["kind"] != "registry"]
        self.assertEqual([row["data"]["kind"] for row in traces],
                         ["mounted_device", "usbstor", "userassist", "bam", "dam", "shimcache"])
        self.assertEqual(traces[2]["data"]["local"], "2024-01-01T08:00:00.1234568+08:00")
        self.assertEqual(self.pages("analysis.timeline", since="1704067200.1234568", until="1704067200.1234569"),
                         traces[2:4])
        for row in traces:
            fact = self.detail(row["id"])
            self.assertEqual((fact["type"], fact["offset"]), (row["data"]["kind"], row["offset"]))
            detail = fact["data"]
            self.assertEqual(detail[row["data"]["field"]], row["data"]["raw"])
            raw = samples[row["name"]]
            at = detail.get("filetime_offset", detail["key_offset"]+4)
            self.assertEqual(struct.unpack_from("<Q", raw, at)[0], int(detail.get("filetime", TICKS)))
            marker = b"10ts" if fact["type"] == "shimcache" else b"vk"
            self.assertEqual(raw[row["offset"]:row["offset"]+len(marker)], marker)
        match, = self.pages("analysis.search", kind="userassist", filter="检测.lnk")
        self.assertEqual(match["id"], traces[2]["id"])
        self.assertEqual(self.ingest()["cached"], 2)
        ws = self.service.ws
        ws.delete("schema", "timeline")
        ws.db.execute("DELETE FROM clock_events")
        Timeline(ws, self.service.engine.index.timeline.settings)
        self.assertEqual(self.pages("analysis.timeline", track="computer"), all_events)
