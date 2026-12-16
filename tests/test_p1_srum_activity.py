"""Dispatch 07. Independent Jet Blue pages, MS-CFB streams and REGF activity."""
import io
import struct
import unittest
from unittest.mock import patch

from forendock.analyzers.computer import link_data
from forendock.native import cfbf, ese, headers, hive, windows_artifacts as wa
from forendock.protocol import Fault, encode
from scripts.fixture_activity import APP_ID, HASH, TARGET, compound, destinations, jump, registry_samples, shell_item
from scripts.fixture_ese import APP, NETWORK, SID, TICKS, seal, srum
from scripts.fixture_windows import hive as regf
from scripts.fixture_windows_artifacts import GUID1, GUID4, shortcut
from scripts.gen_fixtures import dispatch07_samples
from tests.test_host_server_p0 import CaseTests


def parse_jump(data):
    return wa.jumplist(data, APP_ID+".automaticDestinations-ms", link_data, lambda: None)


class JumpTests(CaseTests):
    def test_versions_hex_streams_file_offsets_and_subseconds(self):
        for version, cfb in ((1, 3), (3, 4), (4, 3)):
            self.write(f"v{version}/{APP_ID}.automaticDestinations-ms", jump(version, cfb=cfb))
        self.ingest()
        self.assertEqual({(r["version"], r["cfb_version"], r["records"], r["partial"])
                          for r in self.values("jumplist_summary")}, {(1, 3, 2, False), (3, 4, 2, False), (4, 3, 2, False)})
        rows = self.pages("analysis.search", kind="jumplist_entry")
        self.assertEqual(len(rows), 6)
        for row in rows:
            data = self.detail(row["id"])["data"]
            number = data["entry_number"]
            self.assertEqual((data["app_id_hex"], data["hostname"], data["pinned"], data["target_path"]),
                             (APP_ID, "LAB-PC", number == 1, TARGET+str(number)))
            self.assertEqual((data["droid_file_id"], data["droid_volume_id"]), (GUID1, GUID4))
            self.assertEqual((data["lnk_stream"], data["lnk"]["file_size"]), (f"{number:x}", 73))
            self.assertEqual(data["access_count"], (7.5 if data["version"] == 1 else 12)+(number == 10))
            raw = self.service.ws.resolve(row["uri"]).read_bytes()
            self.assertEqual(raw[row["offset"]:row["offset"]+8], bytes(8))
            self.assertEqual(raw[data["lnk_offset"]:data["lnk_offset"]+4], b"L\0\0\0")
        timeline = self.pages("analysis.timeline")
        self.assertEqual([r["data"]["epoch"] for r in timeline], ["1704067200.1234567"]*3+["1704067200.1234568"]*3)

    def test_missing_corrupt_lnk_and_truncated_second_destlist(self):
        self.write("A.automaticDestinations-ms", compound({"DestList": destinations(3), "1": b"not a link"}))
        self.write("B.automaticDestinations-ms", compound({"DestList": destinations(1)[:-4], "1": shortcut()}))
        self.ingest()
        self.assertEqual(len(self.values("jumplist_entry")), 3)
        broken = [v for v in self.values("jumplist_entry") if v["app_id_hex"] == "a"]
        self.assertTrue(all(r["lnk_warning"] and r["lnk"] is None for r in broken))
        self.assertEqual({r["target_path"] for r in broken}, {TARGET+"1", TARGET+"10"})
        self.assertTrue(all(r["partial"] for r in self.values("jumplist_summary")))
        self.assertEqual(len(self.values("review")), 2)

    def test_difat_and_regular_sector_streams(self):
        data = compound({"DestList": destinations(4, (10,), "大"*2200),
                         "A": shortcut().ljust(4608, b"\0")}, extended=True)
        summary, rows = parse_jump(data)
        self.assertFalse(summary["partial"])
        self.assertEqual(rows[0][0]["lnk"]["file_size"], 73)
        self.assertEqual(rows[0][0]["target_path"], "大"*2200+"10")
        cycle = bytearray(data)
        struct.pack_into("<I", cycle, 72, 2)
        struct.pack_into("<I", cycle, (110+2)*512-4, 110)
        with self.assertRaisesRegex(Fault, "DIFAT"):
            parse_jump(cycle)

    def test_fat_minifat_directory_loops_and_bounds(self):
        raw = jump()
        with patch.object(cfbf, "MAX_HOPS", 1), self.assertRaisesRegex(Fault, "累计"):
            parse_jump(raw)
        for where, value in ((512+4, 1), (3*512, 0), (1024+76, 0), (512+12, 999),
                             (1024+128+120, 2**31), (48, 0xabcdef)):
            broken = bytearray(raw)
            struct.pack_into("<I", broken, where, value)
            with self.subTest(offset=where), self.assertRaises(Fault):
                parse_jump(broken)
        for prefix in (raw[:511], raw[:-1], raw[:-512], bytes(512)+raw[512:]):
            with self.assertRaises(Fault):
                parse_jump(prefix)
        with self.assertRaises(Fault):
            parse_jump(compound({"DestList": destinations(2)}))

    def test_all_destlist_prefixes_terminate_and_remain_serializable(self):
        data = destinations(4)
        for size in range(1, len(data)):
            raw = compound({"DestList": data[:size]})
            if size < 32:
                with self.assertRaises(Fault):
                    parse_jump(raw)
            else:
                report, rows = parse_jump(raw)
                self.assertTrue(report["partial"])
                self.assertLessEqual(len(rows), 2)
                encode([report, rows])


