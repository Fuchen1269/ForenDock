"""Logical row differences between adjacent, independently opened SQLite snapshots."""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from dataclasses import dataclass

from ..protocol import Fault, encode
from .wal_index import IndexedRange, TemporaryIndex

MAX_SNAPSHOT_ROWS = 50_000
MAX_SNAPSHOT_BYTES = 8 * 1024**2
MAX_SCHEMA_BYTES = 2 * 1024**2
# Allow for per-entry descriptors as well as the names themselves.
MAX_TABLES = MAX_SCHEMA_BYTES//128
MAX_SCHEMA_OBJECTS = MAX_SCHEMA_BYTES//48
SCHEMA_FIELDS = ("rootpage", "columns", "column_types", "primary_key", "rowid_alias", "without_rowid")


def _quote(name):
    return '"' + name.replace('"', '""') + '"'


def _text(raw):
    try:
        return raw.decode("utf8")
    except UnicodeDecodeError:
        return {"text_hex": raw.hex()}


def _value(value):
    if isinstance(value, bytes):
        return {"blob_bytes": len(value), "hex": value.hex()}
    if isinstance(value, float) and not math.isfinite(value):
        return {"real": repr(value)}
    return value


def _catalog(db):
    # Use SQLite's own classification. A positive rootpage alone also admits
    # shadow tables belonging to virtual tables.
    tables = {}
    complete = True
    cursor = db.execute("PRAGMA main.table_list")
    if not cursor.description:
        raise sqlite3.NotSupportedError("table_list")
    remaining = MAX_SCHEMA_BYTES
    for _, name, kind, _, without_rowid, *_ in cursor:
        if kind != "table" or name.lower().startswith("sqlite_"):
            continue
        remaining -= 128+len(name.encode())
        if remaining < 0:
            complete = False
            break
        if "\0" in name:
            complete = False
            continue
        tables[name] = {"without_rowid": bool(without_rowid)}
    for name, root in db.execute("SELECT name, rootpage FROM main.sqlite_schema WHERE type='table'"):
        if name in tables:
            tables[name]["rootpage"] = root
    return tables, complete


def snapshot_schema(db):
    tables, complete = _catalog(db)
    return {"tables": sorted(tables), "table_count": len(tables), "partial": not complete}


@dataclass(slots=True)
class _Row:
    key: dict | None
    values: dict
    first_seen: int
    line: int
    rowid: int | None = None


@dataclass(slots=True)
class _Budget:
    rows: int = MAX_SNAPSHOT_ROWS
    remaining_bytes: int = MAX_SNAPSHOT_BYTES


def storage_rows(db, quoted, alias, width, *, offset=0, after=None, limit=None):
    from ..sqlite_values import read_one, too_big
    count=0
    maximum=db.getlimit(sqlite3.SQLITE_LIMIT_LENGTH)
    per_value=min(maximum,4*1024**2//max(1,width))
    while limit is None or count<limit:
        # SQLite's LENGTH is per value, not the sum of the results of SELECT *.
        # Reserve a bounded share per result column on the fast path and restore
        # the caller's budget before yielding or doing separate projections.
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,per_value)
        try:
            try:
                for row in _direct(db,quoted,alias,width,offset=offset+count,after=after,
                                   limit=limit-count if limit is not None else None):
                    count+=1
                    if alias:
                        after=row[0]
                    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,maximum)
                    yield row
                    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,per_value)
                return
            finally:
                db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,maximum)
        except sqlite3.DataError as exc:
            if not too_big(exc):
                raise
        row=read_one(db,quoted,alias,offset+count+1,after=after)
        if alias:
            after=row[0]
        count+=1
        yield row


