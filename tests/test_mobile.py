import io
import json
import struct
import tempfile
import unittest
from pathlib import Path

from forendock.analyzers.mobile import json5_object, record, residuals, varint, wal_records
from forendock.native.database import table_page
from forendock.protocol import Fault
from forendock.service import Service
from scripts.gen_fixtures import OUTPUT


class MobileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.service = Service(tmp.name)
        self.addCleanup(self.service.close)
        self.src = OUTPUT / "sample/mobile"

    def test_tri_os(self):
        job = self.service.engine.submit(self.src, wait=True)
        self.assertEqual(job["data"]["warnings"], 0)
        items = json.loads(Path(job["artifact_path"]).read_bytes())["items"]
        def facts(kind):
            return [f["data"] for item in items for f in item["entities"] if f["type"] == kind]
        self.assertEqual(facts("android_build")[0]["ro.product.model"], "MiniLab")
        self.assertEqual(facts("android_package")[0]["userId"], "10001")
        self.assertEqual(facts("android_boot")[0]["epoch_ms"], "1704067200000")
        info = facts("ios_file")[0]
        self.assertTrue(info["name_verified"])
        self.assertEqual(info["path"], "Documents/receipt.txt")
        self.assertEqual(self.service.ws.resolve(info["mapped_uri"]).read_bytes(), b"A17")
        self.assertEqual(len(facts("ios_backup")), 2)
        self.assertEqual(facts("harmony_module")[0]["name"], "entry")
        self.assertEqual(facts("harmony_module")[1]["bundleName"], "test.example.harmony")
        rdb = facts("arkdata")[0]
        self.assertEqual(rdb["tables"], ["notes"])
        self.assertEqual(table_page(self.service.ws.resolve(rdb["derived"]), "notes")["rows"][0][1], "鸿蒙记录")
        self.assertEqual(facts("harmony_preferences")[0]["fields"], ["theme"])

    def test_multiline_residual_keeps_position_and_spaces(self):
        raw = " compass: 南\r\n\t二层 ".encode()
        cell = bytes([len(raw)+2, 7, 2, 13+2*len(raw)]) + raw
        self.assertEqual(record(cell, 0, "utf8"), (7, [raw.decode()]))

    def test_deleted_and_wal_candidates(self):
        path = self.src/"android/chat.sqlite"
        data = path.read_bytes()
        self.assertEqual(len(table_page(path, "messages")["rows"]), 1)
        info = residuals(io.BytesIO(data), len(data))
        self.assertGreater(info["free_pages"], 1)
        row = next(r for r in info["candidates"] if r["region"] == "freelist")
        self.assertIn("撤回记录-A17", row["values"][2])
        self.assertEqual(row["offset"] // info["page_size"] + 1, row["page"])
        n = row["page"]
        page = data[(n-1)*1024:n*1024]
        wal = (struct.pack(">8I", 0x377f0682, 3007000, 1024, 0, 123, 456, 0, 0)
               + struct.pack(">6I", n, 0, 123, 456, 0, 0) + page)
        candidates = wal_records(io.BytesIO(wal))
        self.assertFalse(candidates["verified_commit"])
        self.assertEqual(candidates["candidates"][0]["region"], "wal_frame")
        with self.assertRaises(ValueError):
            varint(b"\x80", 0)

    def test_cross_db_allowlist(self):
        ws = self.service.ws
        main = ws.register(OUTPUT / "sample/ledger.sqlite", kind="sqlite")["uri"]
        chat = ws.register(self.src / "android/chat.sqlite", kind="sqlite")["uri"]
        query = {"uri": main, "sql": "SELECT count(*) FROM transfers JOIN mobile.messages ON 1=1",
                 "attachments": {"mobile": chat}}
        self.assertEqual(self.service.call("sql.query", query)["data"]["rows"], [[4]])
        for invalid in ({"mobile": "/tmp/other.db"}, {"main": chat}, {"a.b": chat}):
            with self.assertRaises(Fault):
                self.service.call("sql.query", dict(query, attachments=invalid))

    def test_json5_is_data(self):
        data = json5_object(b"{ /* comment */ a:'http://example.test', b:[1,2,], }")
        self.assertEqual(data["a"], "http://example.test")
        self.assertEqual(data["b"], [1, 2])
        with self.assertRaises(ValueError):
            json5_object(b"{a: function() {}}")