class RegistryTests(CaseTests):
    def test_amcache_program_modern_legacy_key_clock(self):
        for path, raw in registry_samples().items():
            if path.endswith(".hve"):
                self.write(path, raw)
        self.ingest()
        files = self.values("amcache_file")
        self.assertEqual(len(files), 3)
        entry, = [r for r in files if r["name"] == "test.exe"]
        self.assertEqual((entry["sha1"], entry["raw_file_id"], entry["publisher"], entry["lower_case_long_path"]),
                         (HASH.lower(), "0000"+HASH, "课题组", r"c:\app\test.exe"))
        self.assertEqual((entry["version"], entry["size"], entry["binary_type"], entry["link_date"]),
                         ("1.2.3", 1101, "pe64", "2023-09-01 12:10:01"))
        self.assertEqual(entry["raw_values"]["FileId"], entry["raw_file_id"])
        self.assertFalse(entry["execution_proven"])
        old, = [r for r in files if r["name"] == "reader"]
        self.assertEqual((old["size"], old["raw_file_id"], old["link_date"], old["lower_case_long_path"]),
                         (42, "0000"+HASH, 1700000000, r"C:\Old\read.exe"))
        self.assertNotIn("sha1", next(r for r in files if r["name"] is None))
        program, = self.values("amcache_program")
        self.assertEqual((program["name"], program["program_id"]), ("ForenDock", "P01"))
        timeline = self.pages("analysis.timeline", filter="Amcache ·")
        self.assertEqual(len(timeline), 4)
        self.assertTrue(all(t["data"]["field"] == "key_modified_utc" and "非执行" in t["data"]["label"]
                            for t in timeline))

    def test_typed_numeric_mru_subkeys_and_unicode_shell_paths(self):
        for name, raw in registry_samples().items():
            if name.lower().endswith("dat"):
                self.write(name, raw)
        self.ingest()
        self.assertEqual([r["sequence"] for r in self.values("typed_path")], [1, 2, 10])
        self.assertEqual([r["target_name"] for r in self.values("recent_doc")], ["报告.docx", "材料.txt", "参考.pdf"])
        self.assertTrue(all(r["order_verified"] for r in self.values("recent_doc")))
        paths = self.values("shellbag_entry")
        self.assertEqual([r["folder_path"] for r in paths], ["C:\\", "C:\\比赛", TARGET]*2)
        self.assertTrue(all(r["path_complete"] for r in paths))
        self.assertEqual(paths[1]["name_source"], "0xbeef0004")
        self.assertEqual(len(self.pages("analysis.timeline", filter="ShellBag")), 6)

    def test_invalid_shell_extension_and_recent_name_are_local_issues(self):
        broken = bytearray(shell_item(0x31, "name"))
        struct.pack_into("<H", broken, 24, 0xffff)
        recent = {"MRUListEx": struct.pack("<II", 8, 0xffffffff), "2": b"x\0", "3": "ok\0".encode("utf-16le")}
        tree = {"Microsoft": {"Windows": {"Shell": {"BagMRU": {"0": bytes(broken), "1": shell_item(0x2f, "D:\\")}},
                                         "CurrentVersion": {"Explorer": {"RecentDocs": recent}}}}}
        self.write("NTUSER.DAT", regf("NTUSER", tree))
        self.ingest()
        self.assertEqual(len(self.values("registry_activity_issue")), 2)
        self.assertEqual(self.values("shellbag_entry")[0]["folder_path"], "D:\\")
        self.assertFalse(self.values("recent_doc")[0]["order_verified"])

    def test_shell_versions_and_record_budget(self):
        for version in (3, 7, 8, 9):
            self.assertEqual(hive._shell_item(shell_item(0x31, "长名称", version))["name"], "长名称")
        self.assertEqual(hive._shell_item(shell_item(0x31, "", 0))["name"], "FOLDER~1")
        raw = registry_samples()["NTUSER.DAT"]
        with patch.object(hive, "MAX_RECORDS", 1):
            summary, rows = hive.Hive(io.BytesIO(raw), len(raw), lambda: None).parse()
        self.assertEqual(len(rows), 1)
        self.assertTrue(summary["partial"])


