"""S3. Score all physical occurrences against independently retained current and deleted rows."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"services/daemon"))
from forendock.mobile.sqlite_wal import scan_sqlite_residuals
from forendock.workspace import digest, fingerprint

WIDTHS = (1024, 4096, 8192)


def create(path, width, secure):
    data = [(k, "memo-"+hashlib.sha256(f"{width}/{k}".encode()).hexdigest()*3, k*19) for k in range(301, 461)]
    with closing(sqlite3.connect(path)) as db:
        db.execute(f"PRAGMA page_size={width}")
        db.execute(f"PRAGMA secure_delete={int(secure)}")
        db.execute("CREATE TABLE LedgerMemo(k INTEGER PRIMARY KEY, body TEXT, value INTEGER)")
        with db:
            db.executemany("INSERT INTO LedgerMemo VALUES(?,?,?)", data)
        with db:
            db.execute("DELETE FROM LedgerMemo WHERE k < 431")
        current = set(db.execute("SELECT * FROM LedgerMemo"))
    assert current == set(data[130:])
    return set(data[:130]), current


def score(info, deleted, live):
    rows = info["candidates"]
    structured = [c for c in rows if "rowid" in c and "values" in c]
    counts = Counter(dict(deleted_occurrences=0, live_occurrences=0, wrong_table=0, live_as_missing=0,
                          live_identified=0, deleted_as_live=0))
    hits, unknown, positions = set(), set(), set()
    for item in structured:
        key = int(item["rowid"])
        cells = item["values"]
        candidate = (key, *cells[1:]) if len(cells) == 3 and cells[0] is None and type(cells[1]) is str and type(cells[2]) is int else None
        hit, existing = candidate in deleted, candidate in live
        counts["deleted_occurrences"] += hit
        counts["live_occurrences"] += existing
        if hit:
            hits.add(candidate)
        if not (hit or existing):
            unknown.add(tuple(item["byte_range"]))
        counts["wrong_table"] += (hit or existing) and item.get("table_candidate") not in ("LedgerMemo", None)
        counts["live_as_missing"] += existing and item.get("evidence_state") == "DISAPPEARED"
        counts["live_identified"] += existing and item.get("evidence_state") == "LIVE_DUPLICATE"
        counts["deleted_as_live"] += hit and item.get("evidence_state") == "LIVE_DUPLICATE"
        positions.add(tuple(item["byte_range"]))
    qualified = len(structured)-counts["live_occurrences"]
    return dict(page_size=info["page_size"], physical=len(rows), structured=len(structured),
                distinct_physical_cells=len(positions), distinct_deleted_keys=len(hits),
                fragments=len(rows)-len(structured), unknown_structured=len(unknown),
                unclassified=len(rows)-len(structured)+len(unknown),
                complete_rate=[counts["deleted_occurrences"], qualified] if qualified else None,
                deleted_recall=[len(hits), len(deleted)], partial=info["partial"],
                duplicate_deleted_occurrences=counts["deleted_occurrences"]-len(hits),
                examples=[dict(page=c["page"], ranges=c["byte_ranges"], key=c["rowid"],
                               evidence_state=c.get("evidence_state")) for c in structured[:2]], **counts)


def matrix():
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        for width in WIDTHS:
            for secure in (False, True):
                path = root/f"{width}-{secure}.db"
                deleted, live = create(path, width, secure)
                before = fingerprint(path.stat()), digest(path)
                result = score(scan_sqlite_residuals(path), deleted, live)
                assert before == (fingerprint(path.stat()), digest(path))
                yield dict(sqlite_version=sqlite3.sqlite_version, secure_delete=secure, sha256=before[1], **result)


if __name__ == "__main__":
    for test in matrix():
        print(json.dumps(test, ensure_ascii=False))
