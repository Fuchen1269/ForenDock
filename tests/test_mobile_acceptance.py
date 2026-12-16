"""P5 competition cases through the public case router, using only synthetic evidence."""
import json
import plistlib
import secrets
import sqlite3
import struct
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from forendock.protocol import BUDGET, FIELDS, FRAME, Fault, encode
from forendock.service import Service
from forendock.workspace import digest, fingerprint
from tests.mobile_tl_cases import message, tl_string


class MobileAcceptanceCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.raw = self.root / "sources"
        self.raw.mkdir()
        self.addCleanup(self.check_raw)
        self.service = Service(self.root / "case")
        self.ws = self.service.ws
        self.addCleanup(self.service.close)

    def write(self, name, data):
        path = self.raw / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(data.encode() if isinstance(data, str) else data)
        return path

    def db(self, name, sql, insert=None, rows=()):
        path = self.raw / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript(sql)
            if insert:
                db.executemany(insert, rows)
        return path

    def rpc(self, method, **params):
        reply = self.service.call(method, params)
        self.assertEqual(set(reply), FIELDS)
        self.assertLessEqual(len(encode(reply["data"])), BUDGET)
        self.assertLessEqual(len(encode(dict(jsonrpc="2.0", id=1, result=reply))), FRAME)
        return reply["data"]

    def rows(self, method="mobile.messages", **params):
        rows, parts, cursor = [], [], 0
        for _ in range(250):
            page = self.rpc(method, cursor=cursor, **params)
            for row in page["items"]:
                if "part" not in row:
                    self.assertFalse(parts)
                    rows.append(row)
                    continue
                self.assertEqual(row["part"], len(parts))
                parts.append(row["json"])
                if row["last"]:
                    rows.append(json.loads("".join(parts)))
                    parts.clear()
            if page["next"] is None:
                self.assertFalse(parts)
                return rows
            self.assertTrue(page["items"])
            self.assertEqual(page["next"], cursor + len(page["items"]))
            cursor = page["next"]
        self.fail(f"{method} did not finish paging the miniature fixture")

    def snapshot(self):
        return {p: (digest(p), fingerprint(p.lstat())) for p in self.raw.rglob("*") if p.is_file()}

    def check_raw(self):
        if hasattr(self, "before"):
            self.assertEqual(self.snapshot(), self.before)

    def ingest(self):
        self.before = self.snapshot()
        self.assertTrue(self.before)
        job = self.rpc("case.import", path=str(self.raw), wait=True)
        self.assertEqual((job["state"], job["warnings"]), ("SUCCEEDED", 0), job)
        return job

    def trace_section(self, section, **params):
        return [r["value"] for r in self.rows("mobile.trace", **params) if r["section"] == section]


