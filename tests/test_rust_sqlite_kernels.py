"""Differential tests for the daemon libraries built by scripts/build_native.py --check."""
import ctypes
import io
import os
import random
import sqlite3
import struct
import tempfile
import unittest
from contextlib import closing, contextmanager
from itertools import combinations
from pathlib import Path
from unittest.mock import patch

from forendock import microtools
from forendock.mobile import pages, sqlite_wal
from forendock.native import sqlite_accel


WIDTH = 512
STRIDE = 24 + WIDTH


def _rechecksum(source, big):
    """Replace SQLite's randomized salts and recompute the entire chain in Python."""
    raw = bytearray(source)
    struct.pack_into(">I", raw, 0, 0x377f0682 + big)
    salts = (0x01234567, 0xfedcba98)
    struct.pack_into(">II", raw, 16, *salts)
    state = sqlite_wal.wal_checksum(raw[:24], big, backend="python")
    struct.pack_into(">II", raw, 24, *state)
    for pos in range(32, len(raw), STRIDE):
        struct.pack_into(">II", raw, pos + 8, *salts)
        data = raw[pos:pos + 8] + raw[pos + 24:pos + STRIDE]
        state = sqlite_wal.wal_checksum(data, big, *state, backend="python")
        struct.pack_into(">II", raw, pos + 16, *state)
    return raw


def _static_group(root):
    """Capture a real growing transaction spanning a batch boundary between two edits."""
    work = root / "writer.db"
    db = root / "messages.db"
    with closing(sqlite3.connect(work)) as writer:
        writer.executescript("""
            PRAGMA page_size=512;
            PRAGMA auto_vacuum=NONE;
            CREATE TABLE messages(id INTEGER PRIMARY KEY, body TEXT);
            PRAGMA journal_mode=WAL;
            PRAGMA wal_autocheckpoint=0;
        """)
        with writer:
            writer.execute("INSERT INTO messages VALUES(1, '初稿')")
        with writer:
            writer.executemany("INSERT INTO messages VALUES(?,?)",
                               ((n, f"正文 {n} " + "a" * 370) for n in range(2, 142)))
        with writer:
            writer.execute("UPDATE messages SET body='改稿' WHERE id=1")
        db.write_bytes(work.read_bytes())
        raw = work.with_name("writer.db-wal").read_bytes()
    return db, raw


def _result(operation, *args, **kwargs):
    result = operation(*args, **kwargs)
    # Each call owns a different private SQLite index. Compare every indexed row.
    for key in ("frames", "commits", "events", "snapshots", "windows"):
        if key in result:
            result[key] = list(result[key])
    return result


def _live_page(codec):
    page = bytearray(WIDTH)
    struct.pack_into(">BHHHB", page, 0, 13, 256, 0, 256, 0)
    struct.pack_into(">HH", page, 256, 0, WIDTH - 256)
    fragment = "中文 mixed 💬".encode(codec)
    page[73:73 + len(fragment)] = fragment
    # SQLite overwrote only the merged block's four-byte header. Two independent
    # cells survived, with a noncanonical two-byte encoding of rowid 1 between them.
    for pos, rowid, value in ((270, b"\xff" * 9, "第一段 text"), (330, b"\x80\x01", "invalid"),
                              (410, b"\x11", "第二段\t💬")):
        data = value.encode(codec)
        cell = bytes([len(data) + 2]) + rowid + bytes([2, 13 + 2 * len(data)]) + data
        page[pos:pos + len(cell)] = cell
    return bytes(page)


def _leaf(page, codec, backend=None, **limits):
    budget = pages._Budget(**limits)
    rows = list(pages.leaf_candidates(page, 2, WIDTH, "live", codec, budget=budget, backend=backend))
    return rows, budget


