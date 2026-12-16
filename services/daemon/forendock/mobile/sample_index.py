"""Independent table samples with a private, exact typed overlap index."""
from __future__ import annotations

import json
from collections import Counter
from contextlib import contextmanager

from ..protocol import Fault, encode
from .history import MAX_SCHEMA_BYTES, MAX_SNAPSHOT_BYTES, _Budget, _catalog, _read_table, _Row
from .wal_index import TemporaryIndex

SAMPLE_BYTES = 128*1024**2


class Samples:
    """Keep one table's sample and at most one declared parent in memory at a time."""

    def __init__(self, db, tables):
        self.db, self.tables = db, tables
        self.names = sorted(tables)
        self.ids = {name:i for i,name in enumerate(self.names)}
        self.max_hints = min(512, 32768//max(1,len(tables)))
        self.parents = False

    def add(self, name, rows, key):
        seq = self.ids[name]
        pk = self.tables[name]["primary_key"]
        self.db.execute("INSERT INTO samples VALUES(?,?)", (seq,encode([r.values for r in rows])))
        if len(pk)==1 and rows:
            self.db.executemany("INSERT OR IGNORE INTO parents VALUES(?,?)",
                                ((k,seq) for r in rows if (k:=key(r,pk)) is not None))
            self.parents = True

    def rows(self, name):
        data, = self.db.execute("SELECT body FROM samples WHERE id=?",(self.ids[name],)).fetchone()
        return [_Row(None, values, 0, i+1) for i,values in enumerate(json.loads(data))]

    def overlaps(self, name, rows, key, check):
        """Report only complete counts for the returned (column, target) pairs."""
        joins = []
        if not self.parents or not rows:
            return joins, False
        remaining = 262144
        skip = self.ids[name]
        for col in self.tables[name]["columns"]:
            check()
            available = self.max_hints - len(joins)
            if available <= 0:
                return joins, True
            values = Counter(k for row in rows if (k:=key(row,[col])) is not None)
            matches = Counter()
            partial = False
            for k, n in values.items():
                remaining -= 1
                found = self.db.execute("SELECT id FROM parents WHERE k=? AND id<>? ORDER BY id LIMIT ?",
                                        (k,skip,available+1))
                for index, (target,) in enumerate(found):
                    remaining -= 1
                    if index == available:
                        partial = True
                        break
                    matches[target] += n
                if remaining < 0:
                    return joins, True
            # The first K globally ordered parents, if present for any key, were also in
            # that key's first K. Later parents may be uncounted, never under-counted.
            for target in sorted(matches)[:available]:
                dest = self.names[target]
                info = self.tables[dest]
                joins.append(dict(table=dest, left=col, right=info["primary_key"][0],
                                  matched=matches[target], checked=values.total(),
                                  parent_partial=bool(info["issue"]), basis="typed_primary_key_overlap"))
            if partial or len(matches)>available:
                return joins, True
        return joins, False


@contextmanager
def sampled(source, limit, key, check, progress=None):
    tables, complete = _catalog(source)
    if not complete:
        raise Fault("普通表清单超过预算")
    index = TemporaryIndex("""
        CREATE TABLE samples(id INTEGER PRIMARY KEY,body BLOB);
        CREATE TABLE parents(k BLOB,id INTEGER,PRIMARY KEY(k,id)) WITHOUT ROWID;""")
    try:
        samples = Samples(index.db,tables)
        remaining = MAX_SCHEMA_BYTES
        per_table = min(MAX_SNAPSHOT_BYTES, SAMPLE_BYTES//max(1,len(tables)))
        if progress:
            progress(0,len(tables),"sample")
        for point, name in enumerate(samples.names):
            check()
            if progress and point and point%16 == 0:
                progress(point,len(tables),"sample")
            rows = {}
            info = tables[name]
            budget = _Budget(remaining_bytes=per_table)
            info["issue"] = _read_table(source,name,info,rows,0,limit,budget)
            remaining -= len(encode([name,info]))
            if remaining < 0:
                raise Fault("候选表结构超过目录预算")
            samples.add(name, list(rows.values()), key)
        yield samples
    finally:
        index.db.close()