def parse_ese(data):
    return ese.parse(io.BytesIO(data), len(data), lambda: None)


class SrumTests(CaseTests):
    def test_pages_ms_catalog_identity_clocks_and_offsets(self):
        for cb, storage, sid in ((4096, "lv", "binary"), (8192, "variable", "utf-16le"),
                                 (16384, "inline", "ascii"), (32768, "lv64", "binary")):
            self.write(f"{cb}/SRUDB.dat", srum(cb, storage=storage, sid=sid, variable_time=cb == 8192))
        self.ingest()
        self.assertEqual([x["format"] for x in self.values("signature")], ["ese"]*4)
        self.assertEqual(len(self.values("srum_id_map")), 8)
        summaries = [self.detail(r["id"])["data"] for r in self.pages("analysis.search", kind="ese_summary")]
        self.assertEqual({s["page_size"] for s in summaries}, set(ese.SIZES))
        for summary in summaries:
            self.assertFalse(summary["partial"], summary)
            self.assertEqual(summary["records"], {"srum_id_map": 2, "srum_network_usage": 1, "srum_app_resource": 1})
            net = next(t for t in summary["tables"] if t["name"] == NETWORK)
            self.assertEqual((net["root"], net["owner"], net["rows_read"]), (8, 30, 1))
            cols = {c["name"]: c["storage"] for c in net["columns"]}
            self.assertEqual(cols["ConnectedTime"], "tagged")
            self.assertEqual(cols["TimeStamp"], "variable" if summary["page_size"] == 8192 else "fixed")
        for hit in self.pages("analysis.search", kind="srum_network_usage"):
            row = self.detail(hit["id"])["data"]
            self.assertEqual((row["app_id"], row["user_id"], row["app_path"], row["user_sid"]), (7, 8, APP, SID))
            self.assertEqual((row["bytes_sent"], row["bytes_recvd"], row["connected_time"]), (999, 123, 61))
            self.assertEqual(row["interface_luid"], 2**53+41)
            self.assertEqual(row["integer_decimal"]["interface_luid"], str(2**53+41))
            self.assertEqual(row["time_basis"], "ole_date_utc")
            data = self.service.ws.resolve(hit["uri"]).read_bytes()
            self.assertEqual(struct.unpack_from("<II", data, hit["offset"]+8), (7, 8))
            self.assertEqual(struct.unpack_from("<I", data, row["app_map_offset"]+4), (7,))
        for row in self.values("srum_app_resource"):
            self.assertEqual((row["foreground_cycle_time"], row["background_cycle_time"]), (111, 22))
            self.assertEqual((row["bytes_read"], row["bytes_written"], row["timestamp_ticks"]), (59, 12, str(TICKS)))
            self.assertEqual(row["timestamp_utc"], "2024-01-01T00:00:00.123456700Z")
        clock = self.pages("analysis.timeline")
        self.assertEqual([r["data"]["epoch"] for r in clock], ["1704067200.1234567"]*4+["1704110400"]*4)

    def test_only_this_file_may_supply_a_mapping(self):
        self.write("one/SRUDB.dat", srum(app=r"C:\one.exe"))
        self.write("two/SRUDB.dat", srum(mapped=False))
        self.write("three/SRUDB.dat", srum(duplicate=True))
        self.write("four/other.dat", srum(app=r"D:\four.exe"))
        self.ingest()
        for kind in ("srum_app_resource", "srum_network_usage"):
            out = [row["data"] for row in self.pages("analysis.search", kind=kind)]
            self.assertCountEqual([(r["app_mapping"], r["app_path"], r["user_sid"]) for r in out],
                                  [("matched", r"C:\one.exe", SID), ("matched", r"D:\four.exe", SID),
                                   ("ambiguous", None, SID), ("missing", None, None)])
            self.assertEqual({(r["app_id"], r["user_id"]) for r in out}, {(7, 8)})

    def test_dirty_or_unsupported_data_is_not_silently_substituted(self):
        self.write("one/SRUDB.dat", srum(state=2, storage="compressed", stamp=float("nan")))
        self.write("two/SRUDB.dat", srum(broken_lv=True, stamp=TICKS, null_recvd=True))
        self.ingest()
        summaries = [self.detail(r["id"])["data"] for r in self.pages("analysis.search", kind="ese_summary")]
        self.assertEqual(len(self.values("review")), 2)
        dirty = next(s for s in summaries if s["dirty_shutdown"])
        self.assertFalse(dirty["log_replayed"])
        self.assertTrue({"dirty_shutdown", "compressed_tag", "timestamp_missing_or_invalid"} <= dirty["issue_counts"].keys())
        self.assertTrue(all(s["partial"] for s in summaries))
        rows = self.values("srum_network_usage")
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["app_id"] == 7 and r["app_path"] is None and r["user_sid"] == SID for r in rows))
        good = next(r for r in rows if not r["dirty_shutdown"])
        self.assertEqual((good["timestamp_ticks"], good["bytes_recvd"]), (str(TICKS), None))
        self.assertEqual([r["data"]["epoch"] for r in self.pages("analysis.timeline")], ["1704067200.1234567"]*3)

    def test_opt_in_case_and_long_path_detail_budget(self):
        path = "证据😀"*500
        self.write("SRUDB.dat", srum(8192, app=path))
        self.ingest()
        hit, = self.pages("analysis.search", kind="srum_network_usage")
        self.assertTrue(hit["data"]["detail_paged"])
        self.assertEqual(self.detail(hit["id"])["data"]["app_path"], path)

    def test_joint_case_reimport_and_manifest_linkage(self):
        files = dispatch07_samples()
        self.assertEqual(files, dispatch07_samples())
        for path, data in files.items():
            self.write(path, data)
        self.ingest()
        kinds = ("srum_network_usage", "srum_app_resource", "jumplist_entry", "amcache_file", "amcache_program",
                 "typed_path", "recent_doc", "shellbag_entry", "web_access_log", "docker_repository", "docker_image",
                 "container_layer_whiteout", "k8s_service_target", "mobile_wifi_config")
        first = {k: [r["id"] for r in self.pages("analysis.search", kind=k)] for k in kinds}
        self.assertTrue(all(first.values()), first)
        self.assertEqual(self.values("docker_repository")[0]["image_id"], self.values("docker_image")[0]["image_id"])
        self.assertEqual(self.values("k8s_service_target")[0]["match_count"], 1)
        self.assertNotIn("non-exported-synthetic-value", str(self.items))
        self.assertEqual(self.ingest()["cached"], len(files))
        self.assertEqual({k: [r["id"] for r in self.pages("analysis.search", kind=k)] for k in kinds}, first)


