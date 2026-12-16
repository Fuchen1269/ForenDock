"""S13 and adjacent read paths. All material is invented classroom data."""
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from forendock.analyzers.computer import connections
from forendock.native.database import aggregate, table_page
from forendock.protocol import BUDGET, Fault, encode
from forendock.service import Service
from forendock.text_evidence import BLOCK
from forendock.workspace import digest, fingerprint
from scripts.gen_fixtures import abx


class Fidelity(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.service = Service(root/"case")
        self.addCleanup(self.service.close)
        self.ws = self.service.ws
        self.folder = root/"class"
        self.folder.mkdir()

    def import_all(self):
        before = [(p, fingerprint(p.stat()), digest(p)) for p in self.folder.iterdir()]
        result = self.service.engine.submit(self.folder, wait=True)
        self.assertEqual(result["data"]["state"], "SUCCEEDED")
        doc = json.loads(Path(result["artifact_path"]).read_bytes())
        self.files = {row["name"]: row for row in doc["items"]}
        for path, stamp, sha in before:
            self.assertEqual((fingerprint(path.stat()), digest(path)), (stamp, sha))
            self.assertEqual(self.files[path.name]["sha256"], sha)
        return result["data"]

    def facts(self, kind):
        return [f for row in self.files.values() for f in row["entities"] if f["type"] == kind]

    def call(self, method, **params):
        data = self.service.call(method, params)["data"]
        self.assertLessEqual(len(encode(data)), BUDGET)
        return data

    def test_s13_classroom(self):
        path = self.folder/"language"
        db = sqlite3.connect(path)
        try:
            for table in ("session", '词法 "分组"', "auth"):
                db.execute('CREATE TABLE "' + table.replace('"', '""') + '"(token, file_hash, private, id)')
                db.execute('INSERT INTO "' + table.replace('"', '""') + '" VALUES(?,?,?,?)',
                           ("noun", "语素", "自习", 2**63-1))
            db.commit()
        finally:
            db.close()
        content = {"settings.abx": abx().replace(b"\0\4site", b"\0\5token"),
                   ".env": b"CLASS=2026\nSTUDY-X=  #1 \nCLASS=\n",
                   "config.v2.json": b'{"Config":{"Env":["CLASS=spring","UNIT=C","GRADE=3"]}}',
                   ".bash_history": ("echo "+"学"*3100+"  \nnotes lesson\n").encode(),
                   "nginx.conf": b'server { listen 8000; Lesson "a#b;c"; }',
                   "group.ncx": b'<Root><Connection Host="localhost" Lesson="Notes" /></Root>',
                   "course.xsh": b"[Connection]\nHost=localhost\n[Course]\nTerm=one\n",
                   "prompt.txt": b"  token and session\r\n ",
                   "system_prompt.txt": "词语\n".encode(),
                   "documents.jsonl": b'{"id":1,"text":"a","content":"b"}\n{"custom":"c"}\n{"text":"d"}'}
        for name, source in content.items():
            (self.folder/name).write_bytes(source)
        self.assertEqual(self.import_all()["warnings"], 0)
        self.assertEqual(len(self.files), 11)
        uri = self.files[path.name]["uri"]
        tables = self.call("sql.schema", uri=uri)["items"]
        self.assertEqual(set(tables), {"session", '词法 "分组"', "auth"})
        for name in tables:
            self.assertEqual(self.call("sql.schema", uri=uri, table=name)["columns"], 4)
            self.assertEqual(table_page(path, name)["rows"], [("noun", "语素", "自习", 2**63-1)])
        self.assertEqual(aggregate(path, "SELECT max(id) FROM session")["rows"], [[str(2**63-1)]])
        env = [e["data"] for e in self.facts("environment_entry")]
        self.assertEqual([e["value"] for e in env], ["2026", "  #1 ", ""])
        self.assertEqual([e["value"] for e in self.facts("docker")[0]["data"]["environment"]],
                         ["spring", "C", "3"])
        self.assertEqual(self.facts("history_entry")[0]["data"]["command"], "echo "+"学"*3100+"  ")
        self.assertEqual(self.facts("web_directive")[-1]["data"]["value"], '"a#b;c"')
        props = [e["data"]["properties"] for e in self.facts("connection")]
        self.assertTrue(any(p.get("Lesson") == "Notes" for p in props))
        self.assertTrue(any(p.get("Course") == {"Term": "one"} for p in props))
        self.assertCountEqual([e["data"]["text"] for e in self.facts("prompt")],
                              ["  token and session\r\n ", "词语\n"])
        self.assertEqual([(d["line"], d["data"]["json_pointer"], d["data"]["text"])
                          for d in self.facts("document")],
                         [(1, "/text", "a"), (1, "/content", "b"), (2, "/custom", "c"), (3, "/text", "d")])
        self.assertIn('name="token"', self.ws.resolve(self.facts("abx")[0]["data"]["derived"]).read_text())
        for text in ("  lesson  ", "token=session", "line 1\r\nline 2\t", "字"*1050, "a"*3200):
            self.assertEqual(self.call("clue.add", text=text)["text"], text)
            self.assertEqual(self.call("clue.list")["items"][0]["text"], text)
        with self.assertRaises(Fault):
            self.call("clue.add", text="a\x01b")

    def test_xsh_duplicate_keys_preserve_lines_and_reopened_sections(self):
        text = ("[Connection]\r\nHost=one.example\r\n; comment\r\nHost=two.example\r\n"
                "[Course]\r\nTerm=one\r\nTerm=two\r\n\r\n[Course]\r\n"
                "Term=  学期=#1;  \r\nterm=\r\n[Connection]\r\nHost=\r\n")
        (self.folder/"class.xsh").write_bytes(text.encode("utf-16"))
        self.assertEqual(self.import_all()["warnings"], 0)
        row, = self.facts("connection")
        data = row["data"]
        self.assertTrue(data["duplicate_keys"])
        self.assertNotIn("host", data)
        self.assertEqual(data["occurrences"], [
            {"section": section, "key": key, "value": value, "line": line}
            for section, key, value, line in [
                ("Connection", "Host", "one.example", 2), ("Connection", "Host", "two.example", 4),
                ("Course", "Term", "one", 6), ("Course", "Term", "two", 7),
                ("Course", "Term", "  学期=#1;  ", 10), ("Course", "term", "", 11),
                ("Connection", "Host", "", 13)]])
        single, = connections("unique.xsh", b"[A]\nTerm=one\n[B]\nTerm=two\n[A]\nterm=three\n")
        self.assertEqual(single["properties"], {"A": {"Term": "one", "term": "three"}, "B": {"Term": "two"}})
        repeated, = connections("reopened.xsh", b"[A]\nTerm=one\n[A]\nTerm=two\n")
        self.assertEqual([r["line"] for r in repeated["occurrences"]], [2, 4])

    def test_connection_json_duplicate_keys_preserve_nested_objects(self):
        (self.folder/"demo_connect_config.json").write_bytes(
            b'{"host":"one","host":"two","nested":[{"a/b~":null,"a/b~":false},{"a/b~":3}],"tail":""}')
        (self.folder/"data-sources.json").write_bytes(
            b'{"connections":{"sample":{"configuration":{"host":"a","host":"b"}},'
            b'"sample":{"configuration":{"host":"c"}}}}')
        self.assertEqual(self.import_all()["warnings"], 0)

        def occurrences(name):
            row, = [r["data"] for r in self.files[name]["entities"] if r["type"] == "connection"]
            self.assertTrue(row["duplicate_keys"])
            self.assertNotIn("host", row)
            return row["occurrences"]

        entries = occurrences("demo_connect_config.json")
        self.assertEqual([r["json_pointer"] for r in entries],
                         ["/host", "/host", "/nested", "/nested/0/a~1b~0", "/nested/0/a~1b~0",
                          "/nested/1/a~1b~0", "/tail"])
        self.assertEqual([(r["key"], r["value"]) for r in entries if r["key"] != "nested"],
                         [("host", "one"), ("host", "two"), ("a/b~", None), ("a/b~", False),
                          ("a/b~", 3), ("tail", "")])
        entries = occurrences("data-sources.json")
        self.assertEqual([(r["json_pointer"], r["value"]) for r in entries if r["key"] == "host"],
                         [("/connections/sample/configuration/host", h) for h in "abc"])
        self.assertEqual(entries[0]["value_format"], "object_pairs")
        self.assertEqual([k for k, v in entries[0]["value"]], ["sample", "sample"])
        nested, = connections("data-sources.json", b'{"connections":{"c":{"port":1,"port":2}}}')
        self.assertEqual([(r["json_pointer"], r["value"]) for r in nested["occurrences"] if r["key"] == "port"],
                         [("/connections/c/port", 1), ("/connections/c/port", 2)])
        record = {"configuration": {"host": "local", "port": 2244}, "nested": [{"k": 1}, {"k": 2}]}
        unique, = connections("data-sources.json", json.dumps({"connections": {"a": record}}).encode())
        self.assertEqual(unique["properties"], record)
        self.assertEqual((unique["host"], unique["port"]), ("local", 2244))

    def test_connection_duplicate_details_paged_and_bounded(self):
        text = "甲" * 2500
        (self.folder/"wide.xsh").write_text("[A]\nTerm=one\nTerm=" + text)
        self.assertEqual(self.import_all()["warnings"], 0)
        fact, = self.call("analysis.search", kind="connection")["items"]
        self.assertTrue(fact["data"]["detail_paged"])
        cursor, parts = 0, []
        while cursor is not None:
            page = self.call("analysis.detail", id=fact["id"], cursor=cursor)
            parts.append(page["text"])
            cursor = page["next"]
        self.assertEqual([r["value"] for r in json.loads("".join(parts))["data"]["occurrences"]],
                         ["one", text])
        with self.assertRaises(Fault):
            connections("huge.xsh", b"[A]\nk=v\n" + b"#" * 2**20)
        with self.assertRaises(Fault):
            connections("deep_connect_config.json", b'{"a":0,"a":' + b'[' * 100 + b']' * 100 + b'}')
        with self.assertRaisesRegex(Fault, "展开预算"):
            connections("wide.xsh", b"[" + b"A" * 65536 + b"]\n" + b"k=1\n" * 128)
        with self.assertRaisesRegex(Fault, "键值数量预算"):
            connections("many.xsh", b"[A]\n" + b"k=1\n" * 16385)
        with self.assertRaisesRegex(Fault, "键值数量预算"):
            connections("many_connect_config.json", b'{' + b'"k":1,' * 16384 + b'"k":1}')

    def test_malformed_neighbour_and_byte_map(self):
        raw = b'{"text":"first"}\n{bad\n{"nested":[{"a/b~":"third"}]}\n'
        (self.folder/"documents.jsonl").write_bytes(raw)
        (self.folder/"settings.abx").write_bytes(abx().replace(b" & ", b"\xc0\x80\xff"))
        self.import_all()
        self.assertEqual(self.facts("vector_store")[0]["data"]["issues"][0]["line"], 2)
        self.assertEqual([row["data"]["text"] for row in self.facts("document")], ["first", "third"])
        self.assertEqual(self.facts("document")[-1]["data"]["json_pointer"], "/nested/0/a~1b~0")
        item = self.facts("abx")[0]["data"]
        index = self.ws.resolve(item["event_index"])
        source = (self.folder/"settings.abx").read_bytes()
        events = [json.loads(row) for row in index.read_bytes().splitlines()]
        self.assertEqual(b"".join(source[e["offset"]:e["end"]] for e in events), source[4:])
        self.assertTrue(any("invalid_mutf8" in e["changes"] for e in events))
        self.assertTrue(item["partial"])
        self.assertEqual(self.ws.node(item["event_index"])["source"], self.files["settings.abx"]["uri"])

    def test_text_ranges_and_paged_reassembly(self):
        body = "ab " + "十"*1000 + "\r\n"
        raw = body.encode().ljust(BLOCK-2, b" ") + "甲乙\n\t".encode() + b"bad:\xff final"
        (self.folder/"unknown").write_bytes(raw)
        (self.folder/"lines").write_bytes(("a\r\n"+"x"*32762+"🧭").encode("utf-16"))
        self.import_all()
        parts = [e for e in self.files["unknown"]["entities"] if e["type"] == "source_text"]
        self.assertEqual(len(parts), 2)
        self.assertTrue(parts[-1]["data"]["partial"])
        for entry in parts:
            data = entry["data"]
            self.assertEqual(hashlib.sha256(raw[entry["offset"]:data["end"]]).hexdigest(), data["sha256"])
        self.assertTrue(self.call("analysis.search", kind="source_text", filter="  甲乙\n")["items"])
        utf = [f["data"]["text"] for f in self.files["lines"]["entities"] if f["type"] == "source_text"]
        self.assertEqual("".join(utf).encode("utf-16-le"), (self.folder/"lines").read_bytes())
        first = self.call("analysis.search", kind="source_text", filter="ab 十")["items"][0]
        self.assertTrue(first["data"]["detail_paged"])
        pos, result = 0, []
        while pos is not None:
            page = self.call("analysis.detail", id=first["id"], cursor=pos)
            result.append(page["text"])
            pos = page["next"]
        self.assertEqual(json.loads("".join(result)), parts[0])
        (self.folder/"unknown").write_bytes(raw+b"changed")
        with self.assertRaises(Fault):
            self.call("analysis.detail", id=first["id"])

    def test_invalid_sqlite_text_keeps_siblings(self):
        path = self.folder/"mixed"
        db = sqlite3.connect(path)
        db.executescript("CREATE TABLE t(v); INSERT INTO t VALUES('first'), (CAST(x'ff' AS TEXT)),"
                         "(x'00ff'), (NULL), ('last');")
        db.close()
        self.assertEqual(table_page(path, "t")["rows"],
                         [("first",), ({"text_hex": "ff", "encoding": "invalid_utf8"},),
                          (b"\0\xff",), (None,), ("last",)])