def _direct(db, quoted, alias, width, *, offset, after, limit):
    """One storage order for projections and proof coordinates, including maximum-width tables."""
    from ..sqlite_index_cell import source
    query = f" FROM main.{quoted} AS t NOT INDEXED" if alias else " FROM "+source(db,quoted)
    args = []
    if alias and after is not None:
        query += f" WHERE t.{alias}>?"
        args.append(after)
    if limit is not None or (offset and after is None):
        query += " LIMIT ?"
        args.append(limit if limit is not None else -1)
        if offset and after is None:
            query += " OFFSET ?"
            args.append(offset)
    # If no extra result column is available, a second read cursor yields just
    # the hidden key from the same immutable b-tree in exactly the same order.
    if alias and width>=db.getlimit(sqlite3.SQLITE_LIMIT_COLUMN):
        ids = db.execute(f"SELECT t.{alias}"+query,args)
        rows = db.execute("SELECT t.*"+query,args)
        for identity,row in zip(ids,rows,strict=True):
            yield (identity[0],*row)
    else:
        prefix = f"t.{alias}, " if alias else ""
        yield from db.execute(f"SELECT {prefix}t.*"+query,args)


def describe_table(db,name,info):
    """Describe the physical projection without fetching or sampling any rows."""
    quoted = _quote(name)
    fields = list(db.execute(f"PRAGMA main.table_xinfo({quoted})"))
    columns = [field[1] for field in fields]
    pk = [field[1] for field in sorted(fields, key=lambda f: f[5]) if field[5]]
    names = {column.lower() for column in columns}
    alias = None if info["without_rowid"] else next(
        (s for s in ("rowid", "_rowid_", "oid") if s not in names), None)
    info.update(columns=columns, column_types=[field[2] for field in fields],
                primary_key=pk, rowid_alias=alias)
    return quoted,columns,pk,alias


def records(db, name, info, index=0, *, offset=0, after=None):
    """One storage-order cursor. Seek by a real rowid when the preceding chunk has one."""
    quoted,columns,pk,alias=describe_table(db,name,info)
    if not columns or not info.get("rootpage"):
        return "invalid_schema"
    old_factory = db.text_factory
    old_limit = db.getlimit(sqlite3.SQLITE_LIMIT_LENGTH)
    incomplete=None
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,min(old_limit,4*1024**2))
    db.text_factory = _text
    stream=None
    try:
        refresh = getattr(db, "renew", None)
        stream = storage_rows(db,quoted,alias,len(columns),offset=offset,after=after)
        for line, record in enumerate(stream, offset+1):
            values = dict(zip(columns, map(_value, record[1:] if alias else record), strict=True))
            if any(isinstance(value,dict) and "sqlite_error" in value for value in values.values()):
                incomplete="generated_value_over_budget"
            # Ordinary SQLite PRIMARY KEYs can contain NULLs. Multiple such
            # records may coexist, so fall back to their physical rowids.
            if pk and all(values[column] is not None for column in pk):
                key = {column: values[column] for column in pk}
            elif alias:
                key = {alias: record[0]}
            else:
                # The original record remains reviewable by line. It cannot be
                # compared as an identity across snapshots without a stable key.
                key=None
                incomplete="no_accessible_rowid" if not pk else "ambiguous_key"
            yield _Row(key, values, index, line, record[0] if alias else None)
            if refresh:
                refresh()
        return incomplete
    finally:
        if stream is not None:
            stream.close()
        db.text_factory = old_factory
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, old_limit)


def _read_table(db, name, info, rows, index, row_limit, budget):
    """Never compare a sampled absence as a fact. Close the cursor on every early stop."""
    source = records(db, name, info, index)
    try:
        row_limit = min(row_limit, budget.rows)
        while True:
            try:
                row = next(source)
            except StopIteration as stop:
                return stop.value
            if len(rows) == row_limit:
                return "row_limit"
            identity = encode(row.key)
            if identity in rows:
                return "ambiguous_key"
            budget.remaining_bytes -= len(identity) + len(encode(row.values))
            if budget.remaining_bytes < 0:
                return "byte_limit"
            budget.rows -= 1
            rows[identity] = row
    finally:
        source.close()


