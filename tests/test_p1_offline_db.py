"""Independent synthetic database files. Integration tests use a fresh CaseWorkspace."""
import io
import json
import struct
import unittest
import zlib
from unittest.mock import patch

from forendock.native import offline_db
from forendock.protocol import encode
from tests.test_host_server_p0 import CaseTests

EPOCH = 1704067200


def inspect(kind, raw, **kwargs):
    return offline_db.parse(io.BytesIO(raw), kind, len(raw), lambda: None, **kwargs)


def rdb_string(value):
    data = value.encode() if isinstance(value, str) else value
    size = len(data)
    if size < 64:
        return bytes([size])+data
    if size < 16384:
        return (0x4000+size).to_bytes(2, "big")+data
    return b"\x80"+struct.pack(">I", size)+data


def rdb(body, version=b"0011"):
    raw = b"REDIS"+version+body+b"\xff"
    # Bit-at-a-time reference independent of the parser's table.
    crc = 0
    for byte in raw:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ (0x95ac9329ac4bc9b5 if crc & 1 else 0)
    return raw+struct.pack("<Q", crc)


def resp(*args):
    raw = b"*%d\r\n" % len(args)
    for arg in args:
        data = arg if isinstance(arg, bytes) else arg.encode()
        raw += b"$%d\r\n" % len(data)+data+b"\r\n"
    return raw


def packed(*values):
    entries = b"".join(bytes([128+len(v)])+v+bytes([len(v)+1]) for v in values)
    return rdb_string(struct.pack("<IH", len(entries)+7, len(values))+entries+b"\xff")


