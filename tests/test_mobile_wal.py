"""Synthetic static SQLite file groups. No SQLite writer ever sees the evidence pair."""
import io
import json
import random
import sqlite3
import struct
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import DEFAULT, patch

from forendock.dependencies import AnalysisGraph
from forendock.mobile.context import classify_source
from forendock.mobile.history import History
from forendock.mobile.pages import record, residuals
from forendock.mobile.sqlite_wal import (inspect_wal, materialize_wal_snapshot, replay_wal_history,
                                           scan_sqlite_residuals, wal_checksum)
from forendock.mobile.store import MobileStore
from forendock.native.database import schema
from forendock.protocol import BUDGET, Fault, encode
from forendock.service import Service
from forendock.workspace import CaseWorkspace, digest, fingerprint, reader

TEXT = "password=Admin@123 token=tok_999 口令: 8888"


def read(path):
    with reader(path) as stream:
        return stream.read()


def rechecksum(data, big):
    """Transcode the captured WAL without changing its page bytes or frame boundaries."""
    raw = bytearray(data)
    struct.pack_into(">I", raw, 0, 0x377f0683 if big else 0x377f0682)
    pair = wal_checksum(raw[:24], big)
    struct.pack_into(">II", raw, 24, *pair)
    width = struct.unpack_from(">I", raw, 8)[0]
    for pos in range(32, len(raw), 24 + width):
        pair = wal_checksum(raw[pos:pos+8] + raw[pos+24:pos+24+width], big, *pair)
        struct.pack_into(">II", raw, pos+16, *pair)
    return raw


class WalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.source = self.root / "mobile"
        self.source.mkdir()
        self.db = self.source / "chat.sqlite"
        self.wal = self.source / "chat.sqlite-wal"
        work = self.root / "writer.db"
        with closing(sqlite3.connect(work)) as db:
            db.execute("PRAGMA page_size=1024")
            db.execute("CREATE TABLE messages(mid INTEGER PRIMARY KEY, body TEXT, token TEXT)")
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
            db.execute("PRAGMA wal_autocheckpoint=0")
            with db:
                db.executemany("INSERT INTO messages VALUES(?,?,?)", [(403, TEXT, None), (408, "原文", "001")])
            with db:
                db.execute("UPDATE messages SET body='改稿' WHERE mid=408")
            with db:
                db.execute("DELETE FROM messages WHERE mid=403")
                db.execute("INSERT INTO messages VALUES(407, '新消息', '')")
            self.db.write_bytes(read(work))
            self.raw = read(work.with_name("writer.db-wal"))
            self.wal.write_bytes(self.raw)

    def stamps(self):
        return [(fingerprint(p.lstat()), digest(p)) for p in (self.db, self.wal)]

    def test_checksums_and_commit_boundaries(self):
        self.assertEqual(wal_checksum(bytes(range(16)), False), (403968012, 824845084))
        self.assertEqual(wal_checksum(bytes(range(16)), True), (202380312, 472066609))
        for big in (False, True):
            self.wal.write_bytes(rechecksum(self.raw, big))
            result = inspect_wal(self.db, self.wal)
            self.assertEqual(result["wal_status"], "verified")
            self.assertEqual(result["big_endian"], big)
            self.assertEqual([c["commit_frame"] for c in result["commits"]], [1, 2, 3])
            self.assertEqual([f["commit_index"] for f in result["frames"]], [1, 2, 3])
            self.assertTrue(all(f["verified_commit"] for f in result["frames"]))
            self.assertEqual([c["db_size_after_commit"] for c in result["commits"]], [2]*3)

    def test_history_snapshots_and_verbatim_deleted_row(self):
        before = self.stamps()
        history = replay_wal_history(self.db, self.wal)
        self.assertFalse(history["partial"])
        self.assertEqual([s["tables"]["messages"]["row_count"] for s in history["snapshots"]], [0, 2, 2, 2])
        events = history["events"]
        self.assertEqual([e["key"]["mid"] for e in events if e["event"] == "inserted"], [403, 408, 407])
        edit, = [r for r in events if r["event"] == "updated"]
        self.assertEqual((edit["commit_index"], edit["key"]), (2, {"mid": 408}))
        self.assertEqual(edit["diff"], {"body": {"before": "原文", "after": "改稿"}})
        deleted, = [r for r in events if r["event"] == "deleted_in_later_commit"]
        self.assertEqual(deleted["visible_commits"], [1, 2])
        self.assertEqual((deleted["last_seen_commit"], deleted["first_missing_commit"]), (2, 3))
        self.assertIs(deleted["missing_in_final"], True)
        self.assertEqual(deleted["row"], {"mid": 403, "body": TEXT, "token": None})
        candidate, = scan_sqlite_residuals(self.db, self.wal, max_rows=1)["candidates"]
        self.assertEqual(candidate["tier"], "committed_wal_history")
        self.assertEqual(candidate["confidence"], "verified_wal_commit")
        self.assertEqual(candidate["row"], deleted["row"])
        for index, expected in ((0, []), (1, [(403, TEXT), (408, "原文")]),
                                (2, [(403, TEXT), (408, "改稿")]), (None, [(407, "新消息"), (408, "改稿")])):
            with materialize_wal_snapshot(self.db, self.wal, index) as db:
                rows = db.execute("SELECT mid,body FROM messages ORDER BY mid").fetchall()
                self.assertEqual(rows, expected)
                self.assertEqual(db.execute("PRAGMA trusted_schema").fetchone(), (0,))
                self.assertEqual(db.execute("PRAGMA query_only").fetchone(), (1,))
                with self.assertRaises(sqlite3.OperationalError):
                    db.execute("DELETE FROM messages")
        self.assertEqual(before, self.stamps())
        self.assertEqual(set(self.source.iterdir()), {self.db, self.wal})
        with self.assertRaises(Fault):
            schema(self.db)

    def test_degradations_never_resume_past_first_bad_frame(self):
        second = 32 + 24 + 1024
        for pos, status, count in ((second+16, "checksum_mismatch", 1),
                                   (second+8, "salt_reused_unverified", 1),
                                   (second+12, "salt_reused_unverified", 1),
                                   (0, "invalid_header", 0), (4, "invalid_header", 0),
                                   (24, "checksum_mismatch", 0)):
            with self.subTest(offset=pos):
                bad = bytearray(self.raw)
                bad[pos] ^= 1
                self.wal.write_bytes(bad)
                history = replay_wal_history(self.db, self.wal)
                self.assertEqual(history["wal_status"], status)
                self.assertTrue(history["partial"])
                self.assertEqual(len(history["commits"]), count)
                self.assertFalse(any(f["verified_commit"] for f in history["frames"][count:]))
                self.assertFalse(any(e["commit_index"] > count for e in history["events"]))
                with self.assertRaises(Fault), materialize_wal_snapshot(self.db, self.wal, count+1):
                    pass
        self.wal.write_bytes(self.raw[:-1])
        history = replay_wal_history(self.db, self.wal)
        self.assertEqual((history["wal_status"], len(history["commits"])), ("partial_tail_truncated", 2))
        self.assertFalse(any(e["event"] == "deleted_in_later_commit" for e in history["events"]))
        # A zero commit marker makes this frame pending, even though its checksum passes.
        pending = bytearray(self.raw)
        struct.pack_into(">I", pending, second + 4, 0)
        self.wal.write_bytes(rechecksum(pending, True))
        info = inspect_wal(self.db, self.wal)
        self.assertEqual([f["commit_index"] for f in info["frames"]], [1, 2, 2])
        self.assertEqual(info["commits"][-1]["first_frame"], 2)
        self.wal.write_bytes(read(self.wal)[:-1])
        info = inspect_wal(self.db, self.wal)
        self.assertFalse(info["frames"][1]["verified_commit"])
        self.assertEqual(len(info["commits"]), 1)
        rows = scan_sqlite_residuals(self.db, self.wal)["candidates"]
        candidates = [r for r in rows if r["region"] == "wal_frame_unverified"]
        self.assertTrue(candidates)
        self.assertTrue(all(r["confidence"] == "wal_unverified_candidate"
                            and not r["verified_commit"] for r in candidates))

    def test_mismatched_or_orphan_wal_and_empty_base(self):
        other = self.root / "other.db"
        with closing(sqlite3.connect(other)) as db:
            db.executescript("PRAGMA page_size=4096; CREATE TABLE test(id);")
        for path, status in ((other, "page_size_mismatch"), (None, "orphan_wal"),
                             (self.root/"missing", "orphan_wal")):
            history = replay_wal_history(path, self.wal)
            self.assertEqual(history["wal_status"], status)
            self.assertFalse(history["verified_commit"])
            self.assertFalse(any(f["verified_commit"] for f in history["frames"]))
            self.assertEqual(history["events"], [])
        self.wal.write_bytes(b"")
        for wal in (None, self.wal):
            history = replay_wal_history(self.db, wal)
            self.assertEqual(history["wal_status"], "empty_wal")
            self.assertEqual(len(history["snapshots"]), 1)
            self.assertEqual(history["events"], [])

    def test_real_restart_leaves_old_salts_outside_the_new_prefix(self):
        path = self.root / "restart.db"
        with closing(sqlite3.connect(path)) as writer:
            writer.executescript("""
                PRAGMA page_size=1024;
                CREATE TABLE t(id INTEGER PRIMARY KEY, body TEXT);
                PRAGMA journal_mode=WAL;
                PRAGMA wal_autocheckpoint=0;
                INSERT INTO t VALUES (1, 'one');
                INSERT INTO t VALUES (2, 'two');
                INSERT INTO t VALUES (3, 'three');
            """)
            self.assertEqual(writer.execute("PRAGMA wal_checkpoint(RESTART)").fetchone(), (0, 3, 3))
            writer.execute("INSERT INTO t VALUES (4, 'four')")
            writer.commit()
            self.db.write_bytes(read(path))
            self.wal.write_bytes(read(self.root / "restart.db-wal"))
        history = replay_wal_history(self.db, self.wal)
        self.assertEqual(history["wal_status"], "salt_reused_unverified")
        self.assertEqual([f["verified_commit"] for f in history["frames"]], [True, False, False])
        event, = history["events"]
        self.assertEqual((event["event"], event["row"]), ("inserted", {"id": 4, "body": "four"}))
        with materialize_wal_snapshot(self.db, self.wal) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM t").fetchone(), (4,))

    def test_multiple_frames_growth_truncation_and_original_field_names(self):
        path = self.root / "growth.db"
        with closing(sqlite3.connect(path)) as writer:
            writer.executescript("""
                PRAGMA page_size=1024;
                PRAGMA auto_vacuum=FULL;
                CREATE TABLE auth(key INTEGER PRIMARY KEY, password TEXT);
                PRAGMA journal_mode=WAL;
                PRAGMA wal_autocheckpoint=0;
            """)
            with writer:
                writer.execute("INSERT INTO auth VALUES (1, ?)", (TEXT * 150,))
            with writer:
                writer.execute("DELETE FROM auth")
            self.db.write_bytes(read(path))
            self.wal.write_bytes(read(self.root / "growth.db-wal"))
        history = replay_wal_history(self.db, self.wal)
        first, second = history["commits"]
        self.assertGreater(first["db_size_after_commit"], second["db_size_after_commit"])
        self.assertGreater(first["commit_frame"], 1)
        self.assertEqual(second["first_frame"], first["commit_frame"] + 1)
        for c in history["commits"]:
            with materialize_wal_snapshot(self.db, self.wal, c["commit_index"]) as db:
                temp = Path(db.execute("PRAGMA database_list").fetchone()[2])
                self.assertEqual(temp.stat().st_size, c["db_size_after_commit"] * 1024)
                self.assertEqual(db.execute("PRAGMA quick_check").fetchone(), ("ok",))
        self.assertEqual(history["events"][-1]["row"], {"key": 1, "password": TEXT * 150})
        service = Service(self.root / "case")
        self.addCleanup(service.close)
        self.assertEqual(service.engine.submit(self.source, wait=True)["data"]["warnings"], 0)
        self.assertEqual(service.engine.index.search(kind="database")["data"]["items"][0]["data"]["tables"],
                         ["auth"])
        stored = MobileStore(service.ws).observations()
        self.assertEqual(stored[0]["row"]["password"], TEXT * 150)
        page = service.engine.index.search(kind="residual")["data"]
        self.assertLessEqual(len(encode(page)), BUDGET)

    def test_checkpoint_limits_and_file_identity(self):
        limited = replay_wal_history(self.db, self.wal, max_commits=2)
        self.assertTrue(limited["partial"])
        self.assertEqual(limited["replayed_commits"], 2)
        self.assertFalse(any(e["commit_index"] == 3 for e in limited["events"]))
        with materialize_wal_snapshot(self.db, self.wal) as db:
            temp = Path(db.execute("PRAGMA database_list").fetchone()[2])
            checkpoint = self.root / "checkpoint"
            checkpoint.write_bytes(read(temp))
        self.assertFalse(temp.exists())
        result = replay_wal_history(checkpoint, self.wal)
        self.assertTrue(result["partial"])
        self.assertEqual(result["first_comparable_commit"], 1)
        self.assertFalse(any(e["commit_index"] == 1 for e in result["events"]))
        link = self.root / "link"
        link.symlink_to(self.wal)
        with self.assertRaises(Fault):
            replay_wal_history(self.db, link)

    def test_ingest_pair_and_late_shm(self):
        service = Service(self.root / "case")
        self.addCleanup(service.close)
        before = self.stamps()
        for _ in range(3):
            job = service.engine.submit(self.source, wait=True)["data"]
            self.assertEqual((job["state"], job["warnings"]), ("SUCCEEDED", 0))
        self.assertEqual(job["cached"], 2)
        self.assertEqual(self.stamps(), before)
        store = MobileStore(service.ws)
        self.assertEqual((store.version(), len(store.sources()), len(store.runs(history=True))), (1, 1, 1))
        self.assertEqual(len(store.observations(query="口令")), 2)
        recovered, = [r for r in store.observations() if r.get("event") == "deleted_in_later_commit"]
        self.assertEqual(recovered["row"]["body"], TEXT)
        facts = service.engine.index.search(kind="sqlite_wal_history")["data"]
        self.assertLessEqual(len(encode(facts)), BUDGET)
        fact, = facts["items"]
        self.assertEqual(fact["data"]["commits"], 3)
        self.assertEqual(fact["data"]["wal_status"], "verified")
        self.assertEqual(service.engine.index.search(kind="local_chat")["data"]["items"][0]["data"]["rows"], 2)
        self.assertEqual(service.engine.index.search(kind="database")["data"]["items"][0]["data"]["tables"],
                         ["messages"])
        other = self.root / "chat.sqlite-shm"
        other.write_bytes(b"other")
        self.assertEqual(service.engine.submit(other, wait=True)["data"]["related"], 0)
        shm = self.source / "chat.sqlite-shm"
        shm.write_bytes(b"same directory")
        job = service.engine.submit(shm, wait=True)["data"]
        self.assertEqual((job["warnings"], job["related"], job["dependencies"]), (0, 1, 2))
        # The withdrawal and the replacement are independently visible to paged readers.
        self.assertEqual(store.version(), 3)
        self.assertEqual({r["role"] for r in store.runs()[0]["inputs"]}, {"raw_db", "wal", "shm"})
        self.assertEqual(len(store.observations(query="口令")), 2)
        self.assertEqual(self.stamps(), before)

    def test_member_graph_isolates_container_and_relative_directory(self):
        def child(uri, relative, source):
            return dict(uri=uri, relative=relative, source=source, name=relative.split("/")[-1],
                        kind="sqlite" if relative.endswith(".db") else "unknown")
        group = AnalysisGraph.members([child("db", "dir/m.db", "one"), child("shm", "dir/m.db-shm", "one"),
                                       child("other", "dir/m.db-shm", "two"), child("far", "m.db-shm", "one")])
        self.assertEqual([n["uri"] for n in group.inputs["db"]], ["shm"])


class SnapshotHistoryTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def capture(self, history, index):
        snapshot = sqlite3.connect(":memory:")
        try:
            snapshot.deserialize(self.db.serialize())
            snapshot.execute("PRAGMA query_only=ON")
            history.capture(snapshot, index)
        finally:
            snapshot.close()

    def test_composite_key_quoted_identifiers_and_typed_values(self):
        self.db.executescript('''
            CREATE TABLE "a""b" ("user id" INTEGER, "m""id" TEXT, token TEXT, secret BLOB,
                                PRIMARY KEY("m""id", "user id")) WITHOUT ROWID;
            CREATE VIEW ignored AS SELECT * FROM "a""b";
            INSERT INTO "a""b" VALUES(1, '001', ' 原文 ', X'00FF'), (2, '001', 'other', NULL);
        ''')
        history = History(10)
        self.capture(history, 3)
        self.db.execute('UPDATE "a""b" SET token=? WHERE "user id"=1', ("新\n值",))
        self.capture(history, 4)
        self.db.execute('DELETE FROM "a""b" WHERE "user id"=1')
        self.capture(history, 5)
        result = history.finish()
        self.assertFalse(result["partial"])
        tables = result["snapshots"][0]["tables"]
        self.assertEqual(list(tables), ['a"b'])
        self.assertEqual(tables['a"b']["primary_key"], ['m"id', "user id"])
        self.assertEqual(tables['a"b']["row_count"], 2)
        self.assertEqual(tables['a"b']["rootpage"], 2)
        update, deletion = result["events"]
        self.assertEqual(update["key"], {'m"id': "001", "user id": 1})
        self.assertEqual(update["diff"], {"token": {"before": " 原文 ", "after": "新\n值"}})
        self.assertEqual(deletion["event"], "deleted_in_later_commit")
        self.assertEqual(deletion["visible_commits"], [3, 4])
        self.assertEqual((deletion["last_seen_commit"], deletion["first_missing_commit"]), (4, 5))
        self.assertIs(deletion["missing_in_final"], True)
        self.assertEqual(deletion["row"], {**update["key"], "token": "新\n值", "secret": {"blob_bytes": 2, "hex": "00ff"}})

    def test_shadowed_rowid_null_primary_key_and_reappearance(self):
        self.db.executescript('''
            CREATE TABLE t(ROWID TEXT, body);
            CREATE TABLE x(id TEXT PRIMARY KEY, body);
            INSERT INTO x VALUES(NULL, 1), (NULL, 2);
        ''')
        history = History(10)
        self.capture(history, 0)
        insert = "INSERT INTO t(_rowid_, ROWID, body) VALUES(-4, 'raw', CAST(X'FF' AS TEXT))"
        self.db.execute(insert)
        self.db.execute("UPDATE x SET body=1e999 WHERE rowid=2")
        self.capture(history, 1)
        self.db.execute("DELETE FROM t")
        self.capture(history, 2)
        self.db.execute(insert)
        self.capture(history, 3)
        result = history.finish()
        json.dumps(result, allow_nan=False)
        first, update, deletion, again = result["events"]
        self.assertEqual(first["event"], "inserted")
        self.assertEqual(first["key"], {"_rowid_": -4})
        self.assertEqual(first["row"], {"ROWID": "raw", "body": {"text_hex": "ff"}})
        self.assertEqual(update["key"], {"rowid": 2})
        self.assertEqual(update["diff"]["body"]["before"], 2)
        self.assertEqual(again["key"], first["key"])
        self.assertIs(deletion["missing_in_final"], False)

    def test_shifted_sample_does_not_imply_deletion_or_insertion(self):
        self.db.executescript("CREATE TABLE t(id INTEGER PRIMARY KEY); INSERT INTO t VALUES (2), (3);")
        history = History(2)
        self.capture(history, 0)
        self.db.execute("INSERT INTO t VALUES(1)")
        self.capture(history, 1)
        self.db.execute("DELETE FROM t WHERE id=1")
        self.capture(history, 2)
        self.db.execute("INSERT INTO t VALUES(4)")
        self.capture(history, 3)
        result = history.finish()
        self.assertTrue(result["partial"])
        sample = result["snapshots"][1]["tables"]["t"]
        self.assertTrue(sample["truncated"])
        self.assertEqual(sample["rows_read"], 2)
        self.assertIsNone(sample["row_count"])
        self.assertNotIn({"id": 3}, [e["key"] for e in result["events"]])
        deletion, = [e for e in result["events"] if e["event"] == "deleted_in_later_commit"]
        self.assertEqual(deletion["key"], {"id": 1})
        self.assertIsNone(deletion["missing_in_final"])

    def test_schema_changes_break_row_identity(self):
        self.db.executescript("CREATE TABLE t(id INTEGER PRIMARY KEY); INSERT INTO t VALUES (1), (2);")
        history = History(10)
        self.capture(history, 0)
        self.db.execute("DELETE FROM t WHERE id=1")
        self.capture(history, 1)
        self.db.execute("ALTER TABLE t ADD COLUMN body TEXT")
        self.capture(history, 2)
        self.db.execute("ALTER TABLE t RENAME TO other")
        self.capture(history, 3)
        result = history.finish()
        self.assertTrue(result["partial"])
        deletion, = result["events"]
        self.assertEqual(deletion["key"], {"id": 1})
        self.assertIsNone(deletion["missing_in_final"])


class MobilePageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve() / "records.db"

    def _create(self, fields):
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        db.executescript(f"PRAGMA page_size=1024; PRAGMA secure_delete=OFF; CREATE TABLE messages({fields});")
        return db

    def test_freelist_overflow_and_invalid_links(self):
        db = self._create("id INTEGER PRIMARY KEY, password TEXT, token TEXT")
        records = [(n, TEXT, f"row {n} " + "证" * 960 + TEXT) for n in range(1, 20)]
        db.executemany("INSERT INTO messages VALUES (?,?,?)", records)
        db.commit()
        db.execute("DELETE FROM messages WHERE id < 19")
        db.commit()
        db.close()
        before = read(self.path)
        info = scan_sqlite_residuals(self.path)
        self.assertEqual(read(self.path), before)
        row = next(r for r in info["candidates"] if r["tier"] == "freelist_record" and len(r["overflow_pages"]) >= 2)
        self.assertEqual(row["confidence"], "record_candidate")
        self.assertEqual(row["values"], [None, *records[int(row["rowid"]) - 1][1:]])
        self.assertEqual(row["columns"], ["id", "password", "token"])
        self.assertEqual(row["schema_matches"], ["messages"])
        self.assertEqual(row["offset"], (row["page"] - 1) * 1024 + row["page_offset"])
        self.assertEqual(row["byte_range"], row["byte_ranges"][0])
        self.assertEqual([a // 1024 + 1 for a, _ in row["byte_ranges"][1:]], row["overflow_pages"])
        a, b = row["byte_range"]
        # The final four bytes of the local cell are the first overflow pointer.
        recovered = before[a:b - 4] + b"".join(before[a:b] for a, b in row["byte_ranges"][1:])
        self.assertTrue(recovered.endswith(row["values"][2].encode()))
        json.dumps(info, allow_nan=False)
        first, last = row["overflow_pages"][0], row["overflow_pages"][-1]
        for page, target in ((first, first), (first, 0), (first, 2), (first, 0xffffffff), (last, first)):
            with self.subTest(page=page, target=target):
                bad = bytearray(before)
                struct.pack_into(">I", bad, (page - 1) * 1024, target)
                result = residuals(io.BytesIO(bad), len(bad))
                self.assertTrue(result["partial"])
                self.assertFalse(any(r["offset"] == row["offset"] for r in result["candidates"]))
        limited = scan_sqlite_residuals(self.path, max_pages=2, max_rows=1)
        self.assertTrue(limited["partial"])
        self.assertLessEqual(limited["inspected"], 2)
        self.assertLessEqual(len(limited["candidates"]), 1)

    def _freeblock(self):
        db = self._create("body TEXT")
        db.executemany("INSERT INTO messages VALUES (?)", [("live head",), ("x" * 440,), ("live tail",)])
        db.commit()
        db.execute("DELETE FROM messages WHERE rowid=2")
        db.commit()
        db.close()
        raw = bytearray(read(self.path))
        free = 1024 + struct.unpack_from(">H", raw, 1025)[0]
        self.assertGreater(free, 1024)
        size, = struct.unpack_from(">H", raw, free + 2)
        raw[free + 4:free + size] = bytes(size - 4)
        return raw, free + 4

    def test_live_freeblock_exact_cell_and_untouched_text(self):
        raw, body = self._freeblock()
        text = TEXT.encode()
        # Model a complete cell left inside a merged freeblock, after the overwritten header.
        cell = bytes([len(text) + 2, 17, 2, 13 + len(text) * 2]) + text
        offset = body + 17
        raw[offset:offset + len(cell)] = cell
        self.path.write_bytes(raw)
        rows = scan_sqlite_residuals(self.path)["candidates"]
        found = [r for r in rows if r["tier"] == "live_freeblock_record"]
        self.assertEqual(len(found), 1)
        row = found[0]
        self.assertEqual((row["page"], row["page_offset"], row["region"]), (2, offset - 1024, "freeblock"))
        self.assertEqual(row["confidence"], "freeblock_record_candidate")
        self.assertEqual(row["byte_range"], [offset, offset + len(cell)])
        self.assertEqual((row["rowid"], row["values"]), ("17", [TEXT]))
        self.assertEqual(row["columns"], ["body"])
        self.assertFalse(any(r.get("text") == TEXT for r in rows))

    def test_no_structured_freeblock_for_decoys(self):
        raw, body = self._freeblock()
        for decoy in (b"", b"random printable example" * 10, random.Random(7).randbytes(320),
                      b"\x06\x01\x02\x0aABCD", b"\x06\x01\x02\x15ABC\xff",
                      b"\x07\x01\x02\x15ABCD!", b"\x06\x80\x01\x02\x15ABCD"):
            with self.subTest(first=decoy[:10]):
                sample = raw.copy()
                sample[body:body + len(decoy)] = decoy
                self.path.write_bytes(sample)
                rows = scan_sqlite_residuals(self.path)["candidates"]
                self.assertTrue(all(r["confidence"] == "fragment_only" for r in rows))
        struct.pack_into(">H", raw, body - 4, body - 4 - 1024)
        self.assertTrue(residuals(io.BytesIO(raw), len(raw))["partial"])

    def test_fragments_unicode_offsets_and_live_row_exclusion(self):
        raw, body = self._freeblock()
        expected = [(1024 + 73, "utf-8", TEXT), (1024 + 224, "utf-16le", "中文历史片段"),
                    (body + 21, "utf-16be", "证据核对位置"), (body + 111, "utf-16le", "A17💬 record")]
        for offset, codec, text in expected:
            payload = text.encode(codec)
            raw[offset:offset + len(payload)] = payload
        self.path.write_bytes(raw)
        rows = scan_sqlite_residuals(self.path)["candidates"]
        self.assertTrue(all(r["tier"] == "unallocated_fragment" for r in rows))
        self.assertTrue(all(r["confidence"] == "fragment_only" for r in rows))
        self.assertFalse(any(r["text"] in ("live head", "live tail") for r in rows))
        for offset, codec, text in expected:
            with self.subTest(codec=codec, text=text):
                hit = next(r for r in rows if r["offset"] == offset and r["encoding"] == codec)
                self.assertEqual(hit["text"], text)
                self.assertEqual(hit["region"], "freeblock" if offset >= body else "unallocated")
                self.assertEqual((hit["page"], hit["page_offset"]), (2, offset - 1024))
                a, b = hit["byte_range"]
                self.assertEqual(raw[a:b].decode(codec), text)
                self.assertEqual(a, offset)

    def test_serial_types_keep_signed_rowid_blob_and_embedded_control(self):
        payload = b"\x04\x01\x10\x13\xfe\xaa\xbbA\0B"
        cell = bytes([len(payload)]) + bytes([255]) * 9 + payload
        self.assertEqual(record(cell, 0, "utf8"), (-1, [-2, {"blob_bytes": 2, "hex": "aabb"}, "A\0B"]))
        with self.assertRaises(ValueError):
            record(cell[:-1], 0, "utf8")


class MobileStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.ws = CaseWorkspace(self.root / "case")
        self.addCleanup(self.ws.close)
        self.store = MobileStore(self.ws)
        self.main = self.register("device1/android/data/user/0/com.tencent.mm/chat.db")

    def register(self, relative, data=b"sample"):
        path = self.root / "fixtures" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return self.ws.register(path, relative=relative)

    def test_profiles_roles_and_occurrences(self):
        context = classify_source(self.main)
        self.assertEqual((context["platform"], context["user_space"], context["app_family"]),
                         ("android", "primary", "wechat"))
        for space in ("user/999", "user_de/999", "dual", "clone", "parallel", "分身", "clone/user/0"):
            profile = classify_source({"relative": f"android/data/{space}/com.tencent.mm/chat.db"})
            self.assertNotEqual(profile["user_space"], context["user_space"])
            self.assertNotEqual(profile["source_group"], context["source_group"])
        for suffix in ("wal", "journal", "shm"):
            side = classify_source(dict(self.main, relative=self.main["relative"] + "-" + suffix))
            self.assertEqual(side["source_role"], suffix)
            self.assertEqual(side["source_group"], context["source_group"])
        for path, platform, role in (("ios/Manifest.db", "ios", "backup_manifest"),
                                     ("harmony/notes.rdb", "harmony", "raw_db"),
                                     ("report/chat.db", "report", "vendor_report"),
                                     ("desktop/result.json", "desktop_export", "desktop_export")):
            result = classify_source({"relative": path})
            self.assertEqual((result["platform"], result["source_role"]), (platform, role))
        for node in (self.main, self.register(self.main["relative"].replace("device1", "device2"))):
            self.store.publish_run(node)
        sources = self.store.sources()
        self.assertEqual(len({s["sha256"] for s in sources}), 1)
        self.assertEqual(len({s["source_group"] for s in sources}), 2)

    def test_atomic_publish_and_nested_failure(self):
        first = self.store.publish_run(self.main, [{"row": {"name": "旧记录"}}])

        def interrupted():
            yield {"row": {"name": "未发布"}}
            raise InterruptedError

        with self.ws.transaction():
            store = MobileStore(self.ws)
            self.assertTrue(self.ws.db.in_transaction)
            with self.assertRaises(InterruptedError):
                store.publish_run(self.main, interrupted(), parser_version="2")
            with self.assertRaises(Fault):
                store.publish_run(self.main, [{"row": {}}], parser_version="2", field_values=[{"obs_index": 1}])
        self.assertEqual(store.runs(history=True), [first])
        self.assertEqual(store.version(), 1)
        self.assertEqual(self.ws.db.execute("SELECT count(*) FROM mobile_observations").fetchone()[0], 1)
        self.assertEqual(store.observations(query="未发布"), [])
        with self.assertRaises(InterruptedError), self.ws.transaction():
            store.publish_run(self.main, [{"row": {"name": "撤销发布"}}], parser_version="2")
            raise InterruptedError
        self.assertEqual(store.runs(history=True), [first])
        self.assertEqual(store.version(), 1)

    def test_separate_import_roots_and_historical_context(self):
        first = self.register("deviceA/chat.db")
        second = self.register("deviceB/chat.db")
        first = self.ws.register(Path(first["path"]))
        second = self.ws.register(Path(second["path"]))
        wal = self.register("deviceA/chat.db-wal")
        self.assertEqual(first["relative"], second["relative"])
        group = classify_source(first)["source_group"]
        self.assertEqual(group, classify_source(wal)["source_group"])
        self.assertNotEqual(group, classify_source(second)["source_group"])
        old = self.store.publish_run(first, [{"event": "edit"}], context={"device": "old"})
        self.store.publish_run(first, [{"event": "edit"}], context={"device": "new"})
        self.assertEqual(self.store.observations()[0]["device"], "new")
        for query in (self.store.observations, self.store.sources):
            self.assertEqual(query(history=True, run_id=old["run_id"])[0]["device"], "old")

    def test_idempotence_retirement_and_history(self):
        path = self.main["relative"] + "-wal"
        wal = self.register(path)
        for _ in range(3):
            run = self.store.publish_run(self.main, [{"event": "insert", "row": {"id": "0009"}}], files=[wal],
                                         field_values=[{"obs_index": 0, "path": "id", "value": "0009"}],
                                         attachments=[{"obs_index": 0, "path": "a"}], unknowns=[{"reason": "layout"}],
                                         relations=[{"type": "reference"}])
        self.assertEqual(self.store.runs(), [run])
        self.assertEqual(self.store.version(), 1)
        self.assertEqual(run["inputs"][1], {"uri": wal["uri"], "sha256": wal["sha256"], "role": "wal"})
        obs = self.store.observations()[0]
        self.assertEqual(self.store.field_values(obs_id=obs["obs_id"])[0]["value"], "0009")
        self.assertEqual(self.store.field_values(query="0009")[0]["obs_id"], obs["obs_id"])
        current = (self.store.observations, self.store.field_values, self.store.sources, self.store.runs,
                   self.store.attachments, self.store.unknowns, self.store.relations)
        self.assertTrue(all(len(query()) == 1 for query in current))
        updated = self.register(path, b"another")
        self.assertEqual(self.store.version(), 2)
        self.assertTrue(all(query() == [] for query in current))
        with self.assertRaises(Fault):
            self.store.publish_run(self.main, files=[wal])
        new = self.store.publish_run(self.main, [{"event": "update"}], files=[updated])
        self.assertNotEqual(run["inputs_sha256"], new["inputs_sha256"])
        self.assertEqual(self.store.runs(), [new])
        self.assertEqual([r["active"] for r in self.store.runs(history=True)], [False, True])
        self.assertEqual(self.store.version(), 3)
        with self.assertRaises(Fault):
            self.store.decide(self.main["uri"], "accept", "经核对", expected_version=2)
        decision = self.store.decide(self.main["uri"], "accept", "经核对", expected_version=3)
        self.assertEqual(self.store.decisions(), [decision])
        self.register(self.main["relative"], b"replacement")
        self.assertTrue(all(query() == [] for query in current))
        self.assertEqual(self.store.decisions(), [])
        self.assertEqual(self.store.decisions(history=True), [decision])

    def test_literal_search_with_and_without_trigrams(self):
        rows = [{"row": {"id": "0001", "nickname": "张小二", "token": 'Q"u\\ote'}},
                {"row": {"id": "0002", "nickname": "张大二", "secret": "原始文本"}}]
        for index, enabled in enumerate((self.store.fts, False)):
            self.store.fts = enabled
            self.store.publish_run(self.main, rows, parser_version=str(index))
            self.assertEqual(len(self.store.observations(query="张")), 2)
            for query in ("张小", "小二", "张小二", "0001", 'Q"u\\ote'):
                self.assertEqual([o["row"] for o in self.store.observations(query=query)], [rows[0]["row"]])
            self.assertEqual(self.store.observations(query="张二"), [])
            self.assertEqual(self.store.observations(cursor=1, limit=1)[0]["row"], rows[1]["row"])
        self.assertEqual(MobileStore(self.ws).observations(query="原始文本")[0]["row"], rows[1]["row"])

    def test_reopen_without_fts_module(self):
        self.store.publish_run(self.main, [{"row": {"name": "原始文本"}}])

        def unavailable(sql, *args):
            if sql.startswith("SELECT rowid FROM mobile_obs_fts"):
                raise sqlite3.OperationalError("no such module: fts5")
            return DEFAULT

        with self.ws.transaction(), patch.object(self.ws, "db", wraps=self.ws.db) as db:
            db.execute.side_effect = unavailable
            reopened = MobileStore(self.ws)
            self.assertFalse(reopened.fts)
            self.assertEqual(len(reopened.observations(query="原始文本")), 1)

    def test_case_isolation_versions_and_reopen(self):
        run = self.store.publish_run(self.main, [{"row": {"nickname": "小李"}}])
        other = CaseWorkspace(self.root / "other")
        self.addCleanup(other.close)
        remote = MobileStore(other)
        self.assertEqual(remote.observations(query="小李"), [])
        self.assertEqual(remote.runs(run_id=run["run_id"]), [])
        with self.assertRaises(Fault):
            remote.publish_run(self.main)
        with self.assertRaises(Fault):
            remote.publish_run(other.register(Path(self.main["path"])), files=[self.main])
        with self.assertRaises(Fault):
            remote.sources(source_uri=self.main["uri"])
        with self.assertRaises(Fault):
            remote.decide(self.main["uri"], "accept", "其他案件", expected_version=0)
        decision = self.store.decide("link", "reject", "证据不足", expected_version=1)
        with self.assertRaises(Fault):
            self.store.decide("link", "accept", "旧版本", expected_version=1)
        old = self.store.save_template("mapping", {"field": "nickname"}, expected_version=2)
        with self.assertRaises(Fault):
            self.store.save_template("mapping", {}, expected_version=2)
        latest = self.store.save_template("mapping", old["rule"], expected_version=3, active=False)
        reopened = CaseWorkspace(self.ws.root)
        self.addCleanup(reopened.close)
        store = MobileStore(reopened)
        self.assertEqual(store.version(), 4)
        self.assertEqual(store.decisions("link"), [decision])
        self.assertEqual(store.templates("mapping"), [latest])
        self.assertEqual(store.templates(history=True), [old, latest])
        self.assertEqual(store.runs(), [run])
        self.assertEqual((remote.version(), remote.templates(), remote.decisions()), (0, [], []))