class MobileTemplates(MobileAcceptanceCase):
    def map_sources(self, rule, *paths):
        sources = {s["relative"]: s["source_uri"] for s in self.rows("mobile.inventory")}
        version = self.rpc("mobile.inventory")["state_version"]
        saved = self.rpc("mobile.template", action="save", rule=rule, expected_version=version)
        version = saved["version"]
        for path in paths:
            applied = self.rpc("mobile.template", action="apply", name=saved["name"],
                               uri=sources[path], expected_version=version)
            version = applied["version"]
        return [sources[path] for path in paths]

    def test_v04_recipient_and_content_identify_conversation_without_guessing_package(self):
        known, loose = "android/data/user/0/dingtong.saichuang", "android/unattributed"
        original = self.write(f"{known}/files/清单.txt", "正本")
        other = self.write(f"{loose}/files/清单.txt", "同名异件")
        schema = "CREATE TABLE Delivery(Id INTEGER PRIMARY KEY, Room, Recipient, Document);"
        self.db(f"{known}/mail.db", schema + """
            INSERT INTO Delivery VALUES(7,'C12','收件人甲','files/清单.txt'),(8,'C13','收件人乙','files/清单.txt');
        """)
        self.db(f"{loose}/mail.db", schema + "INSERT INTO Delivery VALUES(7,'C14','收件人甲','files/清单.txt');")
        self.ingest()
        rule = dict(name="delivery", version=1, table_pattern="Delivery",
                    columns=dict(msg_id="Id", chat_id="Room", attachment_path="Document",
                                 extra=dict(recipient="Recipient")))
        uris = self.map_sources(rule, f"{known}/mail.db", f"{loose}/mail.db")
        self.assertNotEqual(digest(original), digest(other))
        for path, room, package, uri in ((original, "C12", "dingtong.saichuang", uris[0]),
                                         (other, "C14", "", uris[1])):
            hit, = self.rows(text="收件人甲", attachment_sha256=digest(path))
            self.assertEqual((hit["chat_id"], hit["source_uri"], hit["msg_id"]), (room, uri, 7))
            row, = self.trace_section("occurrences", obs_id=hit["obs_id"])
            self.assertEqual((row["extra"]["recipient"], row["app_package"]), ("收件人甲", package))
            attachment, = self.trace_section("attachments", obs_id=hit["obs_id"])
            self.assertEqual((attachment["sha256"], self.ws.resolve(attachment["mapped_uri"])), (digest(path), path))
        self.assertEqual(self.rows(text="收件人乙", attachment_sha256=digest(other)), [])

    def test_v08_current_roster_historical_posters_and_video_foreign_keys(self):
        root = "android/data/user/0/com.mattermost.rn"
        self.db(f"{root}/team.db", """
            CREATE TABLE ChannelMember(ChannelId, UserId, PRIMARY KEY(ChannelId,UserId));
            INSERT INTO ChannelMember VALUES('C1','002'),('C1','003'),('C2','001');
            CREATE TABLE User(Id TEXT PRIMARY KEY, Name);
            INSERT INTO User VALUES('001','清风'),('002','清风'),('003','静默');
            CREATE TABLE Post(Id TEXT PRIMARY KEY, ChannelId, UserId REFERENCES User(Id), Message);
            INSERT INTO Post VALUES('P1','C1','001','视频'),('P2','C1','002','收到'),('P3','C1','001','我退群了'),
                                   ('P4','C2','003','另一群');
            CREATE TABLE File(Id TEXT PRIMARY KEY, PostId REFERENCES Post(Id), Path, Nickname);
            INSERT INTO File VALUES('F1','P1','files/a.mp4','清风'),('F2','missing','files/b.mp4','清风');
        """)
        video = self.write(f"{root}/files/a.mp4", b"first clip")
        orphan = self.write(f"{root}/files/b.mp4", b"unlinked clip")
        self.ingest()
        source, = self.rows("mobile.inventory", app_family="mattermost")
        uri = source["source_uri"]
        # These miniature tables fit in the preview. Check completeness before comparing either set.
        for table, expected in (("ChannelMember", {"002", "003"}), ("Post", {"001", "002"})):
            projection = dict(name="participants", version=1, table_pattern=table,
                              columns=dict(chat_id="ChannelId", extra=dict(user_id="UserId")))
            params = dict(action="preview", uri=uri, rule=projection)
            rows = self.rows("mobile.template", **params)
            self.assertEqual(len(rows), self.rpc("mobile.template", **params)["base_count"])
            self.assertEqual({r["extra"]["user_id"] for r in rows if r["chat_id"] == "C1"}, expected)

        rule = dict(name="mattermost", version=1, table_pattern="File",
                    joins=[dict(table="Post", left="File.PostId", right="Post.Id"),
                           dict(table="User", left="Post.UserId", right="User.Id")],
                    columns=dict(msg_id="Post.Id", chat_id="Post.ChannelId", sender_id="User.Id",
                                 sender_name="User.Name", body_text="Post.Message", attachment_path="File.Path"))
        self.map_sources(rule, f"{root}/team.db")
        post, = self.rows(attachment_sha256=digest(video))
        self.assertEqual((post["chat_id"], post["sender_id"], post["sender_name"]), ("C1", "001", "清风"))
        for field, table, key, column in (("attachment_path", "File", "F1", "Path"),
                                          ("body_text", "Post", "P1", "Message"),
                                          ("sender_id", "User", "001", "Id")):
            item, = self.trace_section("occurrences", obs_id=post["obs_id"], field=field)
            loc = item["locator"]
            self.assertEqual((item["source_uri"], loc["table"], loc["key"], loc["column"]),
                             (uri, table, {"Id": key}, column))
        broken, = self.rows(attachment_sha256=digest(orphan))
        self.assertEqual(broken["record_status"], "partial")
        for field in ("msg_id", "chat_id", "sender_id", "sender_name"):
            self.assertIsNone(broken.get(field))
        self.assertIn(("Post", "orphan_fk"), {(u["table"], u["reason"]) for u in
                                               self.trace_section("unknowns", obs_id=broken["obs_id"])})

    def test_v10_reusable_account_table_preserves_context_and_oral_agreement_only(self):
        accounts = ("00074", "unit_9A")
        paths = ("android/first/im.db", "android/second/im.db")
        for path, account in zip(paths, accounts, strict=True):
            self.db(path, f"""
                CREATE TABLE msg_{account}(Id INTEGER PRIMARY KEY, Room, Author, Body, Amount);
                INSERT INTO msg_{account} VALUES(31,'R','乙','尾款多少？',NULL),
                    (32,'R','甲','口头约定 5600.07 元','5600.07'),(33,'R','乙','还没到账',NULL);
            """)
        self.ingest()
        rule = dict(name="account_im", version=1, table_pattern=r"^msg_(?P<account>[A-Za-z0-9_]+)$",
                    columns=dict(msg_id="Id", chat_id="Room", sender_id="Author", body_text="Body",
                                 extra=dict(amount="Amount")))
        uris = self.map_sources(rule, *paths)
        context = self.rows(chat_id="R")
        self.assertEqual(len({r["namespace"] for r in context}), 2)
        for uri, account in zip(uris, accounts, strict=True):
            rows = sorted((r for r in context if r["source_uri"] == uri), key=lambda r: r["msg_id"])
            self.assertEqual([(r["msg_id"], r["body_text"]) for r in rows],
                             [(31, "尾款多少？"), (32, "口头约定 5600.07 元"), (33, "还没到账")])
            msg = rows[1]
            row, = self.trace_section("occurrences", obs_id=msg["obs_id"])
            self.assertEqual((row["account_id"], row["locator"]["table"]), (account, f"msg_{account}"))
            amount, = self.trace_section("occurrences", obs_id=msg["obs_id"], field="extra.amount")
            self.assertEqual((amount["value"], amount["locator"]["column"]), ("5600.07", "Amount"))
            oral = dict(source_uri=uri, obs_id=msg["obs_id"], source_kind="oral", amount=amount["value"],
                        unit="yuan", account=account)
            # Even an asserted posted status and transaction ID cannot turn speech into a statement.
            proof = self.rpc("mobile.ledger", entries=[dict(oral, kind="agreement"),
                             dict(oral, kind="payment", channel="bank", status="posted", tx_id="claimed")])
            total, = proof["totals"]
            self.assertEqual((total["agreed_cents"], total["confirmed_payment_cents"]), (560007, 0))
            self.assertEqual((total["status"], total["outstanding_cents"]), ("pending_evidence", None))
            self.assertEqual(proof["counts"], dict(included=1, excluded=0, pending_review=1))

    def test_v12_media_events_count_paths_retries_and_distinct_content(self):
        events = [(1, "original", "files/A/photo.jpg"), (2, "copy", "files/B/photo.jpg"),
                  (3, "thumbnail", "files/thumb/photo.jpg"), (4, "upload", "files/B/photo.jpg"),
                  (5, "retry", "files/B/photo.jpg")]
        self.db("android/events.db", "CREATE TABLE Activity(Id INTEGER PRIMARY KEY, Action, Path);",
                "INSERT INTO Activity VALUES(?,?,?)", events)
        original = self.write("android/files/A/photo.jpg", b"image")
        self.write("android/files/B/photo.jpg", b"image")
        thumbnail = self.write("android/files/thumb/photo.jpg", b"preview")
        self.ingest()
        rule = dict(name="media_history", version=1, table_pattern="Activity",
                    columns=dict(msg_id="Id", attachment_path="Path", extra=dict(action="Action")))
        self.map_sources(rule, "android/events.db")
        full, thumb = digest(original), digest(thumbnail)
        for params, counts in (({}, (5, 2)), (dict(attachment_sha256=full), (4, 1)),
                               (dict(attachment_sha256=thumb), (1, 1))):
            trace = self.rpc("mobile.trace", **params)
            self.assertEqual((trace["occurrence_count"], trace["unique_content_count"]), counts)
        rows = {r["obs_id"]: r for r in self.trace_section("occurrences")}
        observed = []
        for ref in self.trace_section("attachments"):
            row = rows[ref["obs_id"]]
            self.assertEqual(self.ws.resolve(ref["mapped_uri"]), self.raw / "android" / ref["path"])
            observed.append((row["msg_id"], row["extra"]["action"], ref["path"], ref["sha256"]))
        self.assertCountEqual(observed, [(*e, thumb if e[1] == "thumbnail" else full) for e in events])


