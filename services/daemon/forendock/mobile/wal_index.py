"""Private, seekable WAL metadata. No source bytes are copied into the index."""
from __future__ import annotations

import sqlite3
import weakref
from collections.abc import Sequence


class TemporaryIndex:
    """SQLite deletes the unnamed index when both metadata sequences go out of scope."""
    def __init__(self, schema):
        # Reads stay on the requesting thread. The last reference to a result
        # may be released by cyclic GC or another case worker.
        self.db = sqlite3.connect("", check_same_thread=False)
        weakref.finalize(self, self.db.close)
        self.db.executescript("""
            PRAGMA cache_size=-2048;
            PRAGMA temp_store=FILE;
            PRAGMA journal_mode=OFF;
        """ + schema)


class IndexedRange(Sequence):
    """Indices are zero-based here. Files and the database use one-based ordinals."""
    def __init__(self, index):
        self._index, self.count = index, 0

    def __len__(self):
        return self.count

    def __iter__(self):
        return self.between(0, self.count)

    def __getitem__(self, i):
        if isinstance(i, slice):
            start, stop, step = i.indices(self.count)
            if step == 1:
                return list(self.between(start, stop))
            return [self[j] for j in range(start, stop, step)]
        if i < 0:
            i += self.count
        if 0 <= i < self.count:
            return next(self.between(i, i+1))
        raise IndexError(i)


class Commits(IndexedRange):
    def __init__(self):
        super().__init__(TemporaryIndex("""
            CREATE TABLE frames(n INTEGER PRIMARY KEY, page INTEGER, size INTEGER, tx INTEGER);
            CREATE INDEX page_history ON frames(page,tx,n);
            CREATE TABLE commits(n INTEGER PRIMARY KEY, first INTEGER, last INTEGER, size INTEGER);
        """))
        self.largest = 0
        self.last = 0

    def add(self, closing_frame, size):
        self.count += 1
        self.largest = max(self.largest, size)
        self._index.db.execute("INSERT INTO commits VALUES(?,?,?,?)",
                               (self.count, self.last+1, closing_frame, size))
        self.last = closing_frame

    def between(self, start, stop):
        for n, first, last, size in self._index.db.execute(
                "SELECT * FROM commits WHERE n>? AND n<=? ORDER BY n", (start, stop)):
            yield dict(commit_index=n, first_frame=first, commit_frame=last, db_size_after_commit=size)


class Frames(IndexedRange):
    def __init__(self, commits, width):
        super().__init__(commits._index)
        self.commits = commits
        self.width = width

    def add(self, page, size):
        self.count += 1
        # The pending tx number is only promoted when a verified closing frame is recorded.
        self._index.db.execute("INSERT INTO frames VALUES(?,?,?,?)",
                               (self.count, page, size, len(self.commits)+1))

    def storage_size(self):
        db = self._index.db
        return db.execute("PRAGMA page_count").fetchone()[0]*db.execute("PRAGMA page_size").fetchone()[0]

    def added_pages(self, previous):
        return self._index.db.execute(
            "SELECT count(DISTINCT page) FROM frames NOT INDEXED WHERE n>? AND page>?",
            (self.commits.last, previous)).fetchone()[0]

    def _row(self, n, page, size, tx):
        verified = tx <= len(self.commits)
        row = dict(frame=n, page=page, offset=56+(n-1)*(self.width+24),
                   db_size_after_commit=size, verified_commit=verified)
        if verified:
            row["commit_index"] = tx
        return row

    def between(self, start, stop):
        for row in self._index.db.execute("SELECT * FROM frames WHERE n>? AND n<=? ORDER BY n", (start, stop)):
            yield self._row(*row)

    def written(self, page, commit):
        if not 1 <= commit <= len(self.commits):
            return None
        row = self._index.db.execute(
            "SELECT * FROM frames WHERE page=? AND tx<=? ORDER BY tx DESC,n DESC LIMIT 1",
            (page, commit)).fetchone()
        return self._row(*row) if row else None

    def initial(self, page):
        return self._index.db.execute(
            "SELECT tx FROM frames WHERE page=? ORDER BY tx,n LIMIT 1", (page,)).fetchone()[0]

    def unverified(self, lower=None, upper=None):
        last = self.commits.last
        if lower is None:
            return self.count-last, self.between(last, self.count)
        where = " FROM frames WHERE n>? AND page BETWEEN ? AND ?"
        args = (last, lower, upper)
        count = self._index.db.execute("SELECT count(*)"+where, args).fetchone()[0]
        return count, (self._row(*r) for r in self._index.db.execute("SELECT *"+where+" ORDER BY n", args))