class _Journal(IndexedRange):
    """Independent seekable event, window and schema sequences on the same scratch database."""
    def __init__(self, index, section):
        super().__init__(index)
        self.section = section
        self.bytes = 0
        self.digest = hashlib.sha256()

    def append(self, row, missing=False):
        body = encode(row)
        priority = 0 if missing else 1 if row.get("event") == "updated" else 3
        self._index.db.execute("INSERT INTO journal VALUES(?,?,?,?,?)",
                               (self.section,self.count,body,missing,priority))
        self.count += 1
        self.digest.update(body)
        self.bytes += len(body)

    def between(self, start, stop):
        for (body,) in self._index.db.execute("SELECT body FROM journal WHERE section=? "
                "AND n>=? AND n<? ORDER BY n", (self.section, start, stop)):
            yield json.loads(body)

    def blocks(self, start):
        yield from self._index.db.execute("SELECT n,body FROM journal WHERE section=? AND n>=? ORDER BY n",
                                          (self.section,start))

    def preview(self, limit):
        # Only the compatibility preview orders deleted and edited rows first.
        remaining = 8*1024**2
        for (body,) in self._index.db.execute("SELECT body FROM journal WHERE section=? "
                "ORDER BY priority,n LIMIT ?", (self.section,limit)):
            remaining -= len(body)
            yield json.loads(body)
            if remaining <= 0:
                break

    def small(self):
        # Keep direct Python callers' familiar list for small results only.
        return list(self) if self.bytes <= 512*1024 else self


