"""Independent USN journal bytes, MFT/bitmap-backed sparse streams and publication boundaries."""
from __future__ import annotations

import io
import json
import os
import struct
import unittest
from unittest.mock import patch

from forendock.disk import source
from forendock.native import usnjrnl
from forendock.protocol import Fault
from scripts.gen_fixtures import usn_record
from tests.image_cases import ImageCase, classic, sha
from tests.test_ntfs import PAGE, WIDTH, attr, filename, index, pack_record

HOLE = 1 << 40
TICKS = 133485408001234567


def journal_chain(base=0):
    data = bytearray()
    for n, (name, mask) in enumerate((("旧档.txt", 0x100), ("旧档.txt", 0x1000),
                                     ("新档.txt", 0x2000), ("新档.txt", 0x80000200))):
        data += usn_record(name, mask, base+len(data), ticks=TICKS+n)
    return bytes(data)


def journal_disk(*, hole=HOLE, corrupt=False, conflict=False, wrong_path=False):
    """A 128 KiB NTFS volume. The first FILE_CREATE straddles two disjoint clusters."""
    data = bytearray(256*PAGE)
    data[:11] = b"\xeb\x52\x90NTFS    "
    struct.pack_into("<HB", data, 11, PAGE, 1)
    struct.pack_into("<QQQb3xb", data, 40, 255, 4, 196, -10, -11)
    data[510:512] = b"\x55\xaa"
    names = {0: filename(0, 5, "$MFT"), 5: filename(5, 5, "."), 6: filename(6, 5, "$Bitmap"),
             11: filename(11, 5, "Other" if wrong_path else "$Extend"), 17: filename(17, 11, "$UsnJrnl")}
    if conflict:
        names[18] = filename(18, 11, "later")
    bits = sum(1 << n for n in names).to_bytes(8, "little")
    used = [0, *range(4, 52), 112, *range(120, 127), 196, 197]
    bitmap = sum(1 << n for n in used).to_bytes(32, "little")
    contents = bytes(480) + journal_chain(hole+480)
    if corrupt:
        contents += b"\x48\x00\x00\x00\x02"
    gap = hole//PAGE
    runs = b"\x04"+struct.pack("<I", gap)+bytes((17, 1, 112, 17, 7, 8, 0))
    stream = attr(128, name="$J", pairs=runs, blocks=gap+8, size=hole+len(contents), flags=0x8000)
    # Sparse nonresident attributes can carry the extra compressed-size field.
    stream[64:64] = struct.pack("<Q", 8*PAGE)
    struct.pack_into("<I", stream, 4, len(stream))
    struct.pack_into("<H", stream, 10, 72)
    struct.pack_into("<HH", stream, 32, 80, 0 if wrong_path else 4)
    attributes = {
        0: [attr(128, pairs=bytes((17, 48, 4, 0)), blocks=48, size=24*WIDTH), attr(176, bits)],
        5: [index([(n, names[n]) for n in (0, 6, 11)])],
        6: [attr(128, bitmap)],
        11: [index([(n, names[n]) for n in names if n > 11])],
        17: [attr(128, bytes(32), name="$Max"), stream],
        18: [attr(128, pairs=bytes((17, 1, 112, 0)), blocks=1, size=37)],
    }
    for n, name in names.items():
        at = 4*PAGE+n*WIDTH
        data[at:at+WIDTH] = pack_record(n, [name], attributes[n], folder=n in (5, 11))
    data[196*PAGE:198*PAGE] = data[4*PAGE:6*PAGE]
    data[112*PAGE:113*PAGE] = contents[:PAGE]
    data[120*PAGE:120*PAGE+len(contents)-PAGE] = contents[PAGE:]
    return bytes(data)