class KernelParity(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, FDOCK_SQLITE_BACKEND="auto"))

    def parity(self, operation, *args, **kwargs):
        expected = _result(operation, *args, backend="python", **kwargs)
        self.assertEqual(_result(operation, *args, backend="rust", **kwargs), expected)
        return expected

    def test_loaded_libraries_and_binary_crc64(self):
        self.assertIs(sqlite_accel.AVAILABLE, True)
        self.assertIsNotNone(sqlite_accel._LIB)
        self.assertIsNotNone(microtools._NATIVE_CRC)
        self.assertIs(microtools._NATIVE_CRC.argtypes[1], ctypes.POINTER(ctypes.c_ubyte))
        self.assertEqual(microtools.crc64(b"123456789"), 0x6c40df5f0b497347)
        self.assertEqual(microtools.crc64(b"", -1), 0xffffffffffffffff)
        seed = 0xfedcba9876543210
        for data in (b"", b"\0a\0\xff\0", bytes(range(256)) * 4096 + b"\0tail"):
            with patch.object(microtools, "_NATIVE_CRC", None):
                expected = microtools.crc64(data, seed)
            self.assertEqual(microtools.crc64(data, seed), expected)

    def test_wal_batches_and_sticky_failure(self):
        db, source = _static_group(self.root)
        wal = self.root / "messages.db-wal"
        self.assertGreater((len(source) - 32) // STRIDE, 129)
        for big in (False, True):
            valid = _rechecksum(source, big)
            salt = valid.copy()
            salt[32 + 127 * STRIDE + 12] ^= 1
            salt[32 + 128 * STRIDE + 16] ^= 1  # next batch cannot supersede the salt failure
            checksum = valid.copy()
            checksum[-STRIDE + 16] ^= 1
            sparse = valid.copy()
            after, = struct.unpack_from(">I", sparse, len(sparse) - STRIDE + 4)
            struct.pack_into(">I", sparse, len(sparse) - STRIDE + 4, after + 1)
            for raw, status, count in (
                    (valid, "verified", 3), (salt, "salt_reused_unverified", 1),
                    (checksum, "checksum_mismatch", 2), (valid[:-1], "partial_tail_truncated", 2),
                    (_rechecksum(sparse, big), "invalid_header", 2)):
                with self.subTest(big=big, status=status):
                    wal.write_bytes(raw)
                    info = self.parity(sqlite_wal.inspect_wal, db, wal)
                    self.assertEqual((info["big_endian"], info["wal_status"]), (big, status))
                    self.assertEqual(len(info["commits"]), count)
                    self.assertEqual(info["partial"], count < 3)
                    self.assertEqual(len(info["frames"]), (len(raw) - 32) // STRIDE)
                    last = info["commits"][-1]["commit_frame"]
                    self.assertFalse(any(row["verified_commit"] for row in info["frames"][last:]))
                    history = self.parity(sqlite_wal.replay_wal_history, db, wal)
                    self.assertEqual(history["frames"], info["frames"])
                    scan = self.parity(sqlite_wal.scan_sqlite_residuals, db, wal)
                    self.assertTrue(scan["candidates"])
                    if count == 3:
                        self.assertGreater(info["commits"][1]["commit_frame"], 128)
                        self.assertTrue(any(e["event"] == "updated" for e in history["events"]))
                    elif count == 1:
                        self.assertTrue(any(r.get("region") == "wal_frame_unverified"
                                            for r in scan["candidates"]))
                    self.assertEqual(wal.read_bytes(), raw)

    def test_live_freeblock_and_carving_budget(self):
        for codec in pages.ENCODINGS.values():
            page = _live_page(codec)
            for limits in ({}, {"carve": 8}, {"carve": 72}, {"fragments": 10}):
                with self.subTest(codec=codec, limits=limits):
                    expected = _leaf(page, codec, "python", **limits)
                    self.assertEqual(_leaf(page, codec, "rust", **limits), expected)
                    rows, budget = expected
                    if limits:
                        self.assertTrue(budget.partial)
                        continue
                    self.assertFalse(budget.partial)
                    records = [r for r in rows if "rowid" in r]
                    self.assertEqual([(r["page_offset"], r["rowid"], r["values"]) for r in records],
                                     [(270, "-1", ["第一段 text"]), (410, "17", ["第二段\t💬"])])
                    for row in records:
                        self.assertEqual(row["byte_ranges"], [row["byte_range"]])
                    fragment = next(r for r in rows if r.get("text") == "中文 mixed 💬")
                    start = WIDTH + 73
                    self.assertEqual(fragment["byte_range"], [start, start + len(fragment["text"].encode(codec))])

    def test_no_python_decodes_for_rejected_offsets(self):
        page = _live_page("utf-8")[:260] + b"\xff" * (WIDTH - 260)
        with patch.object(pages, "_cell", wraps=pages._cell) as decode:
            expected = _leaf(page, "utf-8", "python", fragments=0)
            self.assertEqual(decode.call_count, WIDTH - 260 - 3)
            decode.reset_mock()
            self.assertEqual(_leaf(page, "utf-8", "rust", fragments=0), expected)
            decode.assert_not_called()

    def test_large_page_schema_and_exact_values(self):
        page = bytearray(65536)
        struct.pack_into(">BHHHB", page, 0, 13, 65000, 0, 65000, 0)
        struct.pack_into(">HH", page, 65000, 0, len(page) - 65000)
        text = "高位偏移".encode("utf-16be")
        payload = bytes([5, 7, 16, 1, 13 + 2 * len(text)]) + struct.pack(">d", -0.0) + b"\x00\xff\x80" + text
        cell = bytes([len(payload), 127]) + payload
        page[-len(cell):] = cell
        schema = {2: ("payloads", [("real", "REAL"), ("raw", "BLOB"), ("n", "INT"), ("label", "TEXT")])}

        def read(mode):
            return list(pages.leaf_candidates(bytes(page), 2, 65536, "live", "utf-16be",
                                              schema=schema, backend=mode))

        rows = read("python")
        self.assertEqual(read("rust"), rows)
        row = next(item for item in rows if "rowid" in item)
        self.assertEqual(row["values"], ["-0.0", {"blob_bytes": 2, "hex": "00ff"}, -128, "高位偏移"])
        self.assertEqual(row["table_candidate"], "payloads")
        self.assertEqual(row["byte_range"], [131072 - len(cell), 131072])
        self.assertEqual(page[row["page_offset"]:], cell)

    def test_overlapping_headers_hit_speculative_work_limit(self):
        # Repeated canonical 16385 sizes force failed _decode attempts to spend
        # their full header allowance, even though no cell survives.
        page = bytearray(65536)
        struct.pack_into(">BHHHB", page, 0, 13, 128, 0, 128, 0)
        struct.pack_into(">HH", page, 128, 0, len(page) - 128)
        page[132:] = (b"\x81\x80\x01" * 21802)[:len(page) - 132]
        self.assertIsNone(sqlite_accel.probe_freeblock(page, 132, len(page), len(page), "utf-8", backend="rust"))
        expected = _leaf(page, "utf-8", "python", fragments=0)
        self.assertTrue(expected[1].partial)
        self.assertLess(expected[1].carve, 0)
        self.assertEqual(_leaf(page, "utf-8", "rust", fragments=0), expected)

    def test_unicode_offsets_and_invalid_sequences(self):
        for codec in pages.ENCODINGS.values():
            bad = b"\xc0\x80\xff" if codec == "utf-8" else "\ud800".encode(codec, "surrogatepass")
            for shift in ((0,) if codec == "utf-8" else (0, 1)):
                with self.subTest(codec=codec, shift=shift):
                    raw = bytes(shift) + "abc\x00A中💬文\t".encode(codec) + bad
                    raw += "tail\u2028next\x85last\ue000终点标记".encode(codec) + b"\xff"
                    expected = list(pages._runs(raw, codec, shift, backend="python"))
                    self.assertEqual(list(pages._runs(raw, codec, shift, backend="rust")), expected)
                    self.assertEqual([s for _, _, s in expected], ["A中💬文\t", "tail", "next", "last", "终点标记"])
                    for a, b, value in expected:
                        self.assertEqual(raw[a:b], value.encode(codec))

    def test_freelist_overflow_and_limited_scan(self):
        db = self.root / "free.db"
        with closing(sqlite3.connect(db)) as writer:
            writer.executescript("""
                PRAGMA page_size=1024;
                PRAGMA auto_vacuum=NONE;
                PRAGMA secure_delete=OFF;
                CREATE TABLE messages(id INTEGER PRIMARY KEY, body TEXT);
            """)
            with writer:
                writer.executemany("INSERT INTO messages VALUES(?,?)",
                                   ((n, "证" * 960 + f" row {n}") for n in range(1, 20)))
            with writer:
                writer.execute("DELETE FROM messages WHERE id < 19")
        scan = self.parity(sqlite_wal.scan_sqlite_residuals, db)
        row = next(r for r in scan["candidates"] if len(r.get("overflow_pages", [])) >= 2)
        self.assertEqual(row["region"], "freelist")
        self.assertEqual(row["byte_range"], row["byte_ranges"][0])
        self.assertEqual([a // 1024 + 1 for a, _ in row["byte_ranges"][1:]], row["overflow_pages"])
        limited = self.parity(sqlite_wal.scan_sqlite_residuals, db, max_pages=2, max_rows=1)
        self.assertTrue(limited["partial"])

    def test_auto_fallback(self):
        db, source = _static_group(self.root)
        wal = self.root / "messages.db-wal"
        wal.write_bytes(source)
        page = _live_page("utf-8")
        info = _result(sqlite_wal.inspect_wal, db, wal, backend="python")
        leaf = _leaf(page, "utf-8", "python")
        with patch.multiple(sqlite_accel, AVAILABLE=False, _LIB=None):
            self.assertEqual(_result(sqlite_wal.inspect_wal, db, wal), info)
            self.assertEqual(_leaf(page, "utf-8"), leaf)
            with self.assertRaises(RuntimeError):
                sqlite_wal.inspect_wal(db, wal, backend="rust")
            with self.assertRaises(RuntimeError):
                _leaf(page, "utf-8", "rust")
        with patch.object(sqlite_accel, "wal_scan_batch", return_value=None) as scan, \
                patch.object(sqlite_accel, "probe_freeblock", return_value=None) as probe, \
                patch.object(sqlite_accel, "printable_runs", return_value=None) as runs:
            self.assertEqual(_result(sqlite_wal.inspect_wal, db, wal), info)
            self.assertEqual(_leaf(page, "utf-8"), leaf)
            for kernel in (scan, probe, runs):
                kernel.assert_called()

    def test_selftest_and_forced_backend(self):
        with patch.object(sqlite_accel, "_checksum", return_value=(0, 0)) as corrupt:
            self.assertIsNone(sqlite_accel._load())
            corrupt.assert_called_once()
        with patch.object(ctypes, "CDLL", side_effect=OSError("missing")):
            self.assertIsNone(sqlite_accel._load())
        data = memoryview(bytearray(range(16)))
        expected = sqlite_wal.wal_checksum(data, True, backend="python")
        with patch.dict(os.environ, FDOCK_SQLITE_BACKEND="python"), \
                patch.object(sqlite_accel._LIB, "fd_wal_checksum", return_value=-127) as fail:
            self.assertEqual(sqlite_wal.wal_checksum(data, True), expected)
            fail.assert_not_called()
            self.assertEqual(sqlite_wal.wal_checksum(data, True, backend="auto"), expected)
            fail.assert_called_once()
            with self.assertRaises(RuntimeError):
                sqlite_wal.wal_checksum(data, True, backend="rust")

    def test_cancellation_and_failure_after_first_batch(self):
        db, source = _static_group(self.root)
        raw = _rechecksum(source, False)
        wal = self.root / "messages.db-wal"
        wal.write_bytes(raw)
        expected = _result(sqlite_wal.inspect_wal, db, wal, backend="python")
        split = 32 + sqlite_accel.BATCH_FRAMES * STRIDE
        self.assertTrue(split < len(raw) <= 2 * split - 32)
        stream = io.BytesIO(raw)
        positions = []

        def check():
            positions.append(stream.tell())
            if len(positions) == 2:
                raise InterruptedError

        with self.assertRaises(InterruptedError):
            sqlite_wal._wal(stream, WIDTH, db.stat().st_size, check, backend="rust")
        self.assertEqual(positions, [32, split])
        native = sqlite_accel._LIB.fd_wal_scan_batch
        lengths = []

        def fail_second(*args):
            lengths.append(args[1])
            return native(*args) if len(lengths) == 1 else -127

        with patch.object(sqlite_accel._LIB, "fd_wal_scan_batch", side_effect=fail_second):
            self.assertEqual(_result(sqlite_wal.inspect_wal, db, wal), expected)
        self.assertEqual(lengths, [split - 32, len(raw) - split])


def _buffer(raw):
    return (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)


class FfiBoundaries(unittest.TestCase):
    def setUp(self):
        self.lib = sqlite_accel._LIB
        self.assertIsNotNone(self.lib)

    @contextmanager
    def guarded(self, kind, capacity):
        """Keep one untouched element on either side, including for zero capacity."""
        width = ctypes.sizeof(kind)
        storage = (kind * (capacity + 2))()
        ctypes.memset(storage, 0xa5, ctypes.sizeof(storage))
        yield ctypes.cast(ctypes.byref(storage, width), ctypes.POINTER(kind))
        raw = bytes(storage)
        self.assertEqual(raw[:width] + raw[-width:], b"\xa5" * (width * 2))

    def arrays(self):
        # Every vector yields exactly two output entries with sufficient capacity.
        frames = _buffer(bytes(2 * STRIDE))
        yield self.lib.fd_wal_scan_batch, (frames, len(frames), WIDTH, 0, 0, 0, 0, 0), sqlite_accel.FrameMeta
        text = _buffer(b"first text\0second text")
        yield self.lib.fd_sqlite_printable_runs, (text, len(text), 1, 0), sqlite_accel.TextRange
        cells = b"\x06\x01\x02\x15ABCD" * 2
        page = _buffer(bytes(WIDTH - len(cells)) + cells)
        costs = (ctypes.c_uint32 * (len(cells) + 1))()
        probe = (page, WIDTH, WIDTH - len(cells), WIDTH, WIDTH, 1, costs, len(costs))
        yield self.lib.fd_sqlite_probe_freeblock, probe, ctypes.c_uint16

    def calls(self):
        block = _buffer(bytes(range(16)))
        s0, s1 = ctypes.pointer(ctypes.c_uint32()), ctypes.pointer(ctypes.c_uint32())
        yield self.lib.fd_wal_checksum, (block, len(block), 0, 1, 2, s0, s1), (5, 6)
        for fn, args, kind in self.arrays():
            indices = (6, 8, 10) if fn == self.lib.fd_sqlite_probe_freeblock else (len(args), len(args) + 2)
            yield fn, (*args, (kind * 2)(), 2, ctypes.pointer(ctypes.c_size_t())), indices

    def test_null_alignment_and_overlapping_spans(self):
        scratch = (ctypes.c_ubyte * 2048)()
        for fn, args, outputs in self.calls():
            with self.subTest(symbol=fn.__name__):
                self.assertEqual(fn(*args), 0)
                for i in (0, *outputs):
                    bad = list(args)
                    bad[i] = None
                    self.assertEqual(fn(*bad), -1)
                    if i == 0:
                        bad[1] = 0
                        self.assertEqual(fn(*bad), -1)
                        continue
                    bad[i] = ctypes.cast(ctypes.byref(scratch, 1), fn.argtypes[i])
                    self.assertEqual(fn(*bad), -1)
                    # Aligned partial overlap, with unequal starting addresses.
                    bad[0] = scratch
                    bad[i] = ctypes.cast(ctypes.byref(scratch, 8), fn.argtypes[i])
                    self.assertEqual(fn(*bad), -1)
                for i, j in combinations(outputs, 2):
                    bad = list(args)
                    bad[i] = ctypes.cast(scratch, fn.argtypes[i])
                    bad[j] = ctypes.cast(scratch, fn.argtypes[j])
                    self.assertEqual(fn(*bad), -1)

    def test_lengths_and_parameters(self):
        # Supply an actual allocation even when the advertised size must be rejected.
        size = (64 * 1024**2 // STRIDE + 1) * STRIDE
        oversized = (ctypes.c_ubyte * size)()
        for fn, args, _ in self.calls():
            with self.subTest(symbol=fn.__name__):
                empty_status = -4 if fn == self.lib.fd_sqlite_probe_freeblock else 0
                self.assertEqual(fn(args[0], 0, *args[2:]), empty_status)
                self.assertEqual(fn(oversized, size, *args[2:]), -2)
                if fn in (self.lib.fd_wal_checksum, self.lib.fd_wal_scan_batch):
                    self.assertEqual(fn(args[0], args[1] - 1, *args[2:]), -2)
                else:
                    self.assertEqual(fn(oversized, 65537, *args[2:]), -4)
                if fn == self.lib.fd_wal_scan_batch:
                    for width in (0, 777, 131072):
                        self.assertEqual(fn(*args[:2], width, *args[3:]), -4)
                if fn == self.lib.fd_sqlite_probe_freeblock:
                    for a, b, usable, codec in ((3, 2, WIDTH, 1), (0, 513, WIDTH, 2),
                                                (0, 100, 479, 1), (0, 100, WIDTH, 4)):
                        self.assertEqual(fn(*args[:2], a, b, usable, codec, *args[6:]), -4)
                    with self.guarded(ctypes.c_uint32, 1) as costs:
                        self.assertEqual(fn(*args[:6], costs, 1, *args[8:]), -3)
                        self.assertEqual(args[-1][0], 0)
                if fn == self.lib.fd_sqlite_printable_runs:
                    for codec, shift in ((0, 0), (4, 0), (1, 1), (2, 2)):
                        self.assertEqual(fn(*args[:2], codec, shift, *args[4:]), -4)

    def test_capacity_and_required_count(self):
        for fn, args, kind in self.arrays():
            for cap in (0, 1, 2):
                with self.subTest(symbol=fn.__name__, capacity=cap), self.guarded(kind, cap) as out:
                    count = ctypes.c_size_t()
                    self.assertEqual(fn(*args, out, cap, ctypes.byref(count)), -3 if cap < 2 else 0)
                    self.assertEqual(count.value, 2)

    def test_seeded_noise_and_mutations(self):
        rng = random.Random(0x5a17)
        for i in range(513):
            encoding = i % 3 + 1
            codec = pages.ENCODINGS[encoding]
            if i == 0:
                raw = b"\xff" * WIDTH
            elif i % 2:
                raw = rng.randbytes(WIDTH)
            else:
                page = bytearray(_live_page(codec))
                for _ in range(1 + i % 19):
                    page[rng.randrange(260, WIDTH)] ^= rng.randrange(1, 256)
                raw = bytes(page)
            data = _buffer(raw)
            frame = _buffer(rng.randbytes(24) + raw)
            count = ctypes.c_size_t()
            length = ctypes.byref(count)
            with self.subTest(sample=i), self.guarded(sqlite_accel.FrameMeta, 1) as meta, \
                    self.guarded(sqlite_accel.TextRange, WIDTH) as spans, \
                    self.guarded(ctypes.c_uint16, WIDTH) as offsets, \
                    self.guarded(ctypes.c_uint32, WIDTH + 1) as costs:
                a, b = ctypes.c_uint32(), ctypes.c_uint32()
                self.assertEqual(self.lib.fd_wal_checksum(data, WIDTH, i & 1, 1, 2,
                                                          ctypes.byref(a), ctypes.byref(b)), 0)
                self.assertEqual((a.value, b.value), sqlite_wal.wal_checksum(raw, i & 1, 1, 2, backend="python"))
                self.assertEqual(self.lib.fd_wal_scan_batch(frame, STRIDE, WIDTH, i & 1, 0, 0, 1, 2,
                                                            meta, 1, length), 0)
                self.assertEqual(count.value, 1)
                self.assertEqual((meta[0].pgno, meta[0].db_size_after), struct.unpack_from(">II", frame))
                stop = WIDTH if i == 0 else rng.randrange(WIDTH + 1)
                shift = 0 if encoding == 1 else i & 1
                self.assertEqual(self.lib.fd_sqlite_printable_runs(data, stop, encoding, shift,
                                                                    spans, WIDTH, length), 0)
                self.assertLessEqual(count.value, WIDTH)
                self.assertTrue(all(shift <= r.start < r.end <= stop for r in spans[:count.value]))
                self.assertEqual(list(pages._runs(raw[:stop], codec, shift, backend="rust")),
                                 list(pages._runs(raw[:stop], codec, shift, backend="python")))
                self.assertEqual(self.lib.fd_sqlite_probe_freeblock(data, WIDTH, 0, WIDTH, WIDTH, encoding,
                                                                    costs, WIDTH + 1, offsets, WIDTH, length), 0)
                self.assertLessEqual(count.value, WIDTH)
                self.assertTrue(all(pos < WIDTH for pos in offsets[:count.value]))
                self.assertEqual(bytes(data), raw)
                self.assertEqual(_leaf(raw, codec, "rust"), _leaf(raw, codec, "python"))
