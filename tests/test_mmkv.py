"""Physical boundaries of MMKV, independent of the activity projection."""
import io
import struct
import unittest
import zlib
from unittest.mock import patch

from forendock.native import mmkv
from tests.kv_cases import string, var


def main(body, extra=b"", size=None):
    return struct.pack("<I", len(body) if size is None else size) + body + extra


def crc(body, version=3):
    return struct.pack("<III16sI", zlib.crc32(body), version, 123, bytes(range(16)), len(body))


def read(raw, sidecar=None):
    return list(mmkv.records(io.BytesIO(raw), len(raw), lambda: None, sidecar=sidecar))


class MMKVTests(unittest.TestCase):
    def test_map_holder_or_direct_history_and_non_utf8_keys(self):
        first = string(b"key") + string(b"one")
        body = first + string(b"key") + string(b"two") + string(b"key") + string(b"") + string(b"\xff") + string(b"\x80")
        for prefix in (b"", b"\x00", var(len(first)), var(len(body)), var(0xffffff)):
            with self.subTest(prefix=prefix):
                raw = main(prefix + body, extra=first)
                header, *rows = read(raw, crc(prefix + body))
                fields = header["fields"]
                self.assertEqual(fields["declared_range"], [4, len(raw)-len(first)])
                self.assertEqual(fields["padding_range"], [len(raw)-len(first), len(raw)])
                self.assertEqual(fields["crc_status"], "verified")
                if prefix:
                    self.assertEqual(fields["map_size_holder"]["byte_range"], [4, 4+len(prefix)])
                self.assertEqual([r["fields"]["previous_write_index"] for r in rows], [None, 0, 1, None])
                self.assertEqual([r["value"] for r in rows], [b"one", b"two", b"", b"\x80"])
                self.assertEqual(rows[2]["fields"]["operation"], "delete")
                self.assertEqual(rows[3]["key"], b"\xff")
                for i, row in enumerate(rows):
                    loc = row["loc"]
                    self.assertEqual(loc["write_index"], i)
                    for field in ("key", "value"):
                        a, b = loc[field+"_range"]
                        self.assertEqual(raw[a:b], row[field])
                    a, b = loc["byte_range"]
                    self.assertEqual(raw[a:b], string(row["key"]) + string(row["value"]))

        # The smallest four-byte holder can be smaller than the payload.
        large = bytes(1 << 21)
        body = var(len(large)) + string(b"k") + string(large)
        header, entry = read(main(body))
        self.assertEqual(header["fields"]["map_size_holder"]["basis"], "fixed_width")
        self.assertEqual(entry["value"], large)
        header, entry = read(main(string(large) + string(b"v")))
        self.assertNotIn("map_size_holder", header["fields"])
        self.assertEqual(entry["key"], large)

    def test_sidecar_versions_short_header_and_non_authoritative_size(self):
        body = string(b"k") + string(b"v")
        raw = main(body, extra=body)
        for version in range(5):
            header, entry = read(raw, crc(body, version=version))
            self.assertEqual(entry["fields"]["crc_status"], "verified")
            self.assertEqual(header["fields"].get("recorded_size"), len(body) if version >= 3 else None)
            self.assertEqual(header["fields"].get("sequence"), 123 if version else None)
        self.assertEqual(read(raw)[0]["fields"]["crc_status"], "no_crc_sidecar")
        for sidecar, reason in ((crc(body)[:-1], "truncated_sidecar"), (crc(body, 40), "unsupported_version"),
                                (crc(body+body), "size_mismatch"), (crc(body[::-1]), "crc_mismatch")):
            stream = io.BytesIO(raw)
            header, entry = mmkv.records(stream, len(raw), lambda: None, sidecar=sidecar)
            self.assertEqual(header["fields"]["crc_status"], reason)
            self.assertTrue(header["warnings"])
            self.assertEqual(entry["key"], b"k")
            self.assertEqual(stream.tell(), 4+len(body))
        header, = read(main(b"", extra=body), crc(body))
        self.assertEqual(header["fields"]["crc_status"], "size_mismatch")
        self.assertEqual(header["fields"]["padding_range"], [4, len(raw)-len(body)])

    def test_short_header_and_missing_declared_tail(self):
        header, issue = read(b"\x01\x00")
        self.assertTrue(header["fields"]["header_out_of_bounds"])
        self.assertEqual(issue["loc"]["byte_range"], [0, 2])
        body = string(b"ok") + string(b"V")
        raw = main(body, size=50)
        header, row, issue = read(raw, crc(body))
        self.assertTrue(header["fields"]["header_out_of_bounds"])
        self.assertEqual(header["fields"]["crc_status"], "size_mismatch")
        self.assertEqual(header["fields"]["declared_range"], [4, 54])
        self.assertEqual(header["fields"]["readable_range"], [4, len(raw)])
        self.assertEqual(row["value"], b"V")
        self.assertEqual(issue["loc"]["missing_range"], [len(raw), 54])

    def test_bad_length_stops_at_field_and_preserves_verified_neighbor(self):
        first = string(b"k") + string(b"a")
        for tail, delta, reason in ((b"\x80", 0, "截断"), (b"\x02a", 0, "越过"),
                                    (string(b"x")+b"\x81", 2, "截断"), (string(b"x")+b"\x05v", 2, "越过"),
                                    (b"\xff"*5 + bytes(range(256))*2, 0, "高熵")):
            for prefix in (b"", var(len(first+tail)), var(0xffffff)):
                with self.subTest(tail=tail[:8], prefix=prefix):
                    raw = main(prefix + first + tail)
                    _, row, issue = read(raw)
                    self.assertEqual(row["key"], b"k")
                    self.assertIn(reason, issue["issue"])
                    start = 4 + len(prefix) + len(first)
                    self.assertEqual(issue["loc"]["record_offset"], start)
                    self.assertEqual(issue["loc"]["unread_offset"], start+delta)
                    self.assertEqual(issue["loc"]["byte_range"], [start+delta, len(raw)])

    def test_crc_and_prefix_survive_decode_limits(self):
        first = string(b"k") + string(b"v")
        body = first + string(b"x") + string(b"123")
        raw = main(body)
        for name, budget in (("MAX_ITEMS", 1), ("BUDGET", len(first)), ("BUDGET", len(first)+3)):
            with patch.object(mmkv, name, budget):
                header, row, issue = read(raw, crc(body))
                self.assertEqual(header["fields"]["crc_status"], "verified")
                self.assertEqual(row["value"], b"v")
                self.assertIn("预算", issue["issue"])
                self.assertEqual(issue["loc"]["byte_range"][1], len(raw))
                self.assertEqual(issue["loc"]["complete_entries"], 1)
