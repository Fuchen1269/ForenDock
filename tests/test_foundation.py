import hashlib
import json
import sqlite3
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

from forendock import protocol as rpc
from scripts.gen_fixtures import OUTPUT, generate


class Fixtures(unittest.TestCase):
    def test_preserve_conflicts_and_reject_links(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            target = root/"sample"
            target.mkdir()
            changed = target/"ledger.sqlite"
            changed.write_bytes(b"unrelated file")
            with self.assertRaises(ValueError):
                generate(root)
            self.assertEqual(changed.read_bytes(), b"unrelated file")
            self.assertEqual(list(target.iterdir()), [changed])
            changed.rename(target/"unrelated.bin")
            generate(root)
            self.assertEqual((target/"unrelated.bin").read_bytes(), b"unrelated file")
            changed.write_bytes(b"modified sample")
            with self.assertRaises(ValueError):
                generate(root)
            self.assertEqual(changed.read_bytes(), b"modified sample")
            changed.unlink()
            changed.symlink_to(target/"unrelated.bin")
            with self.assertRaises(ValueError):
                generate(root)
            self.assertEqual((target/"unrelated.bin").read_bytes(), b"unrelated file")

    def test_reproducible_and_well_formed(self):
        expected = json.loads((OUTPUT / "expected.json").read_text())
        with tempfile.TemporaryDirectory() as temp:
            self.assertEqual(generate(Path(temp)), expected)
        sample = OUTPUT / "sample"
        for name, sha in expected["sha256"].items():
            self.assertEqual(hashlib.sha256((sample / name).read_bytes()).hexdigest(), sha)
        with zipfile.ZipFile(sample / "sealed.zip") as z:
            self.assertTrue(z.getinfo("ledger.csv").flag_bits & 1)
            with self.assertRaises(RuntimeError):
                z.read("ledger.csv")
        with tarfile.open(sample / "server.tar") as tar:
            self.assertIn("etc/timezone", tar.getnames())
        db = sqlite3.connect((sample / "ledger.sqlite").as_uri()+"?mode=ro&immutable=1", uri=True)
        try:
            self.assertEqual(db.execute("pragma integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("select count(*) from chat").fetchone()[0], 2)
        finally:
            db.close()


class Protocol(unittest.TestCase):
    def test_checked_types_and_budget(self):
        rpc.validate("focus", {"uri": "vfs://raw_evidence/x", "offset": 0})
        for method, args in [("not-a-method", {}), ("focus", {"uri": 0}),
                             ("focus", {"uri": "x", "offset": True}),
                             ("clue.add", {"text": "汉"*1500}), ("human.ask", {}),
                             ("case.status", {"raw": "bytes"})]:
            with self.subTest(method=method), self.assertRaises(rpc.Fault):
                rpc.validate(method, args)
        self.assertEqual(rpc.FIELDS, rpc.result("ok").keys())
        with self.assertRaises(rpc.Fault):
            rpc.result("ok", ["汉" * 1400])
        for raw in (b"NaN", b"x"*13000, b"\xff"):
            with self.assertRaises(rpc.Fault):
                rpc.decode(raw)

    def test_byte_pagination(self):
        items = [{"id": n, "name": "检材" * 67} for n in range(80)]
        seen, at = [], 0
        while at is not None:
            chunk = rpc.page(items[at:], at)
            self.assertLessEqual(len(rpc.encode(chunk)), 4000)
            seen.extend(chunk["items"])
            at = chunk["next"]
        self.assertEqual(seen, items)