class RecordTests(unittest.TestCase):
    def parse(self, data):
        return usnjrnl.parse(io.BytesIO(data), len(data), lambda: None)

    def test_v3_references_reasons_and_utf16(self):
        raw = usn_record("课程𠀀.bin", 0x80008807, 122, major=3)
        summary, ((kind, data, offset),) = self.parse(bytes(24)+raw)
        self.assertFalse(summary["partial"])
        self.assertEqual((kind, offset, data["physical_offset"], data["logical_offset"]), ("usn_record", 24, 24, 24))
        self.assertEqual((data["major_version"], data["filename"], data["file_attributes"]), (3, "课程𠀀.bin", 32))
        self.assertEqual((data["file_ref"]["record"], data["file_ref"]["sequence"]), (17, 3))
        self.assertEqual((data["parent_ref"]["record"], data["parent_ref"]["sequence"]), (5, 6))
        self.assertEqual(data["file_ref"]["raw_hex"], raw[8:24].hex())
        self.assertEqual(data["parent_ref"]["raw_hex"], raw[24:40].hex())
        self.assertEqual(data["usn"], 122)
        self.assertEqual(data["reasons"], ["DATA_OVERWRITE", "DATA_EXTEND", "DATA_TRUNCATION",
                                           "SECURITY_CHANGE", "BASIC_INFO_CHANGE", "CLOSE"])
        self.assertEqual(data["timestamp_utc"], "2024-01-01T00:00:00.123456700Z")
        self.assertEqual(data["epoch"], "1704067200.1234567")

    def test_bad_fields_quarantine_whole_remainder_without_inventing_records(self):
        good = usn_record("valid", 0x100)
        for field, value in ((0, 8), (0, 65), (0, 4096), (4, 4), (56, 3), (56, 512),
                             (58, 12), (58, 61), (58, 78), (60, 0xdc00)):
            with self.subTest(field=field, value=value):
                bad = bytearray(good)
                struct.pack_into("<H", bad, field, value)
                data = (good+bad+good).ljust(4096, b"\0") + good
                summary, rows = self.parse(data)
                self.assertEqual([r[2] for r in rows], [0, 4096])
                issue, = summary["issues"]
                self.assertEqual((issue["offset"], issue["error_offset"]), (len(good), len(good)+field))
                self.assertEqual((issue["unread_start"], issue["unread_end"]), (len(good), 4096))

    def test_partial_header_truncated_filename_and_page_boundary(self):
        good = usn_record("one", 0x100)
        for length in (1, 5, 8, 20, 63, len(good)-1):
            summary, rows = self.parse(good+good[:length])
            self.assertEqual(len(rows), 1)
            issue, = summary["issues"]
            self.assertEqual((issue["offset"], issue["unread_end"]), (len(good), len(good)+length))
        summary, rows = self.parse(bytes(4096-32)+good)
        self.assertFalse(rows)
        self.assertEqual(summary["issues"][0]["unread_end"], 4096)

    def test_read_and_output_budget_stop_at_exact_offsets(self):
        chain = journal_chain()
        with patch.object(usnjrnl, "MAX_READ", 4096):
            summary, rows = self.parse(bytes(4096)+chain)
        self.assertFalse(rows)
        self.assertEqual(summary["next_offset"], 4096)
        with patch.object(usnjrnl, "MAX_OUTPUT", 1):
            summary, rows = self.parse(bytes(8)+chain)
        self.assertFalse(rows)
        self.assertEqual(summary["next_offset"], 8)
        self.assertEqual(summary["issues"][0]["unread_end"], 8+len(chain))
        with patch.object(usnjrnl, "MAX_RECORDS", 1):
            summary, rows = self.parse(chain)
        self.assertEqual(len(rows), 1)
        self.assertEqual(summary["next_offset"], len(usn_record("旧档.txt", 0x100)))

    def test_standalone_seek_data_and_fallback_never_expand_a_hole(self):
        good = usn_record("文件", 0x100, HOLE)
        reads = []

        class Stream:
            def seek(self, pos, whence=0):
                if whence == 0:
                    self.pos = pos
                    return pos
                return HOLE if whence == os.SEEK_DATA else HOLE+len(good)

            def read(self, size):
                reads.append((self.pos, size))
                return good

        with patch.object(os, "SEEK_DATA", 4, create=True), patch.object(os, "SEEK_HOLE", 3, create=True):
            summary, rows = usnjrnl.parse(Stream(), HOLE+len(good), lambda: None)
        self.assertEqual(reads, [(HOLE, len(good))])
        self.assertEqual((summary["sparse_bytes"], rows[0][2]), (HOLE, HOLE))
        summary, rows = self.parse(bytes(4096)+good)
        self.assertEqual((summary["sparse_bytes"], rows[0][2]), (0, 4096))

    def test_sparse_seek_no_reads_in_holes_and_zero_time(self):
        good = usn_record("核验", 0x100, ticks=0)
        reads = []
        def read(at, size):
            reads.append((at, size))
            return good
        summary, ((_, item, offset),) = usnjrnl.scan(
            read, [(None, HOLE), (13, len(good))], HOLE+len(good), lambda: None,
            locate=lambda at, n: dict(physical=at, length=n))
        self.assertEqual((summary["sparse_bytes"], reads), (HOLE, [(13, len(good))]))
        self.assertEqual((item["physical_offset"], offset), (13, HOLE))
        self.assertIsNone(item["epoch"])


