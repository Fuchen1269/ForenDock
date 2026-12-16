"""P2 acceptance on synthetic app records, registered companions and deliberate counterexamples."""
import hashlib
import io
import json
import plistlib
import sqlite3
import struct
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from forendock.mobile.apps import parse_export, parse_sqlite
from forendock.mobile.sqlite_wal import materialize_wal_snapshot
from forendock.mobile.store import MobileStore
from forendock.protocol import Fault, encode
from forendock.service import Service
from forendock.workspace import digest, fingerprint, reader
# Keep the complete P2 acceptance suite addressable through this one unittest module.
from tests.mobile_formats_cases import MobileFormatsTests, workbook
from tests.mobile_rules_cases import MobileRulesTests
from tests.mobile_tl_cases import TelegramTLTests, message, tl_string, vector, webpage

LINK = "https://example.invalid/t/9"
RAW = "password token secret hash auth key session 口令 密码"
REQUIRED = set("obs_id app_family namespace chat_id chat_name msg_id parent_msg_id version_tag event_type "
               "record_status source_kind sender_id sender_name sent_ts edit_ts body_text locator fields raw_fields".split())


def chat_export():
    rich = {"type": "text_link", "text": "文章", "href": LINK}
    return {"id": "00123456", "name": "群 A", "type": "private_supergroup", "messages": [
        {"id": 56, "date_unixtime": "1777111111", "edited_unixtime": "1777111112", "from_id": "user81",
         "from": "雨", "reply_to_message_id": 41, "text": ["打开", rich], "file": "files/receipt.pdf",
         "photo": "photos/p.jpg", "text_entities": [{"type": "plain", "text": "打开"}, rich], "secret": RAW},
        {"id": 61, "type": "service", "action": "invite_members", "actor_id": "user66", "text": ""},
        {"id": 62, "text_entities": [rich]}]}


class MobileAppsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.src = self.root / "sources"
        self.src.mkdir()

    def db(self, name, sql, insert=None, rows=()):
        path = self.src / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript(sql)
            if insert:
                db.executemany(insert, rows)
        return path

    def parse(self, path):
        before = digest(path), fingerprint(path.stat())
        with materialize_wal_snapshot(path, None) as db:
            out = parse_sqlite(db, path.relative_to(self.src).as_posix())
        self.assertEqual(before, (digest(path), fingerprint(path.stat())))
        for item in out["observations"]:
            self.assertFalse(REQUIRED - item.keys())
        return out

    def service(self):
        service = Service(self.root / "case")
        self.addCleanup(service.close)
        return service

    def submit(self, service, source=None):
        job = service.engine.submit(source or self.src, wait=True)
        facts = service.engine.index.search(kind="warning")["data"]
        self.assertEqual((job["data"]["state"], job["data"]["warnings"]), ("SUCCEEDED", 0), facts)
        return job["data"]

    def test_telegram_android_vary_peers_media_and_route_failures(self):
        doc = (struct.pack("<IIIIqq", 0x9cb070d7, 1, 0x8fd4c4d8, 0, 333, 555)
               + tl_string(b"") + struct.pack("<i", 98) + tl_string("text/plain")
               + struct.pack("<qi", 99, 2) + vector([struct.pack("<I", 0x15590068) + tl_string("例.txt")]))
        unknown = struct.pack("<I", 0xdefa1234)
        rows = [(7, -23, 100, message(media=webpage(LINK, "标题"), sender=1), RAW),
                (7, 23, 100, message(peer_kind="user", media=doc), ""),
                (7, -23, 100, message(peer_kind="channel", edit_date=99), ""),
                (8, 23, 100, unknown, ""), (9, -23, 100, message(9)+b"tail", "")]
        db = self.db("account42/cache4.db", """
            CREATE TABLE messages_v2(mid,uid,date,data BLOB, password);
            CREATE TABLE users(uid,name); INSERT INTO users VALUES(1, '小明');
            CREATE TABLE chats(uid,title); INSERT INTO chats VALUES(23,'小群');
            CREATE TABLE dialogs(did); INSERT INTO dialogs VALUES(-23);
            CREATE TABLE media_v2(mid,uid,data);
            """, "INSERT INTO messages_v2 VALUES (?,?,?,?,?)", rows)
        with closing(sqlite3.connect(db)) as writer, writer:
            writer.execute("INSERT INTO media_v2 VALUES(?,?,?)", (7, 23, doc))
        result = self.parse(db)
        items = [o for o in result["observations"] if o["source_kind"] == "primary_table"]
        self.assertEqual([o["chat_id"] for o in items[:3]], ["chat:23", "user:23", "channel:23"])
        self.assertEqual((items[0]["sender_name"], items[0]["chat_name"]), ("小明", "小群"))
        self.assertEqual(items[0]["raw_fields"]["password"], RAW)
        self.assertEqual(bytes.fromhex(items[0]["raw_fields"]["data"]["hex"]), rows[0][3])
        self.assertEqual(items[0]["fields"]["card_title"], "标题")
        self.assertEqual(items[1]["fields"]["filename"], "例.txt")
        self.assertEqual([a["path"] for a in result["attachments"]], ["例.txt", "例.txt"])
        self.assertEqual({(u["queue"], u["error"]) for u in result["unknowns"]},
                         {("version_queue", "unknown_constructor"), ("layout_queue", "unknown_flags_or_trailing"),
                          ("clock_anomaly", "edit_before_send")})
        svc = self.service()
        self.submit(svc)
        self.assertEqual(len(MobileStore(svc.ws).unknowns()), 3)
        self.assertEqual(len(svc.engine.index.search(kind="mobile_unknown_queue")["data"]["items"]), 1)

    def test_desktop_full_and_single_export_and_vendor_absence(self):
        chat = chat_export()
        for doc, base in [(chat, ""), ({"chats": {"list": [chat]}}, "/chats/list/0")]:
            result = parse_export(io.BytesIO(encode(doc)))
            message, system, rich = result["observations"]
            self.assertEqual(message["locator"]["json_pointer"], base+"/messages/0")
            self.assertEqual((message["sent_ts"], message["edit_ts"]), ("1777111111", "1777111112"))
            self.assertEqual(message["fields"]["links"], [LINK])
            self.assertNotIn("card_title", message["fields"])
            self.assertEqual((message["body_text"], rich["body_text"]), ("打开文章", "文章"))
            self.assertEqual(message["parent_msg_id"], 41)
            self.assertEqual(system["event_type"], "system_event")
            self.assertEqual(len(result["attachments"]), 2)
        path = self.db("opaque.db", """
            CREATE TABLE data_1_4_ChatLog(chat_id, msg_id, payload, "口令");
            CREATE TABLE auditLog(chat_id, msg_id, url, card_title);
            INSERT INTO auditLog VALUES (8, 56, 'noise','decoy');
            """, "INSERT INTO data_1_4_ChatLog VALUES (?,?,?,?)",
                       [("00123456", 56, json.dumps({"card": {"url": LINK, "title": "报告标题"}}), RAW)])
        report = self.parse(path)
        item, = report["observations"]
        self.assertEqual((item["source_role"], item["fields"]["card_title"]), ("vendor_report", "报告标题"))
        self.assertEqual(item["raw_fields"]["口令"], RAW)
        location = next(f["locator"] for f in report["field_values"] if f["field"] == "card_title")
        self.assertEqual([location[k] for k in ("table", "rowid", "column", "nested_path")],
                         ["data_1_4_ChatLog", 1, "payload", ["card", "title"]])

    def test_export_cells_and_report_locators(self):
        doc = parse_export(workbook(), "report.xlsx")
        first, = doc["observations"]
        self.assertTrue(first["fields"]["precision_loss"])
        self.assertEqual(first["fields"]["cells"][3]["formula"], "1+1")
        self.assertEqual(doc["field_values"][0]["locator"]["coordinate"], "Sheet1!C12")
        html = b"""<table><tr><th>chat_id</th><th>msg</th><th>url</th><th>card_title</th></tr>
                   <tr><td>8</td><td>07</td><td>/file</td><td>Card<img src="media/p.jpg"></td></tr></table>"""
        doc = parse_export(html, "report.html")
        title = next(f for f in doc["field_values"] if f["field"] == "card_title")
        self.assertEqual(title["locator"]["cell_index"], 4)
        self.assertEqual(doc["attachments"][0]["path"], "media/p.jpg")
        self.assertEqual(doc["observations"][0]["msg_id"], "07")
        doc = parse_export(b'{"chat_id":"a","msg_id":"b"}\n{"chat_id":"c","msg_id":"0004"}', "report.jsonl")
        self.assertEqual(doc["observations"][1]["locator"]["line"], 2)

    def test_wechat_fts5_and_parallel_profiles(self):
        quote = '<msg><appmsg><title>卡片</title><des>详情</des><url>u</url><refermsg><svrid>9</svrid></refermsg></appmsg></msg>'
        pay = '<appmsg><wcpayinfo><feedesc>￥1.00</feedesc></wcpayinfo></appmsg>'
        for profile in ("user/0", "user/999", "dual"):
            path = self.db(f"android/data/{profile}/com.tencent.mm/EnMicroMsg.db", """
                CREATE TABLE message(msgId, talker, content, createTime);
                CREATE VIRTUAL TABLE FTS5IndexMessage USING fts5(msgId, talker, content);
                INSERT INTO FTS5IndexMessage VALUES (1,'room@chatroom','复本'),(3,'room@chatroom','补充');
                """, "INSERT INTO message VALUES(?,?,?,?)",
                           [(1, "room@chatroom", "wxid_1:\n"+quote, 12), (2, "room@chatroom", "wxid_2:\n"+pay, 34)])
            out = self.parse(path)
            self.assertEqual([out["summary"][k] for k in ("primary_count", "fts_supplemental_count",
                                                          "deduplicated_count")], [2, 1, 3])
            self.assertEqual(sum(o["source_kind"] == "fts_index" for o in out["observations"]), 2)
        service = self.service()
        self.submit(service)
        items = MobileStore(service.ws).observations()
        quotes = [o for o in items if o["event_type"] == "quote_reply"]
        self.assertEqual({o["user_space"] for o in quotes}, {"primary", "user/999", "dual"})
        self.assertEqual(len({o["namespace"] for o in quotes}), 3)
        for item in quotes:
            self.assertEqual((item["chat_id"], item["sender_id"]), ("room@chatroom", "wxid_1"))
            self.assertEqual((item["body_text"], item["fields"]["title"], item["parent_msg_id"]), (quote, "卡片", "9"))
        payment = next(o for o in items if o["event_type"] == "payment_card")
        self.assertFalse(payment["fields"]["settlement_confirmed"])

    def test_qq_forward_parent_and_children(self):
        children = [{"sender": x, "text": "消息"+x} for x in ("甲", "乙", "丙")]
        result = self.parse(self.db("qq/mobile.db", "CREATE TABLE mr_troop(msgid, frienduin, senderuin, msg, msgtype)",
                                    "INSERT INTO mr_troop VALUES(?,?,?,?,?)",
                                    [(51, "group", "forwarder", json.dumps({"MultiMsg": children}), "MultiMsg")]))
        parent, *rows = result["observations"]
        self.assertEqual([result["summary"][k] for k in ("top_level_count", "expanded_child_count")], [1, 3])
        self.assertEqual((parent["event_type"], parent["forward_child_count"]), ("merged_forward", 3))
        self.assertEqual([row["original_sender"] for row in rows], ["甲", "乙", "丙"])
        self.assertTrue(all((r["parent_msg_id"], r["event_type"], r["forwarder"], r["target_chat"]) ==
                            (51, "forward_child", "forwarder", "group") for r in rows))
        self.assertEqual(len(result["relations"]), 3)

    def test_whatsapp_category_id_sets_and_jid(self):
        db = self.db("msgstore.db", """
            CREATE TABLE message(_id INTEGER PRIMARY KEY, chat_row_id, sender_jid_row_id, message_type, deleted, text_data);
            CREATE TABLE jid(_id,raw_string); INSERT INTO jid VALUES(1,'123@g.us'),(2,'99@lid'),(3,'5@s.whatsapp.net');
            CREATE TABLE chat(_id,jid_row_id); INSERT INTO chat VALUES(4,1);
            INSERT INTO message VALUES (7,4,2,0,0,'text'),(9,4,3,7,0,''),(22,4,2,15,0,''),(23,4,2,0,1,NULL);
            """)
        result = self.parse(db)
        self.assertEqual(result["summary"]["category_ids"], {"user_message": [7], "system_event": [9],
                         "revoked_placeholder": [22], "deleted_row": [23]})
        messages = [o for o in result["observations"] if o["source_kind"] == "primary_table"]
        self.assertEqual((messages[0]["chat_id"], messages[0]["sender_id"], messages[1]["sender_id"]),
                         ("123@g.us", "99@lid", "5@s.whatsapp.net"))

    def test_ios_asset_time_boundaries_thumbnail_and_late_original(self):
        db = self.db("ios/PhotoData/Photos.sqlite", """
            CREATE TABLE ZASSET(Z_PK INTEGER PRIMARY KEY,ZUUID,ZFILENAME,ZDIRECTORY,ZDATECREATED,ZADDEDDATE);
            CREATE TABLE ZADDITIONALASSETATTRIBUTES(Z_PK INTEGER PRIMARY KEY,ZASSET,ZORIGINALFILENAME,ZORIGINALFILESIZE);
            INSERT INTO ZADDITIONALASSETATTRIBUTES VALUES (9,1,'Original.jpg',12);
            CREATE TABLE ZGENERICALBUM(Z_PK,ZTITLE); INSERT INTO ZGENERICALBUM VALUES(4,'Album');
            """, "INSERT INTO ZASSET VALUES (?,?,?,?,?,?)", [
                (1, "a", "a.jpg", "DCIM/100APPLE", "0", "19.999"),
                (2, "b", "b.jpg", "DCIM/100APPLE", 100, 120.0),
                (3, "c", "c.jpg", "DCIM/100APPLE", 201, 200),
                (4, "d", "d.jpg", "DCIM/100APPLE", 201, 201)])
        thumb = db.parent / "Thumbnails/b.jpg"
        thumb.parent.mkdir()
        thumb.write_bytes(b"small preview")
        unrelated = self.src / "other/DCIM/100APPLE/a.jpg"
        unrelated.parent.mkdir(parents=True)
        unrelated.write_bytes(b"other device")
        service = self.service()
        self.submit(service)
        store = MobileStore(service.ws)

        def assets():
            return [r["fields"] for r in store.observations() if r.get("event_type") == "photo_asset"]

        fields = assets()
        self.assertEqual(fields[0]["created_unix"], "978307200")
        self.assertEqual(fields[0]["added_unix"], "978307219.999")
        self.assertEqual(fields[0]["added_minus_created_sec"], "19.999")
        self.assertEqual([r["within_20s_strict"] for r in fields], [True, False, False, True])
        self.assertEqual([r["media_status"] for r in fields], ["metadata_only", "thumbnail_only",
                                                               "metadata_only", "metadata_only"])
        self.assertEqual((fields[0]["ZUUID"], fields[0]["ZORIGINALFILENAME"]), ("a", "Original.jpg"))
        photo = self.src / "ios/DCIM/100APPLE/a.jpg"
        photo.parent.mkdir(parents=True)
        photo.write_bytes(b"image sample")
        self.assertEqual(self.submit(service, photo)["related"], 1)
        self.assertEqual(assets()[0]["media_status"], "full_media_file")
        self.assertEqual(service.ws.resolve(assets()[0]["mapped_uri"]), photo)
        self.assertEqual(len(store.runs(history=True)), 2)
        wal = db.with_name(db.name+"-wal")
        wal.write_bytes(b"")
        self.assertEqual(self.submit(service, wal)["related"], 1)
        self.assertEqual(assets()[0]["media_status"], "full_media_file")
        self.assertEqual(assets()[1]["media_status"], "thumbnail_only")

    def test_ios_manifest_keyed_metadata_and_secondary_sources(self):
        domain, rel = "HomeDomain", "Documents/receipt"
        fid = hashlib.sha1(f"{domain}-{rel}".encode(), usedforsecurity=False).hexdigest()
        meta = {"Size": 2, "LastModified": 9718, "Mode": 33188}
        blob = plistlib.dumps({"$top": {"root": plistlib.UID(1)}, "$objects": ["$null", meta]},
                              fmt=plistlib.FMT_BINARY)
        self.db("ios/Manifest.db", "CREATE TABLE Files(fileID,domain,relativePath,flags,file)",
                "INSERT INTO Files VALUES(?,?,?,?,?)", [(fid, domain, rel, 1, blob)])
        payload = self.src / "ios" / fid[:2] / fid
        payload.parent.mkdir()
        payload.write_bytes(b"ok")
        self.db("ios/Caches/index.db", "CREATE TABLE messages(id,body); INSERT INTO messages VALUES(4,'撤回')")
        (self.src / "ios/notifications.json").write_bytes(encode([{"body": "撤回"}]))
        service = self.service()
        self.submit(service)
        store = MobileStore(service.ws)
        rows = {r["source_kind"]: r for r in store.observations()}
        fields = rows["backup_manifest"]["fields"]
        self.assertTrue(fields["name_verified"])
        self.assertEqual(fields["metadata"], meta)
        self.assertEqual(service.ws.resolve(fields["mapped_uri"]), payload)
        wal = self.src / "ios/Manifest.db-wal"
        wal.write_bytes(b"")
        self.assertEqual(self.submit(service, wal)["related"], 1)
        current = next(r for r in store.observations() if r["source_kind"] == "backup_manifest")
        self.assertEqual(current["fields"]["mapped_uri"], fields["mapped_uri"])
        for kind in ("cache_only", "notification_only"):
            self.assertEqual((rows[kind]["event_type"], rows[kind]["body_text"]), ("clue", "撤回"))

    def test_harmony_preferences_kv_rdb_and_backup(self):
        root = self.src / "el2/base"
        (root / "preferences").mkdir(parents=True)
        (root / "preferences/s.xml").write_text(
            '<preferences><map name="期刊"><boolean key="enabled" value="true"/>'
            '<int name="token">1</int><string name="密码">true</string></map></preferences>')
        (self.src / "backup_info").write_bytes(encode({"version": "42", "device": "simulated"}))
        (root / "kv.json").write_bytes(encode({"article/1": {"event": "preload", "title": "文章"},
                                               "article/2": {"event": "read", "title": "文章"},
                                               "article/3": {"title": "内容"}}))
        self.db("el1/base/articles.rdb", "CREATE TABLE kv(key, value)", "INSERT INTO kv VALUES(?,?)",
                [("article/4", json.dumps({"event": "download", "title": "下载"}))])
        service = self.service()
        self.submit(service)
        rows = MobileStore(service.ws).observations()
        prefs = {tuple(r["locator"]["key_path"]): r["fields"]["value"]
                 for r in rows if r.get("source_kind") == "preferences"}
        self.assertIs(prefs["期刊", "enabled"], True)
        self.assertIs(type(prefs["期刊", "token"]), int)
        self.assertEqual(prefs["期刊", "密码"], "true")
        self.assertCountEqual([r["event_type"] for r in rows if r.get("event_type") != "preference"],
                              ["preload_cache", "download_event", "verified_read_event", "kv_record", "backup_info"])

    def test_end_to_end_registered_files_store_cache_and_pagination(self):
        desktop = self.src / "desktop/result.json"
        desktop.parent.mkdir()
        desktop.write_bytes(encode(chat_export()))
        files = desktop.parent / "files"
        files.mkdir()
        receipt = files / "receipt.pdf"
        receipt.write_bytes(b"local attachment")
        vendor = self.src / "reports"
        vendor.mkdir()
        (vendor / "chat.csv").write_bytes(('chat_id,msg_id,body,auth,auth\r\n' + ''.join(
            f'00123456,{i:019},"行一\r\n行二",{RAW},重复\r\n' for i in range(120))).encode("gb18030"))
        (vendor / "cards.xlsx").write_bytes(workbook())
        (vendor / "report.html").write_text('<div class="card" data-chat-id="a">正文<script>fake</script></div>')
        (vendor / "report.jsonl").write_bytes(b'{"msg_id":"09","token":"0"}\n{"msg_id":"11"}')
        (self.src / "settings.plist").write_bytes(plistlib.dumps({"a": True, "b": 1, "c": "true"}))
        self.db("other.db", "CREATE TABLE cards(chat, msg, url, card_title, password)",
                "INSERT INTO cards VALUES (?,?,?,?,?)", [("00123456", 56, LINK, "有据标题", RAW)])
        before = {p: (digest(p), fingerprint(p.stat())) for p in self.src.rglob("*") if p.is_file()}
        service = self.service()
        job = self.submit(service)
        store = MobileStore(service.ws)
        self.assertEqual(len(store.runs()), 7)
        item, = store.observations(query="有据标题")
        self.assertEqual((item["source_role"], item["raw_fields"]["password"]), ("vendor_report", RAW))
        rows = [r for r in store.observations() if r.get("relative") == "reports/chat.csv"]
        self.assertEqual(len(rows), 120)
        self.assertEqual(rows[0]["msg_id"], "0"*19)
        self.assertEqual(rows[0]["body_text"], "行一\r\n行二")
        self.assertEqual(rows[0]["fields"]["extra_fields"], {"5": "重复"})
        self.assertEqual(rows[0]["locator"], {"logical_row": 2, "start_line": 2, "end_line": 3})
        self.assertEqual(store.field_values(obs_id=rows[0]["obs_id"])[0]["locator"]["column_index"], 1)
        self.assertEqual(store.relations()[0]["msg_id"], 41)
        attachment = next(a for a in store.attachments() if a["role"] == "file")
        self.assertEqual(service.ws.resolve(attachment["mapped_uri"]), receipt)
        summaries = service.engine.index.search(kind="plist_typed_summary")["data"]["items"]
        self.assertEqual(summaries[0]["data"]["counts"], {"dict": 1, "bool": 1, "int": 1, "str": 1})
        self.assertEqual(len(service.engine.index.search(uri=rows[0]["source_uri"],
                                                         track="mobile")["data"]["items"]), 1)
        self.assertEqual(self.submit(service)["cached"], job["files"])
        self.assertEqual(len(store.runs(history=True)), 7)
        self.assertEqual({p: (digest(p), fingerprint(p.stat())) for p in before}, before)
        service.close()
        self.assertEqual(len(MobileStore(self.service().ws).observations()), len(rows)+12)

    def test_wal_committed_snapshot_and_history_share_one_run(self):
        writer = self.root / "work.db"
        dest = self.src / "EnMicroMsg.db"
        with closing(sqlite3.connect(writer)) as db:
            db.execute("CREATE TABLE message(msgId INTEGER PRIMARY KEY,talker,content)")
            db.execute("PRAGMA journal_mode=WAL")
            with db:
                db.execute("INSERT INTO message VALUES(5,'group@chatroom','wxid:\nold')")
            with db:
                db.execute("UPDATE message SET content='wxid:\nnew'")
            for suffix in ("", "-wal"):
                with reader(Path(str(writer)+suffix)) as stream:
                    Path(str(dest)+suffix).write_bytes(stream.read())
        service = self.service()
        self.submit(service)
        store = MobileStore(service.ws)
        run, = store.runs()
        self.assertEqual(run["summary"]["primary_count"], 1)
        self.assertEqual(len(run["inputs"]), 2)
        rows = store.observations()
        self.assertTrue(any(r.get("event") == "updated" for r in rows))
        self.assertEqual([r["body_text"] for r in rows if r.get("source_kind") == "primary_table"], ["new"])

    def test_reject_abusive_xml_and_traversal_in_reported_paths(self):
        path = self.db("EnMicroMsg.db", "CREATE TABLE message(talker,content)", "INSERT INTO message VALUES(?,?)",
                       [("A", '<!DOCTYPE a [<!ENTITY s "x">]><appmsg><title>&s;</title></appmsg>')])
        out = self.parse(path)
        self.assertEqual(out["unknowns"][0]["error"], "invalid_appmsg")
        self.assertIn("<!DOCTYPE", out["observations"][0]["body_text"])
        doc = parse_export(encode({"messages": [{"file": "../other/a.txt"}]}))
        self.assertIsNone(doc["attachments"][0]["mapped_uri"])
        with self.assertRaises(Fault):
            parse_export(b"["*90 + b"]"*90, "report.json")

    def test_late_relative_file_and_independent_report_routing(self):
        self.db("reports/wechat/data.db", """
            CREATE TABLE data_1_4_ChatLog(chat_id, msg_id, url, card_title);
            INSERT INTO data_1_4_ChatLog VALUES('a', 8, 'u', '原始标题');
        """)
        self.db("android/mystery.db", """
            CREATE TABLE msg_abc(id, body); INSERT INTO msg_abc VALUES (3, '样例');
            CREATE TABLE audit_events(msg_id,chat_id,url,card_title);
        """)
        (self.src / "messages.json").write_bytes(encode(chat_export()))
        (self.src / "android/prefs.json").write_bytes(encode({"theme": "dark"}))
        service = self.service()
        self.submit(service)
        store = MobileStore(service.ws)
        vendor, = store.observations(query="原始标题")
        self.assertEqual((vendor["source_role"], vendor["app_family"]), ("vendor_report", "wechat"))
        preference, = store.observations(query="dark")
        self.assertEqual(preference["source_kind"], "config")
        run = next(r for r in store.runs() if r["context"]["relative"] == "android/mystery.db")
        self.assertEqual(run["counts"]["observations"], 0)
        self.assertEqual({r["tag"] for r in run["summary"]["candidate_tables"]}, {"decoy_log_or_metric", "candidate"})
        self.assertIsNone(store.attachments()[0]["mapped_uri"])
        receipt = self.src / "files/receipt.pdf"
        receipt.parent.mkdir()
        receipt.write_bytes(b"data")
        self.assertEqual(self.submit(service, receipt)["related"], 1)
        self.assertEqual(service.ws.resolve(store.attachments()[0]["mapped_uri"]), receipt)

    def test_sample_mobile_pagination_and_residual_storage(self):
        from scripts.gen_fixtures import OUTPUT
        from forendock.protocol import BUDGET
        service = self.service()
        self.submit(service, OUTPUT / "sample")
        facts, cursor = [], 0
        while cursor is not None:
            page = service.call("analysis.search", {"track": "mobile", "cursor": cursor})["data"]
            self.assertLessEqual(len(encode(page)), BUDGET)
            facts.extend(page["items"])
            cursor = page["next"]
        # The desktop asks for up to 80 entries at first render.
        self.assertLess(len(facts), 80)
        self.assertTrue({"abx", "harmony_module", "ios_file"} <= {f["type"] for f in facts})
        summary = next(f for f in facts if f["type"] == "sqlite_pages")
        rows = MobileStore(service.ws).observations(source_uri=summary["uri"])
        self.assertEqual(len(rows), summary["data"]["candidates"])
        self.assertTrue(all(REQUIRED <= r.keys() and r["source_kind"] == "page_residual" for r in rows))

    def test_audit_s12_s15_s17_and_mcp_vm_operation(self):
        from forendock.mcp import Session
        # AG05 / S7: fdock_vm MCP control parameter must not collide with action selector.
        session = Session(self.root / "case")
        session.control("initialize", {"protocolVersion": "2025-11-25"})
        tools, cursor = {}, "0"
        while cursor is not None:
            listing = session.control("tools/list", {"cursor":cursor})
            self.assertLessEqual(len(encode(listing)), 12288)
            for tool in listing["tools"]:
                self.assertNotIn(tool["name"], tools)
                tools[tool["name"]] = tool
            following = listing.get("nextCursor")
            if following is not None:
                self.assertGreater(int(following), int(cursor))
            cursor = following
        self.assertEqual(set(tools), set(session.tools))
        self.assertEqual(tools["fdock_vm"]["inputSchema"]["properties"]["action"]["enum"],
                         ["detail", "plan", "list", "control"])
        method, args = session.control("tools/call", {
            "name": "fdock_vm",
            "arguments": {"action": "control", "node": "vm1", "operation": "start", "actor": "agent"},
        })
        self.assertEqual((method, args), ("vm.control", {"node": "vm1", "action": "start", "actor": "agent"}))
        # S12 & S17: empty messages_v2/ZASSET must not swallow WeChat message, and drafts must not match fts.
        mixed = self.db("com.tencent.mm/MicroMsg.db", """
            CREATE TABLE messages_v2(mid INTEGER PRIMARY KEY, uid, date, body);
            CREATE TABLE ZASSET(Z_PK INTEGER PRIMARY KEY, ZUUID, ZFILENAME);
            CREATE TABLE message(msgId INTEGER PRIMARY KEY, talker, content, createTime);
            INSERT INTO message VALUES (1, 'wxid_demo', '真实消息', 1700000000);
            CREATE TABLE drafts(msgId INTEGER PRIMARY KEY, talker, content);
            INSERT INTO drafts VALUES (99, 'wxid_demo', '未发草稿');
        """)
        parsed = self.parse(mixed)
        self.assertEqual([(o["body_text"], o["source_kind"], o["event_type"]) for o in parsed["observations"]],
                         [("真实消息", "primary_table", "user_message"), ("未发草稿", "draft", "draft")])
        # S15: late non-empty rollback journal must retire old active mobile run and mark submitted question STALE.
        svc = self.service()
        self.submit(svc, mixed)
        uri = svc.ws.nodes()["data"]["items"][0]["uri"]
        svc.call("questions.import", {"text": "Q1 [手机] 核对微信消息正文"})
        svc.call("answer.submit", {"qid": "Q1", "value": "真实消息", "uri": uri, "command": "mobile.messages"})
        self.assertEqual(svc.call("questions.list", {})["data"]["items"][0]["state"], "SUBMITTED")
        journal = Path(str(mixed) + "-journal")
        journal.write_bytes(b"\xd9\xd5\x05\xf9\x20\xa1\x63\xd7" + bytes(504))
        late_job = svc.engine.submit(journal, wait=True)["data"]
        self.assertEqual(late_job["warnings"], 1)
        self.assertEqual(svc.call("mobile.messages", {})["data"]["items"], [])
        self.assertEqual(svc.call("questions.list", {})["data"]["items"][0]["state"], "STALE")
        with self.assertRaises(Fault):
            svc.call("report.export", {"format": "md"})
