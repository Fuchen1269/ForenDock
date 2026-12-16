"""Regression controls for S3. Keep all occurrences while excluding live copies from deletion claims."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from forendock.mobile.sqlite_wal import scan_sqlite_residuals
from forendock.service import Service
from scripts.blind_collect import pages
from scripts.verify_recovery import create, matrix
from tests.test_sql_snapshots import four


class RecoveryQuality(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_three_page_sizes_two_delete_modes(self):
        results = list(matrix())
        self.assertEqual(len(results), 6)
        for row in results:
            with self.subTest(width=row["page_size"], secure=row["secure_delete"]):
                self.assertEqual(row["live_identified"], row["live_occurrences"])
                self.assertEqual(row["deleted_as_live"], 0)
                self.assertEqual(row["live_as_missing"], 0)
                self.assertEqual(row["wrong_table"], 0)
                self.assertEqual(row["physical"], row["structured"]+row["fragments"])
                self.assertEqual(row["distinct_physical_cells"], row["structured"])
                if row["secure_delete"]:
                    self.assertEqual(row["structured"], 0)
                else:
                    self.assertGreater(row["distinct_deleted_keys"], 0)
                    self.assertGreater(row["live_occurrences"], 0)
                    self.assertEqual(row["unknown_structured"], 0)
                    self.assertEqual(row["deleted_recall"][1], 130)
                    self.assertTrue(all(e["ranges"] for e in row["examples"]))

    def test_sample_distinct_from_all_cells_and_precise_ranges(self):
        db = self.root/"chat.db"
        deleted, live = create(db, 4096, False)
        physical = scan_sqlite_residuals(db, max_rows=500)
        cells = [r for r in physical["candidates"] if "values" in r]
        self.assertEqual(len(cells), physical["structured_cells"])
        self.assertEqual(len({r["physical_id"] for r in cells}), len(cells))
        raw = db.read_bytes()
        for row in cells:
            key = int(row["rowid"])
            values = (key, *row["values"][1:])
            self.assertIn(values, deleted | live)
            start, end = row["byte_range"]
            self.assertIn(values[1].encode(), raw[start:end])
            self.assertEqual(start // 4096+1, row["page"])
            self.assertEqual(row["evidence_state"], "LIVE_DUPLICATE" if values in live else "RESIDUAL_CANDIDATE")
        with closing(Service(self.root/"case")) as svc:
            svc.engine.submit(db, wait=True)
            run, = list(pages(svc, "mobile.inventory", {}))
            self.assertTrue(run["partial"])
            self.assertEqual(run["recovery"]["returned"], 100)
            self.assertFalse(run["recovery"]["total_known"])
            summary = svc.call("analysis.search", {"kind": "sqlite_pages"})["data"]["items"][0]["data"]
            self.assertEqual((summary["candidates"], summary["sample_count"]), (100, 3))
            self.assertEqual(summary["evidence_counts"], run["recovery"]["evidence_counts"])
            hits = list(pages(svc, "mobile.history", dict(table="LedgerMemo", state="LIVE_DUPLICATE")))
            self.assertEqual(len(hits), summary["evidence_counts"]["LIVE_DUPLICATE"])
            self.assertTrue(all(row["matching_live_tables"] == ["LedgerMemo"] for row in hits))

    def test_an_equal_rowid_is_not_a_match_if_a_value_changes(self):
        path = self.root/"chat.db"
        create(path, 4096, False)
        info = scan_sqlite_residuals(path)
        key = next(int(i["rowid"]) for i in info["candidates"] if i["evidence_state"] == "LIVE_DUPLICATE")
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE LedgerMemo SET value=value+1 WHERE k=?", (key,))
        after = scan_sqlite_residuals(path)
        retained = [r for r in after["candidates"] if r.get("rowid") == str(key)]
        self.assertTrue(retained)
        self.assertTrue(all(r["evidence_state"] == "RESIDUAL_CANDIDATE" for r in retained))

    def test_wal_absence_is_not_a_recall(self):
        four(self.root)
        with closing(Service(self.root/"case")) as svc:
            svc.engine.submit(self.root/"src", wait=True)
            absent, = list(pages(svc, "mobile.history", {"state": "DISAPPEARED"}))
            self.assertEqual(absent["last_seen_commit"], 3)
            self.assertEqual(absent["first_missing_commit"], 4)
            self.assertTrue(absent["verified_commit"])
            self.assertEqual(absent["key"], {"mid": 33})
            self.assertEqual(len(list(pages(svc, "mobile.messages", {}))), 1)
