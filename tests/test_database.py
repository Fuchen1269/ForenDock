import hashlib
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from forendock.gate import beijing, checksum_slice, difference, fullmatch
from forendock.native.database import (aggregate, database, finance, minor_units, money, schema,
                                        table_page)
from forendock.protocol import Fault
from forendock.service import Service
from forendock.workspace import digest
from scripts.gen_fixtures import OUTPUT


class MoneyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / "转账 ?#.sqlite"
        shutil.copyfile(OUTPUT/"sample/ledger.sqlite", self.path)
        self.sha = digest(self.path)

    def tearDown(self):
        self.assertEqual(digest(self.path), self.sha)

    def test_integer_and_decimal(self):
        for column, unit in (("amount_cents", "cents"), ("amount", "yuan")):
            audit = finance(self.path, "transfers", column, "posted", unit)
            self.assertEqual(audit["count"], 3)
            self.assertEqual(audit["income"], "101.35")
            self.assertEqual(audit["expense"], "0.10")
            self.assertEqual(audit["net"], "101.25")
        self.assertEqual(money(minor_units("-0.01")), "-0.01")
        self.assertEqual(money(minor_units("99999999999999999999.08")), "99999999999999999999.08")
        for bad in ("NaN", "2.019", 0.1, None, "5e5", True, ""):
            with self.assertRaises(Fault):
                minor_units(bad)
        with self.assertRaises(Fault):
            minor_units("3.00", "cents")
        self.assertEqual(finance(self.path, "transfers", "amount_cents", "closed")["count"], 0)

    def test_sql(self):
        out = aggregate(self.path, "SELECT count(*),fd_money(amount) FROM transfers WHERE status=?",
                        ["posted"])
        self.assertEqual(out["rows"], [[3, "101.25"]])
        self.assertEqual(schema(self.path)["tables"], ["chat", "transfers"])
        for offset in range(4):
            page = table_page(self.path, "transfers", offset, 1)
            self.assertEqual(page["rows"][0][0], offset+1)
            self.assertEqual(page["next"], offset+1 if offset < 3 else None)
        with self.assertRaises(Fault):
            finance(self.path, "transfers", "missing")
        with self.assertRaises(Fault):
            finance(self.path, "transfers", "amount_cents", unit="auto")

    def test_restricted(self):
        for query in ("DELETE FROM chat", "PRAGMA user_version", "ATTACH ':memory:' as x",
                      "SELECT * FROM chat", "select count(*) from sqlite_master",
                      "select count(*),randomblob(100) from chat", "select * from pragma_table_info('chat')",
                      "select count(*) from chat; DELETE FROM chat",
                      "WITH t AS (select 1) UPDATE chat SET message=''"):
            with self.subTest(query=query), self.assertRaises(Fault):
                aggregate(self.path, query)
        with self.assertRaises(Fault), database(self.path, seconds=0) as (db, *_):
            db.execute("select count(*) from " + ",".join(["transfers"]*10)).fetchone()
        for ext in ("-wal", "-journal"):
            side = Path(str(self.path)+ext)
            side.write_bytes(b"not empty")
            with self.assertRaises(Fault):
                schema(self.path)
            side.unlink()
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_sensitive_columns_and_exact_totals(self):
        other = self.root / "test.sqlite"
        db = sqlite3.connect(other)
        try:
            db.executescript("""
                create table sample(token text, cash text);
                insert into sample values('unused', '0.10'), ('unused','0.20');
                create view hidden as select token from sample;
            """)
        finally:
            db.close()
        with self.assertRaises(Fault):
            aggregate(other, "SELECT max(token) FROM sample")
        with self.assertRaises(Fault):
            aggregate(other, "SELECT count(*) FROM hidden")
        self.assertEqual(finance(other, "sample", "cash", unit="yuan")["net"], "0.30")

    def test_metadata_identifiers_are_readable_and_paged(self):
        path = OUTPUT/"sample/metrics.sqlite"
        self.assertEqual(schema(path)["tables"], ["session_stats"])
        page = table_page(path, "session_stats")
        self.assertEqual(page["columns"], ["file_hash", "token_count", '分词 "结果"'])
        self.assertEqual(page["rows"][0], (hashlib.sha256(b"fixture").hexdigest(), 900, "文"*899+"末尾校验 🧭"))
        agg = aggregate(self.path, "SELECT max(token_count) FROM stats.session_stats", attachments={"stats": path})
        self.assertEqual(agg["rows"], [[900]])
        many = self.root/"many.db"
        conn = sqlite3.connect(many)
        try:
            conn.executescript("BEGIN;"+"".join(f'CREATE TABLE t{i:03}(n INTEGER);' for i in range(520))+"COMMIT;")
            conn.execute('CREATE TABLE "sqliteX普通表"(n TEXT)')
            conn.execute('CREATE TABLE "'+"表"*160+'"(n TEXT)')
        finally:
            conn.close()
        service = Service(self.root/"case")
        self.addCleanup(service.close)
        uri = service.ws.register(many, kind="sqlite")["uri"]
        tables, cursor = [], 0
        while cursor is not None:
            part = service.call("sql.schema", {"uri": uri, "cursor": cursor})["data"]
            tables.extend(part["items"])
            cursor = part["next"]
        self.assertEqual(len(tables), 522)
        self.assertIn("sqliteX普通表", tables)
        self.assertEqual(table_page(many, tables[-1])["columns"], ["n"])

    def test_proof_and_gate(self):
        service = Service(self.root / "case")
        self.addCleanup(service.close)
        uri = service.ws.register(self.path, kind="sqlite")["uri"]
        result = service.call("sql.finance", {"uri": uri, "table": "transfers",
                                               "column": "amount_cents", "status": "posted"})
        proof = result["data"]["proof"]
        gate = service.gate
        rule = {"kind": "finance", "proof": proof, "pattern": r"^\d+\.\d{2}$"}
        self.assertTrue(gate.check("101.25", rule, uri)["accepted"])
        self.assertFalse(gate.check("101.2", rule, uri)["accepted"])
        self.assertFalse(gate.check("101.24", rule, uri)["accepted"])
        fake = service.ws.register(OUTPUT/"sample/label.jpg", kind="jpeg")["uri"]
        with self.assertRaises(Fault):
            gate.check("101.25", rule, fake)
        sha = gate.compute("sha256", uri=uri, start=2, length=12)["data"]
        self.assertEqual(sha["value"], self.sha[2:14])
        md5 = hashlib.md5(self.path.read_bytes()).hexdigest()
        self.assertTrue(gate.check(md5, {"kind": "md5"}, uri)["accepted"])
        self.assertTrue(gate.check("2024-01-01 08:00:00", {"kind": "beijing", "input": "1704067200"})["accepted"])
        self.assertFalse(gate.check("2024-01-01 00:00:00", {"kind": "beijing", "input": "1704067200"})["accepted"])


class DeterminismTests(unittest.TestCase):
    def test_time(self):
        for value in ("1704067200", "1704067200000", "1704067200000000", "1704067200000000000",
                      "2024-01-01T00:00:00Z", "2024-01-01T05:30:00+05:30", "2024-01-01 00:00:00"):
            self.assertEqual(beijing(value), "2024-01-01 08:00:00")
        self.assertEqual(beijing("2024-02-29T19:30:00Z"), "2024-03-01 03:30:00")
        self.assertEqual(difference("1704067200.000000001", "1704067202.750000001"), "2.75")
        self.assertEqual(difference("10", "0"), "-10")
        with self.assertRaises(Fault):
            beijing("not a time")

    def test_gate_bounds(self):
        for start, n in ((1, 4), (-1, 1), (0, 0), (True, 1)):
            with self.assertRaises(Fault):
                checksum_slice("abcd", start, n)
        self.assertTrue(fullmatch("[A-Z]{2}[0-9]{4}", "AC1000"))
        self.assertFalse(fullmatch("[0-9]+", "12x"))
        with self.assertRaises(Fault):
            fullmatch("[", "input")
