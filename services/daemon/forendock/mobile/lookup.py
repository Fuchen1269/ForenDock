"""Candidate indexes only. Reconciliation still decides scope, versions and conflicting fields."""
from __future__ import annotations

import json
import re

from .reconcile import timestamp

# Bound the index expansion for long or highly diverse messages. An overflow
# posting means "also inspect this row", never "ignore the rest of this row".
PAIR = re.compile(r"(?=([\u3400-\u9fff]{2}))")
MAX_PAIRS = 128
# Outside the supported calendar. A separate field may supply the exact time.
CHECK_TIME = -(2**63)
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS mobile_lookup(
        seq INTEGER PRIMARY KEY, run_id TEXT, mid TEXT, sec INTEGER, namespace TEXT, linked INTEGER)""",
    "CREATE INDEX IF NOT EXISTS mobile_mid ON mobile_lookup(mid)",
    "CREATE INDEX IF NOT EXISTS mobile_sec ON mobile_lookup(sec)",
    "CREATE INDEX IF NOT EXISTS mobile_namespace ON mobile_lookup(namespace,run_id)",
    "CREATE INDEX IF NOT EXISTS mobile_linked ON mobile_lookup(run_id) WHERE linked=1",
    "CREATE INDEX IF NOT EXISTS mobile_obs_id ON mobile_observations(obs_id)",
    "CREATE INDEX IF NOT EXISTS mobile_global_errors ON mobile_unknowns(obs_id) WHERE obs_id IS NULL",
    """CREATE TABLE IF NOT EXISTS mobile_pairs(
        pair TEXT, seq INTEGER, PRIMARY KEY(pair,seq)) WITHOUT ROWID""",
)


def index_row(db, seq, run_id, item, search):
    mid = item.get("msg_id")
    mid = str(mid) if type(mid) in (int, str) else None
    extra = dict(item.get("fields") or {})
    if isinstance(item.get("extra_fields"), dict):
        extra.update(item["extra_fields"])
    sent = item.get("sent_ts")
    when = timestamp(sent if sent is not None else extra.get("sent_ts"), item.get("sent_ns", 0))
    sec = None if when is None else when // 10**9
    ns = item.get("namespace")
    linked = (item.get("source_kind") == "wal_history" or item.get("parent_msg_id") is not None
              or item.get("reply_to_msg_id") is not None or "reply_to_msg_id" in extra)
    db.execute("INSERT INTO mobile_lookup VALUES(?,?,?,?,?,?)",
               (seq, run_id, mid, sec, ns if isinstance(ns, str) else None, linked))
    pairs = set()
    for match in PAIR.finditer(search):
        pairs.add(match[1])
        if len(pairs) > MAX_PAIRS:
            pairs = {""}
            break
    if pairs:
        db.executemany("INSERT INTO mobile_pairs VALUES(?,?)", ((pair, seq) for pair in pairs))


def index_detail(db, seq, table, item, body):
    # The store also accepts independent projections. A detail need not be
    # duplicated in the observation text. Include uncertain hits for final filtering.
    if table == "field_values":
        if (item.get("path") or [None])[0] == "raw_fields":
            return
        field = item.get("field")
        if field == "reply_to_msg_id":
            db.execute("UPDATE mobile_lookup SET linked=1 WHERE seq=?", (seq,))
        elif field == "sent_ts":
            db.execute("UPDATE mobile_lookup SET sec=? WHERE seq=? AND sec IS NULL", (CHECK_TIME, seq))
    if not body.isascii() and PAIR.search(body):
        db.execute("INSERT OR IGNORE INTO mobile_pairs VALUES('',?)", (seq,))


def initialize(ws):
    for statement in SCHEMA:
        ws.db.execute(statement)
    if ws.get("schema", "mobile_lookup") != 1:
        for seq, run, body, search in ws.db.execute("SELECT rowid,run_id,body,search FROM mobile_observations"):
            index_row(ws.db, seq, run, json.loads(body), search)
        for table in ("field_values", "attachments"):
            for seq, body in ws.db.execute(f"""SELECT o.rowid,d.body FROM mobile_{table} d
                    JOIN mobile_observations o USING(run_id,obs_id)"""):
                index_detail(ws.db, seq, table, json.loads(body), body)
        ws.put("schema", "mobile_lookup", 1)


def candidates(db, *, msg_id, start, end, text):
    """Expand hits to *all* observations of those IDs before evaluating a fused predicate."""
    if msg_id is not None:
        sql, args = "SELECT seq FROM mobile_lookup WHERE mid=?", (msg_id,)
    elif start is not None or end is not None:
        # Seconds are a coarse index key. The final comparison uses integer nanoseconds.
        lo = start // 10**9 if start is not None else -2**63
        hi = end // 10**9 if end is not None else 2**63 - 1
        sql, args = "SELECT seq FROM mobile_lookup WHERE sec BETWEEN ? AND ? OR sec=?", (lo, hi, CHECK_TIME)
    elif len(text) == 2 and PAIR.match(text):
        sql, args = "SELECT seq FROM mobile_pairs WHERE pair IN ('',?)", (text,)
    else:
        return None
    # Mapping a missing ID can join an otherwise unrelated candidate. Use the full
    # projection when there are explicit identity decisions.
    if db.execute("""SELECT 1 FROM mobile_decisions
                     WHERE json_extract(body,'$.action')='confirm_mapping' LIMIT 1""").fetchone():
        return None
    hits = db.execute(f"""WITH hits AS MATERIALIZED ({sql})
        SELECT seq FROM hits UNION SELECT seq FROM mobile_lookup WHERE mid IN
        (SELECT mid FROM mobile_lookup WHERE seq IN hits)""", args)
    return [r[0] for r in hits]


def standalone_trace(db, obs_id):
    """Use a point lookup only if the occurrence has no possible external edges."""
    if obs_id is None or db.execute("SELECT 1 FROM mobile_decisions LIMIT 1").fetchone():
        return None
    hits = db.execute("""SELECT o.run_id,l.mid,l.namespace FROM mobile_observations o
        JOIN mobile_lookup l ON l.seq=o.rowid WHERE o.obs_id=? LIMIT 2""", (obs_id,)).fetchall()
    if len(hits) != 1:
        return None
    run, mid, ns = hits[0]
    if not ns or ns == "unknown" or mid is None:
        return None
    # A second source sharing the namespace may affect missing-field reasons.
    if db.execute("SELECT 1 FROM mobile_lookup WHERE namespace=? AND run_id<>? LIMIT 1", (ns, run)).fetchone():
        return None
    if db.execute("SELECT 1 FROM mobile_lookup WHERE run_id=? AND linked=1 LIMIT 1", (run,)).fetchone():
        return None
    if db.execute("SELECT 1 FROM mobile_relations WHERE run_id=? LIMIT 1", (run,)).fetchone():
        return None
    return [r[0] for r in db.execute("SELECT seq FROM mobile_lookup WHERE mid=?", (mid,))]