class EseBoundaryTests(unittest.TestCase):
    def test_direct_byte_totals_take_precedence_over_components(self):
        data = bytearray(srum())
        for suffix in (b"Read", b"Written"):
            old = b"ForegroundBytes"+suffix
            pos = data.index(old, 6*4096, 7*4096)
            data[pos:pos+len(old)] = (b"Bytes"+suffix).ljust(len(old), b"\0")
        seal(data, 5, 4096)
        summary, rows = parse_ese(data)
        self.assertFalse(summary["partial"], summary)
        resource, = [r for k, r, _ in rows if k == "srum_app_resource"]
        self.assertEqual((resource["bytes_read"], resource["bytes_written"]), (50, 4))
        self.assertNotIn("bytes_read_basis", resource)

    def test_header_truncations_magic_and_page_size(self):
        raw = srum()
        self.assertEqual(headers.identify(raw[:8]).kind, "ese")
        for buf in (raw[:239], raw[:4]+bytes(4)+raw[8:], raw[:236]+struct.pack("<I", 2048)):
            with self.assertRaises(Fault):
                parse_ese(buf)
        for size in (240, 4095, 8192, 5*4096+100, len(raw)-1):
            with self.subTest(size=size):
                summary, rows = parse_ese(raw[:size])
                self.assertIn("truncated_file", summary["issue_counts"])
                self.assertTrue(all(offset < size for _, _, offset in rows))

    def test_checksums_and_valid_siblings(self):
        for cb in ese.SIZES:
            for offset in ([89] if cb <= 8192 else [89, cb//4, cb//2, 3*cb//4]):
                raw = bytearray(srum(cb))
                raw[10*cb+offset] ^= 1
                summary, rows = parse_ese(raw)
                self.assertIn("page_checksum", summary["issue_counts"])
                self.assertNotIn("srum_network_usage", summary["records"])
                self.assertIn("srum_app_resource", summary["records"])
        raw = bytearray(srum(old=True))
        self.assertFalse(parse_ese(raw)[0]["partial"])
        raw[6*4096+211] ^= 8
        self.assertIn("legacy_checksum", parse_ese(raw)[0]["issue_counts"])

    def test_corrupt_branch_cycles_page_owner_and_tag_offsets(self):
        for branch, reason in ((8, "page_cycle_or_reuse"), (900, "page_bounds"), (11, "foreign_fdp")):
            summary, rows = parse_ese(srum(branch=branch))
            self.assertIn(reason, summary["issue_counts"])
            self.assertIn("srum_network_usage", summary["records"])
            self.assertIn("srum_app_resource", summary["records"])
        raw = bytearray(srum())
        struct.pack_into("<H", raw, 11*4096-6, 0x1fff)
        seal(raw, 9, 4096)
        self.assertIn("tag_bounds", parse_ese(raw)[0]["issue_counts"])

    def test_uncommitted_space_scrub_and_unconsumed_pages(self):
        raw = bytearray(srum())
        pos = 10*4096
        for mask in (0x4000, 0x20000, 0x40000):
            struct.pack_into("<I", raw, pos+36, 0x2002 | mask)
            struct.pack_into("<H", raw, pos+30, 1)
            seal(raw, 9, 4096)
            summary, rows = parse_ese(raw)
            if mask == 0x4000:
                self.assertEqual(summary["scrubbed_pages"], 1)
                self.assertIn("uncommitted_page", summary["issue_counts"])
                self.assertIn("srum_network_usage", summary["records"])
            else:
                self.assertIn("preinitialized_or_deleted_tree", summary["issue_counts"])
                self.assertNotIn("srum_network_usage", summary["records"])

    def test_all_budgets_and_cancellation(self):
        raw = srum()
        for name, reason in (("MAX_DEPTH", "depth_budget"), ("MAX_PAGES", "page_budget"),
                             ("MAX_ROWS", "row_budget"), ("MAX_OUTPUT", "output_budget"),
                             ("MAX_BRANCHES", "branch_budget"), ("MAX_LV", "long_value_header"),
                             ("MAX_LV_BYTES", "long_value_budget")):
            with self.subTest(budget=name), patch.object(ese, name, 0):
                summary, rows = parse_ese(raw)
                self.assertIn(reason, summary["issue_counts"])
                encode([summary, rows])
        def cancel():
            raise Fault("cancelled")
        with self.assertRaisesRegex(Fault, "cancelled"):
            ese.parse(io.BytesIO(raw), len(raw), cancel)

    def test_fixed_bitmap_variable_and_tag_ranges(self):
        for data in (b"", b"\x7f\x7f\4\0", b"\0\x80\4\0\x80\0", b"\0\x81\4\0\2\0\1\0ab"):
            with self.assertRaises(ese.Damaged):
                ese.Record(data)
        for area in (b"x", b"\0\1\0\0", b"\0\1\4\x40", b"\0\1\10\0\1\1\7\0x"):
            with self.assertRaises(ese.Damaged):
                ese.Record(b"\0\x7f\4\0"+area).tags(type("Small", (), {"large": False}), 0, {})
        self.assertEqual(ese._timestamp(struct.pack("<d", -1.25), 8)[0], "1899-12-29T06:00:00.000000000Z")
        self.assertIsNone(ese._sid(b"S-1-5-4294967296"))
        self.assertIsNone(ese._sid(b"\x01\x03\0\0\0\0\0\x05\0"))
