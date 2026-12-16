"""Small independent wire writers and end-to-end mobile import checks. No external samples."""
from __future__ import annotations

import sqlite3
import struct
import unittest
from contextlib import closing
from unittest.mock import patch

from forendock.mcp import content, response
from forendock.mobile import apps, telegram_postbox
from forendock.mobile.context import classify_source
from forendock.mobile.observations import Batch
from forendock.protocol import encode
from tests.device_cases import DeviceCase
from tests.kv_cases import batch, log, sst, var

TS = 1_740_000_000
ROOT = "deviceA/AppDomain-ph.telegra.Telegraph/account-42/postbox/db/db_sqlite"
WEB = "deviceB/data/user/10/com.xingin.xhs/app_webview/Default/IndexedDB/site.indexeddb.leveldb/"
SCHEMA = 'CREATE TABLE T7(KeY BLOB PRIMARY KEY, VaLuE BLOB); CREATE TABLE t2(key BLOB PRIMARY KEY, value BLOB);'


def sized(raw):
    return struct.pack("<i", len(raw)) + raw


def field(key, tag, raw):
    return bytes([len(key)]) + key.encode("ascii") + bytes([tag]) + raw


def text(key, value):
    return field(key, 4, sized(value.encode()))


def integer(key, value):
    return field(key, 1, struct.pack("<q", value))


def obj(type_hash, payload):
    return struct.pack("<I", type_hash) + sized(payload)


def root(type_hash, payload):
    return field("_", 5, obj(type_hash, payload))


def history(mid, namespace=0, peer=-42, suffix=b""):
    return struct.pack(">qiii", peer, namespace, TS, mid) + suffix


def message(body, *, rich=False, author=77, tail=None):
    header = struct.pack("<BIIB", 0, 13, 2, 63 if rich else 0)
    if rich:
        header += struct.pack("<qIqIIq", 101, 2, 103, 4, 5, 106)
    header += struct.pack("<II", 4 if rich else 0, 7)
    if rich:
        header += struct.pack("<Bqiqqii", 63, 61, TS-60, 62, -33, 0, 8)
        header += sized("转发人".encode()) + sized(b"psa") + struct.pack("<i", 1)
    else:
        header += b"\0"
    header += struct.pack("<Bq", 1, author) if author is not None else b"\0"
    if tail is None:
        tail = bytes(12)
    return header + sized(body.encode()) + tail


def insert(table, key, value):
    return f"INSERT INTO {table} VALUES(x'{key.hex()}',x'{value.hex()}');"


def snapshot(sql, name):
    node = dict(name=name.rsplit("/", 1)[-1], relative=name, kind="sqlite")
    output = Batch(node)
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(sql + "PRAGMA trusted_schema=OFF; PRAGMA query_only=ON;")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 4 * 1024**2)
        apps.read_database(output, db)
    return output


class _BoundedCase(DeviceCase):
    def setUp(self):
        super().setUp()
        call = self.s.call

        def checked(method, params):
            result = call(method, params)
            self.assertLessEqual(len(encode(result["data"])), 4000, method)
            for envelope in (response(1, result), response(1, content(result))):
                self.assertLessEqual(len(encode(envelope)) + 1, 12288, method)
            return result

        # Include each page read by DeviceCase.rows, even for split JSON fields.
        self.enterContext(patch.object(self.s, "call", checked))