class MobilePlatforms(MobileAcceptanceCase):
    def occurrences(self, **params):
        return [r["value"] for r in self.rows("mobile.trace", **params) if r["section"] == "occurrences"]

    def test_v03_read_and_download_rankings_and_plist_types(self):
        self.write("el2/base/reader.json", encode({
            "row/1": {"title": "春", "event": "open", "at": 1710000020},
            "row/2": {"title": "夏", "event": "download", "at": 1710000001},
            "row/3": {"title": "秋", "event": "read", "at": 1710000010},
            "row/4": {"title": "春", "event": "download", "at": 1710000030},
            "row/5": {"title": "夏", "event": "read", "at": 1710000020},
            "row/6": {"title": "冬", "event": "preload", "at": 1710000040},
        }))
        switches = {"已打开": True, "已关闭": False, "次数": 1, "字样": "true"}
        self.write("ios/reader.plist", plistlib.dumps({"阅读": switches}, fmt=plistlib.FMT_BINARY))
        self.ingest()

        # Rank the two business times independently, preserving ties regardless of storage order.
        events = self.rows(app_family="harmony")
        values = {r["obs_id"]: r["value"] for r in self.occurrences(field="value")}

        def ranking(kind):
            return sorted(((values[r["obs_id"]]["at"], r["body_text"]) for r in events
                           if r["event_type"] == kind), reverse=True)

        self.assertEqual(ranking("verified_read_event"), [(1710000020, "春"), (1710000020, "夏"), (1710000010, "秋")])
        self.assertEqual(ranking("download_event"), [(1710000030, "春"), (1710000001, "夏")])
        self.assertEqual(ranking("preload_cache"), [(1710000040, "冬")])

        summary, = self.rows("analysis.search", kind="plist_typed_summary")
        self.assertEqual(summary["data"]["counts"], {"dict": 2, "bool": 2, "int": 1, "str": 1})
        prefs = {tuple(r["locator"]["key_path"]): r for r in self.rows(app_family="plist")}
        self.assertEqual(set(prefs), {(), ("阅读",), *(("阅读", k) for k in switches)})
        for key, value in switches.items():
            item, = self.occurrences(obs_id=prefs["阅读", key]["obs_id"])
            self.assertEqual((item["source_uri"], item["locator"]["key_path"]), (summary["uri"], ["阅读", key]))
            self.assertEqual(item["fields"]["type"], type(value).__name__)
            self.assertIs(type(item["raw_fields"]["value"]), type(value))
            self.assertEqual(item["raw_fields"]["value"], value)

    def test_v07_asset_timestamps_and_filename_sources(self):
        self.db("ios/PhotoData/Photos.sqlite", """
            CREATE TABLE ZASSET(Z_PK INTEGER PRIMARY KEY, ZUUID, ZFILENAME, ZORIGINALFILENAME,
                                ZDIRECTORY, ZDATECREATED, ZADDEDDATE);
            INSERT INTO ZASSET VALUES
                (1,'uuid-A','A.jpg','early.jpg','DCIM','100.001','120.000'),
                (2,'uuid-B','B.jpg',NULL,'DCIM','100.001','120.001'),
                (3,'uuid-C','C.jpg',NULL,'DCIM','100.001','100.000'),
                (4,'uuid-D','D.jpg',NULL,'DCIM','100.001','100.001');
            CREATE TABLE ZADDITIONALASSETATTRIBUTES(Z_PK INTEGER PRIMARY KEY,ZASSET,ZORIGINALFILENAME,ZORIGINALFILESIZE);
            INSERT INTO ZADDITIONALASSETATTRIBUTES VALUES (1,2,'other.jpg',321),(8,1,'later.jpg',123);
        """)
        self.ingest()
        summary, = self.rows("analysis.search", kind="ios_photos_summary")
        self.assertEqual(summary["data"], {"metadata_only": 4, "within_20s_strict": 2})
        assets = {r["fields"]["ZUUID"]: r for r in self.occurrences() if r["event_type"] == "photo_asset"}
        self.assertEqual(set(assets), {"uuid-A", "uuid-B", "uuid-C", "uuid-D"})
        for uuid, delta, within in (("uuid-A", "19.999", True), ("uuid-B", "20.000", False),
                                    ("uuid-C", "-0.001", False), ("uuid-D", "0.000", True)):
            row = assets[uuid]
            fields = row["fields"]
            self.assertEqual(fields["added_minus_created_sec"], delta)
            self.assertIs(fields["within_20s_strict"], within)
            self.assertEqual((row["record_status"], fields["media_status"]), ("metadata_only", "metadata_only"))
            self.assertIsNone(fields["mapped_uri"])
        first = assets["uuid-A"]
        self.assertEqual((first["fields"]["created_unix"], first["fields"]["added_unix"]),
                         ("978307300.001", "978307320.000"))
        self.assertEqual(first["fields"]["ZFILENAME"], "A.jpg")
        self.assertEqual(first["fields"]["ZORIGINALFILESIZE"], 123)
        self.assertEqual(assets["uuid-B"]["fields"]["ZORIGINALFILESIZE"], 321)
        for field, table, pk, name in (("raw_fields.ZORIGINALFILENAME", "ZASSET", 1, "early.jpg"),
                                       ("ZORIGINALFILENAME", "ZADDITIONALASSETATTRIBUTES", 8, "later.jpg")):
            original, = self.occurrences(obs_id=first["obs_id"], field=field)
            self.assertEqual((original["value"], original["version_tag"]), (name, "current"))
            loc = original["locator"]
            self.assertEqual((loc["table"], loc["key"], loc["column"]), (table, {"Z_PK": pk}, "ZORIGINALFILENAME"))

    def test_v09_cache_clue_does_not_prove_sender_or_revocation(self):
        self.db("iPhone/Library/Caches/index.db", """
            CREATE TABLE messages(id INTEGER PRIMARY KEY, sender, body, status);
            INSERT INTO messages VALUES (17,'仅缓存昵称','代号 白鹭-09','撤回');
        """)
        self.ingest()
        hit, = self.rows(text="白鹭-09")
        self.assertEqual((hit["body_text"], hit["source_role"]), ("代号 白鹭-09", "cache"))
        clue, = self.occurrences(obs_id=hit["obs_id"])
        self.assertEqual((clue["source_kind"], clue["locator"]["key"]), ("cache_only", {"id": 17}))
        self.assertEqual((clue["raw_fields"]["sender"], clue["raw_fields"]["status"]), ("仅缓存昵称", "撤回"))
        for item in (hit, clue):
            self.assertEqual((item["event_type"], item["record_status"]), ("clue", "partial"))
            for attr in ("chat_id", "msg_id", "sender_id", "sender_name"):
                self.assertIsNone(item.get(attr))
        matched = hit.pop("hits")
        self.assertEqual([(m["path"], m["value"]) for m in matched], [(["raw_fields", "body"], "代号 白鹭-09")])
        self.assertEqual(self.rows(), [hit])
        self.assertFalse(self.rows("mobile.history"))

    def test_v11_harmony_backup_note_and_article_key_origins(self):
        backup = {"backupVersion": "003.17", "device": {"model": "教学机"}}
        self.write("backup_info", encode(backup))
        self.db("el1/base/notes.rdb", """
            CREATE TABLE notes(note_no TEXT PRIMARY KEY, title, data);
            INSERT INTO notes VALUES ('0006','便签','{"blocks":[{"content":"原文"}]}');
        """)
        articles = {
            "article/00~7/read": {"event": "read", "title": "记录", "payload": {"pages": [{"no": "01"}]}},
            "article/00~7/cache": {"title": "记录"},
            "article/00~7/preload": {"title": "记录"},
            "article/008": {"event": "cache", "title": "缓存"},
            "article/009": {"event": "preload", "title": "预载"},
        }
        self.write("el2/base/kv.json", encode(articles))
        self.ingest()
        rows = self.occurrences()
        descriptor, = [r for r in rows if r["event_type"] == "backup_info"]
        self.assertEqual(descriptor["raw_fields"], backup)
        version, = self.occurrences(obs_id=descriptor["obs_id"], field="backupVersion")
        self.assertEqual((version["locator"]["json_pointer"], version["value"]), ("/backupVersion", "003.17"))
        note, = [r for r in rows if r["event_type"] == "note"]
        self.assertEqual((note["source_kind"], note["body_text"]), ("rdb", "便签"))
        cell, = self.occurrences(obs_id=note["obs_id"], field="data")
        loc = cell["locator"]
        self.assertEqual((loc["table"], loc["key"], loc["column"]), ("notes", {"note_no": "0006"}, "data"))
        self.assertEqual(cell["value"], '{"blocks":[{"content":"原文"}]}')
        self.assertEqual(note["fields"]["value"]["blocks"][0]["content"], "原文")

        kv = {r["locator"]["map_key"]: r for r in rows if r["source_kind"] == "kv_json"}
        self.assertEqual({key: row["fields"]["value"] for key, row in kv.items()}, articles)
        read, = [r for r in kv.values() if r["event_type"] == "verified_read_event"]
        self.assertEqual(read["fields"]["key"], "article/00~7/read")
        self.assertEqual(read["locator"]["json_pointer"], "/article~100~07~1read")
        summary, = self.rows("analysis.search", kind="harmony_kv_summary", uri=read["source_uri"])
        self.assertEqual(summary["data"]["events"], {"cache_only": 2, "preload_cache": 2, "verified_read_event": 1})
        self.assertEqual({key for key, row in kv.items() if row["event_type"] == "cache_only"},
                         {"article/00~7/cache", "article/008"})


