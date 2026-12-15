"""Exact event ordering, inclusive windows and index upgrades in existing cases."""
import tempfile
import unittest
from decimal import Decimal

from forendock.protocol import BUDGET, Fault, encode
from forendock.service import Service
from forendock.timeline import events, instant
from scripts.gen_fixtures import OUTPUT


class TimeIndexTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = root.name
        self.s = Service(self.root)
        self.addCleanup(lambda: self.s.close())

    def query(self, method, **kw):
        return self.s.call(method, kw)["data"]

    def ingest(self, name=""):
        job = self.query("case.import", path=str(OUTPUT/"sample"/name), wait=True)
        self.assertEqual(job["state"], "SUCCEEDED")
        return job

    def rows(self, **filters):
        rows, cursor = [], 0
        while cursor is not None:
            page = self.query("analysis.timeline", cursor=cursor, **filters)
            self.assertLessEqual(len(encode(page)), BUDGET)
            rows.extend(page["items"])
            cursor = page["next"]
        return rows

    def test_inclusive_bounds_case_clock_and_cache(self):
        self.ingest()
        rows = self.rows()
        self.assertGreater(len(rows), 50)
        self.assertEqual(len({r["track"] for r in rows}), 6)  # EDR has only relative times.
        self.assertEqual(len({(r["id"], r["data"]["field"]) for r in rows}), len(rows))
        times = [Decimal(r["data"]["epoch"]) for r in rows]
        self.assertEqual(times, sorted(times))
        self.assertFalse(any("local_time" in r["data"]["field"] for r in rows))
        self.assertFalse(self.rows(track="iov_can"))
        ledger = self.rows(track="server", filter="ledger.sqlite")
        self.assertEqual([r["data"]["raw"] for r in ledger], ["1704067200", "1704067203"])
        mobile, = self.rows(track="mobile", since="2024-01-01T08:00:00+08:00", until="1704067200")
        self.assertEqual(mobile["data"]["raw"], "1704067200000")
        self.assertEqual(mobile["data"]["local"], "2024-01-01T08:00:00+08:00")
        self.assertEqual(self.rows(uri=mobile["uri"], until="1704067199.999999999"), [])
        self.assertEqual(self.rows(uri=mobile["uri"], since="1704067200.000000001"), [])
        self.assertGreater(self.ingest()["cached"], 50)
        self.assertEqual(self.rows(), rows)
        self.query("settings.update", patch={"timezone": "UTC-03:30"})
        shifted, = self.rows(uri=mobile["uri"])
        self.assertEqual(shifted["data"]["local"], "2023-12-31T20:30:00-03:30")
        self.assertEqual(shifted["data"]["utc"], mobile["data"]["utc"])
        self.assertEqual(shifted["id"], mobile["id"])
        with self.s.ws.transaction():
            self.s.ws.retire(mobile["uri"])
        self.assertFalse(self.rows(track="mobile"))

    def test_windows_event_100ns_sorted_inclusive_and_backfill(self):
        self.assertEqual(self.ingest("computer/Windows")["warnings"], 0)
        log = self.rows(track="computer", filter="System.evtx")
        self.assertEqual([e["data"]["epoch"] for e in log], ["1704067200.1234567", "1704067200.1234568"])
        self.assertEqual(log[0]["data"]["local"], "2024-01-01T08:00:00.1234567+08:00")
        self.assertEqual(self.rows(uri=log[0]["uri"], since="1704067200.123456701"), log[1:])
        self.assertEqual(self.rows(uri=log[0]["uri"], until="1704067200.1234567"), log[:1])
        self.assertEqual({row["data"]["kind"] for row in self.rows()},
                         {"shortcut", "registry", "registry_run", "registry_value", "sam_rid", "windows_event"})
        self.s.ws.put("schema", "timeline", 1)
        self.s.ws.db.execute("DELETE FROM clock_events")
        self.s.close()
        self.s = Service(self.root)
        self.assertEqual(self.rows(filter="System.evtx"), log)

    def test_backfill_and_invalid_filters(self):
        self.ingest("trace.pcap")
        saved = self.rows()
        self.assertTrue(saved)
        self.s.ws.delete("schema", "timeline")
        self.s.ws.db.execute("DROP TABLE clock_events")
        self.s.close()
        self.s = Service(self.root)
        self.assertEqual(self.rows(), saved)
        for kw in ({"since": "2024-01-01T00:00:00"}, {"track": "bogus"}, {"uri": "file:///sample"},
                   {"since": "1704067202", "until": "1704067200"}, {"until": "900000000000"}):
            with self.subTest(kw=kw), self.assertRaises(Fault):
                self.rows(**kw)

    def test_pre_epoch_and_nanos_without_zone_inference(self):
        self.assertEqual(instant("1970-01-01T07:59:59.999999999+08:00"), (-1, 999999999))
        self.assertEqual(instant("2024-01-01T00:00:00.100000001Z"), (1704067200, 100000001))
        self.assertEqual(instant("1704067200123"), (1704067200, 123000000))
        self.assertEqual(instant("0001-01-01T00:00:00Z"), (-62135596800, 0))
        fact = {"type": "media_times", "track": "ai_forensics", "data": {"metadata": {
            "CreateDate": "2024-01-01T00:00:00Z", "ModifyDate": "2024-01-01T00:00:00",
            "local_time": "2024:01:01 08:00:00", "DateCreated": "2300-01-01T01:00:00+01:00"}}}
        self.assertEqual([e[3] for e in events("e", "u", fact)], ["metadata.CreateDate", "metadata.DateCreated"])