class PostboxImport(_BoundedCase):
    def test_reply_joins_full_peer_namespace_and_id_after_scanning(self):
        sql = SCHEMA
        for target in (30, 31, 32):
            reply = root(0x1C7DC1FD, integer("i", target << 32) + integer("p", -42))
            tail = struct.pack("<i", 1) + sized(reply) + bytes(8)
            sql += insert("t7", history(target + 10, 1), message("本地回复", tail=tail))
            sql += insert("t7", history(target, 1), message("本地同号"))
        sql += insert("t7", history(30, peer=-43), message("其他会话"))
        sql += insert("t7", history(30), message("云端原文"))
        sql += insert("t7", history(32), message("候选一"))
        sql += insert("t7", history(32, suffix=b"\1"), message("候选二"))
        self.database(ROOT, sql)
        self.submit()
        for mid, state in ((40, "RESOLVED"), (41, "MISSING"), (42, "AMBIGUOUS")):
            trace = self.rows("mobile.trace", msg_id=str(mid))
            edge, = [item["value"] for item in trace if item["section"] == "relations"]
            self.assertEqual((edge["resolution"], edge["namespace"], edge["msg_id"]), (state, 0, mid - 10))
            bodies = [item["value"]["body_text"] for item in trace if item["section"] == "related"]
            self.assertEqual(bodies, ["云端原文"] if mid == 40 else [])

    def test_native_history_trace_and_partial_rows(self):
        user = root(0x9E68A52B, integer("i", 77) + text("fn", "林") + text("ln", "桥") +
                    text("un", "linqiao") + text("p", "0100") + field("a", 11, b""))
        chat = root(0x66A17D51, text("t", "夜校"))
        reply = root(0x1C7DC1FD, integer("i", 19 << 32) + integer("p", -42))
        filename = obj(0x729529E7, field("v", 0, bytes(4)) + text("fn", "课程.pdf"))
        media = root(0x27AE4838, field("i", 10, sized(struct.pack("<iq", 5, 81))) +
                     text("mt", "application/pdf") + field("at", 8, struct.pack("<i", 1) + filename))
        tail = struct.pack("<i", 1) + sized(reply) + struct.pack("<i", 1) + sized(media)
        tail += struct.pack("<iiqi", 1, 8, 82, 1) + sized(b"custom")
        body = "\ufeff上课时间 🚆"
        first = message(body, rich=True, tail=tail)
        bad = bytes(4) + struct.pack("<i", 1) + sized(root(99, field("v", 255, b""))) + struct.pack("<iiq", 1, 2, 91)
        second = message("保留正文", tail=bad)
        sql = SCHEMA + insert("t2", struct.pack(">q", 77), user) + insert("t2", struct.pack(">q", -42), chat)
        sql += insert("t7", history(20), first) + insert("t7", history(21, 1, suffix=b"\x01"), second)
        sql += insert("t7", history(22), first[:14]) + insert("t7", history(23), message("末条", author=None))
        self.database(ROOT, sql)
        self.submit()
        store = self.s.mobile.store
        peers = {r["chat_id"]: r for r in store.observations() if r["source_kind"] == "identity_table"}
        self.assertEqual(peers["77"]["fields"]["phone"], "0100")
        self.assertEqual(peers["77"]["fields"]["username"], "linqiao")
        self.assertEqual(peers["-42"]["chat_name"], "夜校")
        main = {r["msg_id"]: r for r in store.observations() if r["source_kind"] == "primary_table"}
        self.assertEqual(set(main), {20, 21, 22, 23})
        row = main[20]
        self.assertEqual((row["chat_id"], row["sender_id"], row["sender_name"], row["chat_name"]),
                         ("-42", "77", "林 桥", "夜校"))
        self.assertEqual((row["body_text"], row["direction"], row["event_type"], row["record_status"]),
                         (body, "RECEIVED", "message", "present"))
        self.assertEqual((row["reply_to_msg_id"], row["sent_ts"], row["fields"]["thread_id"]), (19, TS, 106))
        self.assertEqual(row["fields"]["fwd_from"]["source_message"]["msg_id"], 8)
        self.assertEqual(row["fields"]["fwd_from"]["author_signature"], "转发人")
        self.assertEqual([m["media_id"] for m in row["fields"]["media"]], [81, 82])
        attachment, = store.attachments()
        self.assertEqual((attachment["path"], attachment["mime_type"]), ("课程.pdf", "application/pdf"))
        self.assertEqual(bytes.fromhex(row["raw_fields"]["VaLuE"]["hex"]), first)
        self.assertEqual(bytes.fromhex(row["raw_fields"]["KeY"]["hex"]), history(20))
        lo, hi = row["source_fields"]["body_text"]["byte_range"]
        self.assertEqual(first[lo:hi].decode(), body)
        self.assertEqual((main[21]["fields"]["key_suffix"], main[21]["fields"]["media"][0]["media_id"]), (1, 91))
        self.assertEqual((main[21]["body_text"], main[21]["record_status"]), ("保留正文", "partial"))
        self.assertEqual((main[22]["chat_id"], main[22]["sent_ts"], main[22]["record_status"]), ("-42", TS, "partial"))
        self.assertEqual((main[23]["direction"], main[23]["sender_id"]), ("SENT", None))
        self.assertEqual({r["locator"]["line"] for r in store.unknowns() if r["queue"] == "layout_queue"}, {2, 3})
        self.assertEqual((row["locator"]["table"], row["locator"]["line"]), ("T7", 1))
        self.assertEqual(row["attribution"]["layout"], "Telegram iOS Postbox / 1")
        proof = self.call("sql.locate", uri=row["source_uri"], table="T7", line=1)
        self.assertEqual(proof["physical_status"], "located")
        messages = self.rows("mobile.messages", app_family="telegram", layer="primary")
        self.assertEqual({r["msg_id"]: r.get("body_text") for r in messages},
                         {20: body, 21: "保留正文", 22: None, 23: "末条"})
        hit, = self.rows("mobile.messages", text="上课时间", layer="primary")
        position = hit["hits"][0]["locator"]
        self.assertEqual((position["column"], position["byte_range"]), ("VaLuE", [lo, hi]))
        rooms = self.rows("mobile.threads", app_family="telegram")
        self.assertEqual(sum(r["primary_rows"] for r in rooms), 4)
        events = self.events("message", with_messages=True, platform="ios")
        self.assertEqual({(e["utc"], e["local"]) for e in events},
                         {("2025-02-19T21:20:00+00:00", "2025-02-20T05:20:00+08:00")})
        inv, = self.rows("mobile.inventory", platform="ios", app_family="telegram")
        self.assertEqual((inv["account_id"], inv["telegram"]["input_form"]), ("42", "ios_postbox"))
        self.assertEqual(inv["telegram"]["partial_messages"], 2)

    def test_same_key_scoped_to_snapshot_and_namespace(self):
        long_text = "时间与地点🚄" * 350
        for account, name in (("42", "甲"), ("43", "乙")):
            sql = SCHEMA + insert("t2", struct.pack(">q", 77), text("fn", name))
            sql += insert("t7", history(11), message(long_text))
            sql += insert("t7", history(11, 1), message("本地"))
            self.database(ROOT.replace("-42/", "-" + account + "/"), sql)
        self.submit()
        params = dict(layer="primary", app_family="telegram")
        messages = self.rows("mobile.messages", **params)
        self.assertEqual(len(messages), 4)
        self.assertEqual({(m["account_id"], m["sender_name"]) for m in messages}, {("42", "甲"), ("43", "乙")})
        self.assertEqual(sum(m["body_text"] == long_text for m in messages), 2)
        self.assertIsNotNone(self.call("mobile.messages", **params)["next"])