class TelegramAcceptance(MobileAcceptanceCase):
    def case(self, *, blind=False, raw_only=False):
        # Role numbers describe the action log. No generated ID is used as a lookup constant.
        if blind:
            rng = secrets.SystemRandom()
            group, account, other, *ids = rng.sample(range(100_000, 999_999_999), 12)
            token = secrets.token_hex(7)
            filename, url = f"稿件-{token}-v{rng.randrange(2, 1000)}.pdf", f"https://example.invalid/{token}"
            title = f"交付 {secrets.token_hex(9)}"
            db_name, export_name, cards_name = f"{token}.db", f"{token}.json", f"{token}.sqlite"
        else:
            group, account, other, ids = 23, 12, 84, range(401, 410)
            filename, url, title = "清单-v3.pdf", "https://example.invalid/share/list", "309.85 MB file on MEGA"
            db_name, export_name, cards_name = "cache4.db", "result.json", "cards.sqlite"
        mid = dict(enumerate(ids, 1))
        peer, noise = f"chat:{group}", f"chat:{group + 1}"
        device = f"device{account}"
        phone = f"{device}/android/data/user/0/org.telegram.messenger/account{account}/{db_name}"
        desktop = f"{device}/primary/desktop/telegram/account{account}"
        vendor = f"{device}/primary/report/telegram"
        sent = 1_760_000_000
        # An Android TL webpage with no title flags. The earlier edit has a different filename.
        media = (struct.pack("<IIIIq", 0xddf10c3b, 0, 0xe89c45b2, 0, 72)
                 + tl_string(url) + tl_string("example.invalid") + struct.pack("<i", 0))
        body = {i: f"第{i}条" for i in mid}
        body[8] = f"已发 {filename}"
        draft = "初稿 draft-v1.pdf"

        def tl(i, edited=False):
            if i == 7:
                return struct.pack("<I", 0xdeadbeef)
            return message(mid[i], peer_id=group, date=sent+i, sender=account,
                           text=draft if i == 8 and not edited else body[i],
                           media=media if i == 8 else b"", edit_date=sent+10 if edited else None)

        writer = self.root / "builder.db"
        with closing(sqlite3.connect(writer)) as db:
            db.execute("CREATE TABLE messages_v2(mid INTEGER PRIMARY KEY, uid, date, data BLOB)")
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
            db.execute("PRAGMA wal_autocheckpoint=0")
            with db:
                db.executemany("INSERT INTO messages_v2 VALUES(?,?,?,?)",
                               [(mid[i], -group, sent+i, tl(i)) for i in (1, 2, 3, 4, 5, 7, 8)])
            with db:
                db.execute("UPDATE messages_v2 SET data=? WHERE mid=?", (tl(8, True), mid[8]))
            with db:
                db.execute("DELETE FROM messages_v2 WHERE mid=?", (mid[3],))
            self.write(phone, writer.read_bytes())
            wal = self.write(phone + "-wal", writer.with_suffix(".db-wal").read_bytes())

        if not raw_only:
            messages = [dict(id=mid[i], date_unixtime=str(sent+i), from_id=f"user:{account}",
                             text=body[i], **{"from": "林雨"}) for i in (1, 2, 4, 5, 6, 8)]
            messages[-1].update(text=["已发 ", dict(type="text_link", text=filename, href=url)],
                                file=f"files/{filename}", edited_unixtime=str(sent+10), reply_to_message_id=mid[6])
            messages.append(dict(id=mid[9], type="service", action="invite_members", text=""))
            self.write(f"{desktop}/{export_name}", encode(dict(type="private_group", id=peer, messages=messages)))
            attachment = self.write(f"{desktop}/files/{filename}", f"交付文件 {filename}")

            def cards(owner, entries):
                self.db(f"{vendor}/account{owner}/{cards_name}", """
                    CREATE TABLE data_1_4_ChatLog(chat_id, msg_id, sender_id, sender_name, payload);
                """, "INSERT INTO data_1_4_ChatLog VALUES(?,?,?,'林雨',?)",
                    [(chat, mid[8], f"user:{owner}", json.dumps(dict(card=dict(url=link, title=label))))
                     for chat, link, label in entries])

            cards(account, [(noise, url, "跨群诱饵"), (peer, url, title), (peer, url + "/old", "异链诱饵")])
            cards(other, [(peer, url, "同名账号诱饵")])

        job = self.ingest()
        sources = self.rows("mobile.inventory", app_family="telegram")
        own = {s["source_role"]: s for s in sources if s["account_id"] == str(account)}
        android = own["raw_db"]
        uri = android["source_uri"]
        self.assertEqual((android["app_package"], android["relative"]), ("org.telegram.messenger", phone))
        self.assertEqual((android["wal_status"], android["queues"]), ("verified", {"version_queue": 1}))
        raw = self.rows(view="raw_only")
        self.assertCountEqual([r["msg_id"] for r in raw], [mid[i] for i in (1, 2, 4, 5, 7, 8)])
        current = {r["msg_id"]: r for r in raw}
        edited = current[mid[8]]
        self.assertEqual((edited["body_text"], edited["url"], edited["edit_ts"]), (body[8], url, sent+10))
        self.assertEqual(edited["locator"]["key"], {"mid": mid[8]})
        self.assertTrue(all("card_title" not in r and "reply_to_msg_id" not in r for r in raw))
        unknown = current[mid[7]]
        self.assertEqual(unknown["event_type"], "unparsed_message")
        self.assertNotIn("body_text", unknown)
        issue, = self.trace_section("unknowns", obs_id=unknown["obs_id"])
        self.assertEqual((issue["queue"], issue["error"], issue["constructor"]),
                         ("version_queue", "unknown_constructor", "0xdeadbeef"))
        self.assertEqual(issue["locator"]["key"], {"mid": mid[7]})

        log = self.rows("mobile.history", uri=uri, table="messages_v2", tier="committed_wal_history")
        self.assertEqual({r["commit_index"] for r in log}, {1, 2, 3})
        self.assertTrue(all(r["verified_commit"] and self.ws.resolve(r["locator"]["wal_uri"]) == wal for r in log))
        change, = [r for r in log if r["event"] == "updated"]
        self.assertEqual((change["key"], change["commit_index"]), ({"mid": mid[8]}, 2))
        deleted, = [r for r in log if r["event"] == "deleted_in_later_commit"]
        self.assertEqual((deleted["key"], deleted["visible_commits"], deleted["first_missing_commit"],
                          deleted["missing_in_final"]), ({"mid": mid[3]}, [1, 2], 3, True))
        old = self.rows(view="raw_only", chat_id=peer, include_history=True)
        self.assertCountEqual([(r["msg_id"], r["body_text"], r["version_tag"]) for r in old
                               if r["version_tag"] != "current"],
                              [(mid[3], body[3], "commit:2"), (mid[8], draft, "commit:1")])
        if raw_only:
            self.assertEqual((job["files"], len(sources)), (2, 1))
            self.assertEqual(self.rows(view="report_only"), [])
            self.assertEqual(self.rows(), raw)
            self.assertFalse(self.trace_section("occurrences", obs_id=edited["obs_id"], field="card_title"))
            return

        self.assertEqual(len(sources), 4)
        export, report = (own[k]["source_uri"] for k in ("desktop_export", "vendor_report"))
        for source in own.values():
            # Confirm an account, never rewrite all the chats in a multi-group report.
            self.rpc("mobile.decide", target_id=source["source_uri"], action="confirm_mapping",
                     mapping=dict(canonical_namespace=f"verified-{account}"), reason="核对设备、空间与账号",
                     expected_version=self.rpc("mobile.inventory")["state_version"])
        # No peer type can be decoded from an unknown TL constructor alone.
        self.assertEqual(unknown["chat_id"], f"dialog:{-group}")
        self.rpc("mobile.decide", target_id=unknown["obs_id"], source_uri=uri, action="confirm_mapping",
                 mapping=dict(canonical_namespace=f"verified-{account}", chat_id=peer),
                 reason="用独立动作日志核对该行所属群", expected_version=self.rpc("mobile.inventory")["state_version"])
        diff = self.rpc("mobile.diff", left_uri=uri, right_uri=export, chat_id=peer)["summary"]
        self.assertEqual((diff["total_keys"], diff["only_left"], diff["only_right"]), (8, 1, 2))
        fused = self.rows(chat_id=peer)
        by_id = {r["msg_id"]: r for r in fused if r["source_uri"] in {uri, export}}
        self.assertCountEqual([r["msg_id"] for r in fused if r["source_uri"] in {uri, export}],
                              [mid[i] for i in (1, 2, 4, 5, 6, 7, 8, 9)])
        self.assertEqual((by_id[mid[6]]["source_uri"], by_id[mid[9]]["event_type"]), (export, "system_event"))
        self.assertEqual(by_id[mid[7]]["event_type"], "unparsed_message")
        linked = by_id[mid[8]]
        self.assertEqual((linked["body_text"], linked["sender_id"], linked["edit_ts"]),
                         (body[8], f"user:{account}", sent+10))
        self.assertEqual((linked["url"], linked["card_title"], linked["reply_to_msg_id"],
                          linked["independent_source_count"]), (url, title, mid[6], 3))
        self.assertCountEqual([(r["sender_id"], r["card_title"]) for r in
                               self.rows(chat_id=peer, msg_id=str(mid[8]), sender="林雨")],
                              [(f"user:{account}", title), (f"user:{other}", "同名账号诱饵")])
        decoy, = self.rows(chat_id=noise)
        self.assertEqual((decoy["msg_id"], decoy["card_title"]), (mid[8], "跨群诱饵"))
        obs = linked["obs_id"]
        trail = self.rows("mobile.trace", obs_id=obs, field="card_title")
        card, = [r["value"] for r in trail if r["section"] == "occurrences"]
        self.assertEqual([r["value"]["value"] for r in trail if r["section"] == "excluded"], ["异链诱饵"])
        loc = card["locator"]
        self.assertEqual((card["source_uri"], card["value"], loc["table"], loc["rowid"], loc["column"],
                          loc["nested_path"]), (report, title, "data_1_4_ChatLog", 2, "payload", ["card", "title"]))
        reply, = self.trace_section("occurrences", obs_id=obs, field="reply_to_msg_id")
        self.assertEqual((reply["source_uri"], reply["value"], reply["locator"]["json_pointer"]),
                         (export, mid[6], "/messages/5/reply_to_message_id"))
        relation, = self.trace_section("relations", obs_id=obs)
        self.assertEqual((relation["relation"], relation["msg_id"], relation["source_uri"]), ("reply_to", mid[6], export))
        ref, = self.trace_section("attachments", obs_id=obs)
        self.assertEqual((self.ws.resolve(ref["mapped_uri"]), ref["sha256"], ref["json_pointer"], ref["source_uri"]),
                         (attachment, digest(attachment), "/messages/5/file", export))
        self.assertEqual(linked["attachment"], [digest(attachment)])
        file, = self.trace_section("occurrences", obs_id=obs, field="file")
        self.assertEqual((file["value"], file["locator"]["json_pointer"]), (f"files/{filename}", ref["json_pointer"]))
        urls = self.trace_section("occurrences", obs_id=obs, field="url")
        link, = [u for u in urls if u["source_uri"] == export]
        self.assertEqual((link["value"], link["locator"]["json_pointer"]), (url, "/messages/5/text/1/href"))
        recovered, = self.rows(chat_id=peer, msg_id=str(mid[3]), include_history=True)
        self.assertEqual(recovered["record_status"], "historical")
        prefix = f"{device}/primary/telegram/{account}/{peer}"
        history = f"{prefix}/{mid[3]}/commit:2/body"
        name = f"{prefix}/{mid[8]}/current/file"
        label = f"{prefix}/{mid[8]}/current/card_title"
        native, = [r for r in old if r["msg_id"] == mid[3]]
        # Independently freeze the action log and the actual RPC candidates. The two
        # synthetic report sources contribute different fields to the same message.
        score = self.rpc("mobile.benchmark", truth={history: body[3], name: filename, label: title},
                         tool_a={name: Path(file["value"]).name}, tool_b={label: card["value"]},
                         native_n={history: native["body_text"]}, provenance={history: "wal_history"},
                         fused_f={history: recovered["body_text"], name: Path(ref["path"]).name,
                                  label: linked["card_title"]})
        self.assertEqual([score["scores"][k]["unique_correct"] for k in ("A", "B", "U", "N", "F")], [1, 1, 2, 1, 3])
        self.assertEqual(score["vs_union"]["added_by_source"]["wal_history"], 1)
        self.assertFalse(score["needs_fix"])
        self.check_answers(file, card, attachment)

    def check_answers(self, file, card, attachment):
        questions = self.rpc("questions.import", text="Q13 [mobile] 发送的是哪版文件？\nQ17 [mobile] 当时的链接标题？")
        self.assertEqual(questions["added"], ["Q13", "Q17"])
        loc = card["locator"]
        path = file["locator"]["json_pointer"]
        label = ".".join([loc["column"], *loc["nested_path"]])
        answers = []
        for qid, item, value, method, pos in (
                ("Q13", file, Path(file["value"]).name, f"{path} SHA-256 {digest(attachment)}", dict(line=1)),
                ("Q17", card, card["value"], f"rowid={loc['rowid']} {label}", dict(table=loc["table"], line=loc["line"]))):
            answer = self.rpc("answer.submit", qid=qid, value=value, uri=item["source_uri"],
                              command=f"mobile.trace {item['obs_id']} {method}", **pos)
            self.assertTrue(answer["accepted"])
            self.assertEqual(answer["location"], pos)
            self.assertEqual(answer["mobile_snapshot"]["runs"], {item["source_uri"]: item["run_id"]})
            answers.append(answer)
        result = self.rpc("report.export", format="md")
        self.assertEqual(result, dict(file="writeup.md", total=2, pending=0))
        writeup = (self.ws.root / result["file"]).read_text()
        for answer in answers:
            for key in ("command", "value", "sha256", "uri"):
                self.assertIn(answer[key], writeup)
        for invalid in ("STALE", "待作答", "诱饵", "draft-v1.pdf"):
            self.assertNotIn(invalid, writeup)
        # Revoke only the report mapping. A refused export must leave the signed-off copy intact.
        self.rpc("mobile.decide", target_id=card["source_uri"], action="revert", reason="重新核验报告账号",
                 expected_version=self.rpc("mobile.inventory")["state_version"])
        self.assertEqual({q["qid"]: q["state"] for q in self.rows("questions.list")},
                         {"Q13": "SUBMITTED", "Q17": "STALE"})
        with self.assertRaisesRegex(Fault, "Q17.*STALE"):
            self.rpc("report.export", format="md")
        self.assertEqual((self.ws.root / result["file"]).read_text(), writeup)

    def test_v05_fd_m07_full(self):
        self.case()

    def test_v05_fd_m07_android_only_fresh_case(self):
        self.case(raw_only=True)

    def test_v05_fd_m07_blind(self):
        self.case(blind=True)


