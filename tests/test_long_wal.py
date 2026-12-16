"""Large SQLite commits and the former 32,768-frame and per-snapshot boundaries."""
from __future__ import annotations

import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from forendock.mobile.sqlite_wal import sqlite_group
from forendock.sqlite_cells import locate
from tests.s15_cases import identity


def frame_source(root, width=512, count=32775):
    """One sizeable commit and a second with a known change after its last page."""
    path = root/"source"/"renamed"
    path.parent.mkdir()
    writer = root/"builder.db"
    wal = Path(str(path)+"-wal")
    with closing(sqlite3.connect(writer)) as db:
        db.executescript(f"PRAGMA page_size={width};CREATE TABLE records (id INTEGER PRIMARY KEY, value BLOB);"
                         "PRAGMA journal_mode=WAL;PRAGMA wal_autocheckpoint=0;PRAGMA synchronous=OFF;")
        with db:
            db.executemany("INSERT INTO records VALUES(?,zeroblob(?))", ((i, width-80) for i in range(1,count+1)))
        with db:
            db.execute("UPDATE records SET value=? WHERE id=?",("最后提交",count))
        db_size = db.execute("PRAGMA page_count").fetchone()[0]
        shutil.copyfile(writer,path)
        shutil.copyfile(Path(str(writer)+"-wal"),wal)
    return path, wal, db_size


class LongWal(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_many_pages_in_one_transaction_and_second_commit(self):
        count = 32775
        path,wal,pages = frame_source(self.root, count=count)
        before = identity(path),identity(wal)
        frames = (wal.stat().st_size-32)//536
        self.assertGreater(frames,32768)
        with sqlite_group(path,wal,expected=tuple(i[0] for i in before)) as group:
            info = group.info
            self.assertEqual((len(info["frames"]),len(info["commits"]),info["partial"]),(frames,2,False))
            self.assertEqual(info["commits"][0]["db_size_after_commit"],pages)
            self.assertEqual(info["frames"][32768]["commit_index"],1)
            self.assertEqual(info["frames"][-1]["commit_index"],2)
            self.assertEqual(group._baseline(),0)
            for index,expected in ((1,bytes(432)),(2,"最后提交")):
                group.advance(index)
                with group.connection() as conn:
                    self.assertEqual(conn.execute("SELECT value FROM records WHERE id=?",(count,)).fetchone(),(expected,))
                    root = conn.execute("SELECT rootpage FROM sqlite_schema WHERE name='records'").fetchone()[0]
                ref = {"commit_index":index,"wal_uri":"log","inputs":[{"uri":"main"}]}
                ranges, state = locate(group,ref,root,count,count,False)
                self.assertEqual(state,"located")
                self.assertEqual((ranges[0]["written_at"],ranges[0]["uri"]),(index,"log"))
        self.assertEqual((identity(path),identity(wal)),before)

    def test_damage_at_end_of_large_wal_keeps_whole_first_transaction(self):
        path,wal,_ = frame_source(self.root)
        with wal.open("r+b") as out:
            out.seek(-8,2)
            last = out.read(1)
            out.seek(-1,1)
            out.write(bytes([last[0]^1]))
        before = identity(path),identity(wal)
        with sqlite_group(path,wal) as group:
            info = group.info
            self.assertEqual((info["wal_status"],len(info["commits"]),info["partial"]),("checksum_mismatch",1,True))
            self.assertFalse(info["frames"][-1]["verified_commit"])
            group.advance(1)
            with group.connection() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM records").fetchone(), (32775,))
        self.assertEqual((identity(path),identity(wal)),before)