class RouteSafety(unittest.TestCase):
    def test_composite_sampling_and_disjoint_layers(self):
        cols = {"t7": {"key", "value"}, "t91": {"key", "value"}, "t1": {"key", "value", "aux"},
                "t2_extra": {"key", "value"}}
        self.assertEqual(telegram_postbox.routes(cols, {}, "db_sqlite", ROOT), {"t7", "t91"})
        self.assertFalse(telegram_postbox.routes(cols, {"t91"}, "db_sqlite", ROOT))
        self.assertFalse(telegram_postbox.routes(cols, {}, "other", "data/other"))
        near_match = snapshot("CREATE TABLE t7(key,value); CREATE TABLE t2(key,Key,value);", ROOT)
        self.assertEqual(near_match.routes["t7"]["state"], "UNMATCHED")
        sql = "CREATE TABLE t91(key INTEGER PRIMARY KEY, value BLOB); CREATE TABLE t31(key,value);"
        sql += f"""INSERT INTO t91 VALUES(77, x'{text("firstName", "甲").hex()}');"""
        sql += insert("t31", history(15, suffix=b"\0"), message("异名数据库"))
        parsed = snapshot(sql, "moved.db")
        self.assertEqual(parsed.context["platform"], "ios")
        self.assertEqual(parsed.routes["t31"]["parser"], "telegram_postbox")
        self.assertEqual(parsed.observations[-1]["sender_name"], "甲")
        self.assertEqual(parsed.observations[-1]["locator"]["line"], 1)
        self.assertEqual([t["read"] for t in parsed.coverage["tables"]], [1, 1])
        for folder in ("Library/Caches", "notifications", "search_suggestions"):
            with self.subTest(folder=folder):
                scoped = snapshot(sql, f"ph.telegra.Telegraph/{folder}/db_sqlite")
                self.assertFalse([r for r in scoped.observations if r["source_kind"] == "primary_table"])
        unrelated = snapshot(SCHEMA + insert("t7", bytes(21), b"unrelated"), "moved")
        self.assertEqual(unrelated.routes["T7"]["state"], "UNMATCHED")

    def test_depth_length_unknown_type_and_ambiguous_peers(self):
        deep = text("firstName", "越界")
        for _ in range(9):
            deep = root(77, deep)
        sql = SCHEMA + insert("t2", struct.pack(">q", 75), deep)
        sql += insert("t2", struct.pack(">q", 76), field("p", 10, struct.pack("<i", -1)))
        sql += insert("t2", struct.pack(">q", 77), text("username", "甲"))
        sql += "CREATE TABLE t3(key,value);" + insert("t3", struct.pack(">q", 77), text("username", "乙"))
        sql += insert("t7", history(25), message("边界", tail=struct.pack("<i", 2**31-1)))
        sql += insert("t7", history(26), message("短数据", tail=bytes(12) + b"\x01"))
        sql += insert("t7", history(27), message("无歧义正文"))
        parsed = snapshot(sql, ROOT)
        self.assertEqual(len(parsed.unknowns), 5)
        self.assertTrue(all(u["queue"] == "layout_queue" for u in parsed.unknowns))
        messages = [r for r in parsed.observations if r["source_kind"] == "primary_table"]
        self.assertEqual([r["record_status"] for r in messages], ["partial", "partial", "present"])
        self.assertTrue(all(r["sender_name"] is None for r in messages))

    def test_non_history_keys_and_empty_indexes_are_not_chats(self):
        sql = SCHEMA + insert("t7", history(34, 3), message("计划发送"))
        sql += insert("t7", b"short", message("键截断")) + insert("t7", history(35), message("可用"))
        sql += "CREATE TABLE t10(key,value);" + insert("t10", history(35), bytes(36))
        sql += "CREATE TABLE t11(key,value,extra);" + insert("t2", b"broken", text("title", "未知"))
        scoped = snapshot(sql, ROOT)
        primary, = [r for r in scoped.observations if r["source_kind"] == "primary_table"]
        self.assertEqual((primary["msg_id"], primary["body_text"]), (35, "可用"))
        self.assertEqual(scoped.routes["t11"]["state"], "UNMATCHED")
        self.assertEqual(scoped.summary["telegram"]["unmapped_keys"], 3)
        self.assertEqual([u["error"] for u in scoped.unknowns], ["postbox_key"] * 3)
        self.assertTrue(all(r["record_status"] == "unparsed" and "value" in {k.lower() for k in r["raw_fields"]}
                            for r in scoped.observations if r["event_type"] == "postbox_unmapped_key"))

    def test_package_table_and_clock_all_required(self):
        packages = {
            "alipay": ("com.eg.android.AlipayGphone", "com.alipay.iphoneclient"),
            "douyin": ("com.ss.android.ugc.aweme", "com.zhiliaoapp.musically"),
            "kuaishou": ("com.smile.gifmaker", "com.jiangjia.gif"),
            "xiaohongshu": ("com.xingin.xhs", "com.xingin.discover"),
            "cloud_drive": ("com.baidu.netdisk", "com.alicloud.databox"),
            "navigation_map": ("com.autonavi.minimap", "com.baidu.BaiduMap"),
        }
        for family, bundles in packages.items():
            for package in bundles:
                ctx = classify_source(dict(relative=package + "/a.db", name="a.db"))
                self.assertEqual((ctx["app_package"], ctx["app_family"]), (package, family))
        single = classify_source(dict(name="transfer.db", relative="transfer.db", area="raw_evidence",
                                      path="/registered/data/user/10/com.baidu.netdisk/transfer.db"))
        self.assertEqual((single["app_family"], single["user_space"]), ("cloud_drive", "user/10"))
        sql = """CREATE TABLE Search_History(query TEXT, timestamp_ms INTEGER);
                 INSERT INTO Search_History VALUES('非聊天',1740000000123);
                 CREATE TABLE search_records(query);
                 CREATE TABLE searches(timestamp);
                 CREATE TABLE metrics(keyword, timestamp);
                 CREATE TABLE search_suggestions(query, timestamp);"""
        self.assertFalse(snapshot(sql, "com.other.app/aux.db").observations)
        scoped = snapshot(sql, "com.ss.android.ugc.aweme/aux.db")
        only, = scoped.observations
        self.assertEqual((only["activity_event"], only["source_kind"]), ("search_history", "system_record"))
        self.assertEqual((only["sent_ts"], only["sent_ns"]), (TS, 123000000))
        self.assertEqual([name for name, r in scoped.routes.items() if r["parser"] == "superapp_activity"],
                         ["Search_History"])

    def test_event_clock_priority_and_conflicting_physical_columns(self):
        sql = """CREATE TABLE search_history(keyword, timestamp, search_time_ns);
                 INSERT INTO search_history VALUES('原文', 1740000999, 1740000000987654321);
                 CREATE TABLE searches(keyword, trade_time);
                 INSERT INTO searches VALUES('无关时间列', 1740000000);
                 CREATE TABLE download_list(file_name, filename, time_ms, timems);
                 INSERT INTO download_list VALUES('甲', '乙', 1740000000001, 1740000000002);
                 CREATE TABLE bill_cache(trade_no, amount);
                 INSERT INTO bill_cache VALUES('A0004', '1.23');"""
        parsed = snapshot(sql, "com.eg.android.AlipayGphone/aux.db")
        self.assertEqual(parsed.routes["searches"]["state"], "UNMATCHED")
        rows = {r["activity_event"]: r for r in parsed.observations}
        search = rows["search_history"]
        self.assertEqual((search["sent_ts"], search["sent_ns"]), (TS, 987654321))
        self.assertEqual(search["fields"]["time"]["field"], "search_time_ns")
        download = rows["download_history"]
        self.assertEqual(download["record_status"], "partial")
        self.assertIsNone(download["sent_ts"])
        self.assertNotIn("file_name", download["fields"])
        self.assertEqual((download["raw_fields"]["file_name"], download["raw_fields"]["filename"]), ("甲", "乙"))
        bill = rows["transaction_clue"]
        self.assertTrue(bill["fields"]["requires_ledger_review"])
        self.assertIsNone(bill["sent_ts"])


