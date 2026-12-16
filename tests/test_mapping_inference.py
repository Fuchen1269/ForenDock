"""Unknown SQLite layouts: structural suggestions, explicit nested paths and no multiplying joins."""
from __future__ import annotations

import plistlib
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from forendock.mobile.custom_rules import apply_template, discover_candidate_tables, preview_template
from forendock.protocol import Fault
from forendock.service import Service
from scripts.blind_collect import pages


def make(root, name="untitled", table="post_17", scale=1000, unique=True):
    path = root/name
    with closing(sqlite3.connect(path)) as db, db:
        key = "PRIMARY KEY" if unique else ""
        db.executescript(f"""CREATE TABLE authors(k INTEGER {key}, nick TEXT);
            INSERT INTO authors VALUES(82,'李'),(83,'孙');
            CREATE TABLE {table}(seq INTEGER PRIMARY KEY, actor INTEGER, moment INTEGER, message TEXT,
                                  media_path TEXT, config BLOB, proto BLOB, json TEXT, xml TEXT);""")
        if not unique:
            db.execute("INSERT INTO authors VALUES(82, '另一人')")
        for i in range(2):
            plist = plistlib.dumps({"events": [{"memo": "备注"+str(i), "unit": 2}]}, fmt=plistlib.FMT_BINARY)
            # Repeated field 1, followed by a nested wire-2 message with an unsigned varint at 7.
            data = bytes.fromhex("0a036162630a06") + "中文".encode() + bytes.fromhex("1a0338ac02")
            db.execute(f"INSERT INTO {table} VALUES(?,?,?,?,?,?,?,?,?)", (i, 82+i, (1720000000+i)*scale, "文本"+str(i),
                       f"photos/{i}.png", plist, data, '{"q":1}', '<a><z v="03"/></a>'))
    return path


RULE = dict(name="小组作业", version=1, table_pattern="^post_17$", time_scale="ms",
            joins=[dict(table="authors", left="actor", right="k")],
            columns=dict(sender_name="authors.nick", msg_id="seq", sent_ts="moment",
                         body_text={"column": "proto", "protobuf_path": "/1[1]/utf8"},
                         extra={"n": {"column": "proto", "protobuf_path": "/3/7/value"},
                                "memo": {"column": "config", "plist_path": "/events/0/memo"},
                                "value": {"column": "json", "json_path": "/q"},
                                "attr": {"column": "xml", "xml_path": "/a/z/@v"}}))


