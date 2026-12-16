"""Cross-check coverage from registered inputs rather than successful parsers alone."""
import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from forendock.mobile.history import records
from forendock.protocol import BUDGET, Fault, encode
from forendock.service import Service
from forendock.workspace import digest


class CoverageTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source = root/"device"
        self.source.mkdir()
        self.service = Service(root/"case")
        self.addCleanup(self.service.close)
        self.ws = self.service.ws

    def page(self, **params):
        response = self.service.call("analysis.coverage", params)
        self.assertLessEqual(len(encode(response["data"])), BUDGET)
        return response["data"]

    def rows(self, level="file", **kwargs):
        cursor, version, parts, items = 0, None, [], []
        while cursor is not None:
            page = self.page(level=level, cursor=cursor, **kwargs)
            if version is None:
                version = page["state_version"]
            self.assertEqual(page["state_version"], version)
            for item in page["items"]:
                if "part" in item:
                    self.assertEqual(len(parts), item["part"])
                    parts.append(item["json"])
                    if not item["last"]:
                        continue
                    item = json.loads("".join(parts))
                    parts.clear()
                items.append(item)
            cursor = page["next"]
        self.assertFalse(parts)
        return items

    def database(self, count=3):
        path = self.source/"renamed"
        db = sqlite3.connect(path)
        with db:
            db.executescript('''CREATE TABLE messages_v2(mid INTEGER PRIMARY KEY,uid,body,date,token);
                  CREATE TABLE drafts(id,content);
                  INSERT INTO drafts VALUES(1,'a'),(2,'b');
                  CREATE TABLE empty(x);
                  CREATE TABLE "课 程"(label);
                  INSERT INTO "课 程" VALUES('题外');''')
            db.executemany("INSERT INTO messages_v2 VALUES(?,8,?,123,NULL)",
                           ((i, "课堂"+str(i)) for i in range(1, count+1)))
        db.close()
        return path

    def test_inputs_denominators_and_actual_values(self):
        path = self.database()
        unknown = self.source/"odd"
        unknown.write_bytes(b"\x00\xff"*64)
        (self.source/"lesson").write_text("笔记")
        before = digest(path)
        self.service.engine.submit(self.source, wait=True)
        files = {r["relative"]: r for r in self.rows()}
        self.assertEqual(len(self.rows("evidence")), 3)
        self.assertEqual(len(self.rows("logical_path")), 3)
        self.assertEqual(files["odd"]["state"], "UNPARSED")
        self.assertIn("原文", files["lesson"]["reason"])
        self.assertEqual(self.page()["states"]["UNPARSED"], 2)
        self.assertEqual(self.rows("app_instance")[0]["app_family"], "telegram")
        db, = self.rows("database")
        self.assertEqual((db["total"], db["read"], db["projected"]), (6, 3, 3))
        self.assertEqual(db["state"], "PARTIAL")
        uri = db["source_uri"]
        tables = {r["table"]: r for r in self.rows("table", uri=uri)}
        self.assertEqual(tables["messages_v2"]["projected_cells"], 15)
        self.assertEqual(tables["empty"]["state"], "IDENTIFIED")
        self.assertEqual(tables["drafts"]["state"], "UNPARSED")
        self.assertEqual(tables["课 程"]["skipped"], 1)
        self.assertIsNone(self.page(level="record")["total"])
        self.assertEqual(self.page(level="record", uri=uri)["total"], 6)
        self.assertEqual(self.page(level="field", uri=uri)["total"], 20)
        self.assertEqual(len(self.rows("record", uri=uri)), 6)
        self.assertEqual(len(self.rows("field", uri=uri)), 20)
        missed = self.rows("record", state="UNPARSED")
        self.assertCountEqual([(r["table"], r["line"]) for r in missed], [("drafts", 1), ("drafts", 2), ("课 程", 1)])
        fields = self.rows("field", table="messages_v2", line=2)
        self.assertEqual([f["column"] for f in fields], ["mid", "uid", "body", "date", "token"])
        self.assertTrue(all(f["projected"] for f in fields))
        record = self.ws.db.execute("SELECT body FROM mobile_observations WHERE run_id=? AND obs_id=?",
                                    (fields[0]["run_id"], fields[0]["obs_ids"][0])).fetchone()
        self.assertEqual(json.loads(record[0])["raw_fields"]["body"], "课堂2")
        self.assertTrue(any(r.get("obs_id") for r in self.rows("result", uri=uri)))
        self.assertEqual(digest(path), before)

    def test_s2_budget_is_not_a_complete_read(self):
        path = self.database(7)
        def interrupted(*args, **kwargs):
            for row in records(*args, **kwargs):
                if row.line > 6:
                    return "row_limit"
                yield row

        with patch("forendock.mobile.app_tables.records", interrupted):
            self.service.engine.submit(path, wait=True)
        row, = self.rows("table", table="messages_v2")
        self.assertEqual((row["total"], row["read"], row["projected"], row["skipped"]), (7, 6, 6, 1))
        self.assertEqual((row["state"], row["issue"]), ("PARTIAL", "row_limit"))
        missed, = self.rows("record", state="UNPARSED", table="messages_v2")
        self.assertEqual((missed["read"], missed["line"]), (False, 7))

    def test_failed_unmatched_pending_and_version(self):
        path = self.database()
        uri = self.ws.register(path, kind="sqlite")["uri"]
        page = self.page()
        self.assertEqual(page["items"][0]["state"], "PENDING")
        self.assertIsNone(self.page(level="table")["total"])
        self.assertIsNone(self.page(level="field")["total"])
        bad_json = self.source/"result.json"
        bad_json.write_bytes(b'{"messages":[bad')
        self.service.engine.submit(self.source, wait=True)
        with self.assertRaises(Fault):
            self.page(expected_version=page["state_version"])
        error, = self.rows(state="FAILED")
        self.assertEqual(error["relative"], "result.json")
        self.assertTrue(error["reason"])
        self.assertTrue(self.rows("table", uri=uri))
        (self.source/"renamed-journal").write_bytes(b"nonempty")
        self.service.engine.submit(self.source, wait=True)
        self.assertFalse(self.rows("table", uri=uri))
        self.assertIsNone(self.page(level="record", uri=uri)["total"])
        self.assertEqual(self.rows("database")[0]["state"], "FAILED")

    def test_member_catalog_is_not_content_and_has_coordinates(self):
        target = self.source/"lessons.zip"
        with zipfile.ZipFile(target, "w") as arc:
            arc.writestr("courses/", "")
            arc.writestr("../escape", b"text")
            arc.writestr("courses/notes", b"unknown")
            arc.writestr("courses/.env", b"NAME=summer")
        sha = digest(target)
        self.service.engine.submit(target, wait=True)
        records = self.rows("archive_member")
        self.assertEqual([r["entry"] for r in records], [1, 2, 3, 4])
        self.assertEqual([r["state"] for r in records], ["DISCOVERED", "REVIEW", "UNPARSED", "PARSED"])
        self.assertEqual(records[2]["size"], 7)
        self.assertEqual(digest(target), sha)
        self.assertFalse((self.source.parent/"escape").exists())

    def test_bad_arguments_and_unmapped_text(self):
        for kwargs in ({"line": 0}, {"state": "BAD"}, {"level": "BAD"}, {"uri": "invalid"}):
            with self.assertRaises(Fault):
                self.page(**kwargs)
        doc = self.source/"result.json"
        doc.write_text(json.dumps({"messages": [{"type": "unsupported", "id": 91, "text": "retained"}]}))
        self.service.engine.submit(doc, wait=True)
        source, = self.rows()
        self.assertEqual(source["state"], "PARTIAL")
        self.assertTrue(source["queues"])
        self.assertTrue(self.rows("field"))
        self.assertIsNone(self.page(level="record")["total"])