class RedisTests(CaseTests):
    def test_rdb_integer_lzf_aux_and_precise_expiry(self):
        body = (b"\xfa"+rdb_string("redis-ver")+rdb_string("7.2")+b"\xfe\x03\xfb\x05\x02"
                + b"\xfc"+struct.pack("<q", EPOCH*1000+123)+b"\xf8\x09\0"+rdb_string("甲")+b"\xc0\xff"
                + b"\xfd"+struct.pack("<i", EPOCH)+b"\xf9\x08\0"+rdb_string("乙")+b"\xc1\x00\xff"
                + b"\0"+rdb_string("num")+b"\xc2"+struct.pack("<i", -900000)
                + b"\0"+rdb_string("lzf")+b"\xc3\x06\x09\x02abc\x80\x02"
                + b"\0"+rdb_string("binary")+rdb_string(b"\xff\x00"))
        raw = rdb(body)
        self.write("data/dump.rdb", raw)
        self.ingest()
        info, = self.values("redis_rdb")
        self.assertEqual(info["checksum_status"], "verified")
        self.assertEqual(info["crc64_hex"], raw[-8:].hex())
        self.assertEqual(info["types"], {"string": 5})
        self.assertEqual(self.values("redis_aux"), [{"key": "redis-ver", "value": "7.2"}])
        records = self.values("redis_key")
        self.assertEqual([r["value"] for r in records], ["-1", "-256", "-900000", "abcabcabc", {"hex": "ff00"}])
        self.assertEqual([r["encoding"] for r in records], ["int8", "int16", "int32", "lzf", "raw"])
        self.assertEqual({r["db"] for r in records}, {3})
        self.assertEqual((records[0]["idle"], records[1]["frequency"]), (9, 8))
        events = self.pages("analysis.timeline", track="server")
        self.assertEqual([row["data"]["epoch"] for row in events], ["1704067200", "1704067200.123"])
        self.assertEqual(events[-1]["data"]["local"], "2024-01-01T08:00:00.123+08:00")
        self.assertEqual(self.detail(events[-1]["id"])["data"], records[0])
        self.assertEqual(raw[events[-1]["offset"]:][:5], b"\0\x03"+"甲".encode())
        self.assertEqual(self.ingest()["cached"], 1)

    def test_base_and_compact_types_preserve_order(self):
        short = rdb_string
        small = short("甲")+short("乙")
        body = (b"\x01\x01l\x02"+small+b"\x02\x01s\x02"+small+b"\x04\x01h\x01"+small
                + b"\x03\x01z\x01\x01a\x04-1.5"+b"\x05\x01t\x01\x01b"+struct.pack("<d", 2.5)
                + b"\x0b\x01i"+short(struct.pack("<IIhh", 2, 2, -1, 12))
                + b"\x10\x01p"+packed(b"name", b"value")
                + b"\x11\x01q"+packed(b"a", b"20")
                + b"\x12\x01r\x02\x01"+short("前")+b"\x02"+packed(b"second", b"third")
                + b"\x14\x01u"+packed(b"unique"))
        self.write("dump.rdb", rdb(body))
        self.ingest()
        info, = self.values("redis_rdb")
        self.assertFalse(info["partial"])
        self.assertEqual(info["types"], {"list": 2, "set": 3, "hash": 2, "zset": 3})
        items = {r["key"]: r["entries"] for r in self.values("redis_key")}
        self.assertEqual(items["l"], ["甲", "乙"])
        self.assertEqual(items["s"], ["甲", "乙"])
        self.assertEqual(items["h"], [{"field": "甲", "value": "乙"}])
        self.assertEqual([items[k][0]["score"] for k in "ztq"], ["-1.5", "2.5", "20"])
        self.assertEqual(items["p"], [{"field": "name", "value": "value"}])
        self.assertEqual(items["i"], ["-1", "12"])
        self.assertEqual(items["r"], ["前", "second", "third"])
        self.assertEqual(items["u"], ["unique"])

    def test_truncated_and_tampered_trailer_are_quarantined(self):
        good = rdb(b"\xfd"+struct.pack("<i", EPOCH)+b"\x00\x01a\x01b", version=b"0009")
        for i, raw in enumerate((good[:-1], good+b"!", good[:-1]+bytes([good[-1] ^ 1]))):
            self.write(f"bad{i}.rdb", raw)
        self.write("ok.rdb", good[:-8]+bytes(8))
        self.ingest()
        bad = [r for r in self.values("redis_rdb") if r["partial"]]
        self.assertEqual(sorted(r["trailer_length"] for r in bad), [7, 8, 9])
        self.assertTrue(all(r["quarantined_keys"] == 1 for r in bad))
        self.assertEqual(len(self.values("redis_key")), 1)
        event, = self.pages("analysis.timeline")
        self.assertEqual(event["name"], "ok.rdb")

    def test_unverified_prefix_is_locatable_but_not_on_the_timeline(self):
        # A complete early key is useful even if a later opcode prevents reaching the checksum.
        prefix = b"\xfc"+struct.pack("<q", EPOCH*1000+11)+b"\0\1a\1b"
        self.write("limited.rdb", b"REDIS0011"+prefix+b"\x0f")
        self.ingest()
        summary, = self.values("redis_rdb")
        self.assertEqual(summary["checksum_status"], "unverified_prefix")
        self.assertEqual(summary["next_offset"], 9+len(prefix))
        key, = self.values("redis_key")
        self.assertTrue(key["unverified_prefix"])
        self.assertEqual(key["expires_raw"], EPOCH*1000+11)
        self.assertFalse(self.pages("analysis.timeline", track="server"))

    def test_bad_lzf_lengths_and_duplicate_expiry(self):
        for raw in (b"REDIS00x1", b"REDIS9999", rdb(b"\0\1x\xc3\2\3\x20\0"),
                    rdb(b"\0\1x\xc3\2\2\0x"), rdb(b"\0\1x\xc3\2\x80\1\0\0\0\0x"),
                    rdb(b"\0\1x\x81"+b"\xff"*8), rdb(b"\xfc"+bytes(8)+b"\xfd"+bytes(4)),
                    rdb(b"\x10\1x"+packed(b"odd"))):
            with self.subTest(raw=raw[:30]):
                report = inspect("redis_rdb", raw)
                self.assertTrue(report.summary["partial"])
                self.assertFalse(report.rows)
        self.assertEqual(offline_db.redis_crc64(b"123456789", lambda: None), 0xe9c6d914c4b8d9ca)

    def test_aof_only_observes_command_and_physical_line(self):
        # Inert marker strings. No runnable persistence material.
        commands = [resp("SELECT", "2"), resp("SET", "case", "痕迹\n第二行"), resp("DEL", "case"),
                    resp("CONFIG", "SET", "dir", "/var/spool/cron/example.invalid"),
                    resp("config", "set", "dbfilename", "marker.invalid"),
                    resp("SET", "fixture", "authorized_keys\nTEST MARKER"),
                    resp("MODULE", "LOAD", "example.invalid"), resp("SLAVEOF", "invalid", "0"),
                    resp("replicaof", "invalid", "0"), resp("SET", "raw", b"\x00\xff")]
        raw = b"#TS:1704067200\r\n"+b"".join(commands)
        self.write("appendonly.aof", raw)
        self.ingest()
        summary, = self.values("redis_aof")
        self.assertEqual(summary["commands"]["CONFIG"], 2)
        self.assertEqual(summary["high_risk_count"], 6)
        rows = self.facts("redis_command")
        self.assertEqual(len(rows), len(commands))
        for row, command in zip(rows, commands, strict=True):
            data, at = row["data"], row["offset"]
            self.assertEqual(data["db"], 2)
            self.assertEqual(row["line"], 1+raw[:at].count(b"\n"))
            self.assertEqual(raw[at:data["end_offset"]], command)
        self.assertEqual(rows[1]["data"]["value"], "痕迹\n第二行")
        self.assertEqual(rows[2]["data"]["operation"], "delete")
        self.assertIn("cron_path_or_schedule", rows[3]["data"]["risk_indicators"])
        hit = rows[5]["data"]
        self.assertEqual(hit["prior_config_offsets"], [rows[3]["offset"], rows[4]["offset"]])
        self.assertIn("authorized_keys", hit["risk_indicators"])
        self.assertEqual(raw[slice(*hit["argument_ranges"][2])], hit["value"].encode())
        self.assertEqual(rows[-1]["data"]["value"], {"hex": "00ff"})

    def test_aof_malformed_frames_do_not_resync_inside_bulk(self):
        first = resp("SET", "a", "b")
        for tail in (b"*1\r\n$2\r\nXX", b"*-1\r\n", b"*9999999999\r\n", b"*1\r\n$9999999\r\n",
                     b"*1\r\n$1\r\nx\n\n", b"*2\r\n$2\r\nxx\r\n$99\r\n"+resp("DEL", "a")):
            result = inspect("redis_aof", first+tail)
            self.assertEqual(result.summary["next_offset"], len(first))
            self.assertEqual(result.summary["commands"], {"SET": 1})
            self.assertEqual(result.summary["issues"][0]["line"], 8)

    def test_mixed_aof_and_long_paged_detail(self):
        text = "账簿\n"*1800
        prefix = rdb(b"\x00\x01k\x01v")
        self.write("appendonly.aof", prefix+resp("SET", "audit", text))
        self.ingest()
        self.assertEqual(self.values("redis_rdb")[0]["aof_offset"], len(prefix))
        row, = self.pages("analysis.search", kind="redis_command")
        self.assertEqual(row["offset"], len(prefix))
        self.assertTrue(row["data"]["detail_paged"])
        self.assertEqual(self.detail(row["id"])["data"]["value"], text)

    def test_row_budget_is_explicit(self):
        command = resp("DEL", "abc")
        with patch.object(offline_db, "MAX_ROWS", 3):
            result = inspect("redis_aof", command*5)
        self.assertEqual(len(result.rows), 3)
        self.assertEqual(result.summary["next_offset"], len(command)*3)
        self.assertTrue(result.summary["partial"])

    def test_env_and_ordinary_text_do_not_match_the_rdb_prefix(self):
        self.write("note.env", "REDIS_HOST=localhost\nPORT=8000\n")
        self.write("readme.txt", "REDIS persistence notes")
        self.write("empty.rdb", b"REDIS????")
        self.ingest()
        rdb_info, = self.values("redis_rdb")
        self.assertTrue(rdb_info["partial"])
        self.assertEqual(self.values("environment_entry")[0]["key"], "REDIS_HOST")