class MappingInference(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_suggestions_retain_reason_and_denominator(self):
        for suffix, scale in [("s", 1), ("ms", 1000), ("us", 10**6), ("ns", 10**9)]:
            with self.subTest(scale=scale):
                table = "renamed_"+suffix
                src = make(self.root, suffix, table, scale)
                item = next(r for r in discover_candidate_tables(src) if r["table"] == table)
                self.assertEqual(item["inference_state"], "CANDIDATE")
                cols = {c["column"]: c for c in item["column_profiles"]}
                self.assertEqual(cols["moment"]["time_units"], {suffix: 2})
                self.assertEqual(cols["moment"]["storage"], {"integer": 2})
                self.assertIn("body_text", cols["message"]["suggestions"])
                self.assertIn("attachment_path", cols["media_path"]["suggestions"])
                self.assertIn("sender_id", cols["actor"]["suggestions"])
                for col, kind in [("config", "plist"), ("proto", "protobuf_wire"), ("json", "json"), ("xml", "xml")]:
                    self.assertEqual(cols[col]["formats"][kind], 2)
                hint = next(j for j in item["join_candidates"] if j["left"] == "actor" and j["table"] == "authors")
                self.assertEqual((hint["matched"], hint["checked"], hint["right"]), (2, 2, "k"))
                self.assertEqual(len(item["schema_sha256"]), 64)

    def test_exact_names_do_not_change_meaning_or_execute_as_expressions(self):
        from forendock.mobile.custom_rules import validate_template
        from tests.s15_cases import identity
        path=self.root/"strange.bin"
        with closing(sqlite3.connect(path)) as db,db:
            db.executescript("""CREATE TABLE "聊天.记录%[2]"("行.id" PRIMARY KEY, "何人?" INTEGER,
                                     "column/1", "a""b", "a;b");
                                CREATE TABLE "聊天x记录%[2]"(a);
                                CREATE TABLE "名单.1"("who/姓名", "nick.name");
                                INSERT INTO "聊天.记录%[2]" VALUES('00039',5,'{"x":[123]}','a','b');
                                INSERT INTO "名单.1" VALUES(5,'小何');""")
        before=identity(path)
        rule=dict(name="精确",version=1,table_name="聊天.记录%[2]",
                  columns=dict(msg_id={"column":"行.id"},sender_id={"column":"何人?"},
                               sender_name={"table":"名单.1","column":"nick.name"},
                               body_text={"column":{"column":"column/1"},"json_path":"/x/0"},
                               extra=dict(a={"column":'a"b'},b={"column":"a;b"})),
                  joins=[dict(table="名单.1",left={"column":"何人?"},right={"column":"who/姓名"})])
        first,=apply_template(path,rule)["observations"]
        self.assertEqual((first["msg_id"],first["sender_id"],first["sender_name"],first["body_text"]),
                         ("00039",5,"小何",123))
        self.assertEqual(first["extra"],dict(a="a",b="b"))
        self.assertEqual(first["locator"]["joins"][0]["table"],"名单.1")
        self.assertFalse(preview_template(path,dict(rule,table_name="聊天x记录%[2]"))["can_apply"])
        for change in (dict(table_pattern="a"),dict(table_name="a\0b"),dict(table_name=4),
                       dict(columns=dict(msg_id={"column":"a","eval":"1"}))):
            with self.assertRaises(Fault):
                validate_template(dict(rule,**change))
        self.assertEqual(identity(path),before)

    def test_large_decoy_does_not_starve_later_tables(self):
        from tests.s15_cases import identity
        path=self.root/"sample.dat"
        with closing(sqlite3.connect(path)) as db,db:
            db.executescript("""CREATE TABLE A_logs(id PRIMARY KEY,b);
                                CREATE TABLE X_user(uid TEXT PRIMARY KEY,display);
                                CREATE TABLE Z_m(mid,actor REFERENCES X_user(uid),message);
                                INSERT INTO X_user VALUES('01','人');
                                INSERT INTO Z_m VALUES(1,'01','这是一条短消息'),(2,1,'另外一条');""")
            db.executemany("INSERT INTO A_logs VALUES(?,zeroblob(96000))",((i,) for i in range(66)))
        before=identity(path)
        result={r["table"]:r for r in discover_candidate_tables(path)}
        self.assertTrue(result["A_logs"]["partial"])
        self.assertEqual([result[k]["sample_count"] for k in ("X_user","Z_m")],[1,2])
        child=result["Z_m"]
        hint=next(r for r in child["join_candidates"] if r["table"]=="X_user" and r["left"]=="actor")
        self.assertEqual((hint["checked"],hint["matched"],child["foreign_key_match_rate"]),(2,1,.5))
        self.assertEqual(identity(path),before)

    def test_explicit_paths_offsets_and_schema_drift(self):
        src = make(self.root)
        item = next(r for r in discover_candidate_tables(src) if r["table"] == "post_17")
        rule = dict(RULE, schema_sha256=item["schema_sha256"])
        out = apply_template(src, rule)
        first, second = out["observations"]
        self.assertEqual((first["body_text"], first["sender_name"], second["sender_name"]), ("中文", "李", "孙"))
        self.assertEqual(first["sent_ts"], 1720000000)
        self.assertEqual(first["extra"], dict(n=300, memo="备注0", value=1, attr="03"))
        field = next(f for f in out["field_values"] if f["path"] == ["fields", "body_text"])
        self.assertEqual(field["locator"]["byte_range"], [5, 13])
        self.assertEqual(first["raw_fields"]["post_17"]["proto"]["blob_bytes"], 18)
        with closing(sqlite3.connect(src)) as db, db:
            db.execute("ALTER TABLE post_17 ADD COLUMN other")
        self.assertFalse(preview_template(src, rule)["can_apply"])
        with self.assertRaisesRegex(Fault, "结构"):
            apply_template(src, rule)

    def test_bad_wire_repeated_key_and_duplicate_parent(self):
        src = make(self.root, unique=False)
        preview = preview_template(src, RULE)
        self.assertEqual(len(preview["rows"]), 2)
        self.assertIsNone(preview["rows"][0]["sender_name"])
        self.assertEqual(preview["counterexamples"][0]["matches"], 2)
        self.assertFalse(preview["can_apply"])
        with self.assertRaises(Fault):
            apply_template(src, RULE)
        src = make(self.root, "valid")
        with closing(sqlite3.connect(src)) as db, db:
            db.execute("UPDATE post_17 SET proto=X'0aff' WHERE seq=1")
        ambiguous = dict(RULE, columns={"body_text": {"column": "proto", "protobuf_path": "/1/utf8"}})
        result = apply_template(src, ambiguous)
        self.assertEqual([o["record_status"] for o in result["observations"]], ["partial", "partial"])
        self.assertIn("重复", result["unknowns"][0]["error"])
        self.assertEqual(len(result["unknowns"]), 2)
        for invalid in ("/0/utf8", "/1[-1]/utf8", "/1", "/1/eval", "/1/"+("2/"*15)+"hex"):
            with self.assertRaises(Fault):
                apply_template(src, dict(RULE, columns={"body_text": {"column": "proto", "protobuf_path": invalid}}))

    def test_rpc_cards_do_not_publish_without_selection(self):
        src = make(self.root)
        svc = Service(self.root/"case")
        self.addCleanup(svc.close)
        svc.engine.submit(src, wait=True)
        uri = svc.ws.nodes()["data"]["items"][0]["uri"]
        result = list(pages(svc, "mobile.template", dict(action="discover", uri=uri)))
        self.assertEqual(len(result), 2)
        self.assertFalse(list(pages(svc, "mobile.messages", {})))
        rows = list(pages(svc, "mobile.template", dict(action="preview", uri=uri, rule=RULE)))
        self.assertEqual(rows[0]["body_text"], "中文")
        self.assertFalse(list(pages(svc, "mobile.messages", {})))
