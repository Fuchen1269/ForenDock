"""Read ordinary SQLite records with P1's budgets, key handling and exact blob representation."""
from __future__ import annotations

import re
import string

from ..protocol import Fault, encode
from .history import MAX_SCHEMA_BYTES, MAX_SCHEMA_OBJECTS, MAX_TABLES, _Budget, _catalog, _quote, _read_table

# SQLite identifier comparisons fold ASCII only. Ä and ä may be distinct tables.
ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


class Tables:
    def __init__(self, db, batch):
        self.db, self.batch = db, batch
        self.catalog, complete = _catalog(db)
        if not complete:
            batch.summary["partial"] = True
        self.budget = _Budget(rows=20_000, remaining_bytes=24 * 1024**2)
        self.names = {name.translate(ASCII_LOWER): name for name in self.catalog}
        self.fts = {}
        self._columns = {}
        self._schema_bytes = MAX_SCHEMA_BYTES
        self._charge(self.catalog)
        self._fts_storage()

    def _charge(self, metadata):
        self._schema_bytes -= len(encode(metadata))
        if self._schema_bytes < 0:
            raise Fault("应用表结构超出预算")

    def _issue(self, name, issue):
        self.batch.summary.setdefault("coverage_issues", {})[name] = issue
        self.batch.summary["partial"] = True

    def _fts_storage(self):
        # Read FTS5 storage directly. Do not invoke virtual table search or
        # evaluate external-content table expressions from the schema.
        kinds = {}
        for i, (_, name, kind, *_) in enumerate(self.db.execute("PRAGMA main.table_list")):
            if i >= MAX_SCHEMA_OBJECTS:
                self.batch.summary["partial"] = True
                break
            if kind in {"virtual", "shadow"}:
                self._charge(name)
                kinds[name] = kind
        cursor = self.db.execute("SELECT name,sql FROM main.sqlite_schema "
                                 "WHERE type='table' AND rootpage=0 LIMIT ?", (MAX_TABLES + 1,))
        for i, (name, sql) in enumerate(cursor):
            if i >= MAX_TABLES:
                self.batch.summary["partial"] = True
                break
            if kinds.get(name) != "virtual" or not sql or not re.search(r"\bUSING\s+fts5\s*\(", sql, re.I):
                continue
            shadow = name + "_content"
            if kinds.get(shadow) != "shadow" or re.search(r"[(,]\s*content\s*=", sql, re.I):
                self._issue(name, "fts_content_unavailable")
                continue
            info = self.db.execute("SELECT rootpage FROM main.sqlite_schema WHERE type='table' AND name=?",
                                   (shadow,)).fetchone()
            if not info or info[0] <= 0:
                self._issue(name, "fts_content_unavailable")
                continue
            table = name.translate(ASCII_LOWER)
            self.fts[table] = (shadow, dict(rootpage=info[0], without_rowid=False))
            self.names[table] = name

    def columns(self, table):
        if table not in self._columns:
            name = self.names[table]
            columns = []
            for row in self.db.execute(f"PRAGMA main.table_xinfo({_quote(name)})"):
                if row[6] == 1:
                    continue
                if len(columns) >= 1024:
                    raise Fault("应用表列数超出预算")
                self._charge(row[1])
                columns.append(row[1])
            self._columns[table] = columns
        return self._columns[table]

    def rows(self, table):
        if table not in self.names:
            return
        name = self.names[table]
        storage, info = self.fts.get(table, (name, self.catalog.get(name)))
        rows = {}
        first = "columns" not in info
        issue = _read_table(self.db, storage, info, rows, 0, 20_000, self.budget)
        if first:
            self._charge(info)
            if table not in self.fts:
                self._columns[table] = info["columns"]
        if issue:
            self._issue(name, issue)
        if table in self.fts:
            cols = self.columns(table)
            if set(info["columns"]) != {"id", *(f"c{i}" for i in range(len(cols)))}:
                raise Fault("FTS5 存储列不匹配")
        for row in rows.values():
            self.batch.check()
            locator = {"table": name, "key": row.key, "rowid": row.rowid, "line": row.line}
            values = row.values
            if table in self.fts:
                locator["storage_table"] = storage
                values = {column: values[f"c{i}"] for i, column in enumerate(cols)}
            yield locator, values
