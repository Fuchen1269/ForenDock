"""Logical row differences between adjacent, independently opened SQLite snapshots."""
from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass

from ..protocol import Fault, encode

MAX_TABLES = 256
MAX_SCHEMA_OBJECTS = 4096
MAX_SNAPSHOT_ROWS = 50_000
MAX_SNAPSHOT_BYTES = 8 * 1024**2
MAX_SCHEMA_BYTES = 2 * 1024**2
MAX_EVENTS = 10_000
MAX_EVENT_BYTES = 8 * 1024**2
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
    for position, (_, name, kind, _, without_rowid, *_) in enumerate(cursor):
        if position >= MAX_SCHEMA_OBJECTS:
            complete = False
            break
        if kind != "table" or name.lower().startswith("sqlite_"):
            continue
        if len(tables) >= MAX_TABLES:
            complete = False
            break
        if len(name.encode()) > 8192 or "\0" in name:
            complete = False
            continue
        tables[name] = {"without_rowid": bool(without_rowid)}
    for name, root in db.execute("SELECT name, rootpage FROM main.sqlite_schema WHERE type='table' LIMIT ?",
                                 (MAX_SCHEMA_OBJECTS,)):
        if name in tables:
            tables[name]["rootpage"] = root
    return tables, complete


def snapshot_schema(db):
    tables, complete = _catalog(db)
    return {"tables": sorted(tables), "table_count": len(tables), "partial": not complete}


@dataclass(slots=True)
class _Row:
    key: dict
    values: dict
    first_seen: int
    line: int
    rowid: int | None = None


@dataclass(slots=True)
class _Budget:
    rows: int = MAX_SNAPSHOT_ROWS
    remaining_bytes: int = MAX_SNAPSHOT_BYTES


def _read_table(db, name, info, rows, index, row_limit, budget):
    """Return a coverage issue, if any. Never use a sampled absence as a fact."""
    quoted = _quote(name)
    fields = list(db.execute(f"PRAGMA main.table_xinfo({quoted})"))
    columns = [field[1] for field in fields]
    pk = [field[1] for field in sorted(fields, key=lambda f: f[5]) if field[5]]
    names = {column.lower() for column in columns}
    alias = None if info["without_rowid"] else next(
        (s for s in ("rowid", "_rowid_", "oid") if s not in names), None)
    info.update(columns=columns, column_types=[field[2] for field in fields],
                primary_key=pk, rowid_alias=alias)
    if not columns or not info.get("rootpage"):
        return "invalid_schema"
    if not pk and not alias:
        return "no_accessible_rowid"

    # Scan the table B-tree in storage order, without sorting the entire table
    # just to take a sample. Hidden rowid aliases never overwrite user fields.
    prefix = f"t.{alias}, " if alias else ""
    query = f"SELECT {prefix}t.* FROM main.{quoted} AS t NOT INDEXED LIMIT ?"
    old_factory = db.text_factory
    old_limit = db.getlimit(sqlite3.SQLITE_LIMIT_LENGTH)
    # Virtual generated columns can each produce a full-length value in one row.
    virtual = sum(field[6] == 2 for field in fields)
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, min(old_limit, 4 * 1024**2 // (virtual + 1)))
    db.text_factory = _text
    try:
        row_limit = min(row_limit, budget.rows)
        for line, record in enumerate(db.execute(query, (row_limit + 1,)), 1):
            if len(rows) == row_limit:
                return "row_limit"
            values = dict(zip(columns, map(_value, record[1:] if alias else record), strict=True))
            # Ordinary SQLite PRIMARY KEYs can contain NULLs. Multiple such
            # records may coexist, so fall back to their physical rowids.
            if pk and all(values[column] is not None for column in pk):
                key = {column: values[column] for column in pk}
            elif alias:
                key = {alias: record[0]}
            else:
                return "ambiguous_key"
            identity = encode(key)
            if identity in rows:
                return "ambiguous_key"
            size = len(identity) + len(encode(values))
            budget.remaining_bytes -= size
            if budget.remaining_bytes < 0:
                return "byte_limit"
            budget.rows -= 1
            rows[identity] = _Row(key, values, index, line, record[0] if alias else None)
    finally:
        db.text_factory = old_factory
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, old_limit)