class MobileChats(MobileAcceptanceCase):
    def test_v01_huawei_wechat_context_before_confirmation_is_profile_local(self):
        card = "<appmsg><wcpayinfo><feedesc>￥50000.00</feedesc><memo>确认收款</memo></wcpayinfo></appmsg>"
        target = "0009007199254740993"
        for profile, sender, purpose in (("0", "wx_04", "材料费"), ("999", "wx_81", "工程尾款")):
            self.db(f"phone_huawei/android/data/user/{profile}/com.tencent.mm/EnMicroMsg.db", f"""
                CREATE TABLE rcontact(username TEXT PRIMARY KEY, nickname);
                INSERT INTO rcontact VALUES('{sender}', '阿宁'), ('wx_32', '小王');
                CREATE TABLE message(msgId TEXT PRIMARY KEY, talker, content, createTime);
            """, "INSERT INTO message VALUES(?,'team@chatroom',?,?)",
                    [("18", "wx_32:\n款项用途？", 1700000000000), (target, sender + ":\n" + purpose, 1700000000123),
                     ("03", sender + ":\n" + card, 1700000000124), ("09", "wx_32:\n收到", 1700000000130)])
        self.ingest()
        query = dict(app_family="wechat", chat_id="team@chatroom")
        both = self.rows(**query, sender="阿宁", text="50000.00")
        self.assertCountEqual([r["user_space"] for r in both], ["primary", "user/999"])
        scope = dict(query, user_space="user/999")
        confirmation, = self.rows(**scope, text="确认收款")
        self.assertEqual((confirmation["msg_id"], confirmation["event_type"]), ("03", "payment_card"))
        context = sorted(self.rows(**scope, until=str(confirmation["sent_ts"])), key=lambda r: r["sent_ts"])
        self.assertEqual([(r["msg_id"], r["body_text"]) for r in context],
                         [("18", "款项用途？"), (target, "工程尾款"), ("03", card)])
        before = context[-2]
        self.assertEqual((before["sender_id"], before["sender_name"]), ("wx_81", "阿宁"))
        self.assertEqual({r["source_uri"] for r in context}, {confirmation["source_uri"]})
        row, = self.trace_section("occurrences", obs_id=before["obs_id"])
        self.assertEqual((row["device"], row["user_space"]), ("phone_huawei", "user/999"))
        self.assertEqual((row["locator"]["key"], row["raw_fields"]["content"]),
                         ({"msgId": target}, "wx_81:\n工程尾款"))

    def test_v02_ledger_links_statement_voucher_failure_and_refund_to_report_rows(self):
        contract = dict(kind="agreement", project="尾款", currency="CNY", amount="50", unit="wan")
        payment = dict(contract, kind="payment", amount="5", channel="bank", account="007", tx_id="A",
                       direction="out", status="posted", counterparty="施工方", source_kind="statement")
        records = [contract, payment, dict(payment, tx_id="B", amount="100000.00", unit="yuan"),
                   dict(payment, source_kind="screenshot"), dict(payment, tx_id="C", status="failed"),
                   dict(payment, kind="refund", tx_id="D", direction="in", amount=2_000_000, unit="cents")]
        report = self.write("reports/ledger.json", encode(dict(records=records)))
        self.ingest()
        raw = self.trace_section("occurrences")
        self.assertEqual([r["raw_fields"] for r in raw], records)
        self.assertEqual([r["locator"]["json_pointer"] for r in raw], [f"/records/{i}" for i in range(6)])
        entries = [dict(r["raw_fields"], source_uri=r["source_uri"], locator=r["locator"]) for r in raw]
        self.assertEqual({self.ws.resolve(e["source_uri"]) for e in entries}, {report})
        scope = dict(project="尾款", unit="wan")
        for n, debt, refund in ((3, 35, 0), (5, 35, 0), (6, 37, 2_000_000)):
            proof = self.rpc("mobile.ledger", entries=entries[:n], **scope)
            total, = proof["totals"]
            self.assertEqual((total["status"], total["currency"], total["agreed_cents"]),
                             ("computed", "CNY", 50_000_000))
            self.assertEqual((total["confirmed_payment_cents"], total["confirmed_refund_cents"]), (15_000_000, refund))
            self.assertEqual((total["outstanding_cents"], total["display_amount"]), (debt * 1_000_000, str(debt)))
        rows = self.rows("mobile.ledger", entries=entries, **scope)
        by_index = {r["value"]["index"]: r["value"] for r in rows}
        self.assertEqual([by_index[i]["raw"] for i in range(6)], entries)
        self.assertEqual({i for i, row in by_index.items() if row["included"]}, {0, 1, 2, 5})
        self.assertEqual((by_index[3]["exclusion_reason"], by_index[3]["attached_to"]), ("duplicate_voucher", 1))
        self.assertEqual(by_index[4]["exclusion_reason"], "unconfirmed_status")
        missing = self.rpc("mobile.ledger", entries=[entries[0], entries[3]], **scope)
        self.assertEqual(missing["status"], "pending_evidence")
        self.assertIsNone(missing["totals"][0]["outstanding_cents"])
        self.assertEqual(missing["counts"]["pending_review"], 1)

    def test_v06_whatsapp_per_source_primary_keys_and_category_differences(self):
        common = [(7, 0, 0), (9, 7, 0), (13, 15, 0), (25, 1, 1)]
        paths = ("android/A/com.whatsapp/msgstore.db", "android/B/com.whatsapp/msgstore.db")
        schema = "CREATE TABLE message(_id INTEGER PRIMARY KEY, key_id, key_remote_jid, message_type, deleted);"
        for path, extra in zip(paths, ([(20, 0, 0)], [(30, 0, 0), (31, 7, 0), (32, 0, 1)]), strict=True):
            self.db(path, schema,
                    "INSERT INTO message VALUES(?,?,'12@g.us',?,?)",
                    [(pk, f"m{pk}", kind, deleted) for pk, kind, deleted in common + extra])
        self.ingest()
        sources = {s["relative"]: s for s in self.rows("mobile.inventory", app_family="whatsapp")}
        left, right = [sources[p]["source_uri"] for p in paths]
        observed = self.rows(app_family="whatsapp", chat_id="12@g.us")
        for path, count, expected in (
                (paths[0], 5, dict(user_message={7, 20}, system_event={9}, revoked_placeholder={13}, deleted_row={25})),
                (paths[1], 7, dict(user_message={7, 30}, system_event={9, 31},
                                   revoked_placeholder={13}, deleted_row={25, 32}))):
            source = sources[path]
            rows = [r for r in observed if r["source_uri"] == source["source_uri"]]
            self.assertEqual((len(rows), source["counts"]["observations"]), (count, count))
            actual = {}
            for row in rows:
                actual.setdefault(row["event_type"], set()).add(row["locator"]["key"]["_id"])
            self.assertEqual(actual, expected)
            self.rpc("mobile.decide", action="confirm_mapping", target_id=source["source_uri"],
                     mapping=dict(canonical_namespace="same-account"), reason="合成样本的同账号同群对照",
                     expected_version=self.rpc("mobile.inventory")["state_version"])
        delta = self.rows("mobile.diff", left_uri=left, right_uri=right)
        self.assertEqual({r["msg_id"] for r in delta if r.get("status") == "only_left"}, {"m20"})
        self.assertEqual({r["msg_id"] for r in delta if r.get("status") == "only_right"}, {"m30", "m31", "m32"})

    def test_v06_totals_without_ids_never_identify_missing_messages(self):
        for name, count in (("A", 109), ("B", 111)):
            self.write(f"reports/whatsapp/{name}.json", encode(dict(chat_id="12@g.us", total=count)))
        self.ingest()
        rows = self.trace_section("occurrences", chat_id="12@g.us")
        self.assertCountEqual([r["raw_fields"]["total"] for r in rows], [109, 111])
        left, right = [r["source_uri"] for r in rows]
        scope = dict(left_uri=left, right_uri=right)
        summary = self.rpc("mobile.diff", **scope)["summary"]
        self.assertEqual((summary["total_keys"], summary["only_left"], summary["only_right"]), (0, 0, 0))
        delta = self.rows("mobile.diff", **scope)
        self.assertEqual([(r["status"], r["reason"], r["observation"]["msg_id"]) for r in delta],
                         [("weak_candidate", "missing_native_id", None)] * 2)

    def test_v13_deletion_date_and_original_image_type_without_pixels_or_body(self):
        db = self.db("android/data/user/0/com.tencent.mm/EnMicroMsg.db", """
            CREATE TABLE message(msgId INTEGER PRIMARY KEY, talker, createTime, deleted_at, isDeleted,
                                 message_type, content, imgPath);
            INSERT INTO message VALUES
                (9,'wx_12','2024-05-04T07:00:00Z','2024-05-04T15:59:59Z',1,'text','前一天',NULL),
                (10,'wx_12','2024-05-04T10:00:00Z','2024-05-04T16:00:00Z',1,'image',NULL,NULL),
                (11,'wx_12','2024-05-05T10:00:00Z','2024-05-05T16:00:00Z',1,'video',NULL,NULL),
                (12,'wx_12','2024-05-05T10:00:00Z',NULL,0,'image',NULL,NULL);
        """)
        self.ingest()
        # Use the explicit deletion clock, not the send date or absence of content.
        messages = self.rows(app_family="wechat", chat_id="wx_12")
        self.assertEqual([r["msg_id"] for r in messages if r["event_type"] == "deleted_row"], [9, 10, 11])
        dates = self.trace_section("occurrences", chat_id="wx_12", field="deleted_at")
        self.assertEqual([d["locator"]["key"] for d in dates if d["value"] is None], [{"msgId": 12}])
        deletion, = [d for d in dates if d["value"] is not None and
                     self.rpc("gate.compute", kind="beijing", value=d["value"])["value"].startswith("2024-05-05 ")]
        self.assertEqual((deletion["locator"]["column"], deletion["value"]), ("deleted_at", "2024-05-04T16:00:00Z"))
        obs = deletion["obs_id"]
        kind, = self.trace_section("occurrences", obs_id=obs, field="message_type")
        loc = kind["locator"]
        self.assertEqual((self.ws.resolve(kind["source_uri"]), kind["value"]), (db, "image"))
        self.assertEqual((loc["table"], loc["key"], loc["column"]), ("message", {"msgId": 10}, "message_type"))
        row, = self.trace_section("occurrences", obs_id=obs)
        self.assertEqual((row["record_status"], row["event_type"]), ("deleted_row", "deleted_row"))
        self.assertIsNone(row["body_text"])
        self.assertIsNone(row["raw_fields"]["imgPath"])
        self.assertEqual(self.trace_section("attachments", obs_id=obs), [])
        self.assertEqual(self.trace_section("occurrences", obs_id=obs, field="body_text"), [])


