"""S7 and X5. A format check, a location and a reproducible field assertion are different."""
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from forendock.cli import parse
from forendock.mcp import catalogue
from forendock.protocol import BUDGET, Fault, encode
from forendock.service import Service
from forendock.text_evidence import line_range
from forendock.workspace import digest
from tests.s15_cases import NAME, generate


class FieldProofTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.s = Service(self.base/"work")
        self.addCleanup(self.s.close)
        self.call("questions.import", text="Q1 [mobile] 正文\nQ2 [mobile] 第二项\nQ3 [mobile] 第三项\nQ4 第四项")

    def call(self, method, **kwargs):
        data = self.s.call(method, kwargs)["data"]
        self.assertLessEqual(len(encode(data)), BUDGET)
        return data

    def submit(self, uri, value, qid="Q1", **kwargs):
        return self.call("answer.submit", uri=uri, qid=qid, value=value, command="逐字段比对", **kwargs)

    def receipt(self, answer, expected="CURRENT"):
        pos, parts = 0, []
        while pos is not None:
            page = self.call("answer.evidence", id=answer["id"], cursor=pos)
            self.assertEqual(page["state"], expected)
            pos = page["next"]
            parts.append(page["text"])
        self.assertEqual(hashlib.sha256("".join(parts).encode()).hexdigest(), answer["verification"]["sha256"])
        return json.loads("".join(parts))

    def import_file(self, name, body):
        path = self.base/name
        path.write_bytes(body)
        self.s.engine.submit(path, wait=True)
        return self.call("vfs.list", filter=name)["items"][0]["uri"]

    def test_s7_format_is_not_a_source_match(self):
        uri = self.import_file("note.txt", b"original\n")
        for value in ("original", "different"):
            answer = self.call("answer.verify", qid="Q1", value=value)
            self.assertEqual(answer["verification"], "FORMAT_ONLY")
        for line in (0, 2, 99, 2**53-1):
            with self.assertRaises(Fault):
                self.submit(uri, "different", line=line)
        self.assertEqual(self.call("answer.list")["items"], [])
        for value, expected in (("different", False), ("original", True)):
            check = self.call("answer.verify", qid="Q1", value=value, uri=uri, line=1, evidence={"kind": "line"})
            self.assertEqual(check["accepted"], expected)
        manual = self.submit(uri, "analysis", line=1)
        self.assertEqual(manual["verification"]["level"], "LOCATION_ONLY")
        with self.assertRaises(Fault):
            self.submit(uri, "different", line=1, evidence={"kind": "line"})
        good = self.submit(uri, "original", line=1, evidence={"kind": "line"})
        self.receipt(manual, "SUPERSEDED")
        self.assertEqual(self.receipt(good)["text_range"]["end"], 8)
        self.assertEqual(self.call("report.export", format="md")["pending"], 3)
        self.assertEqual(self.call("questions.list")["items"][0]["verification"], "SOURCE_MATCH")

    def test_multibyte_and_physical_lines(self):
        for encoding in ("utf-8", "utf-8-sig", "utf-16", "utf-32"):
            path = self.base/encoding
            path.write_bytes(("x"*65535+"\r\n甲\r乙\n\n尾").encode(encoding))
            for i, text in enumerate((None, "甲", "乙", "", "尾"), 1):
                bounds, value = line_range(path, i)
                self.assertEqual(value, text)
                raw = path.read_bytes()[bounds["offset"]:bounds["end"]]
                self.assertEqual(bounds["bytes_sha256"], hashlib.sha256(raw).hexdigest())
            with self.assertRaises(Fault):
                line_range(path, 6)
        uri = self.import_file("line.bin", b"one\rtwo\r")
        with self.assertRaises(Fault):
            self.submit(uri, "two", line=2, offset=0, evidence={"kind": "line"})
        proof = self.receipt(self.submit(uri, "two", line=2, evidence={"kind": "line"}))
        self.assertEqual(proof["text_range"]["offset"], 4)

    def test_typed_sqlite_row_cell_and_replay(self):
        path = self.base/"classbook"
        db = sqlite3.connect(path)
        with db:
            db.execute('CREATE TABLE "a""b"(id TEXT PRIMARY KEY, value, mixed) WITHOUT ROWID')
            db.executemany('INSERT INTO "a""b" VALUES(?,?,?)',
                           (("2", "same", None), ("1", 2**63-1, b"\x00\xff")))
        db.close()
        uri = self.s.ws.register(path, kind="sqlite")["uri"]
        sha = digest(path)
        for bad in ({"line": 1}, {"table": "none"}, {"line": 3, "table": 'a"b'},
                    {"line": 1, "table": 'a"b', "evidence": {"kind": "cell", "column": "value"}},
                    {"line": 2, "table": 'a"b', "evidence": {"kind": "cell", "column": "absent"}}):
            with self.assertRaises(Fault):
                self.submit(uri, "same", **bad)
        evidence = {"kind": "cell", "column": "value"}
        answer = self.submit(uri, str(2**63-1), table='a"b', line=1, evidence=evidence)
        receipt = self.receipt(answer)
        self.assertEqual(receipt["physical_row"]["key"], {"id": "1"})
        self.assertEqual(receipt["raw"], 2**63-1)
        self.submit(uri, "00ff", qid="Q2", table='a"b', line=1,
                    evidence={"kind": "cell", "column": "mixed", "conversion": "hex"})
        self.call("report.export", format="json")
        self.assertEqual(sha, digest(path))
        receipt["raw"] = "wrong"
        with self.s.ws.transaction():
            self.s.ws.put("answer_evidence", answer["id"], receipt)
        with self.assertRaisesRegex(Fault, "回执"):
            self.call("report.export", format="md")

    def test_mobile_and_entity_binding(self):
        data = {"messages": [{"id": 7, "text": "原文", "date_unixtime": "1704067200",
                              "extra": {"escaped/key": ["值"]}}]}
        uri = self.import_file("result.json", encode(data))
        row, = self.call("mobile.messages")["items"]
        spec = {"kind": "mobile", "run_id": row["run_id"], "obs_id": row["obs_id"],
                "path": ["raw_fields", "extra", "escaped/key", 0]}
        proof = self.receipt(self.submit(uri, "值", evidence=spec))
        self.assertEqual(proof["locator"]["json_pointer"], "/messages/0/extra")
        self.assertEqual(proof["obs_id"], row["obs_id"])
        self.submit(uri, "2024-01-01 08:00:00", "Q2", evidence=dict(spec, path=["sent_ts"], conversion="beijing"))
        for edit in ({"obs_id": "none"}, {"run_id": "none"}, {"path": ["msg_id"]},
                     {"path": ["raw_fields", "extra", "escaped/key", -1]}, {"path": []}):
            with self.assertRaises(Fault):
                self.submit(uri, "值", evidence={**spec, **edit})
        fact = self.call("analysis.search", kind="signature", uri=uri)["items"][0]
        self.submit(uri, fact["data"]["format"], "Q3", entity=fact["id"],
                    evidence={"kind": "entity", "path": ["format"]})
        with self.assertRaises(Fault):
            self.submit(uri, "值", "Q3", entity=fact["id"], evidence={"kind": "entity", "path": ["format"]})
        other = self.import_file("note.txt", b"original")
        with self.assertRaises(Fault):
            self.submit(other, "值", evidence=spec)

    def test_x5_wal_position_three_affected_one_control(self):
        generate(self.base)
        path = self.base/"01-wal"/NAME
        self.s.engine.submit(path.parent, wait=True)
        source = self.call("vfs.list", kinds=["sqlite"])["items"][0]
        row, = self.call("mobile.messages")["items"]
        spec = {"kind": "mobile", "run_id": row["run_id"], "obs_id": row["obs_id"], "path": ["raw_fields", "body"]}
        for qid in ("Q1", "Q2", "Q3"):
            answer = self.submit(source["uri"], "updated", qid, table="messages_v2", line=1, evidence=spec)
            receipt = self.receipt(answer)
            self.assertEqual(receipt["physical_row"]["rowid"], 101)
            self.assertEqual(receipt["physical_row"]["snapshot"]["commit_index"], 1)
        control = self.import_file("note.txt", b"original")
        good = self.submit(control, "original", "Q4", line=1, evidence={"kind": "line"})
        self.call("report.export", format="md")
        side = Path(str(path)+"-wal")
        original = side.read_bytes()
        side.write_bytes(original[:-10])
        self.s.engine.submit(side, wait=True)
        with self.assertRaises(Fault):
            self.call("report.export", format="md")
        side.write_bytes(original)
        self.s.engine.submit(side, wait=True)
        self.assertEqual([q["state"] for q in self.call("questions.list")["items"]], ["STALE"]*3+["SUBMITTED"])
        self.receipt(good)
        self.receipt(answer, "STALE")
        with self.assertRaises(Fault):
            self.submit(source["uri"], "updated", table="messages_v2", line=2, evidence=spec)

    def test_cli_and_both_mcp_catalogues(self):
        self.assertEqual(parse(["answer", "evidence", "abc"]), ("answer.evidence", {"id": "abc"}))
        method, params = parse(["answer", "verify", "Q1", "abc", "--evidence", '{"kind":"line"}', "--line", "1"])
        self.assertEqual((method, params["evidence"]), ("answer.verify", {"kind": "line"}))
        for scoped in (False, True):
            entry, actions = catalogue(scoped)["fdock_answer"]
            self.assertEqual(actions["evidence"], "answer.evidence")
            self.assertEqual(entry["inputSchema"]["properties"]["evidence"]["type"], "object")