class JournalTests(ImageCase):
    def test_standalone_chain_scoped_by_filename_and_exact_clock_jump(self):
        data = bytes(4096+24)+journal_chain(4096+24)
        first = self.file("$J", data)
        second = self.file("other/$UsnJrnl", data+b"\x20")
        self.file("other/ordinary.bin", data)
        self.submit()
        records = self.rows("analysis.search", kind="usn_record")
        self.assertEqual(len(records), 8)
        for path in (first, second):
            uri = self.uri(path)
            summary, = self.rows("analysis.search", kind="usnjrnl", uri=uri)
            self.assertEqual(summary["data"]["partial"], path == second)
            if path == second:
                self.assertEqual(summary["data"]["issues"][0]["offset"], len(data))
            items = [r for r in records if r["uri"] == uri]
            self.assertEqual([r["data"]["reasons"] for r in items],
                             [["FILE_CREATE"], ["RENAME_OLD_NAME"], ["RENAME_NEW_NAME"], ["FILE_DELETE", "CLOSE"]])
            ticks = self.rows("analysis.timeline", uri=uri)
            self.assertEqual([r["id"] for r in ticks], [r["id"] for r in items])
            self.assertEqual(ticks[0]["data"]["local"], "2024-01-01T08:00:00.1234567+08:00")
            for event in ticks:
                detail = json.loads(self.call("analysis.detail", id=event["id"])["text"])
                self.assertEqual(event["offset"], detail["data"]["usn"])
                self.assertEqual(event["offset"], detail["data"]["physical_offset"])
        self.submit()
        self.assertEqual(self.rows("analysis.search", kind="usn_record"), records)

    def test_sparse_fragmented_mft_index_provenance_and_replay(self):
        raw = journal_disk()
        disk = self.file("journal.img", raw)
        self.submit()
        job = self.scan(disk)
        self.assertFalse(job["partial"], self.items(job, "issues"))
        stream, = self.items(job, state="USN_STREAM")
        self.assertNotIn("sha256", stream)
        summary, = self.items(job, "history", state="USN_SUMMARY")
        self.assertEqual((summary["records"], summary["sparse_bytes"]), (4, HOLE))
        self.assertEqual(summary["read_bytes"], 480+len(journal_chain()))
        self.assertEqual(self.items(job, "history", state="USN_RUN")[0]["length"], HOLE)
        records = self.items(job, "history", state="USN_RECORD", entry=stream["entry"])
        self.assertEqual(len(records), 4)
        first = records[0]
        self.assertEqual((first["logical_offset"], first["physical_offset"]), (HOLE+480, 112*PAGE+480))
        self.assertEqual([s["physical"] for s in first["spans"]], [112*PAGE+480, 120*PAGE])
        reconstructed = b"".join(raw[s["physical"]:s["physical"]+s["length"]] for s in first["spans"])
        self.assertEqual(reconstructed, usn_record("旧档.txt", 0x100, HOLE+480))
        output, = self.items(job, "outputs")
        path = self.ws.resolve(output["uri"])
        self.assertEqual(output["status"], "USN_INDEX")
        self.assertEqual([json.loads(line) for line in path.read_bytes().splitlines()], records)
        proof = json.loads(path.with_name(path.name+".provenance.json").read_text())
        self.assertEqual(proof["details"]["logical_sha256"], sha(raw))
        self.assertEqual(proof["source"], self.uri(disk))
        timeline = self.rows("analysis.timeline", uri=output["uri"])
        self.assertEqual(len(timeline), 4)
        for n,event in enumerate(timeline):
            self.assertEqual(event["line"], n+1)
            self.assertEqual(json.loads(path.read_bytes()[event["offset"]:].splitlines()[0]), records[n])
        again = self.scan(disk, expected_sha256=sha(raw))
        self.assertEqual(self.items(again, "outputs")[0]["uri"], output["uri"])
        self.assertEqual(self.rows("analysis.timeline", track="computer"), timeline)

    def test_small_sparse_and_corruption_leave_extractable_verified_stream(self):
        disk = self.file("broken.img", journal_disk(hole=4096, corrupt=True))
        self.submit()
        job = self.scan(disk)
        self.assertTrue(job["partial"])
        stream, = self.items(job, path="$UsnJrnl:$J")
        self.assertEqual(stream["state"], "FILE")
        issue, = self.items(job, "issues")
        stop = 4096+480+len(journal_chain())
        self.assertEqual((issue["offset"], issue["unread_end"]), (stop, stop+5))
        self.assertEqual(len(self.items(job, "history", state="USN_RECORD")), 4)
        out, path, proof = self.output(job, entry=stream["entry"])
        self.assertEqual(path.read_bytes(), bytes(4096+480)+journal_chain(4096+480)+b"\x48\x00\x00\x00\x02")
        self.assertEqual(len(self.rows("analysis.timeline", track="computer")), 4)

    def test_wrong_parent_and_late_crosslink_never_publish(self):
        wrong = self.file("other.img", journal_disk(hole=4096, wrong_path=True))
        cross = self.file("overlap.img", journal_disk(conflict=True))
        self.submit()
        for path in (wrong, cross):
            job = self.scan(path)
            if path == wrong:
                self.assertEqual(self.items(job, path="$UsnJrnl:$J")[0]["state"], "FILE")
            self.assertEqual(self.items(job, "history", state="USN_RECORD"), [])
            self.assertEqual(self.items(job, "outputs"), [])
        self.assertEqual(self.rows("analysis.search", kind="usn_record"), [])

    def test_segment_membership_change_retires_index(self):
        raw = journal_disk()
        first = self.file("raw.001", raw[:112*PAGE+500])
        self.file("raw.002", raw[112*PAGE+500:])
        self.submit()
        job = self.scan(first, expected_bytes=len(raw))
        output, = self.items(job, "outputs")
        first_row = self.items(job, "history", state="USN_RECORD")[0]
        self.assertEqual([s["segment"] for s in first_row["spans"]], [1, 2, 2])
        extra = self.file("raw.003", bytes(512))
        self.call("case.import", path=str(extra), wait=True)
        self.assertEqual(self.rows("analysis.timeline", track="computer"), [])
        with self.assertRaises(Fault):
            self.ws.resolve(output["uri"])

    def test_segmented_compressed_image_uses_encoded_locator(self):
        parts = classic(journal_disk(), sectors=8)
        for i, part in enumerate(parts, 1):
            main = self.file(f"disk.E{i:02}", part)
        self.submit()
        job = self.scan(main)
        row = self.items(job, "history", state="USN_RECORD")[0]
        ref = row["spans"][0]
        self.assertEqual((ref["codec"], ref["within"]), ("zlib", 480))
        self.assertEqual(ref["physical"], row["physical_offset"])
        self.assertEqual(row["image_offset"], 112*PAGE+480)
        self.assertEqual(len(self.rows("analysis.search", kind="usn_record")), 4)

    def test_final_recheck_failure_never_publishes(self):
        disk = self.file("later.img", journal_disk())
        self.submit()
        verify = source.Sources.verify
        calls = []
        def fail_on_recheck(sources):
            calls.append(1)
            if len(calls) == 2:
                raise Fault("模拟复核失败")
            verify(sources)
        with patch.object(source.Sources, "verify", fail_on_recheck):
            job = self.call("disk.scan", uri=self.uri(disk), wait=True)
        self.assertEqual(job["state"], "FAILED")
        self.assertEqual(self.rows("analysis.search", kind="usn_record"), [])
        self.assertEqual(self.rows("analysis.timeline", track="computer"), [])
        with self.assertRaises(Fault):
            self.items(job, "history", state="USN_RECORD")
        self.assertFalse(self.ws.outputs(self.uri(disk)))

    def test_cancel_during_publication_rolls_back_and_resumes_once(self):
        disk = self.file("cancel.img", journal_disk())
        self.submit()
        publish = self.s.engine.index.publish

        def interrupt(*args, **kwargs):
            publish(*args, **kwargs)
            self.s.engine.cancel(next(iter(self.s.engine.cancel_flags)))

        with patch.object(self.s.engine.index, "publish", interrupt):
            job = self.call("disk.scan", uri=self.uri(disk), wait=True)
        self.assertEqual(job["state"], "CANCELLED")
        self.assertFalse(self.ws.outputs(self.uri(disk)))
        self.assertFalse(list(self.ws.derived.rglob("usn-records.jsonl*")))
        self.assertEqual(self.rows("analysis.timeline", track="computer"), [])
        resumed = self.call("job.resume", id=job["id"], wait=True)
        self.assertEqual((resumed["state"], resumed["cached"]), ("SUCCEEDED", 1))
        self.assertEqual(len(self.rows("analysis.timeline", track="computer")), 4)
        self.assertEqual(len(self.items(resumed, "outputs")), 1)
