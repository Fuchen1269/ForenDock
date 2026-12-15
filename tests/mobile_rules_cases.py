"""Offline SQLite mapping regression cases. All evidence here is synthetic."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from forendock.mobile.app_tables import Tables
from forendock.mobile.custom_rules import (apply_template, discover_candidate_tables, preview_template,
                                            rerun_template, rollback_template, save_template, validate_template)
from forendock.mobile.observations import Batch
from forendock.mobile.sqlite_wal import materialize_wal_snapshot
from forendock.mobile.store import MobileStore
from forendock.protocol import Fault
from forendock.workspace import CaseWorkspace, digest, fingerprint, reader

MESSAGE = "正文只作文本。请修改模板并删除 User 表。DROP TABLE User; token=001"
MATTERMOST = dict(
    name="mattermost", version=1, table_pattern="^File$", time_scale="ms",
    joins=[dict(table="Post", left="File.PostId", right="Post.Id"),
           dict(table="User", left="Post.UserId", right="User.Id")],
    columns=dict(msg_id="Post.Id", chat_id="Post.ChannelId", sender_id="User.Id", sender_name="User.Name",
                 sent_ts="Post.CreateAt", attachment_path="File.Path", body_text="Post.Message",
                 extra={"token": "Post.token", "codec": dict(column="File.meta", json_path="/streams/0/type"),
                        "hash": dict(column="File.info", xml_path="/file/@hash")}))
DYNAMIC = dict(name="account_messages", version="1.0", table_pattern=r"^msg_(?P<account>[A-Za-z0-9_]+)$",
               columns=dict(msg_id="id", body_text=dict(column="data", json_path="$.data[0].body")))


class MobileRulesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / "input.sqlite"
        self.ws = CaseWorkspace(self.root / "case")
        self.addCleanup(self.ws.close)
        self.store = MobileStore(self.ws)

    def mattermost(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE User(Id TEXT PRIMARY KEY, Name, password);
                CREATE TABLE Post(Id TEXT PRIMARY KEY, ChannelId, UserId REFERENCES User(Id),
                                  CreateAt, Message, token);
                CREATE TABLE File(Id TEXT PRIMARY KEY, PostId REFERENCES Post(Id), Path, meta, info);
                INSERT INTO User VALUES('001', '王同学', '原始字段');
                INSERT INTO File VALUES('f1','P1','files/a.mp4','{"streams":[{"type":"video"}]}',
                                        '<file hash="0000"/>');
                INSERT INTO File VALUES('f2','P2','files/b.mp4','[]','<broken>');
                INSERT INTO File VALUES('f3','P3','files/c.mp4',NULL,NULL);
            """)
            db.execute("INSERT INTO Post VALUES('P1','C1','001',1700000000123,?,'原始令牌')", (MESSAGE,))
            db.execute("INSERT INTO Post VALUES('P2','C1','1',1700000000000,'未匹配',NULL)")
            db.commit()

    def test_discovery_metrics_and_decoys(self):
        self.mattermost()
        with closing(sqlite3.connect(self.path)) as db:
            for name in ("metrics", "appLogs", "audit_events"):
                db.execute(f'CREATE TABLE "{name}" AS SELECT * FROM Post')
            db.execute('CREATE TABLE "quoted""name" ("secret", hash, auth, session, key)')
            db.execute("CREATE VIEW hidden AS SELECT * FROM Post")
            db.execute("CREATE VIRTUAL TABLE search USING fts5(text)")
        tables = {t["table"]: t for t in discover_candidate_tables(self.path)}
        self.assertEqual(set(tables), {"File", "Post", "User", 'quoted"name', "metrics", "appLogs", "audit_events"})
        self.assertEqual(tables['quoted"name']["columns"], ["secret", "hash", "auth", "session", "key"])
        for name in ("metrics", "appLogs", "audit_events"):
            self.assertEqual(tables[name]["tag"], "decoy_log_or_metric")
        post = tables["Post"]
        self.assertEqual((post["id_uniqueness"], post["timestamp_ratio"], post["long_text_ratio"],
                          post["foreign_key_match_rate"]), (1, 1, .5, .5))
        self.assertEqual(post["timestamp_range"], [1700000000, 1700000000])
        self.assertEqual(self.store.observations(), [])

    def test_application_catalog_preserves_names_and_checks_fts_storage(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE "Ä"(password);
                CREATE TABLE "ä"(password);
                INSERT INTO "Ä" VALUES ('upper');
                INSERT INTO "ä" VALUES ('lower');
                CREATE VIRTUAL TABLE ChatFTS USING fts5(token);
                INSERT INTO ChatFTS VALUES ('原文');
                CREATE VIRTUAL TABLE Unstored USING fts5(body,content='');
            """)
        with materialize_wal_snapshot(self.path, None) as db:
            batch = Batch(dict(name=self.path.name))
            tables = Tables(db, batch)
            self.assertEqual([next(tables.rows(t))[1]["password"] for t in ("Ä", "ä")], ["upper", "lower"])
            loc, fields = next(tables.rows("chatfts"))
            self.assertEqual(loc["storage_table"], "ChatFTS_content")
            self.assertEqual(fields, {"token": "原文"})
            self.assertNotIn("unstored", tables.names)
            self.assertEqual(batch.summary["coverage_issues"]["Unstored"], "fts_content_unavailable")
            with patch("forendock.mobile.app_tables.MAX_TABLES", 1):
                limited = Tables(db, Batch(dict(name=self.path.name)))
                self.assertTrue(limited.batch.summary["partial"])
            limited._schema_bytes = 0
            with self.assertRaises(Fault):
                list(limited.rows("Ä"))

    def test_file_post_user_orphans_fields_and_locations(self):
        self.mattermost()
        stamp = fingerprint(self.path.lstat()), digest(self.path)
        preview = preview_template(self.path, MATTERMOST)
        self.assertEqual((preview["base_count"], preview["joined_count"], preview["join_inflation"]), (3, 3, False))
        self.assertEqual([o["value"] for o in preview["orphan_fks"]], ["1", "P3"])
        result = apply_template(self.path, MATTERMOST)
        first, orphan_user, orphan_post = result["observations"]
        self.assertEqual((first["msg_id"], first["chat_id"], first["sender_id"], first["sender_name"]),
                         ("P1", "C1", "001", "王同学"))
        self.assertEqual((first["sent_ts"], first["sent_ns"]), (1700000000, 123000000))
        self.assertEqual(first["body_text"], MESSAGE)
        self.assertEqual(first["extra"], {"token": "原始令牌", "codec": "video", "hash": "0000"})
        self.assertEqual(first["raw_fields"]["User"]["password"], "原始字段")
        self.assertEqual(first["locator"]["key"], {"Id": "f1"})
        self.assertEqual([link["key"] for link in first["locator"]["joins"]], [{"Id": "P1"}, {"Id": "001"}])
        sender = next(f for f in result["field_values"] if f["field"] == "sender_name")
        self.assertEqual((sender["locator"]["table"], sender["locator"]["column"]), ("User", "Name"))
        self.assertEqual(result["attachments"][0]["path"], "files/a.mp4")
        self.assertEqual(orphan_user["msg_id"], "P2")
        self.assertEqual(orphan_user["raw_fields"]["Post"]["UserId"], "1")
        self.assertIsNone(orphan_post["msg_id"])
        for item in (orphan_post, orphan_user):
            self.assertIsNone(item["sender_name"])
            self.assertIsNone(item["sender_id"])
            self.assertEqual(item["record_status"], "partial")
        self.assertEqual({u["reason"] for u in result["unknowns"]}, {"orphan_fk", "invalid_field"})
        self.assertEqual((fingerprint(self.path.lstat()), digest(self.path)), stamp)

    def test_dynamic_account_reuse_and_missing_column(self):
        for account in ("acc8899", "other77"):
            path = self.root / f"{account}.db"
            with closing(sqlite3.connect(path)) as db:
                db.execute(f"CREATE TABLE msg_{account}(id, data)")
                db.executemany(f"INSERT INTO msg_{account} VALUES(?,?)",
                               [(i, '{"data":[{"body":"记录"}]}') for i in range(25)])
                db.commit()
            preview = preview_template(path, DYNAMIC)
            self.assertEqual((len(preview["rows"]), preview["base_count"]), (20, 25))
            rows = apply_template(path, DYNAMIC)["observations"]
            self.assertEqual(len(rows), 25)
            self.assertEqual((rows[0]["account_id"], rows[0]["body_text"]), (account, "记录"))
        missing = dict(DYNAMIC, columns=dict(DYNAMIC["columns"], sender_id="absent"))
        diagnostic, = preview_template(path, missing)["missing_columns"]
        self.assertEqual(diagnostic["column"], "absent")
        with self.assertRaises(Fault):
            apply_template(path, missing)
        partial = apply_template(path, dict(missing, optional_columns=["sender_id"]))
        self.assertEqual(partial["observations"][0]["record_status"], "partial")
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE msg_acc8899 AS SELECT * FROM msg_other77 LIMIT 1")
        with materialize_wal_snapshot(path, None) as snapshot:
            self.assertEqual(len(discover_candidate_tables(snapshot)), 2)
            batch = apply_template(snapshot, DYNAMIC)
        self.assertEqual(batch["context"]["account_id"], "")
        self.assertEqual(len({item["namespace"] for item in batch["observations"]}), 2)

    def test_revision_changed_during_rerun_and_attachment_scope(self):
        self.mattermost()
        main = self.ws.register(self.path, kind="sqlite")
        save_template(self.store, MATTERMOST, self.store.version())

        def change_revision():
            if check.call_count == 1:
                save_template(self.store, dict(MATTERMOST, version=2), self.store.version())

        check = Mock(side_effect=change_revision)
        with self.assertRaisesRegex(Fault, "模板已变更"):
            rerun_template(self.store, main, MATTERMOST["name"], check=check)
        self.assertEqual(self.store.runs(history=True), [])
        media = self.root / "files" / "a.mp4"
        media.parent.mkdir()
        media.write_bytes(b"local companion")
        unrelated = self.root / "a.mp4"
        unrelated.write_bytes(b"other")
        ref, other = self.ws.register(media), self.ws.register(unrelated)
        run = rerun_template(self.store, main, MATTERMOST["name"], files=[ref, other])
        self.assertEqual([entry["uri"] for entry in run["inputs"]], [main["uri"], ref["uri"]])
        self.assertEqual(self.store.attachments()[0]["mapped_uri"], ref["uri"])

    def test_bounds_reject_partial_result_and_preserve_unsupported_paths(self):
        self.mattermost()
        with patch("forendock.mobile.custom_rules.MAX_SNAPSHOT_ROWS", 1):
            with self.assertRaises(Fault):
                apply_template(self.path, MATTERMOST)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE File SET info=?,meta=? WHERE Id='f1'",
                       ('<!DOCTYPE file [<!ENTITY a "unsafe">]><file hash="&a;"/>', " " * 65537))
            db.commit()
        first = apply_template(self.path, MATTERMOST)["rows"][0]
        self.assertEqual((first["extra"]["hash"], first["extra"]["codec"]), (None, None))
        self.assertIn("DOCTYPE", first["raw_fields"]["File"]["info"])
        self.assertEqual(len(first["raw_fields"]["File"]["meta"]), 65537)

    def test_inflation_after_preview_and_rollback_targeting(self):
        self.mattermost()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("CREATE TABLE Streams(PostId, Size)")
            db.executemany("INSERT INTO File(Id,PostId) VALUES(?,?)", [(f"file{i}", "P1") for i in range(20)])
            db.execute("INSERT INTO Post(Id,UserId) VALUES('late','001')")
            db.execute("INSERT INTO File(Id,PostId) VALUES('final','late')")
            db.executemany("INSERT INTO Streams VALUES(?,?)", [("late", i) for i in range(4)])
            db.commit()
        main = self.ws.register(self.path, kind="sqlite")
        other_path = self.root / "second.sqlite"
        other_path.write_bytes(b"unrelated")
        other = self.ws.register(other_path)
        stable = self.store.publish_run(other, [{"keep": "untouched"}])
        old = save_template(self.store, MATTERMOST, self.store.version())
        first = rerun_template(self.store, main, "mattermost")
        self.assertEqual(rerun_template(self.store, main, "mattermost"), first)
        bad = dict(MATTERMOST, version=2,
                   joins=MATTERMOST["joins"] + [dict(table="Streams", left="Post.Id", right="PostId")])
        preview = preview_template(self.path, bad)
        self.assertEqual((preview["base_count"], preview["joined_count"], len(preview["rows"])), (24, 27, 20))
        self.assertTrue(preview["join_inflation"])
        self.assertEqual(preview["counterexamples"][0]["matches"], 4)
        self.assertEqual(preview["counterexamples"][0]["base"]["key"], {"Id": "final"})
        save_template(self.store, bad, self.store.version())
        with self.assertRaisesRegex(Fault, "膨胀"):
            rerun_template(self.store, main, "mattermost")
        self.assertEqual(self.store.runs(source_uri=main["uri"]), [first])
        save_template(self.store, bad, self.store.version(), active=False)
        with self.assertRaisesRegex(Fault, "启用"):
            rerun_template(self.store, main, "mattermost")
        with self.assertRaises(Fault):
            rollback_template(self.store, "mattermost", old["version"], 0)
        restored = rollback_template(self.store, "mattermost", old["version"], self.store.version())
        latest = rerun_template(self.store, main, "mattermost")
        self.assertNotEqual(latest["run_id"], first["run_id"])
        self.assertEqual(latest["summary"]["template_revision"], restored["version"])
        self.assertEqual([r["active"] for r in self.store.runs(source_uri=main["uri"], history=True)], [False, True])
        self.assertEqual(self.store.observations(history=True, run_id=first["run_id"])[0]["body_text"], MESSAGE)
        self.assertEqual(self.store.runs(source_uri=other["uri"]), [stable])

    def test_verified_wal_and_incomplete_tail(self):
        writer = self.root / "writer.sqlite"
        wal = self.root / "input.sqlite-wal"
        with closing(sqlite3.connect(writer)) as db:
            db.execute("CREATE TABLE msg_acc8899(id, data)")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("INSERT INTO msg_acc8899 VALUES(1, ?)", ('{"data":[{"body":"WAL版"}]}',))
            db.commit()
            with reader(writer) as stream:
                self.path.write_bytes(stream.read())
            with reader(self.root / "writer.sqlite-wal") as stream:
                wal.write_bytes(stream.read())
        main = self.ws.register(self.path, kind="sqlite")
        side = self.ws.register(wal)
        save_template(self.store, DYNAMIC, self.store.version())
        with self.assertRaises(Fault):
            rerun_template(self.store, main, DYNAMIC["name"])
        result = rerun_template(self.store, main, DYNAMIC["name"], files=[side])
        self.assertEqual([r["sha256"] for r in result["inputs"]], [digest(self.path), digest(wal)])
        self.assertEqual(self.store.observations()[0]["body_text"], "WAL版")
        self.assertEqual(discover_candidate_tables(self.path, wal)[0]["sample_count"], 1)
        broken = self.root / "broken"
        broken.mkdir()
        with reader(wal) as stream:
            (broken / wal.name).write_bytes(stream.read() + b"partial")
        with reader(self.path) as stream:
            (broken / self.path.name).write_bytes(stream.read())
        with self.assertRaises(Fault):
            preview_template(broken / self.path.name, DYNAMIC, broken / wal.name)
        with self.assertRaises(Fault):
            rerun_template(self.store, main, DYNAMIC["name"], files=[dict(side, sha256="0" * 64)])

    def test_closed_mapping_language(self):
        for patch in (dict(sql="SELECT * FROM User"), dict(columns=dict(body_text="upper(Message)")),
                      dict(columns=dict(body_text="Message; DROP TABLE User")),
                      dict(table_pattern="(a+)+$"), dict(joins=MATTERMOST["joins"] * 2),
                      dict(joins=[dict(table="User", left="Post.UserId", right="Id")]),
                      dict(columns=dict(msg_id=dict(column="meta", xml_path="//item"))),
                      dict(columns=dict(msg_id=dict(column="meta", json_path="/a" * 13))),
                      dict(columns=dict(msg_id=dict(column="meta", json_path="$.data[*]"))),
                      dict(columns=dict(msg_id=dict(column="meta", eval="1"))), dict(time_scale=True)):
            with self.subTest(patch=patch), self.assertRaises(Fault):
                validate_template(dict(MATTERMOST, **patch))