TABLE_ID = 0x12345678abcd
TABLE = TABLE_ID.to_bytes(6, "little")
MAPPING = TABLE+bytes(2)+b"\x03lab\0\x04test\0\x02\x03\x0f\x02\x14\x00\x02"


def query(text):
    return struct.pack("<IIBHH", 99, 2, 3, 0, 2)+b"\x01\x00lab\0"+text.encode()


def images(code, flags=0):
    before = b"\x00\x01\0\0\0\x01a"
    after = b"\x00\x01\0\0\0\x01b"
    extra = b"\x02\x00" if code >= 30 else b""
    update = code in (24, 31)
    return (TABLE+struct.pack("<H", flags)+extra+b"\x02\x03"
            + (b"\x03"+before+after if update else before))


def binlog(*events, checksum=True, fde=True):
    out = b"\xfebin"
    positions = []
    if fde:
        widths = bytearray(41)
        for code, width in ((2, 13), (19, 8), (23, 8), (24, 8), (25, 8), (30, 10), (31, 10), (32, 10)):
            widths[code-1] = width
        fmt = struct.pack("<H50sIB", 4, b"8.0.34", EPOCH, 19)+widths+bytes([checksum])
        events = ((15, fmt), *events)
    for i, (event, body) in enumerate(events):
        positions.append(len(out))
        crc = checksum or event == 15
        size = 19+len(body)+4*crc
        header = struct.pack("<IBIIIH", EPOCH+i, event, 7, size, len(out)+size, 0)
        content = header+body
        out += content+(struct.pack("<I", zlib.crc32(content)) if crc else b"")
    return out, positions


