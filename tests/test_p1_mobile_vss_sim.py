"""Dispatch 07. Synthetic device files, NTFS catalogs and non-executing disk plans."""
import json
import os
import struct
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from forendock.disk import vss
from forendock.mobile.store import MobileStore
from forendock.protocol import Fault
from scripts.gen_fixtures import vss_catalog, whatsapp_extra, wifi_xml
from tests import test_ntfs
from tests.image_cases import ImageCase, classic, sha

STORE = UUID("00112233-4455-6677-8899-aabbccddeeff")
COPY = UUID("a1112233-4455-6677-8899-aabbccddeeff")
SET = UUID("b2112233-4455-6677-8899-aabbccddeeff")
CATALOG = 0x4000
HEADER = 208*512


class SystemTests(ImageCase):
    def test_whatsapp_edits_are_distinct_and_call_is_not_a_message(self):
        self.file("android/data/user/0/com.whatsapp/databases/msgstore.db", whatsapp_extra())
        self.submit()
        message, = self.events("whatsapp_user_message")
        self.assertEqual((message["preview"], message["nano"]), ("before", 0))
        edits = self.events("whatsapp_message_edit_info")
        self.assertEqual([(e["preview"], e["nano"]) for e in edits], [("after", 123000000), ("again", 234000000)])
        self.assertEqual([self.record(e)["parent_msg_id"] for e in edits], ["m01", "m01"])
        self.assertEqual(self.record(edits[0])["edit_ts"], 1704067200)
        calls = [self.record(e) for e in self.events("whatsapp_call_log")]
        fields, other = (r["fields"] for r in calls)
        self.assertEqual((fields["jid"], fields["duration"], fields["direction"], fields["video_call"],
                          fields["result"], calls[0]["sent_ns"]), ("a@lid", 42, "OUTGOING", True, 5, 345000000))
        self.assertIsNone(other["jid"])
        self.assertEqual(other["direction"], "INCOMING")
        cards = self.events("whatsapp_message_vcard")
        props = self.record(cards[0])["fields"]["vcard_summary"]["properties"]
        self.assertEqual(props, {"FN": ["甲"], "TEL": ["10000"]})
        places = {e["preview"]: self.record(e) for e in self.events("whatsapp_message_location")}
        location = places["校区"]["fields"]
        self.assertEqual((location["latitude"], location["longitude"], location["address"], location["url"]),
                         ("32.125", "118.5", "东门", "https://example.test/map"))
        self.assertNotIn("coordinates", places["异常"]["fields"])
        self.assertIsNone(places["异常"]["parent_msg_id"])
        summary, = self.rows("analysis.search", kind="mobile_app_summary")
        self.assertEqual(sum(summary["data"]["category_counts"].values()), 1)
        self.assertEqual(len(self.rows("mobile.messages", layer="primary")), 1)

    def test_card_summary_and_isolated_generic_database(self):
        self.database("android/com.whatsapp/msgstore.db", """
            CREATE TABLE message_vcard(message_row_id,vcard);
            INSERT INTO message_vcard VALUES(1,'FN:'||printf('%020000d', 1));""")
        self.database("android/user/0/other.app/calls.db", """
            CREATE TABLE call_log(jid_row_id, timestamp, duration);
            INSERT INTO call_log VALUES(1, 1704067200123, 9);""")
        self.submit()
        self.assertFalse(self.events("whatsapp_call_log"))
        item, = MobileStore(self.ws).observations()
        self.assertTrue(item["fields"]["vcard_summary"]["partial"])
        self.assertEqual(len(item["raw_fields"]["vcard"]), 20003)
        self.assertLessEqual(len(item["fields"]["vcard_summary"]["display_name"]), 192)

    def test_wifi_metadata_only_and_naive_clock(self):
        path = self.file("android/data/misc/wifi/WifiConfigStore.xml", wifi_xml())
        self.submit()
        rows = {r["data"]["ssid"]: r for r in self.rows("analysis.search", kind="mobile_wifi_config")}
        info = rows['"class"']["data"]
        self.assertEqual((info["security_type"], info["mac_randomization_setting"], info["ip_assignment"],
                          info["ip_address"], info["prefix_length"], info["gateway"], info["dns_servers"]),
                         ("WPA_PSK", 1, "STATIC", "192.0.2.3", 24, "192.0.2.1", ["192.0.2.2"]))
        self.assertTrue(info["credential_fields"]["PreSharedKey"]["present"])
        self.assertNotIn("timestamp_utc", rows['"local"']["data"])
        self.assertEqual(rows['"local"']["data"]["timestamps"]["CreationTime"]["timezone_explicit"], False)
        event, = self.rows("analysis.timeline", uri=self.uri(path))
        self.assertEqual(event["data"]["local"], "2024-01-01T08:00:00.123+08:00")
        self.assertEqual(len(self.events("mobile_wifi_config")), 2)
        self.assertFalse(self.rows("analysis.search", kind="source_text"))
        self.assertNotIn("non-exported-synthetic-value", str(list(MobileStore(self.ws).observations())))
        self.assertEqual(path.read_bytes(), wifi_xml())

    def test_wifi_xml_hostile_and_explicit_iso(self):
        self.file("one/WifiConfigStore.xml", b'<!DOCTYPE x [<!ENTITY x "x">]><WifiConfigStore/>')
        self.file("two/WifiConfigStore.xml", wifi_xml().replace(b"2024-01-01 00:00:00", b"2024-01-01T08:00:00+08:00"))
        self.file("three/WifiConfigStore.xml", b"<WifiConfigStore><NetworkList><Network>")
        self.submit()
        self.assertEqual(len(self.events("android_unparsed")), 2)
        stamps = self.rows("analysis.timeline", track="mobile")
        self.assertEqual([e["data"]["epoch"] for e in stamps], ["1704067200", "1704067200.123"])

    def test_wifi_distinct_explicit_clocks_and_unzoned_text(self):
        extra = (b'<long name="LastUpdatedTime" value="1704067200300"/>'
                 b'<string name="CreationTime">2023-12-30 08:00:00</string>')
        self.file("WifiConfigStore.xml", wifi_xml().replace(b"</WifiConfiguration>", extra+b"</WifiConfiguration>", 1))
        self.submit()
        events = self.rows("analysis.timeline", track="mobile")
        self.assertEqual([item["data"]["epoch"] for item in events], ["1704067200.123", "1704067200.3"])
        self.assertEqual(events[1]["data"]["field"], "timestamps.LastUpdatedTime.timestamp_utc")

    def test_system_positions_and_residual_layers(self):
        for system in ("android", "ios"):
            self.database(system+"/system/events.db", """
                CREATE TABLE gps_locations(latitude, longitude, accuracy, timestamp_ms);
                INSERT INTO gps_locations VALUES('30.250',-70,3.5,1704067200001);
                CREATE TABLE cell_location(mcc,mnc,lac,tac,cid,latitude,longitude,timestamp_ms);
                INSERT INTO cell_location VALUES('460','01',NULL,45,10,0.5,1,1704067200002);
                CREATE TABLE clipboard(content,timestamp_ms);
                INSERT INTO clipboard VALUES('copy',1704067200003);
                CREATE TABLE notifications(title,text,pkg,timestamp_ms);
                INSERT INTO notifications VALUES('通知','preview','com.example',1704067200004);
            """)
        self.submit()
        for system in ("android", "ios"):
            gps = self.record(self.events(system+"_location")[0])["fields"]
            self.assertEqual((gps["location_source"], gps["latitude"], gps["accuracy"]), ("gps", "30.250", 3.5))
            cell = self.record(self.events(system+"_cell")[0])["fields"]
            self.assertEqual((cell["mcc"], cell["mnc"], cell["tac"], cell["cid"]), ("460", "01", 45, 10))
            self.assertFalse({"latitude", "longitude", "coordinates"} & set(cell))
            for typ, layer in (("clipboard", "clipboard_residual"), ("notification", "notification_summary")):
                record = self.record(self.events(system+"_"+typ)[0])
                self.assertEqual(record["fields"]["evidence_layer"], layer)
                self.assertFalse(record["fields"]["sent_confirmed"])
        self.assertFalse(self.rows("mobile.messages", layer="primary"))

    def test_xml_json_and_cached_ios_summaries(self):
        self.file("android/system/archive.xml", '<clipboard><item text="pasted"/></clipboard>')
        self.file("ios/Library/clipboard.json", '[{"text":"local"}]')
        self.database("ios/Library/Caches/notifications.db", """
            CREATE TABLE bulletin(bundle_id, body, zdate);
            INSERT INTO bulletin VALUES('example', 'preview', 725760000.0001);""")
        self.submit()
        rows = list(MobileStore(self.ws).observations())
        self.assertCountEqual([r["fields"]["evidence_layer"] for r in rows],
                              ["clipboard_residual", "clipboard_residual", "notification_summary"])
        event, = self.events("ios_notification")
        self.assertEqual((event["sec"], event["nano"]), (1704067200, 100000))

    def test_mixed_cell_and_location_rows_keep_distinct_evidence(self):
        for system in ("android", "ios"):
            self.database(system+"/system/mixed.db", """
                CREATE TABLE locations(provider, mcc, mnc, lac, cid, latitude, longitude, timestamp_ms);
                INSERT INTO locations VALUES('gps',NULL,NULL,NULL,NULL,28,108,1704067200001),
                                            ('cell','460','03',8,14,10,102,1704067200002),
                                            ('cell',NULL,NULL,NULL,91,11,103,1704067200003);""")
        self.submit()
        for system in ("android", "ios"):
            fix, = self.events(system+"_location")
            fields = self.record(fix)["fields"]
            self.assertEqual((fields["location_source"], fields["latitude"]), ("gps", "28"))
            self.assertNotIn("cid", fields)
            towers = [self.record(e)["fields"] for e in self.events(system+"_cell")]
            self.assertCountEqual([r["cid"] for r in towers], [14, 91])
            self.assertTrue(all("coordinates" not in r for r in towers))


