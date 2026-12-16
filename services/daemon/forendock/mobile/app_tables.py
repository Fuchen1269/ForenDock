"""Read ordinary SQLite records with P1's budgets, key handling and exact blob representation."""
from __future__ import annotations

import re
import string
import sqlite3

from ..protocol import Fault, encode
from .history import MAX_SCHEMA_BYTES, MAX_SCHEMA_OBJECTS, MAX_TABLES, _catalog, _quote, records

# SQLite identifier comparisons fold ASCII only. Ä and ä may be distinct tables.
ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


class Tables:
    def __init__(self, db, batch):
        self.db, self.batch = db, batch
        self.catalog, complete = _catalog(db)
        self.complete = complete
        self.reads = {}
        if not complete:
            batch.summary["partial"] = True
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
        # Read FTS storage directly. Do not invoke virtual table search or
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
            version = re.search(r"\bUSING\s+fts([345])\s*\(", sql or "", re.I)
            if kinds.get(name) != "virtual" or not version:
                continue
            shadow = name + "_content"
            if kinds.get(shadow) != "shadow" or re.search(r"[(,]\s*(?:content|(?:un)?compress)\s*=", sql, re.I):
                self._issue(name, "fts_content_unavailable")
                continue
            info = self.db.execute("SELECT rootpage FROM main.sqlite_schema WHERE type='table' AND name=?",
                                   (shadow,)).fetchone()
            if not info or info[0] <= 0:
                self._issue(name, "fts_content_unavailable")
                continue
            table = name.translate(ASCII_LOWER)
            # Posting lists, dictionaries and per-document sizes are not additional message occurrences.
            suffixes = ("content","data","idx","docsize","config","segments","segdir","stat")
            shadows = [name+"_"+s for s in suffixes if kinds.get(name+"_"+s) == "shadow"]
            self.fts[table] = (shadow, dict(rootpage=info[0], without_rowid=False,
                                           fts_version=int(version[1]), shadows=shadows))
            self.names[table] = name

    def columns(self, table):
        if table not in self._columns:
            name = self.names[table]
            columns = []
            for row in self.db.execute(f"PRAGMA main.table_xinfo({_quote(name)})"):
                if row[6] == 1:
                    continue
                self._charge(row[1])
                columns.append(row[1])
            self._columns[table] = columns
        return self._columns[table]

    def coverage(self):
        """Measure denominators on the same query-only snapshot, including unmatched tables."""
        entries = []
        for table, name in self.names.items():
            self.batch.check()
            storage, info = self.fts.get(table, (name, self.catalog.get(name)))
            item = {"table": name, "rows": None, "columns": None, "read": self.reads.get(name, 0),
                    "visited": name in self.reads, "rootpage": info.get("rootpage")}
            if route := getattr(self.batch, "routes", {}).get(name):
                item["routing"] = route
            if storage != name:
                item["storage_table"] = storage
                item["fts_version"] = info["fts_version"]
                item["index_storage"] = dict(source_kind="fts_index", record_status="indexed", tables=info["shadows"])
            problem = self.batch.summary.get("coverage_issues", {}).get(name)
            if problem:
                item["issue"] = problem
            try:
                item["columns"] = self.columns(table)
                item["rows"] = self.db.execute(
                    f"SELECT count(*) FROM main.{_quote(storage)} NOT INDEXED").fetchone()[0]
            except (sqlite3.Error, Fault, UnicodeError) as exc:
                item["count_error"] = getattr(exc, "sqlite_errorname", type(exc).__name__)
            entries.append(item)
        for name, issue in self.batch.summary.get("coverage_issues", {}).items():
            if name not in self.names.values():
                entries.append({"table": name, "issue": issue, "rows": None, "columns": None,
                                "read": 0, "visited": False})
        return {"tables": entries, "catalog_complete": self.complete}

    def rows(self, table):
        if table not in self.names:
            return
        name = self.names[table]
        storage, info = self.fts.get(table, (name, self.catalog.get(name)))
        cursor = self.batch.position(name) if hasattr(self.batch,"position") else {}
        offset = cursor.get("line",0)
        cols = self.columns(table) if table in self.fts else None
        if cols is not None:
            modern = info["fts_version"] == 5
            keys = [f"c{i}" if modern else f"c{i}{c}" for i,c in enumerate(cols)]
            expected = ["id" if modern else "docid", *keys]
        first = "columns" not in info
        source = records(self.db, storage, info, offset=offset, after=cursor.get("rowid"))
        self.reads[name] = max(offset, self.reads.get(name,0))
        try:
            while True:
                self.batch.check()
                try:
                    row = next(source)
                except StopIteration as stop:
                    if stop.value:
                        self._issue(name, stop.value)
                    break
                except (sqlite3.Error, UnicodeError) as exc:
                    self._issue(name, getattr(exc,"sqlite_errorname",type(exc).__name__))
                    break
                if first:
                    self._charge(info)
                    first = False
                    if cols is not None and info["columns"] != expected:
                        self._issue(name, "fts_storage_columns_mismatch")
                        break
                self.reads[name] = row.line
                locator = {"table":name, "key":row.key, "rowid":row.rowid, "line":row.line}
                values = row.values
                if any(isinstance(v,dict) and "sqlite_ref" in v for v in values.values()):
                    self._issue(name,"deferred_sqlite_fields")
                if cols is not None:
                    locator["storage_table"] = storage
                    values = {column: values[key] for column,key in zip(cols,keys,strict=True)}
                yield locator, values
                if hasattr(self.batch, "step"):
                    self.batch.step(dict(table=name, line=row.line, rowid=row.rowid))
        finally:
            source.close()
        if first and "columns" in info:
            self._charge(info)
        if "columns" in info and table not in self.fts:
            self._columns[table] = info["columns"]
