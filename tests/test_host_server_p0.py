"""Dispatch 03. Synthetic offline evidence only, independent of the shared fixture generator."""
import io
import json
import sqlite3
import struct
import tempfile
import unittest
import uuid
import zlib
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from forendock.native import evtx, remote_control
from forendock.protocol import BUDGET, FRAME, Fault, encode
from forendock.service import Service
from forendock.timeline import Timeline, events, time_fields
from forendock.workspace import digest, fingerprint

HEADER = b"\x0f\x01\x01\x00"
TICKS = 133485408001234567


def literal(value):
    raw = value.encode("utf-16le")
    return struct.pack("<BBH", 5, 1, len(raw)//2)+raw


def slot(index, kind=1, optional=False):
    return struct.pack("<BHB", 14 if optional else 13, index, kind)


def element(name, *children, **attrs):
    return name, children, attrs


def fragment(base, root, *, template=False):
    buf = bytearray(HEADER)

    def named(name):
        raw = name.encode("utf-16le")
        buf.extend(struct.pack("<IIHH", base+len(buf)+4, 0, 0, len(raw)//2)+raw+b"\0\0")

    def put(node):
        if isinstance(node, bytes):
            buf.extend(node)
            return
        name, children, attrs = node
        buf.append(0x41 if attrs else 1)
        if template:
            buf.extend(b"\xff\xff")
        start = len(buf)
        buf.extend(bytes(4))
        named(name)
        if attrs:
            pos = len(buf)
            buf.extend(bytes(4))
            for i, (k, v) in enumerate(attrs.items(), 1):
                buf.append(0x46 if i < len(attrs) else 6)
                named(k)
                put(v)
            struct.pack_into("<I", buf, pos, len(buf)-pos-4)
        if children:
            buf.append(2)
            for child in children:
                put(child)
            buf.append(4)
        else:
            buf.append(3)
        struct.pack_into("<I", buf, start, len(buf)-start-4)

    put(root)
    return bytes(buf)+b"\0"


def instance(base, root, slots, ref=None, ident=17):
    at = base+14 if ref is None else ref
    body = HEADER + struct.pack("<BBII", 12, 1, ident, at)
    if ref is None:
        template = fragment(at+24, root, template=True)
        body += struct.pack("<II12xI", 0, ident, len(template))+template
    body += struct.pack("<I", len(slots))
    values, descriptors = bytearray(), bytearray()
    for kind, value in slots:
        if callable(value):
            value = value(base+len(body)+len(slots)*4+len(values))
        if isinstance(value, str):
            value = value.encode("utf-16le")
        values.extend(value)
        descriptors.extend(struct.pack("<HBB", len(value), kind, 0))
    return body+descriptors+values+b"\0"


def chunk(*builders):
    raw = bytearray(65536)
    pos = 512
    for i, builder in enumerate(builders, 1):
        start = pos
        body = builder(pos+24)
        size = (28+len(body)+7) & ~7
        struct.pack_into("<IIQQ", raw, pos, 0x2a2a, size, i, TICKS+i)
        raw[pos+24:pos+24+len(body)] = body
        pos += size
        struct.pack_into("<I", raw, pos-4, size)
    struct.pack_into("<8sQQQQIIII", raw, 0, b"ElfChnk\0", 1, i, 1, i, 128, start, pos, zlib.crc32(raw[512:pos]))
    struct.pack_into("<I", raw, 124, zlib.crc32(raw[:120]+raw[128:512]))
    return raw


def log(*chunks):
    header = bytearray(4096)
    struct.pack_into("<8sQQQI4H", header, 0, b"ElfFile\0", 0, len(chunks)-1, 100, 128, 1, 3, 4096, len(chunks))
    struct.pack_into("<I", header, 124, zlib.crc32(header[:120]))
    return bytes(header)+b"".join(chunks)


def parse(*chunks):
    raw = log(*chunks)
    summary, facts = evtx.parse(io.BytesIO(raw), len(raw), lambda: None)
    return summary, [row for _, row, _ in facts]


def event(code, *fields):
    data = element("EventData", *(element("Data", literal(v), **({"Name": literal(k)} if k else {}))
                                 for k, v in fields))
    root = element("Event", element("System", element("EventID", literal(str(code)))), data)
    return lambda pos: fragment(pos, root)


class PayloadTests(unittest.TestCase):
    def test_direct_legacy_hex_id_unknown_literal_and_interleaved_names(self):
        code = struct.pack("<BBI", 5, 0x15, 4625)
        opaque = b"\x05\x62\x00\x04\x00\x0c"
        payload = element("EventData", element("Data", literal("first"), Name=literal("Status")),
                          element("Data", opaque, Name=literal("Opaque")),
                          element("Data", literal("last"), Name=literal("Status")))
        root = element("Event", element("System", element("EventID", code)), payload)
        block = chunk(lambda at: fragment(at, root))
        summary, rows = parse(block)
        row, = rows
        self.assertEqual(row["event_id"], 4625)
        self.assertEqual(row["event_data"]["Status"], ["first", "last"])
        value = row["event_data"]["Opaque"]
        self.assertEqual(value, {"type_code": 0x62, "raw_hex": opaque[2:].hex(),
                                 "chunk_offset": block.index(opaque)+2})
        self.assertEqual((summary["incomplete_payloads"], summary["unresolved"]), (1, 0))

    def test_checked_single_byte_variants_do_not_consume_neighbour(self):
        root = element("Event", element("System", element("EventID", slot(0, 6))), slot(1, 33, True))
        data = element("EventData", element("Data", slot(0), Name=slot(1)))
        def nested(pos):
            return instance(pos, data, [(1, "例"), (1, "TargetUserName")])
        raw = chunk(lambda pos: instance(pos, root, [(6, b"\x20\x12"), (33, nested)]),
                    event(104, ("Channel", "C")))
        end = 512+struct.unpack_from("<I", raw, 516)[0]-4
        free = struct.unpack_from("<I", raw, 48)[0]
        for offset in range(536, end):
            for value in (0, 0xff, 0x0e, 0x01, 0x0c):
                changed = raw.copy()
                changed[offset] = value
                struct.pack_into("<I", changed, 52, zlib.crc32(changed[512:free]))
                struct.pack_into("<I", changed, 124, zlib.crc32(changed[:120]+changed[128:512]))
                summary, rows = parse(changed)
                self.assertEqual((summary["records"], rows[-1]["event_id"]), (2, 104), (offset, value))
                encode(rows)

    def test_nested_depth_slot_and_expansion_limits(self):
        root = element("Event", element("System", element("EventID", literal("1102"))), slot(0, 33, True))
        middle = element("UserData", slot(0, 33, True))
        def inner(base):
            return instance(base, middle, [(33, lambda at: fragment(at, element("Address", literal("192.0.2.11"))))])
        raw = chunk(lambda at: instance(at, root, [(33, inner)]), event(104))
        for bound, value in [("MAX_FRAGMENTS", 1), ("MAX_DEPTH", 2), ("MAX_TOKENS", 1),
                             ("MAX_SLOTS", 0), ("MAX_EXPANDED", 8)]:
            with self.subTest(bound=bound), patch.object(evtx, bound, value):
                summary, rows = parse(raw)
                self.assertTrue(summary["partial"])
                self.assertEqual([r["record_id"] for r in rows], ["1", "2"])
                self.assertTrue("id_status" in rows[0] or "payload_status" in rows[0])
        _, rows = parse(raw)
        self.assertEqual(rows[0]["user_data"]["Address"], "192.0.2.11")

    def test_direct_fields_duplicates_and_categories(self):
        script = "第一行\r\n" + "  仅作课堂记录  \n"*350
        raw = chunk(event(4624, ("LogonType", "10"), ("TargetUserName", "甲"), ("IpAddress", "192.0.2.3"),
                          (None, "无名1"), ("TargetUserName", "乙"), (None, "无名2"), ("TargetUserName", "甲")),
                    event(4625, ("IpAddress", "2001:db8::1"), ("Status", "0xc000006d"), ("SubStatus", "0x0")),
                    event(4688, ("NewProcessName", "example.exe"), ("CommandLine", '  demo "原样"  '),
                          ("ParentProcessName", "lab.exe")),
                    event(4104, ("ScriptBlockText", script), ("ScriptBlockId", "a"), ("MessageNumber", "1"),
                          ("MessageTotal", "2"), ("Path", "D:\\课件.ps1")),
                    event(7045, ("ServiceName", "课程服务"), ("ImagePath", "D:\\class.exe")),
                    event(1102, ("SubjectUserName", "小明")))
        summary, rows = parse(raw)
        self.assertFalse(summary["partial"])
        self.assertEqual([r["category"] for r in rows], ["logon_success", "logon_failure", "process_creation",
                                                         "powershell_script_block", "service_install", "audit_clear"])
        self.assertEqual(rows[0]["event_data"]["TargetUserName"], ["甲", "乙", "甲"])
        self.assertEqual(rows[0]["event_data_unnamed"], ["无名1", "无名2"])
        self.assertEqual([r["value"] for r in rows[0]["event_data_items"]],
                         ["10", "甲", "192.0.2.3", "无名1", "乙", "无名2", "甲"])
        self.assertEqual(rows[0]["highlights"]["ip_address"], "192.0.2.3")
        self.assertEqual(rows[1]["highlights"]["ip_address"], "2001:db8::1")
        self.assertEqual(rows[1]["highlights"]["sub_status"], "0x0")
        self.assertEqual(rows[2]["highlights"]["command_line"], '  demo "原样"  ')
        self.assertEqual(rows[3]["highlights"]["script_block_text"], script)
        self.assertEqual(rows[3]["event_data"]["MessageTotal"], "2")
        self.assertEqual(rows[4]["highlights"]["image_path"], "D:\\class.exe")
        self.assertEqual(rows[5]["highlights"]["subject_user_name"], "小明")

    def test_outer_and_inner_templates_reuse_independent_slots_and_chunk_offsets(self):
        sid = b"\x01\x02\x00\x00\x00\x00\x00\x05"+struct.pack("<II", 21, 1001)
        system = element("System", element("Provider", Name=slot(0), Guid=slot(1, 15)),
                         element("EventID", slot(2, 6), Qualifiers=slot(3, 6, True)),
                         element("Security", UserID=slot(4, 19)), element("Channel", literal("Security")),
                         element("Computer", slot(5)))
        root = element("Event", system, slot(6, 33, True))
        data = element("EventData", element("Data", slot(0), Name=literal("IpAddress")),
                       element("Data", slot(1, 0x61), Name=literal("Opaque")),
                       element("Data", slot(2, 8), Name=literal("IpPort")),
                       element("Data", slot(3, 1, True), Name=literal("Omitted")))
        refs = {}
        def build(code, address):
            def outer(base):
                def nested(pos):
                    inner = instance(pos, data, [(1, address), (0x61, b"\0\xaa\xbb"),
                                                 (8, struct.pack("<I", 3389)), (0, b"")], refs.get("inner"), 42)
                    refs["inner"] = refs.get("inner", pos+14)
                    return inner
                slots = [(1, "Sample"), (15, bytes(16)), (6, struct.pack("<H", code)),
                         (6, b"\x03\0"), (19, sid), (1, "计算机A"), (33, nested)]
                body = instance(base, root, slots, refs.get("outer"))
                refs["outer"] = refs.get("outer", base+14)
                return body
            return outer
        good = chunk(build(4624, "192.0.2.12"), build(4625, "192.0.2.14"))
        bad = good.copy()
        bad[558] ^= 1
        summary, rows = parse(bad, good)
        self.assertEqual((summary["invalid_chunks"], summary["unresolved"], summary["records"]), (1, 0, 2))
        self.assertEqual([r["event_data"]["IpAddress"] for r in rows], ["192.0.2.12", "192.0.2.14"])
        for r in rows:
            self.assertEqual((r["channel"], r["provider"], r["computer"], r["qualifiers"], r["security_sid"]),
                             ("Security", "Sample", "计算机A", 3, "S-1-5-21-1001"))
            self.assertEqual(struct.unpack_from("<H", log(bad, good), r["event_id_offset"])[0], r["event_id"])
            self.assertNotIn("Omitted", r["event_data"])
            self.assertEqual(r["highlights"]["ip_port"], 3389)
            opaque, = r["unknown_values"]
            self.assertEqual(r["event_data"]["Opaque"], opaque)
            self.assertEqual((opaque["type_code"], opaque["raw_hex"]), (0x61, "00aabb"))
            self.assertEqual(good[opaque["chunk_offset"]:opaque["chunk_offset"]+3], b"\0\xaa\xbb")
        with self.assertRaisesRegex(Fault, "CRC32"):
            parse(bad)

    def test_nested_direct_user_data_and_opaque_binary(self):
        root = element("Event", element("System", element("EventID", literal("1149"))), slot(0, 14, True))
        user = element("UserData", element("EventXML", element("Param1", literal("甲")),
                                           element("Param2", literal("LAB")), element("Param3", literal("192.0.2.7")),
                                           element("Param3", literal("192.0.2.8")), xmlns=literal("urn:demo")))
        _, rows = parse(chunk(lambda pos: instance(pos, root, [(14, lambda base: fragment(base, user))])))
        self.assertEqual(rows[0]["user_data"]["EventXML"]["@xmlns"], "urn:demo")
        self.assertEqual(rows[0]["user_data"]["EventXML"]["Param3"], ["192.0.2.7", "192.0.2.8"])
        self.assertEqual(rows[0]["highlights"], {"target_user_name": "甲", "target_domain_name": "LAB",
                                                 "ip_address": ["192.0.2.7", "192.0.2.8"]})

    def test_types_endianness_and_invalid_width(self):
        guid = uuid.UUID("11223344-5566-7788-99aa-bbccddeeff00")
        examples = [(1, "中文", "中文"), (2, b"caf\xe9\0", "café"),
                    (13, b"\x01\0\0\0", True), (13, b"\0", False), (14, b"\0\xaa\xff", "00aaff"),
                    (15, guid.bytes_le, str(guid)), (17, struct.pack("<Q", TICKS), "2024-01-01T00:00:00.123456700Z"),
                    (18, struct.pack("<8H", 2024, 2, 4, 29, 5, 6, 7, 89), "2024-02-29T05:06:07.089"),
                    (20, b"\x78\x56\x34\x12", "0x12345678"), (21, b"\x20"+bytes(7), "0x0000000000000020"),
                    (0x81, "甲\0乙\0", ["甲", "乙"]), (0x84, b"\x01\x02", [1, 2])]
        for i, width in enumerate((1, 2, 4, 8)):
            examples.extend([(3+i*2, b"\xff"*width, -1), (4+i*2, b"\xff"*width, 2**(8*width)-1)])
        data = element("EventData", *(element("Data", slot(i, kind)) for i, (kind, _, _) in enumerate(examples)),
                       element("Data", slot(len(examples), 18)))
        root = element("Event", element("System", element("EventID", literal("104"))), data)
        values = [(k, v) for k, v, _ in examples]+[(18, b"\x00")]
        _, rows = parse(chunk(lambda pos: instance(pos, root, values)))
        self.assertEqual(rows[0]["event_data_unnamed"][:-1], [v for _, _, v in examples])
        self.assertEqual(rows[0]["event_data_unnamed"][-1]["raw_hex"], "00")

    def test_no_id_inference_fragment_and_file_limits(self):
        fake = element("Event", element("EventData", element("EventID", literal("4624"))))
        broken = element("Event", element("System", element("EventID", literal("4104"))), slot(0, 33))
        raw = chunk(lambda pos: fragment(pos, fake),
                    lambda pos: instance(pos, broken, [(33, HEADER+b"\x0c")]), event(7045))
        summary, rows = parse(raw)
        self.assertEqual((summary["unresolved"], len(rows)), (1, 3))
        self.assertIsNone(rows[0]["event_id"])
        self.assertNotIn("category", rows[0])
        self.assertEqual(rows[1]["event_id"], 4104)
        self.assertIn("payload_status", rows[1])
        self.assertEqual(rows[2]["event_id"], 7045)
        with patch.object(evtx, "MAX_OUTPUT", 1):
            summary, rows = parse(raw)
        self.assertEqual((summary["next_offset"], rows), (4096+512, []))

    def test_classification_covers_all_requested_ids(self):
        ids = [4624, 4625, 4634, 4647, 4648, 1149, 21, 22, 24, 25, 4778, 4779, 4672,
               4720, 4722, 4724, 4726, 4728, 4732, 4756, 4688, 4698, 4699, 4702,
               7045, 106, 200, 4104, 1102, 104]
        _, rows = parse(chunk(*(event(code) for code in ids)))
        self.assertEqual([r["event_id"] for r in rows if r.get("category")], ids)


class CaseTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.service = Service(root/"work")
        self.addCleanup(self.service.close)
        self.source = root/"sample"
        self.source.mkdir()

    def write(self, name, raw):
        path = self.source/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw if isinstance(raw, bytes) else raw.encode())

    def db(self, name, sql):
        path = self.source/name
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript(sql)
        return path

    def call(self, method, **kw):
        response = self.service.call(method, kw)
        self.assertLessEqual(len(encode(response)), FRAME)
        self.assertLessEqual(len(encode(response["data"])), BUDGET)
        return response["data"]

    def pages(self, method, **kw):
        cursor, rows = 0, []
        while cursor is not None:
            page = self.call(method, cursor=cursor, **kw)
            rows.extend(page["items"])
            cursor = page["next"]
        return rows

    def detail(self, ident):
        parts, cursor = [], 0
        while cursor is not None:
            page = self.call("analysis.detail", id=ident, cursor=cursor)
            parts.append(page["text"])
            cursor = page["next"]
        return json.loads("".join(parts))

    def ingest(self):
        before = {p: (fingerprint(p.stat()), digest(p)) for p in self.source.rglob("*") if p.is_file()}
        result = self.service.engine.submit(self.source, wait=True)
        self.assertEqual(result["data"]["state"], "SUCCEEDED")
        self.items = json.loads(Path(result["artifact_path"]).read_bytes())["items"]
        self.assertEqual([f for item in self.items for f in item["entities"] if f["type"] == "warning"], [])
        self.assertEqual(result["data"]["warnings"], 0)
        self.assertEqual({p: (fingerprint(p.stat()), digest(p)) for p in before}, before)
        return result["data"]

    def facts(self, kind):
        return [f for item in self.items for f in item["entities"] if f["type"] == kind]

    def values(self, kind):
        return [f["data"] for f in self.facts(kind)]


class EvidenceClockTests(CaseTests):
    def test_event_card_keeps_exact_clock_and_filetime_source_with_added_metadata(self):
        system = element("System", element("Provider", Name=literal("Lab")),
                         element("EventID", literal("6005"), Qualifiers=literal("7")))
        raw = log(chunk(lambda at: fragment(at, element("Event", system))))
        self.write("System.evtx", raw)
        self.ingest()
        hit, = self.pages("analysis.search", kind="windows_event")
        data = hit["data"]
        # The default native bridge orders object keys, and a desktop card shows eight fields.
        visible = dict(sorted(data.items())[:8])
        self.assertIn(data["timestamp_utc"], json.dumps(visible))
        self.assertEqual(visible["event_id"], 6005)
        source = data["clock_source"]
        start, stop = source["byte_range"]
        self.assertEqual((start, stop), (hit["offset"]+16, hit["offset"]+24))
        self.assertEqual(int.from_bytes(raw[start:stop], "little"), int(data["filetime"]))
        self.assertEqual(source["utc"], "2024-01-01T00:00:00.123456800Z")
        self.assertEqual(len(self.pages("analysis.timeline")), 1)

    def test_mixed_case_rebuild_preserves_ids_and_nanosecond_boundaries(self):
        self.write("sys.evtx", log(chunk(event(4624, ("IpAddress", "192.0.2.3")))))
        self.db("backup.db", """CREATE TABLE logs(uid,log,addtime);
                INSERT INTO logs VALUES(1,'检查','2024-01-01T08:00:00.123456799+08:00');""")
        self.write("ToDesk/host.log",
                   "2024-01-01T00:00:00.123456801Z incoming connected local ClientId=111111 RemoteId=222222\n"
                   "2024-01-01 08:00:00 incoming connected peer_id=222222 targetId=333333\n")
        self.db("webui.db", """CREATE TABLE chat_message(id,chat_id,role,content,model,created_at);
                INSERT INTO chat_message VALUES('m1','c1','assistant','样例','m','1704067200.123456802');""")
        self.ingest()
        rows = self.pages("analysis.timeline")
        self.assertEqual([r["data"]["kind"] for r in rows],
                         ["panel_log", "windows_event", "remote_session", "ai_chat_message"])
        self.assertEqual(self.pages("analysis.timeline", since="1704067200.1234568",
                                    until="1704067200.123456801"), rows[1:3])
        session, ambiguous = self.values("remote_session")
        self.assertEqual(session["peer_id"], "222222")
        self.assertNotIn("peer_id", ambiguous)
        self.assertEqual(ambiguous["peer_conflicts"], ["222222", "333333"])
        ws = self.service.ws
        ws.delete("schema", "timeline")
        ws.db.execute("DELETE FROM clock_events")
        Timeline(ws, self.service.engine.index.timeline.settings)
        self.assertEqual(self.pages("analysis.timeline"), rows)
        for entry in rows:
            detail = self.detail(entry["id"])
            self.assertEqual(detail["type"], entry["data"]["kind"])
            self.assertEqual(detail["data"]["epoch"], entry["data"]["epoch"])

    def test_long_script_utc_and_entity_byte_offsets(self):
        script = "记录首部\n" + "  原始内容 🧭\r\n"*500 + "末尾记号"
        raw = log(chunk(event(4104, ("ScriptBlockText", script), ("Path", "sample.ps1"))))
        self.write("logs/record.evtx", raw)
        self.ingest()
        hit, = self.pages("analysis.search", kind="windows_event", filter="末尾记号")
        self.assertTrue(hit["data"]["detail_paged"])
        tick, = self.pages("analysis.timeline", uri=hit["uri"])
        self.assertEqual((tick["id"], tick["offset"]), (hit["id"], 4096+512))
        self.assertEqual(tick["data"]["epoch"], "1704067200.1234568")
        data = self.detail(tick["id"])["data"]
        self.assertEqual(data["event_data"]["ScriptBlockText"], script)
        where = 4096+data["event_data_items"][0]["chunk_offset"]
        expected = script.encode("utf-16le")
        self.assertEqual(raw[where:where+len(expected)], expected)

    def test_no_borrowed_zone_at_index_time_or_backfill(self):
        for text in ("2024-01-01 08:00:00", "2024-01-01 08:00:00+08:71",
                     "2024-02-30T01:00:00Z", "1704067200", "2024-01-01T00:00:00.1234567891Z"):
            row = time_fields(text)
            self.assertNotIn("epoch", row)
            self.assertEqual(row["local_time_raw"], text)
        self.assertEqual(time_fields("-1", unix_unit="ms")["epoch"], "-0.001")
        self.assertEqual(time_fields("1704067200123.000001", unix_unit="auto")["epoch"], "1704067200.123000001")
        self.assertEqual(time_fields("2024-01-01 00:00:00 -03:30")["timestamp_utc"], "2024-01-01T03:30:00Z")
        data = {"epoch": "1704067200", "timezone_explicit": False, "end_epoch": "1704067201",
                "end_timezone_explicit": True}
        fact = {"track": "computer", "type": "remote_session", "data": data}
        self.assertEqual([r[3] for r in events("id", "uri", fact)], ["end_epoch"])
        self.write("TeamViewer/Connections.txt",
                   "111222333\t机房A\t2024-01-01 08:00:00\t2024-01-01T08:00:02+08:00\n")
        self.ingest()
        self.assertEqual(self.service.ws.db.execute("SELECT count(*) FROM clock_events").fetchone()[0], 1)
        tick, = self.pages("analysis.timeline")
        self.assertEqual((tick["data"]["field"], tick["data"]["epoch"]), ("end_epoch", "1704067202"))


class RemoteTests(CaseTests):
    def test_labelled_session_times_preserve_the_prefix_and_own_direction(self):
        self.write("AnyDesk/ad.trace",
                   "outgoing connected peer_id=876543 hostname=lab start_time=2024-01-01T00:00:01Z "
                   "end_time=2024-01-01T08:00:04.002+08:00\n"
                   "incoming session peer_id=009900 start=2024-01-01 08:00:07 end=2024-01-01 08:00:19\n")
        self.ingest()
        first, second = self.values("remote_session")
        self.assertEqual((first["direction"], first["hostname"], first["peer_id"]), ("outgoing", "lab", "876543"))
        self.assertEqual(second["direction"], "incoming")
        self.assertEqual(second["end_local_time_raw"], "2024-01-01 08:00:19")
        rows = self.pages("analysis.timeline")
        self.assertEqual([r["data"]["epoch"] for r in rows], ["1704067201", "1704067204.002"])
        self.assertEqual(rows[0]["id"], rows[1]["id"])

    def test_no_prefix_coercion_of_timezone_or_relay(self):
        stamps = ("2024-01-01 08:00:00 UTC+8", "2024-01-01 08:00:00+08:00:33",
                  "2024-01-01 08:00:00Z+08:00", "2024-01-01 08:00:00+08:77")
        self.write("ToDesk/host.log", "".join(
            f"{stamp} incoming connected peer=123456 relay_ip=192.0.2.9:3322\n" for stamp in stamps))
        self.ingest()
        first, *invalid = self.values("remote_session")
        self.assertEqual(first["timestamp_raw"], stamps[0])
        self.assertEqual(first["epoch"], "1704067200")
        self.assertNotIn("peer_ip", first)
        self.assertEqual([row["local_time_raw"] for row in invalid], list(stamps[1:]))
        self.assertTrue(all(not row["timezone_explicit"] and "epoch" not in row for row in invalid))
        self.assertEqual([r["line"] for r in self.pages("analysis.timeline")], [1])

    def test_only_complete_lines_and_explicit_matching_ids(self):
        first = "2024-01-01 00:00:01Z incoming connected peer=001122 local ip=192.0.2.1 remote ip=192.0.2.2\r\n"
        self.write("ToDesk/2024.log", first+"2024-01-01 00:00:02Z outgoing connected peer=222111 错位末行")
        with patch.object(remote_control, "LOG_BYTES", len(first.encode())+56):
            self.ingest()
        row, = self.values("remote_session")
        self.assertEqual((row["peer_ip"], row["peer_id"], row["line"]), ("192.0.2.2", "001122", 1))
        self.assertTrue(any("远控日志" in v["reason"] for v in self.values("review")))

    def test_content_fingerprints_and_conflicting_config(self):
        self.write("a/config.ini", "[ToDesk]\nClientId=000001\nClientId=000002\nAuthPass=  a=b  \n")
        self.write("b/config.ini", "[base]\nfastcode=009900\nbind_account=课堂\n")
        self.write("system.conf", "ad.anynet.id=321123\nad.anynet.alias=room@ad\n")
        self.write("other/ordinary.ini", "[ToDesk]\nClientId=55555\n")
        self.write("ad.trace", "Outgoing connected peer_id=1234567\n"
                   "2024-01-01 08:00:02 incoming connection request: 555666777\n")
        self.ingest()
        configs = {r["product"]: r for r in self.values("remote_config")}
        self.assertEqual(len(self.values("remote_config")), 3)
        self.assertEqual(configs["AnyDesk"]["local_id"], "321123")
        self.assertEqual(configs["SunLogin"]["account"], "课堂")
        self.assertNotIn("local_id", configs["ToDesk"])
        self.assertEqual(configs["ToDesk"]["conflicts"]["local_id"], ["000001", "000002"])
        self.assertEqual(configs["ToDesk"]["properties"]["AuthPass"], "  a=b  ")
        self.assertEqual([e["peer_id"] for e in self.values("remote_session")], ["1234567", "555666777"])
        self.assertEqual(self.pages("analysis.timeline"), [])

    def test_four_clients_and_unzoned_clock_exclusion(self):
        self.write("ToDesk/config.ini", "[General]\r\nClientId=001234567\r\nVersion=4.7\r\n"
                   "LoginAccount=练习号\r\nPhone=00000000000\r\nEmail=a@example.test\r\n"
                   "TempPassword=  #课堂=1;  \r\nSecurityPassword=\r\nTempPassword=重复\r\n")
        self.write("SunLoginClient/config.ini", "[base]\nfastcode=990011\nBindAccount=合成用户\n".encode("utf-16"))
        self.write("AnyDesk/system.conf", "ad.anynet.id=123456789\nad.anynet.alias=lab@ad\n")
        self.write("AnyDesk/user.conf", "ad.user.alias=示例\n")
        self.write("ToDesk/log/2024.log", "noise\r\n2024-01-01T08:00:00.123456789+08:00 outgoing connected "
                   "peer_id=00222222 ip=192.0.2.9:4001 session_id=01\r\n"
                   "2024-01-01 08:00:02 disconnected session_id=01\r\n"
                   "2024-01-01 08:00:03 incoming connection established peer=00333333 remote_ip=192.0.2.10\r\n"
                   '2024-01-01T00:00:04Z file transfer outgoing peer=00333333 path="D:\\上课 1.txt"\r\n')
        self.write("向日葵/history.log", ("2024-01-01 08:00:04 被控连接成功 对端ID=112233 IP=192.0.2.11\n"
                   "2024-01-01 08:00:05 +0800 主控连接成功 对端=223344 ip=[2001:db8::1]:2024\n"
                   "2024-01-01 08:00:06 文件传输 对端=223344 路径=D:\\练习.txt\n").encode("gb18030"))
        self.write("AnyDesk/ad.trace", "info 2024-01-01 08:01:02 Outgoing session to 456789123 hostname=lab-pc\n")
        self.write("AnyDesk/ad_svc.trace", "2024-01-01 00:02:03 UTC Incoming connection request from 333444555\n")
        self.write("TeamViewer/Connections_incoming.txt", "00123456\t实验室 A\t01.01.2024 08:10:10\t"
                   "01.01.2024 08:12:13\tLocal\tRemoteControl\n")
        self.write("TeamViewer/Connections.txt", "66778899\tlab-b\t2024-01-01T00:10:00Z\t"
                   "2024-01-01T08:11:00+08:00\tLocal\tRemoteControl\n")
        self.ingest()
        configs = self.values("remote_config")
        self.assertEqual(len(configs), 4)
        desk, = [e for e in configs if e["product"] == "ToDesk"]
        self.assertEqual((desk["local_id"], desk["version"], desk["account"], desk["phone"], desk["email"]),
                         ("001234567", "4.7", "练习号", "00000000000", "a@example.test"))
        self.assertEqual(desk["properties"]["TempPassword"], ["  #课堂=1;  ", "重复"])
        self.assertEqual(desk["password_configured"], {"TempPassword": [True, True], "SecurityPassword": False})
        self.assertEqual([e["line"] for e in desk["entries"] if e["key"] == "TempPassword"], [7, 9])
        sun, = [e for e in configs if e["product"] == "SunLogin"]
        self.assertEqual((sun["account"], sun["local_id"]), ("合成用户", "990011"))
        self.assertCountEqual([e["alias"] for e in configs if e["product"] == "AnyDesk"], ["lab@ad", "示例"])
        sessions = self.values("remote_session")
        self.assertEqual(len(sessions), 9)
        for product in ("ToDesk", "SunLogin", "AnyDesk", "TeamViewer"):
            self.assertEqual({e["direction"] for e in sessions if e["product"] == product}, {"incoming", "outgoing"})
        self.assertEqual({e["peer_id"] for e in sessions},
                         {"00222222", "00333333", "112233", "223344", "456789123", "333444555", "00123456", "66778899"})
        by_peer = {e["peer_id"]: e for e in sessions if e["action"] != "disconnected"}
        self.assertEqual((by_peer["00222222"]["peer_ip"], by_peer["00222222"]["peer_port"]), ("192.0.2.9", 4001))
        self.assertEqual((by_peer["223344"]["peer_ip"], by_peer["223344"]["peer_port"]), ("2001:db8::1", 2024))
        self.assertEqual(by_peer["00222222"]["end_line"], 3)
        self.assertEqual(by_peer["00222222"]["epoch"], "1704067200.123456789")
        self.assertEqual(by_peer["456789123"]["hostname"], "lab-pc")
        self.assertEqual(by_peer["333444555"]["action"], "requested")
        self.assertEqual(by_peer["00123456"]["hostname"], "实验室 A")
        self.assertEqual(by_peer["00123456"]["end_local_time_raw"], "01.01.2024 08:12:13")
        self.assertEqual(by_peer["66778899"]["end_timestamp_utc"], "2024-01-01T00:11:00Z")
        self.assertEqual(by_peer["00333333"]["local_time_raw"], "2024-01-01 08:00:03")
        self.assertFalse(by_peer["00333333"]["timezone_explicit"])
        self.assertNotIn("epoch", by_peer["00333333"])
        self.assertCountEqual([(f["line"], f["data"]["path"]) for f in self.facts("remote_transfer")],
                              [(5, "D:\\上课 1.txt"), (3, "D:\\练习.txt")])
        rows = self.pages("analysis.timeline", track="computer")
        self.assertEqual([(r["name"], r["line"], r["data"]["field"]) for r in rows],
                         [("2024.log", 2, "epoch"), ("2024.log", 5, "epoch"), ("history.log", 2, "epoch"),
                          ("ad_svc.trace", 1, "epoch"), ("Connections.txt", 1, "epoch"),
                          ("Connections.txt", 1, "end_epoch")])
        self.assertEqual(rows[0]["data"]["local"], "2024-01-01T08:00:00.123456789+08:00")
        self.assertEqual(self.detail(rows[0]["id"])["data"], by_peer["00222222"])

    def test_unrelated_logs_config_and_ambiguous_sessions(self):
        self.write("config.ini", "[General]\nUserName=A\nPassword=课堂\nID=10001\n")
        self.write("misc/system.conf", "alias=network\nid=0011\n")
        self.write("service.log", "2024-01-01T00:00:00Z incoming connection peer_id=12345678\n")
        self.write("misc/Connections.txt", "chat\t2024-01-01T08:00:00Z\t2024-01-01T08:00:03Z\n")
        self.write("ToDesk/info.log", "2024-01-01T00:00:00Z connected server_ip=192.0.2.13\n"
                   "2024-01-01 08:00:00 outgoing connection failed peer=111222\n"
                   "2024-01-01 08:00:01 incoming connected session_id=dup peer=111222\n"
                   "2024-01-01 08:00:02 outgoing connected session_id=dup peer=222333\n"
                   "2024-01-01 08:00:03 disconnected session_id=dup\n")
        self.ingest()
        self.assertFalse(self.facts("remote_config"))
        rows = self.values("remote_session")
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[0]["action"], "failed")
        self.assertTrue(all("end_line" not in r and "start_line" not in r for r in rows))
        self.assertEqual(rows[-1]["direction"], "unknown")
        self.assertFalse(self.pages("analysis.timeline", track="computer"))


class PanelTests(CaseTests):
    def test_without_rowid_timeline_to_original_cell_and_overflow(self):
        path = self.db("default.db", """
            CREATE TABLE crontab(name TEXT PRIMARY KEY,sBody TEXT,addtime INTEGER) WITHOUT ROWID;
            CREATE INDEX by_time ON crontab(addtime DESC);
            INSERT INTO crontab VALUES('z','短记录',1704067201);
        """)
        script = "课堂开头" + "记录 1 \n"*2200 + "这是末尾"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("INSERT INTO crontab VALUES(?,?,?)", ("a", script, 1704067200))
        self.ingest()
        tick, other = self.pages("analysis.timeline", track="server")
        self.assertEqual((tick["line"], other["line"]), (1, 2))
        data = self.detail(tick["id"])["data"]
        proof = self.call("sql.locate", uri=tick["uri"], table=data["table"], line=tick["line"])
        self.assertEqual(proof["key"], {"name": "a"})
        self.assertEqual(proof["physical_status"], "located")
        chunks = self.pages("sql.locate", uri=tick["uri"], table=data["table"], line=tick["line"])
        self.assertGreater(len(chunks), 1)
        raw = path.read_bytes()
        parts = [raw[start:end] for start, end in (c["byte_range"] for c in chunks)]
        # The cell ends with a big-endian overflow pointer. The later ranges exclude their links.
        self.assertEqual(int.from_bytes(parts[0][-4:], "big"), chunks[1]["page"])
        self.assertTrue(script.encode() in parts[0][:-4]+b"".join(parts[1:]))
        self.assertEqual(data["row"]["sBody"], script)

    def test_explicit_epoch_fields_and_calendar_fallback_across_schemas(self):
        self.db("backup.db", """CREATE TABLE logs(uid,log,epoch_ms);
                INSERT INTO logs VALUES(3,'样例',1234);""")
        self.db("core.db", """CREATE TABLE cronjobs(script,createdAtMs,updated_at);
                INSERT INTO cronjobs VALUES('正文',0,1704067200);""")
        self.db("webui.db", """CREATE TABLE chat_message(id,chat_id,role,content,timestamp,created_at);
                INSERT INTO chat_message VALUES(1,2,'user','问题','2024-01-01 08:00:00','2024-01-01T00:00:00Z');""")
        self.ingest()
        rows = self.pages("analysis.timeline")
        self.assertEqual([(r["data"]["kind"], r["data"]["epoch"]) for r in rows],
                         [("panel_crontab", "0"), ("panel_log", "1.234"), ("ai_chat_message", "1704067200")])
        records = [self.detail(r["id"])["data"] for r in rows]
        self.assertEqual([d["time_column"] for d in records], ["createdAtMs", "epoch_ms", "created_at"])
        self.assertEqual(records[-1]["row"]["timestamp"], "2024-01-01 08:00:00")

    def test_bt_all_families_full_values_missing_columns_and_clock(self):
        path = self.db("default.db", """
            CREATE TABLE Users(id,username,password,salt,email,phone,update_time,extra);
            INSERT INTO Users VALUES(1,'课堂甲',' dummy_hash=1 ','示例盐','a@example.test','000',1704067200,x'00ff');
            CREATE TABLE config(backup_path,server); INSERT INTO config VALUES('/srv/备份','demo');
            CREATE TABLE sites(id,name,path); INSERT INTO sites VALUES(2,'site.example.test','/srv/my site');
            CREATE TABLE domain(pid,name); INSERT INTO domain VALUES(2,'site.example.test');
            CREATE TABLE binding(pid,domain); INSERT INTO binding VALUES(2,'site.example.test');
            CREATE TABLE databases(name,username,password,accept); INSERT INTO databases VALUES('demo','lab','样例=#  ','local');
            CREATE TABLE ftps(name,password,path,status); INSERT INTO ftps VALUES('demo',' 示例 ', '/srv/课件',1);
            CREATE TABLE firewall(port,protocol,strategy,ps,addtime);
            INSERT INTO firewall VALUES('4001','tcp','allow','课堂',1704067201);
            CREATE TABLE crontab(name,sType,cycle,sBody,echo,status,addtime, "time");
            CREATE TABLE logs(type,log,addtime,uid,ip);
            INSERT INTO logs VALUES('操作','示例一','2024-01-01T08:00:02.000000001+08:00',1,'192.0.2.7');
            INSERT INTO logs VALUES('操作',CAST(x'ff' AS TEXT),'2024-01-01 08:00:03',2,'192.0.2.8');
            INSERT INTO logs VALUES('操作','示例三',1704067203000,3,'192.0.2.9');
            CREATE TABLE backup(filename); INSERT INTO backup VALUES('a.zip');
            CREATE TABLE tasks(id); INSERT INTO tasks VALUES(5);
            CREATE TABLE database_servers(host); INSERT INTO database_servers VALUES('db.example.test');
            CREATE TABLE task_list(name); INSERT INTO task_list VALUES('记录');
            CREATE TABLE connections(host); INSERT INTO connections VALUES('host.example.test');
            CREATE TABLE clients(id); INSERT INTO clients VALUES(3);
            CREATE VIEW login_logs AS SELECT * FROM logs;
        """)
        body = "  课堂演示\n" + "记录甲\n"*1200+"  \r\n"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("INSERT INTO crontab VALUES(?,?,?,?,?,?,?,?)",
                       ("备份", "week", 2, body, "原始内容 # ;", 1, 1704067201, 1704067299))
        self.db("bt/system.db", "CREATE TABLE sites(name); INSERT INTO sites VALUES('missing-root.test');")
        self.db("bt/backup.db", "CREATE TABLE backup(pid); INSERT INTO backup VALUES(1);")
        self.ingest()
        types = {f["type"] for item in self.items for f in item["entities"] if f["type"].startswith("panel_")}
        self.assertEqual(types, {"panel_"+k for k in ("user", "config", "site", "domain", "binding", "database",
                                                       "ftp", "firewall", "crontab", "log", "backup", "task",
                                                       "database_server", "task_list", "connection", "client")})
        user, = self.values("panel_user")
        self.assertEqual((user["table"], user["panel"]), ("Users", "bt"))
        self.assertEqual(user["row"], dict(id=1, username="课堂甲", password=" dummy_hash=1 ", salt="示例盐",
                                           email="a@example.test", phone="000", update_time=1704067200,
                                           extra={"blob_hex": "00ff"}))
        self.assertEqual(self.values("panel_database")[0]["row"]["password"], "样例=#  ")
        self.assertEqual(self.values("panel_ftp")[0]["row"]["password"], " 示例 ")
        self.assertEqual(self.values("panel_firewall")[0]["row"]["strategy"], "allow")
        self.assertEqual(len(self.values("panel_backup")), 2)
        self.assertCountEqual([(s["domain"], s["root"]) for s in self.values("panel_site")],
                              [("site.example.test", "/srv/my site"), ("missing-root.test", None)])
        self.assertEqual(self.values("panel_log")[1]["row"]["log"], {"text_hex": "ff", "encoding": "invalid_utf8"})
        job, = self.pages("analysis.search", kind="panel_crontab", filter="记录甲")
        self.assertTrue(job["data"]["detail_paged"])
        full = self.detail(job["id"])["data"]
        self.assertEqual((full["row"]["sBody"], full["row"]["echo"]), (body, "原始内容 # ;"))
        self.assertEqual(full["time_column"], "addtime")
        times = self.pages("analysis.timeline", track="server")
        self.assertEqual([(r["data"]["epoch"], r["line"]) for r in times],
                         [("1704067201", 1), ("1704067202.000000001", 1), ("1704067203", 3)])
        self.assertEqual(times[0]["id"], job["id"])
        self.assertEqual(self.detail(times[1]["id"])["data"]["row"]["log"], "示例一")

    def test_onepanel_audit_and_core_db_signature(self):
        self.db("panel/1Panel.db", """
            CREATE TABLE settings(key,value); INSERT INTO settings VALUES('mode','原值');
            CREATE TABLE users(id,name); INSERT INTO users VALUES(1,'小甲');
            CREATE TABLE websites(primary_domain,site_dir); INSERT INTO websites VALUES('shop.test','/srv/store');
            CREATE TABLE website_proxies(website_id,proxy_pass); INSERT INTO website_proxies VALUES(1,'lab');
            CREATE TABLE database_mysqls(name,username,password); INSERT INTO database_mysqls VALUES('db','lab','样例');
            CREATE TABLE firewall_rules(port); INSERT INTO firewall_rules VALUES('4040');
            CREATE TABLE hosts(addr); INSERT INTO hosts VALUES('192.0.2.2');
            CREATE TABLE containers(name); INSERT INTO containers VALUES('worker');
            CREATE TABLE cronjobs(name,spec,command,script,created_at,updated_at);
            INSERT INTO cronjobs VALUES('演示','0 0 * * *','  课堂命令  ','示例正文 ','2024-01-01T08:00:01+08:00',1704067999);
            INSERT INTO cronjobs VALUES('每周','1 0 * * 1',NULL,'示例二',NULL,1704067600);
            CREATE TABLE operation_logs(id,detail,ip,created_at);
            INSERT INTO operation_logs VALUES(1,'操作一','192.0.2.5',1704067202001);
            CREATE TABLE login_logs(ip,status,login_time);
            INSERT INTO login_logs VALUES('192.0.2.5','Success','2024-01-01 08:00:03');
            INSERT INTO login_logs VALUES('192.0.2.5','Fail','2024-01-01T00:00:04Z');
        """)
        self.db("panel/core.db", "CREATE TABLE cronjobs(script); INSERT INTO cronjobs VALUES('静态样例');")
        self.db("misc/core.db", "CREATE TABLE users(name); INSERT INTO users VALUES('路人');"
                "CREATE TABLE settings(k,v); INSERT INTO settings VALUES(1,2);")
        self.db("misc/1Panel.db", "CREATE TABLE random(k,v); INSERT INTO random VALUES(1,2);")
        self.db("misc/default.db", "CREATE TABLE logs(note); INSERT INTO logs VALUES('ignore');")
        self.ingest()
        self.assertEqual(len(self.values("panel_user")), 1)
        self.assertEqual(len(self.values("panel_config")), 1)
        for suffix in ("site", "proxy", "database", "firewall", "host", "container", "log"):
            item, = self.values("panel_"+suffix)
            self.assertEqual(item["panel"], "1panel")
        self.assertEqual(self.values("panel_site")[0]["domain"], "shop.test")
        self.assertEqual(self.values("panel_database")[0]["row"]["password"], "样例")
        self.assertEqual(len(self.values("panel_crontab")), 3)
        cron, = [r for r in self.values("panel_crontab") if "epoch" in r]
        self.assertEqual((cron["row"]["command"], cron["row"]["script"]), ("  课堂命令  ", "示例正文 "))
        rows = self.pages("analysis.timeline", track="server", filter="1Panel.db")
        self.assertEqual([(r["data"]["kind"], r["data"]["epoch"]) for r in rows],
                         [("panel_crontab", "1704067201"), ("panel_log", "1704067202.001"),
                          ("panel_login", "1704067204")])
        self.assertEqual(self.detail(rows[-1]["id"])["data"]["row"]["status"], "Fail")

    def test_partial_table_does_not_hide_next_table(self):
        self.db("default.db", "CREATE TABLE users(name); INSERT INTO users VALUES('a'),('b'),('c');"
                "CREATE TABLE logs(ip); INSERT INTO logs VALUES('192.0.2.17');")
        with patch("forendock.analyzers.server.PANEL_LIMIT", 2):
            self.ingest()
        self.assertEqual([r["row"]["name"] for r in self.values("panel_user")], ["a", "b"])
        self.assertEqual(self.values("panel_partial")[0]["issues"][0]["next_line"], 3)
        self.assertEqual(self.values("panel_log")[0]["row"]["ip"], "192.0.2.17")


class ChatTests(CaseTests):
    def test_sample_limit_cannot_manufacture_a_unique_join(self):
        self.db("chatbox.sqlite", """
            CREATE TABLE sessions(id, name); INSERT INTO sessions VALUES('x','第一项'),('x','第二项');
            CREATE TABLE messages(id,session_id,role,text);
            INSERT INTO messages VALUES(1,'x','assistant','甲答'),(1,'x','assistant','乙答');
            CREATE TABLE tool_calls(call_id,message_id,name,arguments);
            INSERT INTO tool_calls VALUES('ambiguous',1,'demo','原文');
        """)
        with patch("forendock.analyzers.computer.CHAT_LIMIT", 1):
            self.ingest()
        first, = self.values("ai_chat_message")
        self.assertIsNone(first["title"])
        self.assertEqual(first["tool_calls"], [])
        call, = self.values("ai_tool_call")
        self.assertFalse(call["linked"])
        self.assertEqual(call["arguments"], "原文")
        self.assertEqual({i["table"] for i in self.values("ai_chat_partial")[0]["issues"]},
                         {"sessions", "messages"})

    def test_wal_only_change_invalidates_and_replaces_long_message_artifact(self):
        writer = self.source.parent/"writer.db"
        wal = writer.with_name(writer.name+"-wal")
        with closing(sqlite3.connect(writer)) as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                PRAGMA wal_autocheckpoint=0;
                CREATE TABLE chats(id,title);
                CREATE TABLE messages(id,chat_id,role,content,model_name,created_at);
                INSERT INTO chats VALUES(1,'合成提交');
            """)
            db.execute("INSERT INTO messages VALUES(1,1,'assistant',?,'m',1704067200)", ("旧稿"*1200,))
            db.commit()
            self.write("Ollama/db.sqlite", writer.read_bytes())
            self.write("Ollama/db.sqlite-wal", wal.read_bytes())
            self.ingest()
            old, = self.values("ai_chat_message")
            ws = self.service.ws
            out = ws.resolve(old["derived"])
            proof = json.loads(out.with_name(out.name+".provenance.json").read_bytes())["details"]
            self.assertEqual(proof["wal_snapshot"], old["wal_snapshot"])
            self.assertEqual(proof["inputs"][1]["sha256"], digest(wal))
            self.assertEqual(proof["inputs"][1]["uri"], old["wal_snapshot"]["wal_uri"])
            previous = self.pages("analysis.timeline", track="computer")[0]["id"]
            db.execute("UPDATE messages SET content=?, created_at=1704067202", ("新稿"*1200,))
            db.commit()
            self.write("Ollama/db.sqlite-wal", wal.read_bytes())
            with self.assertRaises(Fault):
                ws.resolve(old["derived"])
            self.ingest()
            new, = self.values("ai_chat_message")
            self.assertEqual(new["wal_snapshot"]["commit_index"], old["wal_snapshot"]["commit_index"]+1)
            self.assertNotEqual(old["derived"], new["derived"])
            self.assertEqual(json.loads(ws.resolve(new["derived"]).read_bytes())["text"], "新稿"*1200)
            self.assertEqual(self.pages("analysis.search", kind="ai_chat_message", filter="旧稿"), [])
            tick, = self.pages("analysis.timeline", track="computer")
            self.assertNotEqual(tick["id"], previous)
            self.assertEqual(tick["data"]["epoch"], "1704067202")

    def test_embedded_map_pointer_and_fractional_time_lexeme(self):
        self.db("Chatbox/chat.db", """
            CREATE TABLE conversations(id,title,messages);
            INSERT INTO conversations VALUES('one','教学',
                '{"m/1":{"role":"user","content":"提问","timestamp":1704067200.000000001}}');
            INSERT INTO conversations VALUES('two','其他',
                '[{"id":3,"role":"assistant","content":"答复","epoch_ms":-1}]');
        """)
        self.ingest()
        first, second = self.values("ai_chat_message")
        self.assertEqual((first["json_pointer"], first["message_id"], first["epoch"]),
                         ("/m~11", "m/1", "1704067200.000000001"))
        self.assertEqual((second["json_pointer"], second["time_column"], second["epoch"]), ("/0", "epoch_ms", "-0.001"))
        self.assertEqual([r["data"]["epoch"] for r in self.pages("analysis.timeline")],
                         ["-0.001", "1704067200.000000001"])

    def test_ollama_schema_multi_role_tool_call_and_exact_time(self):
        path = self.db("Ollama/db.sqlite", """
            CREATE TABLE chats(id TEXT PRIMARY KEY, title TEXT, created_at);
            INSERT INTO chats VALUES('c1','合成课堂',1704067100);
            CREATE TABLE messages(id INTEGER PRIMARY KEY, chat_id, role, content, model_name, created_at, tool_call_id);
            INSERT INTO messages VALUES(1,'c1','system','说明','m1',1704067200,NULL);
            INSERT INTO messages VALUES(2,'c1','user','  提问  ','m1',1704067200123,NULL);
            INSERT INTO messages VALUES(3,'c1','assistant','','m1','2024-01-01T08:00:01.987654321+08:00',NULL);
            INSERT INTO messages VALUES(4,'c1','tool','  示范结果  ','m1','2024-01-01 08:00:04','callA');
            CREATE TABLE tool_calls(id,message_id,type,function_name,function_arguments,function_result);
        """)
        args = '  { "记录" : [1,2], "k" : "a=b" } \t'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("INSERT INTO tool_calls VALUES(?,?,?,?,?,?)", ("callA", 3, "function", "demo", args, "结果"))
            db.execute("INSERT INTO tool_calls VALUES(?,?,?,?,?,?)", ("callB", 3, "function", "demo2", "原文", None))
        self.ingest()
        self.assertEqual(self.values("local_chat"), [{"table": "messages", "rows": 4}, {"table": "chats", "rows": 1}])
        rows = self.values("ai_chat_message")
        self.assertEqual([m["role"] for m in rows], ["system", "user", "assistant", "tool"])
        self.assertEqual([m["text"] for m in rows], ["说明", "  提问  ", "", "  示范结果  "])
        self.assertTrue(all((m["conversation_id"], m["title"], m["model"]) == ("c1", "合成课堂", "m1") for m in rows))
        self.assertEqual(rows[3]["tool_call_id"], "callA")
        calls = rows[2]["tool_calls"]
        self.assertEqual([(c["id"], c["name"], c["arguments"], c["line"]) for c in calls],
                         [("callA", "demo", args, 1), ("callB", "demo2", "原文", 2)])
        self.assertEqual(calls[0]["result"], "结果")
        self.assertEqual(calls[0]["row"]["function_arguments"], args)
        events = self.pages("analysis.timeline", track="computer", filter="db.sqlite")
        self.assertEqual([e["data"]["epoch"] for e in events], ["1704067200", "1704067200.123", "1704067201.987654321"])
        self.assertEqual(events[-1]["data"]["local"], "2024-01-01T08:00:01.987654321+08:00")
        self.assertEqual(self.detail(events[-1]["id"])["data"], rows[2])
        self.assertEqual(events[-1]["line"], 3)
        self.assertEqual(self.ingest()["cached"], 1)
        self.assertEqual(self.pages("analysis.timeline", track="computer"), events)

    def test_inline_calls_and_long_text_derived_replay(self):
        path = self.db("Cherry Studio/main.sqlite", """
            CREATE TABLE conversations(id, title, model);
            INSERT INTO conversations VALUES('01','中文课','example-v1');
            CREATE TABLE Messages(id,conversationId,role,content,toolCalls,createdAt);
        """)
        body = " \r\n" + "长消息🧭\t"*1200 + "\n尾部  "
        args = '  {"练习":"   ","n":0.0010} '
        call = {"id": "call-001", "function": {"name": "demo", "arguments": args}}
        raw = json.dumps([call], ensure_ascii=False, indent=2)
        with closing(sqlite3.connect(path)) as db, db:
            db.executemany("INSERT INTO Messages VALUES(?,?,?,?,?,?)",
                           [("q", "01", "user", body, None, "2024-01-01T00:00:00Z"),
                            ("a", "01", "assistant", "说明", raw, 1704067200001),
                            ("b", "01", "assistant", "无效调用原文", " not-json ", "2024-01-01 12:12:12")])
        self.ingest()
        user, assistant, invalid = self.values("ai_chat_message")
        self.assertEqual((user["table"], user["model"], user["text"]), ("Messages", "example-v1", body))
        self.assertEqual(assistant["tool_calls_raw"], raw)
        self.assertEqual(assistant["tool_calls"], [{"id": "call-001", "name": "demo", "arguments": args}])
        self.assertTrue(invalid["tool_calls_unparsed"])
        self.assertEqual(invalid["tool_calls_raw"], " not-json ")
        self.assertNotIn("epoch", invalid)
        entry, = self.pages("analysis.search", kind="ai_chat_message", filter="尾部")
        self.assertTrue(entry["data"]["detail_paged"])
        self.assertLess(len(entry["data"]["text"]), len(body))
        self.assertEqual(self.detail(entry["id"])["data"], user)
        events = self.pages("analysis.timeline", uri=entry["uri"], until="1704067200")
        self.assertEqual([row["id"] for row in events], [entry["id"]])
        detail = self.service.ws.resolve(user["derived"])
        self.assertEqual(json.loads(detail.read_bytes().splitlines()[user["derived_line"]-1])["text"], body)
        proof = json.loads(detail.with_name(detail.name+".provenance.json").read_bytes())
        self.assertEqual((proof["source"], proof["source_sha256"], proof["sha256"]),
                         (entry["uri"], digest(path), digest(detail)))

    def test_open_webui_history_branches_and_invalid_neighbours(self):
        path = self.db("webui.db", "CREATE TABLE chat(id, title, chat);")
        first = {"id": "a/b~c", "role": "user", "content": "提问", "timestamp": 1704067201}
        second = {"id": "m", "role": "assistant", "content": "回答", "parentId": "a/b~c", "model": "m1",
                  "tool_calls": [{"id": "id1", "function": {"name": "demo", "arguments": '{"x":  2}'}}]}
        alt = dict(second, id="m2", content="其他分支")
        doc = {"history": {"messages": {m["id"]: m for m in (first, second, alt)}}, "messages": [first, second],
               "models": ["model-default"]}
        with closing(sqlite3.connect(path)) as db, db:
            db.executemany("INSERT INTO chat VALUES(?,?,?)",
                           [("bad", "损坏", "{"), ("abc", "题目", json.dumps(doc)),
                            ("dup", "重复", '{"messages":[],"messages":[]}'),
                            ("deep", "过深", "["*90+"]"*90),
                            ("valid", "再次", json.dumps({"messages": [dict(first, id="after")]}))])
        self.ingest()
        rows = self.values("ai_chat_message")
        self.assertEqual([r["message_id"] for r in rows], ["a/b~c", "m", "m2", "after"])
        self.assertEqual(rows[0]["json_pointer"], "/history/messages/a~1b~0c")
        self.assertEqual(rows[0]["model"], "model-default")
        self.assertEqual((rows[1]["title"], rows[1]["conversation_id"], rows[1]["column"]), ("题目", "abc", "chat"))
        self.assertEqual(rows[1]["parent_id"], "a/b~c")
        self.assertEqual(rows[1]["tool_calls"][0]["arguments"], '{"x":  2}')
        self.assertEqual([f["line"] for f in self.facts("ai_chat_message")], [2, 2, 2, 5])
        self.assertEqual([i["line"] for i in self.values("ai_chat_partial")[0]["issues"]], [1, 3, 4])
        self.assertEqual(len(self.pages("analysis.timeline", track="computer")), 2)

    def test_unrelated_sqlite_and_cross_conversation_ids_not_joined(self):
        self.db("normal.sqlite", "CREATE TABLE messages(id,role,body); INSERT INTO messages VALUES(1,'user','公告');")
        self.db("chatbox.sqlite", """
            CREATE TABLE sessions(id, name); INSERT INTO sessions VALUES('x','甲'),('y','乙');
            CREATE TABLE messages(id,session_id,role,text);
            INSERT INTO messages VALUES(1,'x','assistant','甲答'),(1,'y','assistant','乙答');
            CREATE TABLE tool_calls(call_id,message_id,session_id,name,arguments);
            INSERT INTO tool_calls VALUES('ambiguous',1,NULL,'demo','重复');
            INSERT INTO tool_calls VALUES('valid',1,'y','demo','原文');
            INSERT INTO tool_calls VALUES('orphan',9,'x','demo','缺失');
        """)
        self.ingest()
        first, second = self.values("ai_chat_message")
        self.assertEqual(first["title"], "甲")
        self.assertFalse(first["tool_calls"])
        self.assertEqual(second["title"], "乙")
        self.assertEqual(second["tool_calls"][0]["id"], "valid")
        self.assertEqual([r["id"] for r in self.values("ai_tool_call")], ["ambiguous", "orphan"])

    def test_legacy_summary_and_capped_index(self):
        self.db("conversations.sqlite", "CREATE TABLE messages(id,role,content);"
                "INSERT INTO messages VALUES(1,'user','a'),(2,'assistant','b');")
        with patch("forendock.analyzers.computer.CHAT_LIMIT", 1):
            self.ingest()
        self.assertEqual(self.values("local_chat"), [{"table": "messages", "rows": 2}])
        self.assertEqual(len(self.facts("ai_chat_message")), 1)
        self.assertEqual(self.values("ai_chat_partial")[0]["issues"][0]["next_line"], 2)
