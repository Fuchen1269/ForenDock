"""Independent Android sparse v1 vectors and case-level logical disk receipts."""
from __future__ import annotations

import struct
import zlib
from unittest.mock import patch

from forendock.disk import source
from forendock.native.headers import identify
from forendock.protocol import Fault
from scripts.fixture_disks import REPORT, TITLE, fat_image
from scripts.gen_fixtures import android_sparse
from tests.image_cases import ImageCase, sha
from tests.test_ext import BODY, volume

BLOCK = 4096
RAW, FILL, HOLE, CRC = 0xCAC1, 0xCAC2, 0xCAC3, 0xCAC4


def chunk(kind, blocks, body=b"", width=12):
    return struct.pack("<HHII", kind, 0, blocks, width + len(body)).ljust(width, b"C") + body


def sparse(blocks, parts, checksum=0, width=12, start=28):
    head = struct.pack("<I4H4I", 0xed26ff3a, 1, 2, start, width, BLOCK, blocks, len(parts), checksum)
    return head.ljust(start, b"H") + b"".join(parts)


class AndroidSparseTests(ImageCase):
    def test_all_chunk_types_extended_headers_ext4_and_logical_ranges(self):
        # Fill otherwise free blocks after the final allocated ext4 block.
        prefix = volume()[:10*BLOCK]
        word = b"\x13\x27\xaf\xe0"
        logical = prefix + word * (2*BLOCK//4) + bytes(20*BLOCK)
        first, last = zlib.crc32(prefix), zlib.crc32(logical)
        data = sparse(32, [
            chunk(RAW, 10, prefix, 16), chunk(CRC, 0, struct.pack("<I", first), 16),
            chunk(FILL, 2, word, 16), chunk(HOLE, 20, width=16),
            chunk(CRC, 0, struct.pack("<I", last), 16)
        ], last, width=16, start=36)
        path = self.file("userdata.img", data)
        self.submit()
        uri = self.uri(path)
        plan = self.call("disk.plan", uri=uri)
        self.assertEqual((plan["mode"], plan["verified"], plan["physical_bytes"]),
                         ("android_sparse", False, len(data)))
        fact, = self.call("analysis.search", kind="disk", uri=uri)["items"]
        self.assertEqual(fact["data"]["capacity"], len(logical))
        job = self.scan(path, expected_sha256=sha(logical), expected_bytes=len(logical))
        self.assertEqual((job["format"], job["partial"], job["value"]), ("Android Sparse", False, sha(logical)))
        summary, = self.items(job, "summary")
        self.assertEqual(summary["chunk_counts"], {"RAW": 1, "FILL": 1, "DONT_CARE": 1, "CRC32": 2})
        self.assertEqual((summary["logical_crc32"], summary["verified_crc32_chunks"]), (last, 2))
        self.assertEqual([(r["declared"], r["logical_end"]) for r in summary["crc32_chunks"]],
                         [(first, len(prefix)), (last, len(logical))])
        self.assertEqual(self.items(job, "volumes")[0]["format"], "ext4")
        entry, = self.items(job, path="资料/readme.dat")
        self.assertEqual(entry["sha256"], sha(BODY))
        _, member, proof = self.output(job, entry=entry["entry"], expected_sha256=sha(BODY))
        self.assertEqual(member.read_bytes(), BODY)
        self.assertEqual(proof["segments"][0]["sha256"], sha(data))
        loc = proof["physical_mapping"]["head"][0]
        self.assertEqual((loc["chunk_type"], loc["physical"] - loc["logical"]), ("RAW", 36+16))
        _, result, proof = self.output(job, offset=len(prefix)-17, length=2*BLOCK+47)
        self.assertEqual(result.read_bytes(), logical[len(prefix)-17:12*BLOCK+30])
        raw, fill, hole = proof["physical_mapping"]["head"]
        self.assertEqual([raw["codec"], fill["codec"], hole["codec"]], ["raw", "fill", "zero"])
        self.assertEqual(data[fill["physical"]:fill["physical"]+fill["stored_bytes"]], word)
        self.assertIsNone(hole["physical"])
        for delta in (1, 2, 3):
            start = len(prefix)+delta
            _, selected, proof = self.output(job, offset=start, length=59)
            self.assertEqual(selected.read_bytes(), logical[start:start+59])
            self.assertEqual(proof["physical_mapping"]["head"][0]["inner"], delta)

    def test_gpt_fat_container_hash_is_distinct_from_logical_digest(self):
        raw = fat_image(gpt=True)
        image = android_sparse(raw)
        path = self.file("opaque", image)
        self.submit()
        invalid = self.call("disk.scan", uri=self.uri(path), expected_sha256=sha(image), wait=True)
        self.assertEqual(invalid["state"], "FAILED")
        job = self.scan(path, expected_sha256=sha(raw))
        self.assertEqual(self.items(job, "summary")[0]["scheme"], "GPT")
        self.assertEqual(self.items(job, "volumes")[0]["format"], "FAT16")
        row, = self.items(job, path=TITLE)
        self.assertEqual(self.output(job, entry=row["entry"])[1].read_bytes(), REPORT)

    def test_crc_at_each_checkpoint_and_header_failure_publish_nothing(self):
        raw = volume()
        prefix = raw[:BLOCK]
        first = struct.pack("<I", zlib.crc32(prefix))
        last = struct.pack("<I", zlib.crc32(raw))
        data = sparse(32, [chunk(RAW, 1, prefix), chunk(CRC, 0, first), chunk(CRC, 0, first),
                           chunk(RAW, 31, raw[BLOCK:]), chunk(CRC, 0, last)], zlib.crc32(raw))
        # Equal logical endpoints cannot mask a corrupted preceding declaration.
        variants = []
        for pos in (24, 28+12+BLOCK+12, len(data)-1):
            bad = bytearray(data)
            bad[pos] ^= 1
            variants.append(self.file(f"bad-{pos}.img", bad))
        self.submit()
        for path in variants:
            with self.subTest(path=path.name):
                job = self.call("disk.scan", uri=self.uri(path), wait=True)
                self.assertEqual((job["state"], job["verified"]), ("FAILED", False))
                self.assertIn("CRC32", job["error"])
                with self.assertRaises(Fault):
                    self.items(job, "summary")
                with self.assertRaises(Fault):
                    self.call("disk.materialize", id=job["id"], offset=0, length=10)

    def test_reject_inconsistent_geometry_chunk_totals_and_truncations(self):
        base = sparse(1, [chunk(FILL, 1, b"abcd")])
        vectors = [base[:4], base[:-1], base + b"tail", sparse(1, [chunk(0xCAFF, 1)]),
                   sparse(1, [chunk(HOLE, 1, b"x")]), sparse(1, [chunk(RAW, 1, bytes(42))]),
                   sparse(1, [chunk(FILL, 1, b"123")]), sparse(1, [chunk(HOLE, 0)]),
                   sparse(1, [chunk(CRC, 1, bytes(4))]), sparse(1, [chunk(CRC, 0, b"xx")]),
                   sparse(1, [chunk(HOLE, 2)]), sparse(2, [chunk(HOLE, 1)]),
                   sparse(1, [chunk(CRC, 0, bytes(4))]*4097+[chunk(HOLE, 1)])]
        for offset, fmt, value in ((4, "H", 2), (8, "H", 27), (10, "H", 11), (12, "I", 0),
                                   (12, "I", 4097), (12, "I", 2**21), (16, "I", 0),
                                   (20, "I", 0), (20, "I", 2**32-1), (36, "I", 2**32-1)):
            bad = bytearray(base)
            struct.pack_into("<"+fmt, bad, offset, value)
            vectors.append(bad)
        paths = [self.file(f"bad-{i}.img", data) for i, data in enumerate(vectors)]
        self.submit(warnings=None)
        for path in paths:
            with self.subTest(path=path.name):
                job = self.call("disk.scan", uri=self.uri(path), wait=True)
                self.assertEqual((job["state"], job["verified"]), ("FAILED", False))
                self.assertIn("Android Sparse", job["error"])

    def test_sparse_hole_uses_no_payload_or_unbounded_read(self):
        blocks = 1 << 28
        path = self.file("terabyte.img", sparse(blocks, [chunk(HOLE, blocks)]))
        self.submit()
        uri = self.uri(path)
        job = self.call("disk.scan", uri=uri, wait=True)
        self.assertEqual(job["state"], "FAILED")
        self.assertIn("逻辑总长度", job["error"])
        spec = dict(source.describe(self.ws, uri), expected_bytes=blocks*BLOCK)
        with source.open_image(self.ws, spec, lambda: None) as image:
            self.assertEqual((image.size, image.meta["mapped_runs"]), (1 << 40, 1))
            with patch.object(image.source, "read", side_effect=AssertionError("unexpected payload read")):
                self.assertEqual(image.at(image.size-13, 13), bytes(13))
                self.assertIsNone(image.locate(12, 30)["physical"])
                with self.assertRaises(Fault):
                    image.at(0, source.LIMIT+1)

    def test_signature_precedes_embedded_headers_and_zero_checksum_is_optional(self):
        raw = bytearray(BLOCK)
        raw[217:222] = b"ustar"
        data = sparse(1, [chunk(RAW, 1, raw)])
        self.assertEqual(identify(data).kind, "android_sparse")
        self.assertNotEqual(identify(data[:4][::-1]+data[4:]).kind, "android_sparse")
        path = self.file("no-checksum", data)
        self.submit()
        scan = self.scan(path, expected_sha256=sha(raw))
        summary, = self.items(scan, "summary")
        self.assertEqual((summary["image_checksum"], summary["crc32_chunks"]), (0, []))