def realm():
    header = struct.pack("<QQ4sBBBB", 0, 24, b"T-DB", 0, 23, 0, 1)
    group = b"AAAA" + bytes([0x47, 0, 0, 2]) + struct.pack("<QQ", 48, 0)
    names = b"BBBB" + bytes([0x0D, 0, 0, 2])
    for value in ("class_Msg", "课堂"):
        raw = value.encode()
        names += raw.ljust(15, b"\0") + bytes([15-len(raw)])
    return header + group + names + b"class_stale\0"


class StructureImport(_BoundedCase):
    def test_realm_streaming_and_table_slot_budget(self):
        plain = realm()
        head = struct.pack("<QQ4sBBBB", 2**64 - 1, 0, b"T-DB", 22, 0, 0, 0)
        footer = struct.pack("<QQ", 24, 0x3034125237E526C8)
        self.file("ios/stream.realm", head + plain[24:88] + footer)
        self.file("ios/bad-footer.realm", head + plain[24:88] + bytes(16))
        # Two bytes per slot. A valid name just beyond the selection must not leak into results.
        names = b"AAAA" + bytes([0x0a, 0, 8, 1]) + b"A\x00" + b"\x00\x01" * 2047 + b"B\x00" + bytes(6)
        self.file("ios/limited.realm", plain[:48] + names)
        self.submit()
        records = {r["relative"].split("/")[-1]: r["fields"] for r in self.s.mobile.store.observations()}
        stream = records["stream.realm"]
        self.assertTrue(stream["streaming"])
        self.assertEqual((stream["active_slot"], stream["format_version"], stream["top_ref"]), (0, 22, 24))
        self.assertEqual(stream["table_names"], ["class_Msg", "课堂"])
        self.assertFalse(records["bad-footer.realm"]["table_names"])
        limited = records["limited.realm"]
        self.assertEqual((limited["slot_count"], limited["table_names"]), (2049, ["A"]))
        self.assertFalse(limited["table_names_complete"])

    def test_realm_active_root_ranges_and_rejection(self):
        plain = realm()
        self.file("ios/plain.realm", plain)
        self.file("ios/opaque.realm", bytes(range(256)))
        self.file("ios/cyclic.realm", plain[:32] + struct.pack("<Q", 24) + plain[40:])
        self.file("ios/broken.realm", plain[:54])
        self.file("ios/offset.realm", plain[:8] + struct.pack("<Q", 2**63) + plain[16:])
        self.file("ios/slot.realm", plain[:71] + b"\xff" + plain[72:])
        self.submit()
        rows = {r["relative"].split("/")[-1]: r for r in self.s.mobile.store.observations()}
        info = rows["plain.realm"]["fields"]
        self.assertEqual((info["top_ref"], info["active_slot"], info["format_version"]), (24, 1, 23))
        self.assertEqual(info["table_names"], ["class_Msg", "课堂"])
        self.assertFalse(info["semantic_mapping"])
        self.assertEqual(info["evidence_state"], "STRUCTURE_ONLY")
        for slot in info["string_slots"]:
            a, b = slot["byte_range"]
            self.assertEqual(plain[a:b].decode(), slot["name"])
        self.assertEqual(rows["opaque.realm"]["evidence_state"], "ENCRYPTED_OR_OPAQUE_REALM")
        self.assertEqual(rows["slot.realm"]["fields"]["table_names"], ["课堂"])
        self.assertEqual(rows["slot.realm"]["fields"]["invalid_slots"], [0])
        for name in ("opaque.realm", "cyclic.realm", "broken.realm", "offset.realm"):
            self.assertFalse(rows[name]["fields"]["table_names"])
            self.assertNotEqual(rows[name]["record_status"], "present")
            self.assertTrue(self.s.mobile.store.unknowns(obs_id=rows[name]["obs_id"]))
        self.assertFalse(self.rows("mobile.messages", layer="primary"))

    def test_indexeddb_name_keys_fragments_and_bad_neighbors(self):
        origin = "https://example.invalid"
        db_name = "本地🚆"
        store = "本地表"

        def name(value, codec="utf-16-be"):
            raw = value.encode(codec)
            return var(len(raw) // 2) + raw

        global_key = bytes(4) + b"\xc9" + name(origin) + name(db_name)
        store_key = var(9) + bytes(2) + b"\xc8" + name("\ufeff" + store, "utf-16-le")
        damaged = bytearray(log(batch(1, [(global_key, b"\xff")])))
        damaged[0] ^= 1
        good = log(batch(2, [(global_key, struct.pack("<Q", 9)), (store_key, b"\x02"),
                             (b"\0\x09\0\0\x32\x81", b"invalid")]))
        self.file(WEB + "000009.log", damaged + good)
        value = ("课" * 11000).encode()
        fragments = log(batch(5, [(b"\0\x09\x02\x01\x01", value)]))
        self.file(WEB + "000010.log", fragments)
        self.submit()
        records = {r["fields"]["sequence"]: r for r in self.s.mobile.store.observations()
                   if r["event_type"] == "indexeddb_entry"}
        self.assertEqual(set(records), {2, 3, 4, 5})
        self.assertEqual(records[2]["fields"]["origin"], origin)
        self.assertEqual(records[2]["fields"]["database_name"], db_name)
        self.assertEqual(records[2]["fields"]["named_database_id"], 9)
        self.assertEqual(records[3]["fields"]["object_store_name"], store)
        self.assertEqual(records[3]["fields"]["key_codec"], "varint")
        self.assertEqual(records[4]["record_status"], "partial")
        self.assertEqual(records[5]["fields"]["value_preview"], "课" * 256)
        ranges = records[5]["locator"]["value_ranges"]
        self.assertEqual(len(ranges), 2)
        self.assertEqual(b"".join(fragments[a:b] for a, b in ranges), value)
        self.assertTrue(any("CRC32C" in u.get("reason", "") for u in self.s.mobile.store.unknowns()))

    def test_indexeddb_physical_log_and_table(self):
        database = b"\0\x01\0\0\x01"
        store = b"\0\x01\0\0\x32\x02\0"
        key = var(129) + var(2) + var(1) + b"record"
        raw = log(batch(101, [(database, "笔记".encode("utf-16-be")), (store, "Store".encode("utf-16-le")),
                              (key, "只读预览".encode()), (key, None)]))
        self.file(WEB + "000001.log", raw)
        groups = [[(b"\0\x01\x02\x01\x01", 11, 1, b"preview")]]
        self.file(WEB + "000002.ldb", sst(groups))
        self.file(WEB + "000003.sst", sst(groups, compression=1))
        self.file(WEB + "000004.ldb", sst(groups, corrupt=0))
        self.file("android/leveldb/000001.log", log(batch(1, [(b"plain", b"ordinary")])))
        self.submit()
        entries = self.events("indexeddb_entry")
        self.assertEqual(len(entries), 5)
        self.assertEqual(len(self.events("storage_put")), 1)
        self.assertTrue(all(r["evidence_state"] == "CACHE_OR_STORAGE" for r in entries))
        docs = {row["fields"]["sequence"]: row for row in self.s.mobile.store.observations()
                if row["event_type"] == "indexeddb_entry"}
        self.assertEqual(docs[101]["fields"]["database_name"], "笔记")
        self.assertEqual(docs[102]["fields"]["object_store_name"], "Store")
        self.assertEqual(docs[102]["fields"]["string_encodings"]["object_store_name"]["encoding"], "utf-16-le")
        self.assertEqual(docs[102]["fields"]["named_object_store_id"], 2)
        self.assertEqual(docs[103]["fields"]["value_preview"], "只读预览")
        self.assertEqual([docs[103]["fields"][k] for k in ("database_id", "object_store_id", "index_id")], [129, 2, 1])
        self.assertEqual(docs[104]["fields"]["operation"], "delete")
        self.assertEqual(docs[11]["fields"]["value_preview"], "preview")
        self.assertEqual(b"".join(raw[a:b] for a, b in docs[103]["locator"]["key_ranges"]), key)
        summary = {e["relative"].split("/")[-1]: self.record(e)["fields"] for e in self.events("indexeddb_summary")}
        self.assertEqual(summary["000001.log"]["key_codecs"], {"chromium_key_prefix": 2, "varint": 2})
        self.assertEqual(summary["000001.log"]["metadata_names"][0]["database_name"], "笔记")
        self.assertEqual(summary["000003.sst"]["compressed_blocks"], 1)
        self.assertEqual(summary["000003.sst"]["compressed_offsets"], [0])
        self.assertEqual(summary["000003.sst"]["entry_count"], 0)
        self.assertEqual(summary["000004.ldb"]["entry_count"], 0)
        self.assertTrue(summary["000004.ldb"]["partial"])
        self.assertFalse(self.rows("mobile.messages", layer="primary"))

    def test_indexeddb_projection_limit_and_webview_directory(self):
        key = b"\0\x01\x02\x01\x01"
        raw = log(batch(0, [(key + var(i), b"v") for i in range(257)]))
        self.file("android/app_webview/default/indexeddb/000001.log", raw)
        self.submit()
        run, = self.s.mobile.store.runs()
        summary = run["summary"]["indexeddb_summary"]
        self.assertEqual((summary["entry_count"], summary["scanned_entries"]), (256, 257))
        self.assertTrue(summary["truncated"])
        self.assertEqual(run["summary"]["events"]["indexeddb_entry"], 256)

    def test_superapp_auxiliary_records_keep_original_coordinates(self):
        self.database("data/data/com.eg.android.AlipayGphone/cache.db", """
            CREATE TABLE transaction_cache(trade_no, amount, time);
            INSERT INTO transaction_cache VALUES('0007','9.50',1740000000);""")
        self.database("data/user/10/com.baidu.netdisk/history.db", """
            CREATE TABLE transfer_list(file_name,local_path,server_path,file_size,create_time);
            INSERT INTO transfer_list VALUES('课程.pdf','F/课程.pdf','A/课程.pdf',123,1740000000);""")
        self.database("AppDomain-com.autonavi.minimap/poi.db", """
            CREATE TABLE poi_history(poi_name,address,lat,lon,coord_type,visit_time);
            INSERT INTO poi_history VALUES('教室','东路','29.95000','110.87001','GCJ-02',1740000000);""")
        self.database("data/data/com.smile.gifmaker/search.db", """
            CREATE TABLE search_history(search_word,time);
            INSERT INTO search_history VALUES('检索原文',1740000000);""")
        self.submit()
        observations = {r["activity_event"]: r for r in self.s.mobile.store.observations()}
        self.assertEqual(set(observations), {"transaction_clue", "download_history", "poi_history", "search_history"})
        self.assertTrue(all(r["source_kind"] == "system_record" for r in observations.values()))
        tx = observations["transaction_clue"]
        self.assertEqual((tx["app_family"], tx["raw_fields"]["amount"]), ("alipay", "9.50"))
        self.assertEqual((tx["locator"]["table"], tx["locator"]["line"]), ("transaction_cache", 1))
        self.assertFalse(tx["fields"]["settlement_verified"])
        self.assertFalse(tx["fields"]["ledger_included"])
        poi = observations["poi_history"]
        self.assertEqual(poi["platform"], "ios")
        self.assertEqual((poi["fields"]["lat"], poi["fields"]["lon"]), ("29.95000", "110.87001"))
        self.assertEqual(poi["fields"]["coord_datum"], "source_declared_unverified")
        self.assertEqual(poi["raw_fields"]["coord_type"], "GCJ-02")
        self.assertEqual(observations["download_history"]["fields"]["server_path"], "A/课程.pdf")
        self.assertEqual(observations["search_history"]["fields"]["keyword"], "检索原文")
        self.assertFalse(self.rows("mobile.messages", layer="primary"))
        self.assertFalse(self.rows("mobile.threads"))