class BinlogTests(CaseTests):
    def test_corrupt_events_consume_the_header_budget(self):
        raw, positions = binlog(*[(16, bytes(7))]*7, checksum=False, fde=False)
        with patch.object(offline_db, "MAX_ITEMS", 4):
            result = inspect("mysql_binlog", raw)
        self.assertEqual(result.summary["headers_examined"], 4)
        self.assertEqual(result.summary["event_count"], 0)
        self.assertEqual(result.summary["next_offset"], positions[4])

    def test_in_use_flag_is_excluded_from_fde_crc(self):
        raw, _ = binlog((2, query("SELECT 1")))
        raw = raw[:21]+b"\x01"+raw[22:]
        info = inspect("mysql_binlog", raw).summary
        self.assertFalse(info["partial"])
        self.assertEqual(info["event_count"], 2)

    def test_ddl_dml_map_row_versions_commit_and_timeline(self):
        statement = "CREATE TABLE lab.test (id INT, name VARCHAR(20)) /*中文*/"
        dml = "UPDATE lab.test SET name='账目' WHERE id=1"
        raw, off = binlog((2, query(statement)), (2, query(dml)), (19, MAPPING),
                          *((code, images(code)) for code in (23, 24, 25, 30, 31, 32)),
                          (16, struct.pack("<Q", 2**57+37)))
        self.write("binlog.000001", raw)
        self.ingest()
        info, = self.values("mysql_binlog")
        self.assertFalse(info["partial"])
        self.assertEqual(info["event_count"], 11)
        self.assertEqual(info["row_events"], {"WRITE": 2, "UPDATE": 2, "DELETE": 2})
        fmt, = self.values("mysql_format")
        self.assertEqual((fmt["server_version"], fmt["header_length"], fmt["checksum"]), ("8.0.34", 19, "CRC32"))
        mapping, = self.values("mysql_table_map")
        self.assertEqual((mapping["table_id"], mapping["column_types"]), (TABLE_ID, [3, 15]))
        self.assertEqual([f["sql"] for f in self.values("mysql_query")], [statement, dml])
        for fact in self.values("mysql_query"):
            self.assertEqual(fact["schema"], "lab")
            self.assertEqual(fact["execution_seconds"], 2)
            self.assertTrue(raw[fact["sql_offset"]:].startswith(fact["sql"].encode()))
        for i, row in enumerate(self.facts("mysql_rows")):
            data = row["data"]
            self.assertEqual((data["schema"], data["table"], data["map_offset"]), ("lab", "test", off[3]))
            self.assertEqual((data["version"], data["crc32_verified"]), (1+i//3, True))
            self.assertEqual(row["offset"], off[i+4])
            self.assertEqual(data["rows_offset"]+data["rows_bytes"], off[i+5]-4)
        self.assertEqual(self.values("mysql_xid")[0]["xid"], str(2**57+37))
        events = self.pages("analysis.timeline", track="server")
        self.assertEqual([row["offset"] for row in events], [off[1], off[2], *off[4:]])
        self.assertEqual(self.detail(events[0]["id"])["data"]["sql"], statement)
        self.assertEqual(events[-1]["data"]["utc"], "2024-01-01T00:00:10+00:00")

    def test_statement_end_and_bad_map_never_reuse_table(self):
        raw, pos = binlog((19, MAPPING), (30, images(30, 1)), (32, images(32)), (19, MAPPING),
                          (19, MAPPING[:-1]), (23, images(23)), checksum=False)
        result = inspect("mysql_binlog", raw)
        rows = [data for kind, data, *_ in result.rows if kind == "mysql_rows"]
        self.assertEqual([r["linked"] for r in rows], [True, False, False])
        self.assertNotIn("table", rows[2])
        self.assertEqual([i["offset"] for i in result.summary["issues"]], [pos[3], pos[5], pos[6]])
        self.assertEqual(result.summary["checksum"], "off")

    def test_corrupt_crc_and_truncation_do_not_forge_timeline(self):
        raw, offsets = binlog((2, query("SELECT 1")), (2, query("SELECT 2")), (2, query("SELECT 3")))
        damaged = bytearray(raw)
        damaged[offsets[2]-1] ^= 1
        self.write("log.bin", bytes(damaged[:-1]))
        self.ingest()
        info, = self.values("mysql_binlog")
        self.assertEqual(info["next_offset"], offsets[3])
        self.assertEqual(info["issue_count"], 2)
        event, = self.pages("analysis.timeline", track="server")
        self.assertEqual(self.detail(event["id"])["data"]["sql"], "SELECT 2")
        damaged[offsets[1]-1] ^= 2
        self.assertFalse(inspect("mysql_binlog", damaged).rows)

    def test_unsupported_header_status_and_column_bounds(self):
        for code, body in [(2, bytes(12)), (2, query("ok")[:11]+b"\xff\xff"),
                           (30, TABLE+bytes(4)), (19, MAPPING[:-5]), (16, bytes(7)), (15, bytes(57))]:
            raw, _ = binlog((code, body), checksum=False, fde=False)
            with self.subTest(code=code):
                result = inspect("mysql_binlog", raw)
                self.assertTrue(result.summary["partial"])
                self.assertFalse(result.rows)
        invalid = b"\xfebin"+struct.pack("<IBIIIH", EPOCH, 2, 1, 18, 22, 0)
        self.assertEqual(inspect("mysql_binlog", invalid).summary["next_offset"], 4)


def ibd_page(number, kind, width=16384):
    page = bytearray(width)
    struct.pack_into(">I", page, 4, number)
    struct.pack_into(">H", page, 24, kind)
    struct.pack_into(">I", page, 34, 7)
    if kind == 8:
        struct.pack_into(">I", page, 54, (width.bit_length()-10) << 6)
    return page


def index_page(number, width=16384, *, sdi=False, cycle=False):
    page = ibd_page(number, 17853 if sdi else 17855, width)
    chain = [160] if sdi else [208, 160]
    free = [] if sdi else [264, 320]
    struct.pack_into(">4H", page, 38, 2, width-32, 0x8000+2+len(chain)+len(free), 0 if sdi else free[0])
    struct.pack_into(">H", page, 54, len(chain))
    struct.pack_into(">Q", page, 66, 33)
    page[99:107], page[112:120] = b"infimum\0", b"supremum"
    page[96], page[109] = 2, 3
    for a, b in zip([99, *chain], [*chain, 112], strict=True):
        struct.pack_into(">H", page, a-2, (b-a) % 65536)
    if not sdi:
        page[155] = 32
        struct.pack_into(">H", page, 262, 56)
        if cycle:
            struct.pack_into(">H", page, 318, 65536-56)
    return page


def sdi_data():
    return {"dd_object_type": "Table", "dd_object": {"name": "交易表", "schema_ref": "lab",
            "columns": [{"name": "id", "type": 4}, {"name": "原字段", "type": 16,
                         "column_type_utf8": "varchar(70)", "is_nullable": False}],
            "indexes": [{"name": "部件索引", "type": 2, "elements": [{"column_opx": 1, "length": 12}]}]}}


def sdi_page(number, width=16384, external=False):
    page = index_page(number, width, sdi=True)
    doc = encode(sdi_data())
    compressed = zlib.compress(doc)
    struct.pack_into(">IQ13xII", page, 160, 1, 900, len(doc), len(compressed))
    if external:
        page[153:155] = b"\x14\xc0"
        struct.pack_into(">IIIQ", page, 193, 7, number+1, 38, len(compressed))
        blob = ibd_page(number+1, 18, width)
        struct.pack_into(">II", blob, 38, len(compressed), 0xffffffff)
        blob[46:46+len(compressed)] = compressed
        return page+blob
    struct.pack_into("<H", page, 153, len(compressed) | 32768)
    page[193:193+len(compressed)] = compressed
    return page


class InnoDBTests(CaseTests):
    def test_inline_sdi_and_backwards_index_chain(self):
        width = 16384
        raw = bytes(ibd_page(0, 8)+sdi_page(1)+index_page(2))
        self.write("data/table.ibd", raw)
        self.ingest()
        info, = self.values("innodb_tablespace")
        self.assertFalse(info["partial"])
        self.assertEqual(info["page_types"], {"8": 1, "17853": 1, "17855": 1})
        self.assertEqual((info["active_records"], info["delete_marked"], info["free_candidates"]), (1, 1, 2))
        index, = self.values("innodb_index_page")
        self.assertEqual(index["delete_offsets"], [2*width+160])
        self.assertEqual(index["delete_mark_offsets"], [2*width+155])
        self.assertTrue(raw[index["delete_mark_offsets"][0]] & 32)
        self.assertEqual(index["free_offsets"], [2*width+264, 2*width+320])
        hit, = self.pages("analysis.search", filter="原字段")
        sdi = self.detail(hit["id"])["data"]
        self.assertEqual(hit["offset"], width+193)
        self.assertEqual(sdi["table"], "交易表")
        self.assertEqual(sdi["columns"], sdi_data()["dd_object"]["columns"])
        self.assertEqual(sdi["indexes"], sdi_data()["dd_object"]["indexes"])
        self.assertEqual(json.loads(zlib.decompress(raw[slice(*sdi["byte_ranges"][0])])), sdi_data())

    def test_declared_8k_and_external_sdi_blob(self):
        width = 8192
        raw = ibd_page(0, 8, width)+sdi_page(1, width, external=True)+index_page(3, width)
        report = inspect("innodb_tablespace", raw)
        self.assertFalse(report.summary["partial"])
        self.assertEqual((report.summary["page_size"], report.summary["scanned_pages"]), (width, 4))
        item, = [data for kind, data, *_ in report.rows if kind == "innodb_sdi"]
        self.assertEqual(item["byte_ranges"][0][0], 2*width+46)
        struct.pack_into(">I", raw, 2*width+42, 2)
        bad = inspect("innodb_tablespace", raw)
        self.assertTrue(bad.summary["partial"])
        self.assertEqual((bad.summary["sdi_objects"], bad.summary["active_records"]), (0, 1))

    def test_sdi_residual_is_labeled_and_not_confused_with_index_payload(self):
        page = ibd_page(0, 17853)
        payload = zlib.compress(encode(sdi_data()))
        page[312:312+len(payload)] = payload
        page[1000:1002] = b"\x78\x9c"
        wrong = ibd_page(1, 17855)
        wrong[312:312+len(payload)] = payload
        report = inspect("innodb_tablespace", page+wrong)
        sdi, = [(d, at) for k, d, at, _ in report.rows if k == "innodb_sdi"]
        self.assertEqual(sdi[1], 312)
        self.assertTrue(sdi[0]["candidate"])
        self.assertEqual(report.summary["active_records"], 0)

    def test_bad_chain_lengths_and_zlib_isolate_neighbour(self):
        broken = sdi_page(0)
        struct.pack_into(">I", broken, 185, 0xffffffff)
        raw = broken+index_page(1, cycle=True)+index_page(2)+b"truncated"
        result = inspect("innodb_tablespace", raw)
        self.assertEqual(result.summary["issue_count"], 3)
        self.assertEqual((result.summary["sdi_objects"], result.summary["active_records"]), (0, 1))
        self.assertEqual(result.summary["next_offset"], 49152)
        bomb = zlib.compress(b" "*400000)
        page = ibd_page(0, 17853)
        page[240:240+len(bomb)] = bomb
        self.assertEqual(inspect("innodb_tablespace", page).summary["sdi_objects"], 0)


def heap_page():
    page = bytearray(8192)
    slots = []

    def row(pos, text, xmax, mask=0):
        value = text.encode()
        data = struct.pack("<III5HBx", 101, xmax, 3, 0, 9, len(slots)+1, 1, mask | 2, 24)
        data += bytes([(len(value)+1)*2+1])+value
        page[pos:pos+len(data)] = data
        slots.append(pos | (1 << 15) | (len(data) << 17))

    row(8128, "甲记录", 0)
    row(8064, "old-row", 203, 0x0400)
    row(8000, "locked", 204, 0x0080)
    row(7936, "aborted", 205, 0x0800)
    slots.extend([1 | (2 << 15), 3 << 15, 0])
    struct.pack_into("<Q6HI", page, 0, 1, 0, 0, 24+len(slots)*4, 7936, 8192, 8196, 203)
    struct.pack_into("<7I", page, 24, *slots)
    return page


def control(version):
    data = bytearray(8192)
    struct.pack_into("<QIII4xqQ", data, 0, 2**60+1, version, 202307071, 6, EPOCH, 0x100000012)
    struct.pack_into("<Id4I", data, 204, 8, 1234567.0, 8192, 131072, 8192, 16777216)
    struct.pack_into("<I", data, 252, 1)
    at = 292 if version == 1800 else 288
    crc = 0xffffffff
    for b in data[:at]:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ (0x82f63b78 if crc & 1 else 0)
    struct.pack_into("<I", data, at, crc ^ 0xffffffff)
    return data


class PostgresTests(CaseTests):
    def test_heap_offsets_text_and_xmax_are_physical_only(self):
        raw = bytes(8192)+bytes(heap_page())
        self.write("pg/base/1234/7654.1", raw)
        self.ingest()
        info, = self.values("postgres_heap")
        self.assertFalse(info["partial"])
        self.assertEqual(info["pointers"], {"normal": 4, "redirect": 1, "dead": 1, "unused": 1, "zero_pages": 1})
        self.assertEqual(info["old_version_candidates"], 1)
        tuples = self.values("postgres_tuple")
        self.assertEqual([r["deleted_or_old_candidate"] for r in tuples], [False, True, False, False])
        self.assertEqual([r["t_xmax"] for r in tuples], [0, 203, 204, 205])
        self.assertEqual(tuples[1]["tuple_offset"], 8192+8064)
        self.assertEqual(tuples[1]["pointer_offset"], 8192+28)
        self.assertEqual(tuples[1]["t_ctid"], [9, 2])
        self.assertTrue(tuples[2]["xmax_lock_only"])
        self.assertTrue(tuples[3]["xmax_invalid"])
        for row in tuples:
            self.assertFalse(row["visibility_known"])
            text, = row["text_candidates"]
            self.assertEqual(raw[slice(*text["byte_range"])].decode(), text["text"])
        self.assertEqual(tuples[0]["text_candidates"][0]["text"], "甲记录")
        redirect, dead = self.values("postgres_pointer")
        self.assertEqual((redirect["redirect_to"], dead["state"]), (1, "dead"))
        self.assertFalse(self.pages("analysis.timeline", track="server"))

    def test_malformed_page_does_not_consume_next_page(self):
        for field, value in [(12, 25), (14, 8), (16, 8184), (18, 8195)]:
            damaged = heap_page()
            struct.pack_into("<H", damaged, field, value)
            result = inspect("postgres_heap", damaged+heap_page()+b"tail")
            self.assertEqual(result.summary["issue_count"], 2)
            self.assertEqual(result.summary["next_offset"], 16384)
            self.assertEqual(result.summary["pointers"]["normal"], 4)
            self.assertTrue(all(at >= 8192 for _, _, at, _ in result.rows))

    def test_bad_tuple_overlapping_row_and_redirect_loop(self):
        page = heap_page()
        page[8128+22] = 250
        page[32:36] = page[28:32]
        struct.pack_into("<I", page, 40, 5 | (2 << 15))
        result = inspect("postgres_heap", page)
        self.assertEqual([r["item"] for r in result.summary["issues"]], [1, 3, 5])
        self.assertEqual([r["item"] for kind, r, *_ in result.rows if kind == "postgres_tuple"], [2, 4])

    def test_pg_control_version_layout_crc_and_no_misattribution(self):
        raw = control(1300)
        self.write("ok/global/pg_control", bytes(raw))
        raw[24] ^= 1
        self.write("tampered/global/pg_control", bytes(raw))
        self.write("unrelated/pg_control", bytes(heap_page()))
        self.ingest()
        event, = self.pages("analysis.timeline", track="server")
        self.assertEqual(event["relative"], "ok/global/pg_control")
        data = self.detail(event["id"])["data"]
        self.assertEqual(data["system_identifier"], str(2**60+1))
        self.assertEqual((data["checkpoint_lsn"], data["block_size"]), ("1/12", 8192))
        self.assertEqual(sum(r["partial"] for r in self.values("postgres_control")), 2)
        self.assertFalse(self.values("postgres_heap"))
        for version in (1700, 1800):
            self.assertTrue(inspect("postgres_control", control(version)).summary["crc32c_valid"])

    def test_non_database_and_sqlite_rdb_do_not_route_as_redis(self):
        self.db("notes.rdb", "CREATE TABLE notes(body TEXT);")
        self.write("readme.txt", "Ordinary text.")
        self.write("qa/123456", bytes(8192))
        self.ingest()
        self.assertEqual(len(self.values("database")), 1)
        self.assertFalse(self.values("redis_rdb"))
        self.assertFalse(self.values("postgres_heap"))


class BoundaryTests(unittest.TestCase):
    def test_single_byte_variants_stay_serializable_and_in_bounds(self):
        streams = [
            ("redis_rdb", rdb(b"\xfe\0\0\1k\xc3\6\11\2abc\x80\2\x10\1p"+packed(b"key", b"value")
                              + b"\x12\1q\1\2"+packed(b"item"))),
            ("redis_aof", resp("SET", "data", "intro\nsecond")+resp("DEL", "data")),
            ("mysql_binlog", binlog((2, query("SELECT * FROM book")), (19, MAPPING),
                                    (30, images(30)), (16, bytes(8)), checksum=False)[0]),
            ("innodb_tablespace", bytes(ibd_page(0, 8)+sdi_page(1)+index_page(2))),
            ("postgres_heap", bytes(heap_page())),
        ]
        for kind, raw in streams:
            positions = range(len(raw))
            if kind == "postgres_heap":
                positions = [*range(110), *range(7936, 8192)]
            elif kind == "innodb_tablespace":
                positions = [i*16384+j for i in range(3) for j in range(410)]
            for pos in positions:
                for byte in (0, 1, 127, 128, 254, 255):
                    changed = raw[:pos]+bytes([byte])+raw[pos+1:]
                    result = inspect(kind, changed)
                    encode(result.summary)
                    encode(result.rows)
                    self.assertTrue(all(0 <= at <= len(changed) for _, _, at, _ in result.rows),
                                    (kind, pos, byte))

    def test_each_truncation_has_a_bounded_result(self):
        for kind, raw in [("redis_rdb", rdb(b"\0\1x\1y")), ("redis_aof", resp("SET", "k", "v")),
                          ("mysql_binlog", binlog((2, query("CREATE TABLE t(a INT)")))[0])]:
            for length in range(1, len(raw)):
                result = inspect(kind, raw[:length])
                self.assertTrue(result.summary["partial"] or kind == "mysql_binlog" and
                                length in (4, len(binlog()[0])), (kind, length))
                self.assertFalse([row for row in result.rows if row[0] != "mysql_format"])

    def test_cancellation_is_not_swallowed(self):
        def cancel():
            raise InterruptedError

        raw = bytes(heap_page())
        with self.assertRaises(InterruptedError):
            offline_db.parse(io.BytesIO(raw), "postgres_heap", len(raw), cancel)