class IndexedMessages(MobileAcceptanceCase):
    def test_exact_id_short_terms_and_time_filters_keep_conflicting_siblings(self):
        long_text = "".join(chr(0x4e00 + i) for i in range(200)) + "核验"
        self.write("desktop/result.json", encode(dict(id="chat:05", type="private_group", messages=[
            dict(id="001", date_unixtime="1700000000.000000001", text="原文"),
            dict(id="001", date_unixtime="1700000001", text="另稿"),
            dict(id="1", date_unixtime="1700000000.000000002", text=long_text),
            dict(id="10", type="future_media", payload="未适配"),
            dict(id="11", type="future_media", text="可读说明"),
        ])))
        self.ingest()
        conflict, = self.rows(text="原文")
        self.assertEqual((conflict["msg_id"], set(conflict["conflicts"])), ("001", {"body_text", "sent_ts"}))
        self.assertNotIn("body_text", conflict)
        matches = conflict.pop("hits")
        self.assertEqual([(m["value"], m["locator"]["json_pointer"]) for m in matches],
                         [("原文", "/messages/0/text")])
        self.assertEqual(self.rows(msg_id="001"), [conflict])
        self.assertEqual(self.rows(msg_id="01"), [])
        self.assertEqual(self.rows(until="1700000000.000000001"), [])
        target, = self.rows(text="核验")
        self.assertEqual((target["msg_id"], target["body_text"]), ("1", long_text))
        at = "1700000000.000000002"
        self.assertEqual([m["value"] for m in target.pop("hits")], [long_text])
        self.assertEqual(self.rows(since=at, until=at), [target])
        item, = self.rows(msg_id="10")
        self.assertEqual((item["event_type"], item["record_status"]), ("unparsed_message", "partial"))
        raw, = self.trace_section("occurrences", obs_id=item["obs_id"])
        self.assertEqual(raw["raw_fields"]["payload"], "未适配")
        issue, = self.trace_section("unknowns", obs_id=item["obs_id"])
        self.assertEqual((issue["error"], issue["value"]), ("unknown_message_type", "future_media"))
        partial, = self.rows(msg_id="11")
        self.assertEqual((partial["body_text"], partial["record_status"]), ("可读说明", "partial"))


