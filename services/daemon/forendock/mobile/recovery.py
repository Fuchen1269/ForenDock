"""Compare all recovered cells with present rows. Never infer deletion from free space."""
from __future__ import annotations

import hashlib
import sqlite3
from collections import Counter, defaultdict

from ..protocol import encode
from .history import _quote, _text, _value
from .pages import page_schema

STATES = {"CURRENT", "HISTORICAL", "DISAPPEARED", "EXPLICITLY_DELETED", "RESIDUAL_CANDIDATE",
          "LIVE_DUPLICATE", "FRAGMENT", "UNKNOWN"}


def _digest(data):
    return hashlib.sha256(encode(data)).hexdigest()


def _access(db, name, columns):
    alias = next((k for k in ("rowid", "_rowid_", "oid") if k not in {c.lower() for c, _ in columns}), None)
    if not alias:
        return None
    quoted = _quote(name)
    # SQLite encodes an INTEGER PRIMARY KEY alias as serial type 0. DESC primary keys can have a real index.
    pks = [r for r in db.execute(f"PRAGMA main.table_xinfo({quoted})") if r[5]]
    pk_alias = (len(pks) == 1 and (pks[0][2] or "").upper() == "INTEGER"
                and all(row[3] != "pk" for row in db.execute(f"PRAGMA main.index_list({quoted})")))
    projection = ["NULL" if pk_alias and pks[0][1] == name else f"t.{_quote(name)}" for name, _ in columns]
    return f"SELECT {','.join(projection)} FROM main.{quoted} AS t NOT INDEXED WHERE t.{alias}=? LIMIT 1"


def _same(values, item):
    if len(values) != len(item["values"]):
        return False
    for code, expected, value in zip(item["serial_types"], item["values"], values, strict=True):
        # REAL affinity may present an exactly representable on-disk integer as a REAL.
        if code == 7 and type(value) is float:
            value = repr(value)
        elif code in (1, 2, 3, 4, 5, 6, 8, 9) and type(value) is float and value.is_integer():
            value = int(value)
        if encode(expected) != encode(_value(value)):
            return False
    return True


class LiveRows:
    def __init__(self, db, budget=25000):
        self.db = db
        self.budget = budget
        self.tables = defaultdict(list)
        self.failed = False
        if db is not None:
            try:
                for name, columns in page_schema(db).values():
                    self.tables[len(columns)].append((name, _access(db, name, columns)))
            except (sqlite3.Error, UnicodeError):
                self.failed = True

    def check(self, item):
        if self.db is None:
            return [], "no_current_snapshot"
        checked = False
        complete = not self.failed
        matches = []
        old = self.db.text_factory
        try:
            self.db.text_factory = _text
            for name, query in self.tables[len(item["values"])]:
                if not query:
                    complete = False
                    continue
                if self.budget <= 0:
                    return matches, "lookup_budget"
                self.budget -= 1
                try:
                    raw = self.db.execute(query, (int(item["rowid"]),)).fetchone()
                    checked = True
                    if raw is not None and _same(raw, item):
                        matches.append(name)
                except (sqlite3.Error, UnicodeError, ValueError, OverflowError):
                    complete = False
        finally:
            self.db.text_factory = old
        status = "checked" if checked and complete else "incomplete" if not complete else "no_compatible_table"
        return matches, status


def annotate(info, live, check=lambda: None):
    counts, logical, physical = Counter(), set(), set()
    comparison = Counter()
    for item in info["candidates"]:
        check()
        if item.get("tier") == "committed_wal_history":
            state = "DISAPPEARED" if item.get("event") == "deleted_in_later_commit" else "HISTORICAL"
        else:
            position = [item.get(k) for k in ("region", "frame", "page", "byte_ranges", "byte_range")]
            item["physical_id"] = _digest(position)
            physical.add(item["physical_id"])
            if "rowid" in item and "values" in item:
                item["cell_digest"] = _digest([item["rowid"], item.get("serial_types"), item["values"]])
                item["duplicate_occurrence"] = item["cell_digest"] in logical
                logical.add(item["cell_digest"])
                present, status = live.check(item)
                item["matching_live_tables"] = present
                item["live_comparison"] = status
                comparison[status] += 1
                state = ("LIVE_DUPLICATE" if present else "UNKNOWN" if status != "checked"
                         or item.get("region", "").startswith("wal_") else "RESIDUAL_CANDIDATE")
            else:
                state = "FRAGMENT" if item.get("tier") == "unallocated_fragment" else "UNKNOWN"
        item["evidence_state"] = state
        counts[state] += 1
    info.update(evidence_counts=dict(counts), distinct_cells=len(logical), physical_occurrences=len(physical),
                comparison_counts=dict(comparison), structured_cells=sum(comparison.values()))
    if comparison["lookup_budget"] or comparison["incomplete"]:
        info.update(partial=True, comparison_partial=True)
    return info