def shadow_disk(signature=bytes.fromhex("3808876bc176484eb7ae04046e6cc752")):
    # Move the first $MFT run away from the last sector of $Boot.
    buf = bytearray(test_ntfs.disk())
    struct.pack_into("<Q", buf, 48, 108)
    run = bytes([17, 20, 4, 17, 28, 76, 0])
    at = buf.index(run)
    buf[at:at+7] = bytes([17, 20, 108, 17, 28, 228, 0])
    buf[108*512:128*512] = buf[4*512:24*512]
    buf[196*512:198*512] = buf[4*512:6*512]
    buf[4*512:24*512] = bytes(20*512)
    for sector in (*range(16), *range(108, 128), *range(32, 64), *range(208, 240)):
        buf[150*512+sector//8] |= 1 << (sector % 8)
    return vss_catalog(buf, signature)


class ShadowTests(ImageCase):
    def test_two_volumes_with_identical_store_guids_have_separate_outputs(self):
        image = bytearray(2560*512)
        image[510:512] = b"\x55\xaa"
        for i, sector in enumerate((2048, 2304)):
            struct.pack_into("<B3xB3xII", image, 446+16*i, 0, 7, sector, 256)
            image[sector*512:(sector+256)*512] = shadow_disk()
        path = self.file("two.img", image)
        self.submit()
        job = self.scan(path)
        self.assertFalse(job["partial"], self.items(job, "issues"))
        history = self.items(job, "history", state="VSS_SNAPSHOT")
        self.assertEqual({r["volume_offset"] for r in history}, {2048*512, 2304*512})
        outputs = self.items(job, "outputs")
        self.assertEqual(len({r["uri"] for r in outputs}), 2)
        rows = [json.loads(self.ws.resolve(r["uri"]).read_bytes()) for r in outputs]
        self.assertCountEqual([r["partition"] for r in rows], [1, 2])
        self.assertEqual(len(self.rows("analysis.timeline", track="computer")), 2)

    def test_split_ewf_vss_index_records_all_input_segments(self):
        parts = classic(shadow_disk(), segments=2, sectors=4)
        paths = [self.file(f"volume.E{i:02d}", raw) for i, raw in enumerate(parts, 1)]
        self.submit()
        uris = [self.uri(p) for p in paths]
        job = self.scan(paths[0], segments=uris)
        out, = self.items(job, "outputs")
        child = self.ws.resolve(out["uri"])
        proof = json.loads(child.with_name(child.name+".provenance.json").read_bytes())
        self.assertEqual([p["uri"] for p in proof["details"]["segments"]], uris)
        self.assertEqual(json.loads(child.read_bytes())["creation_utc"], "2024-01-01T00:00:00.123456700Z")

    def test_volume_catalog_and_provenance(self):
        raw = shadow_disk()
        disk = self.file("shadow.img", raw)
        self.submit()
        job = self.scan(disk)
        self.assertFalse(job["partial"], self.items(job, "issues"))
        row, = self.items(job, "history", state="VSS_SNAPSHOT")
        self.assertEqual((row["store_guid"], row["shadow_copy_guid"], row["shadow_copy_set_guid"]),
                         tuple(map(str, (STORE, COPY, SET))))
        self.assertEqual((row["store_header_offset"], row["attribute_flags"], row["flags"]),
                         (HEADER, 0x20001, 0x440))
        self.assertEqual(row["creation_utc"], "2024-01-01T00:00:00.123456700Z")
        output, = self.items(job, "outputs")
        path = self.ws.resolve(output["uri"])
        self.assertEqual(json.loads(path.read_bytes()), row)
        proof = json.loads(path.with_name(path.name+".provenance.json").read_text())
        self.assertEqual(proof["details"]["logical_sha256"], sha(raw))
        self.assertEqual(proof["source"], self.uri(disk))
        event, = self.rows("analysis.timeline", uri=output["uri"])
        self.assertEqual(event["data"]["local"], "2024-01-01T08:00:00.1234567+08:00")
        again = self.scan(disk, expected_sha256=sha(raw))
        self.assertEqual(self.items(again, "outputs"), [dict(output, job=again["id"], scan=again["id"])])

    def test_loop_bad_store_and_truncated_block_are_partial(self):
        for name, addr, value in (("cycle", CATALOG+40, CATALOG), ("overrun", CATALOG+40, 0x1e000),
                                  ("store", CATALOG+544, 0x100000), ("self", CATALOG+32, 0)):
            buf = bytearray(shadow_disk(bytes.fromhex("6b87083876c1484eb7ae04046e6cc752")))
            struct.pack_into("<Q", buf, addr, value)
            self.file(name+".img", buf)
        self.submit()
        for path in self.inputs:
            job = self.scan(path)
            vol, = self.items(job, "volumes")
            self.assertTrue(job["partial"] and vol["vss"]["partial"] and vol["vss"]["unverified_blocks"])
            self.assertEqual(job["counts"]["FILE"], 8)
            if path.stem == "store":
                row, = self.items(job, "history", state="VSS_SNAPSHOT")
                self.assertIsNone(row["shadow_copy_guid"])
                self.assertTrue(row["partial"])

    def test_partition_coordinates_cross_block_and_budget(self):
        base = 8192
        raw = bytearray(bytes(base)+shadow_disk())
        next_block = 0x10000
        raw[base+next_block:base+next_block+128] = raw[base+CATALOG:base+CATALOG+128]
        struct.pack_into("<Q", raw, base+CATALOG+40, next_block)
        struct.pack_into("<QQ", raw, base+next_block+24, 0x4000, next_block)
        raw[base+next_block+128:base+next_block+256] = raw[base+CATALOG+512:base+CATALOG+640]
        raw[base+CATALOG+512:base+CATALOG+640] = bytes(128)

        def parse(size):
            def read(pos, count):
                self.assertTrue(base <= pos < pos+count <= base+size)
                return bytes(raw[pos:pos+count])
            return vss.parse(read, base, size, lambda: None)
        total = len(raw)-base
        self.assertIsNone(parse(7679))
        self.assertTrue(parse(7710)[0]["partial"])
        summary, rows = parse(total)
        self.assertEqual((summary["catalog_blocks"], rows[0]["offset"]), (2, base+CATALOG+128))
        self.assertEqual(rows[0]["shadow_copy_set_guid"], str(SET))
        with patch.object(vss, "MAX_BLOCKS", 1):
            self.assertTrue(parse(total)[0]["partial"])

    def test_multiple_faults_in_one_catalog_block_are_counted_once(self):
        raw = bytearray(shadow_disk())
        raw[CATALOG+512:CATALOG+640] = bytes(128)
        struct.pack_into("<Q", raw, CATALOG+128+48, 0)
        summary, rows = vss.parse(lambda off, n: bytes(raw[off:off+n]), 0, len(raw), lambda: None)
        self.assertEqual((len(summary["issues"]), summary["unverified_blocks"]), (2, 1))
        self.assertTrue(summary["partial"] and rows[0]["partial"])
        self.assertIsNone(rows[0]["creation_utc"])


def qcow_child(parent=b"source-copy.vmdk", *, version=3):
    buf = bytearray(512)
    struct.pack_into(">4sIQII", buf, 0, b"QFI\xfb", version, 128, len(parent), 9)
    if version == 3:
        struct.pack_into(">I", buf, 100, 104)
    buf[128:128+len(parent)] = parent
    return bytes(buf)


def descriptor(parent="", sparse=False, name="source-copy.vmdk"):
    data = ('# Disk DescriptorFile\nversion=1\nRW 2048 SPARSE "'+name+'"\n').encode()
    if parent:
        data += f'parentFileNameHint = "{parent}"\n'.encode()
    if not sparse:
        return data
    head = bytearray(512)
    struct.pack_into("<4sI20xQQ", head, 0, b"KDMV", 1, 1, 1)
    return bytes(head)+data.ljust(512, b"\0")


class ParentTests(ImageCase):
    def plan(self, name="preview"):
        disk = self.file("local.img", test_ntfs.disk())
        self.submit()
        plan = self.s.vm.plan(self.uri(disk), name)
        root = Path(plan["artifact_path"]).parent
        args = self.s.vm.detail(name)["data"]["boot"]
        self.assertEqual(args[1:4], ["-nodefaults", "-no-user-config", "-nic"])
        return root

    def blocked(self):
        vm = self.s.vm
        before = self.ws.require("vm", "preview")
        for call in (lambda: vm.detail("preview"), lambda: vm.control("preview", "start", "agent"),
                     lambda: vm.control("preview", "release", "human")):
            with self.assertRaises(Fault):
                call()
        self.assertEqual(self.ws.require("vm", "preview"), before)

    def test_fixed_siblings_and_nested_parent_rejection(self):
        root = self.plan()
        (root/"source-copy.vmdk").write_bytes(descriptor())
        (root/"protected.vmdk").write_bytes(descriptor("source-copy.vmdk", True, "protected.vmdk"))
        for ver in (2, 3):
            (root/"session.qcow2").write_bytes(qcow_child(version=ver))
            self.assertTrue(self.s.vm.detail("preview")["data"]["dry_run"])
        (root/"source-copy.vmdk").write_bytes(descriptor("protected.vmdk"))
        self.blocked()

    def test_invalid_header_missing_external_or_duplicate_hint(self):
        root = self.plan()
        child = root/"session.qcow2"
        child.write_bytes(qcow_child())
        self.blocked()
        (root/"source-copy.vmdk").write_bytes(descriptor(sparse=True))
        for payload in (qcow_child(b"../raw_evidence/x"), qcow_child(b"/other/a"), qcow_child(b"a\0b"),
                        qcow_child(b"protected.vmdk"), qcow_child()[:130], b"QFI\xfb", qcow_child(version=1)):
            child.write_bytes(payload)
            self.blocked()
        child.write_bytes(qcow_child())
        for data in (descriptor("..\\raw_evidence\\x", True, "protected.vmdk"),
                     descriptor("../x", name="protected.vmdk"), descriptor(name="../x"),
                     descriptor("source-copy.vmdk", name="protected.vmdk")+b'parentfilenamehint="bad"',
                     descriptor(sparse=True)[:520], b"x"*1048577):
            (root/"protected.vmdk").write_bytes(data)
            self.blocked()

    def test_links_rejected_even_without_children(self):
        root = self.plan()
        copy = root/"source-copy.vmdk"
        link = self.base/"other.vmdk"
        link.write_bytes(descriptor())
        os.link(link, copy)
        self.blocked()
        copy.unlink()
        copy.symlink_to(link)
        self.blocked()
        copy.unlink()
        (root/"session.qcow2").symlink_to("missing")
        self.blocked()