class MobilePerformance(unittest.TestCase):
    def test_quick_end_to_end(self):
        from scripts import verify_mobile_perf

        summary = verify_mobile_perf.run_benchmark(scale="quick")
        self.assertEqual((summary["records"], summary["raw_mutations"]), (2000, 0))
        self.assertGreater(summary["raw_inputs_checked"], 0)
        self.assertEqual(summary["dataset"], dict(rich_text=200, unknown=100, media_references=20, body_bytes=256))
        ingest = summary["ingest"]
        self.assertGreater(ingest["records_per_second"], 0)
        self.assertLessEqual(ingest["first_hit_ms"], ingest["elapsed_ms"])
        self.assertEqual(ingest["cached"]["samples"], 5)
        for key in ("cjk", "exact_id", "time_range", "trace"):
            query = summary["queries"][key]
            self.assertEqual(query["samples"], 100)
            self.assertLessEqual(query["p50_ms"], query["p95_ms"])
        wal = summary["incremental"]
        self.assertEqual(wal["changed_app"], "wechat")
        self.assertGreater(wal["unrelated"], 0)
        self.assertEqual(wal["unrelated"], wal["cached"])
        self.assertEqual((wal["unrelated_reparses"], wal["duplicate_rows"]), (0, 0))
        cancelled = summary["cancellation"]
        self.assertGreater(cancelled["staged_rows"], 0)
        self.assertEqual((cancelled["state"], cancelled["published_rows"]), ("CANCELLED", 0))
        self.assertTrue(cancelled["restart_verified"])
        self.assertGreater(summary["memory"]["tracemalloc_peak_mib"], 0)
        json.dumps(summary, allow_nan=False)