class History:
    """Keep two bounded snapshots in memory and retain only their changes."""

    def __init__(self, max_rows_per_table):
        if type(max_rows_per_table) is not int or not 1 <= max_rows_per_table <= MAX_SNAPSHOT_ROWS:
            raise Fault("SQLite 历史单表采样行数超出范围")
        self._limit = max_rows_per_table
        self._snapshots = []
        self._previous = {}
        self._events = []
        self._schema_bytes = MAX_SCHEMA_BYTES
        self._event_bytes = MAX_EVENT_BYTES
        self._events_truncated = False

    def capture(self, connection, commit_index):
        """The caller provides a fresh immutable connection and a progress timeout."""
        previous = self._snapshots[-1] if self._snapshots else None
        if (type(commit_index) is not int or commit_index < 0
                or (previous and commit_index <= previous["commit_index"])):
            raise ValueError("commit_index")
        gap = bool(previous and commit_index != previous["commit_index"] + 1)
        snapshot = {"commit_index": commit_index, "tables": {}, "partial": gap, "catalog_complete": False}
        self._snapshots.append(snapshot)
        current = {}
        budget = _Budget()
        try:
            connection.execute("PRAGMA trusted_schema=OFF")
            tables, complete = _catalog(connection)
        except (sqlite3.Error, UnicodeError, MemoryError):
            snapshot.update(partial=True, reason="catalog_error")
            self._previous = {}
            return
        snapshot["catalog_complete"] = complete
        if not complete:
            snapshot.update(partial=True, reason="catalog_limit")
        # A rename or DROP does not establish any row-level deletions. Do not
        # label a table appearing at the same time as a batch of fresh inserts.
        disappeared = complete and bool(self._previous.keys() - tables.keys())
        if disappeared:
            snapshot.update(partial=True, reason="table_set_changed")
        for name, info in sorted(tables.items()):
            if not budget.rows or budget.remaining_bytes <= 0 or self._schema_bytes <= 0:
                snapshot.update(partial=True, catalog_complete=False, reason="snapshot_limit")
                break
            rows = {}
            try:
                issue = _read_table(connection, name, info, rows, commit_index, self._limit, budget)
            except (sqlite3.Error, ValueError, MemoryError):
                issue = "read_error"
            info.update(rows_read=len(rows), row_count=None if issue else len(rows),
                        partial=bool(issue), truncated=bool(issue), comparable_since=commit_index)
            if issue:
                info["reason"] = issue
                snapshot["partial"] = True
            self._schema_bytes -= len(encode(name)) + len(encode(info))
            if self._schema_bytes < 0:
                snapshot.update(partial=True, catalog_complete=False, reason="schema_limit")
                break
            snapshot["tables"][name] = info
            current[name] = rows
            if not previous or gap:
                continue
            prior = previous["tables"].get(name)
            if prior is None and (disappeared or not previous["catalog_complete"]):
                continue
            if prior:
                if any(prior.get(k) != info.get(k) for k in SCHEMA_FIELDS):
                    info["comparison"] = "schema_changed"
                    snapshot["partial"] = True
                    continue
                info["comparable_since"] = prior["comparable_since"]
            if not self._events_truncated:
                self._compare(name, rows, commit_index, prior, info)
        self._previous = current

    def _compare(self, name, rows, index, prior, info):
        previous = self._previous.get(name, {})
        for identity, row in rows.items():
            old = previous.get(identity)
            if not old:
                if not prior or not prior["partial"]:
                    self._emit("inserted", name, index, row)
                continue
            row.first_seen = old.first_seen
            diff = {column: {"before": old.values[column], "after": value}
                    for column, value in row.values.items()
                    if old.values[column] != value or type(old.values[column]) is not type(value)}
            if diff:
                self._emit("updated", name, index, row, diff=diff)
        if not info["partial"]:
            for identity, row in previous.items():
                if identity not in rows:
                    self._emit("deleted_in_later_commit", name, index, row,
                               visible_commits=list(range(row.first_seen, index)),
                               last_seen_commit=index-1, first_missing_commit=index)

    def _emit(self, kind, name, index, row, **detail):
        if self._events_truncated:
            return
        event = {"event": kind, "table": name, "commit_index": index,
                 "key": row.key, "row": row.values, **detail}
        self._event_bytes -= len(encode(event)) + 32  # reserve missing_in_final
        if self._event_bytes < 0 or len(self._events) >= MAX_EVENTS:
            self._events_truncated = True
            return
        self._events.append(event)

    def finish(self):
        for event in self._events:
            if event["event"] != "deleted_in_later_commit":
                continue
            name = event["table"]
            info = self._snapshots[-1]["tables"].get(name)
            missing = None
            if info and info["comparable_since"] < event["commit_index"]:
                if encode(event["key"]) in self._previous[name]:
                    missing = False
                elif not info["partial"]:
                    missing = True
            event["missing_in_final"] = missing
        return {"snapshots": self._snapshots, "events": self._events,
                "events_truncated": self._events_truncated,
                "partial": self._events_truncated or any(s["partial"] for s in self._snapshots)}