class History:
    """Compare two consecutive storage-order row sets without keeping either table in RAM."""
    def __init__(self, max_rows_per_table=None, *, check=lambda: None, table=None, location=None):
        if max_rows_per_table is not None and (type(max_rows_per_table) is not int or max_rows_per_table < 1):
            raise Fault("SQLite 历史单表采样行数超出范围")
        self._limit, self.check, self.table, self.location = max_rows_per_table, check, table, location
        self._scratch = TemporaryIndex("""
            CREATE TABLE records(n INTEGER PRIMARY KEY, slot INTEGER, tab INTEGER, id BLOB,
                                 body BLOB, pos INTEGER, rid INTEGER, since INTEGER,
                                 UNIQUE(slot,tab,id));
            CREATE INDEX by_position ON records(slot,tab,pos);
            CREATE TABLE journal(section TEXT, n INTEGER, body BLOB, missing INTEGER, priority INTEGER,
                                 PRIMARY KEY(section,n)) WITHOUT ROWID;
            CREATE INDEX priority ON journal(section,priority,n);
            CREATE INDEX disappeared ON journal(n) WHERE missing=1;
        """)
        self._snapshots = _Journal(self._scratch,"snapshots")
        self._events = _Journal(self._scratch,"events")
        self.windows = _Journal(self._scratch,"windows")
        self.last = None
        self.partial = False
        self._tabs = {}
        self._slot = 0
        self._closing = {}

    def journals(self):
        return self._snapshots,self._events,self.windows

    def visibility(self):
        """Run lengths of physical lines suffice to resume the logical visibility intervals."""
        previous = None
        for tab,pos,since in self._scratch.db.execute(
                "SELECT tab,pos,since FROM records WHERE slot=? ORDER BY tab,pos",(self._slot,)):
            self.check()
            if previous and previous[0]==tab and previous[3]==since and previous[2]+1==pos:
                previous[2] = pos
            else:
                if previous:
                    yield previous
                previous = [tab,pos,pos,since]
        if previous:
            yield previous

    def restore(self, connection, ranges):
        """Re-read one complete anchor so no cached value can become a new current row."""
        self.last = anchor = self._snapshots[-1]
        tables, complete = _catalog(connection)
        if anchor["partial"] or not complete or tables.keys() != anchor["tables"].keys():
            raise Fault("WAL 续读锚点与数据库表清单不一致")
        seen = 0
        for tab,(name,info) in enumerate(sorted(tables.items())):
            self._tabs[name] = tab
            self._read(connection,name,info,tab,anchor["commit_index"])
            saved = anchor["tables"][name]
            if (info["partial"] or info["row_count"] != saved["row_count"]
                    or any(info.get(k) != saved.get(k) for k in SCHEMA_FIELDS)):
                raise Fault("WAL 续读锚点的表结构或行数不一致")
            seen += info["row_count"]
        db = self._scratch.db
        for tab,begin,end,since in ranges:
            self.check()
            if not 1<=begin<=end or not 0<=since<=anchor["commit_index"]:
                raise Fault("WAL 续读区间无效")
            n = db.execute("UPDATE records SET since=? WHERE slot=? AND tab=? AND pos BETWEEN ? AND ?",
                           (since,self._slot,tab,begin,end)).rowcount
            if n != end-begin+1:
                raise Fault("WAL 续读区间行数不一致")
            seen -= n
        if seen:
            raise Fault("WAL 续读记录有缺口")

    def capture(self, connection, commit_index):
        previous = self.last
        if (type(commit_index) is not int or commit_index < 0
                or previous and commit_index <= previous["commit_index"]):
            raise ValueError("commit_index")
        gap = bool(previous and commit_index != previous["commit_index"] + 1)
        snapshot = dict(commit_index=commit_index, tables={}, partial=gap, catalog_complete=False)
        if gap:
            snapshot["reason"] = "nonadjacent_commits"
        self._closing = self.location(commit_index) if self.location and commit_index else {}
        db = self._scratch.db
        self._slot = 1-self._slot
        db.execute("DELETE FROM records WHERE slot=?", (self._slot,))
        before = self._tabs
        self._tabs = {}
        try:
            connection.execute("PRAGMA trusted_schema=OFF")
            tables, complete = _catalog(connection)
        except (sqlite3.Error, UnicodeError, MemoryError):
            snapshot.update(partial=True, reason="catalog_error")
        else:
            snapshot["catalog_complete"] = complete
            if not complete:
                snapshot.update(partial=True, reason="catalog_limit")
            disappeared = complete and bool(before.keys() - tables.keys())
            if disappeared:
                snapshot.update(partial=True, reason="table_set_changed")
            remaining = MAX_SCHEMA_BYTES
            for tab, (name, info) in enumerate(sorted(tables.items())):
                self.check()
                if self.table is not None and name != self.table:
                    continue
                if remaining <= 0:
                    snapshot.update(partial=True,catalog_complete=False,reason="schema_bytes",first_unread_table=name)
                    break
                self._tabs[name] = tab
                prior = previous["tables"].get(name) if previous else None
                self._read(connection, name, info, tab, commit_index)
                snapshot["tables"][name] = info
                remaining -= len(encode(info))+len(encode(name))
                snapshot["partial"] |= info["partial"]
                if not previous or gap or prior is None and (disappeared or not previous["catalog_complete"]):
                    continue
                if prior:
                    if any(prior.get(k) != info.get(k) for k in SCHEMA_FIELDS):
                        info["comparison"] = "schema_changed"
                        snapshot["partial"] = True
                        continue
                    info["comparable_since"] = prior["comparable_since"]
                self._compare(name, tab, commit_index, before.get(name), prior, info)
        self.last = snapshot
        self._snapshots.append(snapshot)
        self.partial |= snapshot["partial"]
        return snapshot

    def _read(self, db, name, info, tab, index):
        source = records(db, name, info, index)
        count = 0
        issue = None
        try:
            while True:
                self.check()
                try:
                    row = next(source)
                except StopIteration as stop:
                    issue = stop.value
                    break
                except (sqlite3.Error, ValueError, MemoryError) as error:
                    issue = getattr(error, "sqlite_errorname", type(error).__name__)
                    break
                if count == self._limit:
                    issue = "row_limit"
                    break
                try:
                    self._scratch.db.execute("INSERT INTO records VALUES(NULL,?,?,?,?,?,?,?)",
                        (self._slot,tab,encode(row.key),encode(row.values),row.line,row.rowid,index))
                except sqlite3.IntegrityError:
                    issue = "ambiguous_key"
                    break
                count += 1
        finally:
            source.close()
        info.update(rows_read=count, row_count=None if issue else count,
                    partial=bool(issue), truncated=bool(issue), comparable_since=index)
        if issue:
            info.update(reason=issue, first_unread_line=count+1)

    def _compare(self, name, tab, index, prior_tab, prior, info):
        db = self._scratch.db
        # Keep physical line and rowid independently of the logical key. A row
        # shifted by a deletion is still the same row at a different coordinate.
        sql = """SELECT r.n,r.id,r.body,r.pos,r.rid,p.body,p.pos,p.rid,p.since
                 FROM records r LEFT JOIN records p ON p.slot=? AND p.tab=? AND p.id=r.id
                 WHERE r.slot=? AND r.tab=? ORDER BY r.pos"""
        for seq, key, body, line, rid, old, old_line, old_rid, since in db.execute(
                sql,(1-self._slot,prior_tab,self._slot,tab)):
            self.check()
            if old is None:
                if not prior or not prior["partial"]:
                    self._emit("inserted",name,index,key,body,line,rid)
                continue
            db.execute("UPDATE records SET since=? WHERE n=?", (since,seq))
            if old != body:
                current, earlier = json.loads(body), json.loads(old)
                diff = {column: {"before": earlier[column], "after": value}
                        for column, value in current.items() if encode(earlier[column]) != encode(value)}
                if diff:
                    self._emit("updated",name,index,key,body,line,rid,diff=diff,
                               prior_line=old_line,prior_rowid=old_rid)
        if info["partial"] or prior is None:
            return
        # Absence is meaningful only after exhausting the new table.
        missing = """SELECT p.id,p.body,p.pos,p.rid,p.since FROM records p
                     WHERE p.slot=? AND p.tab=? AND NOT EXISTS (
                         SELECT 1 FROM records r WHERE r.slot=? AND r.tab=? AND r.id=p.id)
                     ORDER BY p.pos"""
        for key, body, line, rid, since in db.execute(missing,(1-self._slot,prior_tab,self._slot,tab)):
            self.check()
            visible = dict(visible_commit_range=[since,index-1])
            if index-since <= 1024:
                visible["visible_commits"] = list(range(since,index))
            self._emit("deleted_in_later_commit",name,index,key,body,line,rid,**visible,
                       last_seen_commit=index-1,first_missing_commit=index)

    def _emit(self, kind, name, index, key, body, line, rid, **detail):
        missing = kind == "deleted_in_later_commit"
        event = {"event":kind, "table":name, "commit_index":index,
                 "evidence_state":"DISAPPEARED" if missing else "HISTORICAL",
                 "key":json.loads(key), "row":json.loads(body), "line":line, "rowid":rid,
                 "row_commit":index-1 if missing else index, **detail}
        if self._closing:
            event.update(tier="committed_wal_history", region="wal_commit", verified_commit=True,
                         confidence="verified_wal_commit", **self._closing)
        self._events.append(event,missing)

    def finish(self, *, final=True, stream=False):
        db = self._scratch.db
        for seq, body in db.execute("SELECT n,body FROM journal WHERE missing=1 ORDER BY n"):
            self.check()
            event = json.loads(body)
            name = event["table"]
            info = self.last["tables"].get(name)
            missing = None
            if final and info and info["comparable_since"] < event["commit_index"]:
                if db.execute("SELECT 1 FROM records WHERE slot=? AND tab=? AND id=?",
                              (self._slot,self._tabs[name],encode(event["key"]))).fetchone():
                    missing = False
                elif not info["partial"]:
                    missing = True
            event["missing_in_final"] = missing
            db.execute("UPDATE journal SET body=? WHERE section='events' AND n=?", (encode(event),seq))
        return {"snapshots":self._snapshots if stream else self._snapshots.small(),
                "events":self._events if stream else self._events.small(),
                "events_truncated":False,"partial":self.partial}
