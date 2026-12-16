"""Candidate indexes only. Reconciliation still decides scope, versions and conflicting fields."""
from __future__ import annotations

import json
import re

from ..protocol import encode
from .reconcile import REPORTS, _active, timestamp

# Bound the index expansion for long or highly diverse messages. An overflow
# posting means "also inspect this row", never "ignore the rest of this row".
PAIR = re.compile(r"(?=([\u3400-\u9fff]{2}))")
MAX_PAIRS = 128
# Outside the supported calendar. A separate field may supply the exact time.
CHECK_TIME = -(2**63)
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS mobile_subsecond(seq INTEGER PRIMARY KEY, nano INTEGER NOT NULL)",
    """CREATE TABLE IF NOT EXISTS mobile_activity(
        seq INTEGER PRIMARY KEY, platform TEXT, device TEXT, user_space TEXT, package TEXT, event TEXT,
        sec INTEGER, nano INTEGER)""",
    "CREATE INDEX IF NOT EXISTS activity_time ON mobile_activity(sec,nano)",
    "CREATE INDEX IF NOT EXISTS activity_scope ON mobile_activity(platform,device,user_space,package,event)",
    """CREATE TABLE IF NOT EXISTS mobile_im(
        seq INTEGER PRIMARY KEY, run_id TEXT, family TEXT, chat TEXT, actor TEXT, role TEXT)""",
    "CREATE INDEX IF NOT EXISTS mobile_im_room ON mobile_im(run_id,family,chat,actor,role)",
    "CREATE INDEX IF NOT EXISTS mobile_im_contact ON mobile_im(family,actor) WHERE role='contact'",
    """CREATE TABLE IF NOT EXISTS mobile_lookup(
        seq INTEGER PRIMARY KEY, run_id TEXT, mid TEXT, sec INTEGER, namespace TEXT, linked INTEGER)""",
    "CREATE INDEX IF NOT EXISTS mobile_mid ON mobile_lookup(mid)",
    "CREATE INDEX IF NOT EXISTS mobile_sec ON mobile_lookup(sec)",
    "CREATE INDEX IF NOT EXISTS mobile_namespace ON mobile_lookup(namespace,run_id)",
    "CREATE INDEX IF NOT EXISTS mobile_linked ON mobile_lookup(run_id) WHERE linked=1",
    "CREATE INDEX IF NOT EXISTS mobile_obs_id ON mobile_observations(obs_id)",
    """CREATE INDEX IF NOT EXISTS mobile_attachment_digest
       ON mobile_attachments(lower(json_extract(body,'$.sha256')),run_id,obs_id)""",
    "CREATE INDEX IF NOT EXISTS mobile_global_errors ON mobile_unknowns(obs_id) WHERE obs_id IS NULL",
    """CREATE TABLE IF NOT EXISTS mobile_alt_mid(
        mid TEXT, seq INTEGER, PRIMARY KEY(mid,seq)) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS mobile_alt_seq ON mobile_alt_mid(seq)",
    """CREATE TABLE IF NOT EXISTS mobile_alias(
        target TEXT PRIMARY KEY, source TEXT, mid TEXT) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS mobile_alias_mid ON mobile_alias(mid)",
    "CREATE TABLE IF NOT EXISTS mobile_extra_seq(seq INTEGER PRIMARY KEY, search TEXT)",
    """CREATE TABLE IF NOT EXISTS mobile_scopes(
        run_id TEXT, namespace TEXT, scope TEXT, PRIMARY KEY(run_id,namespace,scope)) WITHOUT ROWID""",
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
    if when is not None and when%10**9 and not item.get("artifact"):
        db.execute("INSERT INTO mobile_subsecond VALUES(?,?)",(seq,when%10**9))
    if item.get("im_role"):
        from .im import key
        db.execute("INSERT INTO mobile_im VALUES(?,?,?,?,?,?)",(seq,run_id,item.get("im_scope",item["app_family"]),
                   key(item.get("chat_id")),key(item.get("sender_id")),item["im_role"]))
    if item.get("artifact") or item.get("im_role"):
        db.execute("INSERT INTO mobile_activity VALUES(?,?,?,?,?,?,?,?)",
                   (seq,item.get("platform"),item.get("device"),item.get("user_space"),item.get("app_package"),
                    item.get("activity_event",item["event_type"]),sec,None if when is None else when%10**9))
    ns = item.get("namespace")
    linked = (item.get("source_kind") == "wal_history" or item.get("parent_msg_id") is not None
              or item.get("reply_to_msg_id") is not None or "reply_to_msg_id" in extra)
    db.execute("INSERT INTO mobile_lookup VALUES(?,?,?,?,?,?)",
               (seq, run_id, mid, sec, ns if isinstance(ns, str) else None, linked))
    _alternatives(db, seq, run_id, item)
    pairs = set()
    for match in PAIR.finditer(search):
        pairs.add(match[1])
        if len(pairs) > MAX_PAIRS:
            pairs = {""}
            break
    if pairs:
        db.executemany("INSERT INTO mobile_pairs VALUES(?,?)", ((pair, seq) for pair in pairs))


def _alternatives(db, seq, run_id, item):
    for key in ("server_msg_id", "local_msg_id"):
        value = item.get(key)
        if type(value) in (str, int) and str(value).strip() and str(value) != str(item.get("msg_id")):
            db.execute("INSERT OR IGNORE INTO mobile_alt_mid VALUES(?,?)", (str(value),seq))
    scope = [item.get(k) for k in ("device", "user_space", "app_family", "account_id")]
    db.execute("INSERT OR IGNORE INTO mobile_scopes VALUES(?,?,?)",
               (run_id, encode(item.get("namespace")).decode(), encode(scope).decode()))


def index_detail(db, seq, table, item, body, observation=None):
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
        own = (observation or {}).get("fields", {})
        if field in own and encode(own[field]) == encode(item.get("value")):
            return
    # Only values not already serialized into the observation need a second projection.
    db.execute("""INSERT INTO mobile_extra_seq VALUES(?,?) ON CONFLICT(seq)
                  DO UPDATE SET search=search||char(10)||excluded.search""", (seq,body.casefold()))
    if not body.isascii() and PAIR.search(body):
        db.execute("INSERT OR IGNORE INTO mobile_pairs VALUES('',?)", (seq,))


def index_mapping(db, target):
    """Maintain just effective observation-specific ID bindings. History stays append-only."""
    db.execute("DELETE FROM mobile_alias WHERE target=?", (target,))
    stack = _active(json.loads(r[0]) for r in db.execute(
        "SELECT body FROM mobile_decisions WHERE target_id=? ORDER BY version", (target,)))
    decision = stack.get(target, {})
    value, uri = decision.get("value"), decision.get("source_uri")
    if (decision.get("action") == "confirm_mapping" and uri and target != uri
            and isinstance(value, dict) and type(value.get("msg_id")) in (int,str)):
        db.execute("INSERT INTO mobile_alias VALUES(?,?,?)", (target,uri,str(value["msg_id"])))


def initialize(ws):
    for statement in SCHEMA:
        ws.db.execute(statement)
    version = ws.get("schema", "mobile_lookup")
    if version != 2:
        for seq, run, body, search in ws.db.execute("SELECT rowid,run_id,body,search FROM mobile_observations"):
            if version == 1:
                _alternatives(ws.db, seq, run, json.loads(body))
            else:
                index_row(ws.db, seq, run, json.loads(body), search)
        ws.db.execute("DELETE FROM mobile_extra_seq")
        for table in ("field_values", "attachments"):
            for seq, body, parent in ws.db.execute(f"""SELECT o.rowid,d.body,o.body FROM mobile_{table} d
                    JOIN mobile_observations o USING(run_id,obs_id)"""):
                index_detail(ws.db, seq, table, json.loads(body), body, json.loads(parent))
        for target, in ws.db.execute("SELECT DISTINCT target_id FROM mobile_decisions"):
            index_mapping(ws.db, target)
        ws.put("schema", "mobile_lookup", 2)
    if not ws.get("schema","mobile_subsecond"):
        if version in (1,2):
            for seq,body in ws.db.execute("""SELECT o.rowid,o.body FROM mobile_observations o
                         JOIN mobile_lookup l ON l.seq=o.rowid WHERE l.sec IS NOT NULL"""):
                item = json.loads(body)
                extra = {**(item.get("fields") or {}),**(item.get("extra_fields") or {})}
                sent = item.get("sent_ts")
                t = timestamp(sent if sent is not None else extra.get("sent_ts"),item.get("sent_ns",0))
                if t is not None and t%10**9 and not item.get("artifact"):
                    ws.db.execute("INSERT INTO mobile_subsecond VALUES(?,?)",(seq,t%10**9))
        ws.put("schema","mobile_subsecond",1)


def scopes(db, sources):
    """String aliases need global uniqueness even when the hit list only includes one owner."""
    by_run = {src["run_id"]:src for src in sources.values()}
    names = ("device", "user_space", "app_family", "account_id")
    for run, ns, values in db.execute("""SELECT run_id,namespace,scope FROM mobile_scopes
                                         WHERE run_id IN (SELECT value FROM json_each(?))""", (encode(list(by_run)).decode(),)):
        row = dict(by_run[run], namespace=json.loads(ns))
        row.update({k:v for k,v in zip(names,json.loads(values)) if v is not None})
        yield row


# Compute a superset by ID, never requiring two evidence sources to have the same format.
ALIASES = """SELECT o.rowid AS seq,a.mid FROM mobile_alias a
             CROSS JOIN mobile_observations o ON o.obs_id=a.target
             JOIN mobile_runs r ON r.run_id=o.run_id AND r.source_uri=a.source AND r.active=1"""
BY_ID = """SELECT seq FROM mobile_lookup WHERE mid IN keys
           UNION SELECT seq FROM mobile_alt_mid WHERE mid IN keys
           UNION SELECT seq FROM aliases WHERE mid IN keys"""
KEYS = """SELECT mid FROM mobile_lookup WHERE seq IN hits
          UNION SELECT mid FROM mobile_alt_mid WHERE seq IN hits
          UNION SELECT mid FROM aliases WHERE seq IN hits"""
# For a common predicate, stream ordered windows. The limit only selects a query plan.
SPARSE = 4096


def expand(db, seqs):
    sql = f"""WITH aliases AS MATERIALIZED ({ALIASES}),
              hits(seq) AS MATERIALIZED (SELECT value FROM json_each(?)), keys(mid) AS MATERIALIZED ({KEYS})
              SELECT seq FROM hits UNION {BY_ID}"""
    return [r[0] for r in db.execute(sql, (encode(seqs).decode(),))]


def trigrams(literal):
    """A necessary condition only. Every selected triple must occur, in any order.

    A compact FTS5 index has no offsets. Limit the MATCH expression, never the
    literal itself. The caller checks the complete value after this step.
    """
    last = len(literal)-3
    if last<0:
        raise ValueError("至少需要三个字符")
    positions = range(last+1) if last<16 else (i*last//15 for i in range(16))
    terms = dict.fromkeys(literal[i:i+3] for i in positions)
    return " AND ".join('"'+term.replace('"','""')+'"' for term in terms)


def candidates(db, *, msg_id, start, end, text, fts=True, attachment_sha256=None):
    """Expand hits to all versions of their IDs before evaluating a fused predicate."""
    if msg_id is not None:
        sql = f"WITH aliases AS MATERIALIZED ({ALIASES}), keys(mid) AS (VALUES(?)) {BY_ID}"
        return [r[0] for r in db.execute(sql, (msg_id,))]
    if attachment_sha256 is not None:
        # A reviewed attachment changes the projection, never its physical row.
        # Include previous accepts as candidates. links.apply decides which still hold.
        sql = """SELECT o.rowid FROM mobile_attachments a CROSS JOIN mobile_observations o
                 ON o.run_id=a.run_id AND o.obs_id=a.obs_id WHERE lower(json_extract(a.body,'$.sha256'))=?
                 UNION SELECT o.rowid FROM mobile_decisions d CROSS JOIN mobile_observations o
                 ON o.run_id=json_extract(d.body,'$.link.left.run_id')
                 AND o.obs_id=json_extract(d.body,'$.link.left.obs_id')
                 WHERE d.target_id LIKE 'link:%' AND json_extract(d.body,'$.action')='accept_link'
                 AND json_extract(d.body,'$.link.kind')='attachment'
                 AND lower(json_extract(d.body,'$.link.right.sha256'))=?"""
        args = (attachment_sha256.lower(),) * 2
    elif start is not None or end is not None:
        lo = start // 10**9 if start is not None else -2**63
        hi = end // 10**9 if end is not None else 2**63 - 1
        sql, args = "SELECT seq FROM mobile_lookup WHERE sec BETWEEN ? AND ? OR sec=?", (lo, hi, CHECK_TIME)
    elif len(text) == 2 and PAIR.match(text):
        sql, args = "SELECT seq FROM mobile_pairs WHERE pair IN ('',?)", (text,)
    elif fts and len(text) >= 3:
        # The fused view can synthesize these key names from multiple columns.
        term = text.casefold()
        if (any(term in s for s in ("reply_to_msg_id","attachment","url","raw_fields.")) or
                any(term.startswith("raw_fields."[i:]) for i in range(len("raw_fields.")))):
            return None
        needle = encode(text).decode()[1:-1].casefold()
        sql = """SELECT rowid FROM mobile_obs_fts WHERE mobile_obs_fts MATCH ?
                 UNION ALL SELECT seq FROM mobile_extra_seq WHERE instr(search,?)>0"""
        args = (trigrams(needle), needle)
    else:
        return None
    hits = [r[0] for r in db.execute(sql+" LIMIT ?", (*args, SPARSE+1))]
    return None if len(hits)>SPARSE else expand(db, hits)


def needs_replay(db):
    """Only unprojected WAL events can synthesize extra rows by grouping a whole prior commit."""
    return db.execute("""SELECT 1 FROM mobile_lookup l INDEXED BY mobile_linked
        CROSS JOIN mobile_runs r ON r.run_id=l.run_id AND r.active=1
        CROSS JOIN mobile_observations o ON o.rowid=l.seq
        WHERE l.linked=1 AND l.mid IS NULL AND json_extract(o.body,'$.source_kind')='wal_history'
        LIMIT 1""").fetchone() is not None


def prefix(store, view, source_role, select):
    """Use the reference source order and bound memory when a query has many hits."""
    # Defer even source enumeration until a window is absent from the verified page cache.
    read = None

    def windows(mark=None):
        nonlocal read
        if read is None:
            read = _windows(store,view,source_role,select())
        return read(mark)

    return windows


def _windows(store, view, source_role, focus):
    sources = store.sources()
    active = [s["run_id"] for s in sources if s.get("mixed_roles") or (
        (view == "fused" or (s["source_role"] in REPORTS) == (view == "report_only"))
        and (source_role is None or source_role == s["source_role"]))]
    by_run = len(active) != len(sources)

    ranks = {run:i for i,run in enumerate(active)}

    def slots(rank, after):
        if focus is not None:
            sql = """SELECT rowid,run_id,obs_id FROM mobile_observations WHERE rowid IN
                     (SELECT value FROM json_each(?)) ORDER BY rowid"""
            hits = [r for r in store.db.execute(sql,(encode(focus).decode(),)) if r[1] in ranks]
            for row in sorted(hits,key=lambda r:ranks[r[1]]) if by_run else hits:
                if (ranks[row[1]] if by_run else 0, row[0]) > (rank,after):
                    yield row
        elif by_run:
            for index in range(rank,len(active)):
                yield from store.db.execute("""SELECT rowid,run_id,obs_id FROM mobile_observations
                    WHERE run_id=? AND rowid>? ORDER BY rowid""", (active[index],after if index==rank else 0))
        else:
            yield from store.db.execute("""SELECT o.rowid,o.run_id,o.obs_id FROM mobile_observations o
                CROSS JOIN mobile_runs r ON r.run_id=o.run_id AND r.active=1
                WHERE o.rowid>? ORDER BY o.rowid""", (after,))

    def windows(mark=None):
        from itertools import islice
        if focus is not None and len(focus)<=128:
            # The candidate query has already expanded IDs. This single window owns every hit.
            if mark is None and (owners := {(r[1],r[2]) for r in slots(0,0)}):
                yield focus, owners, "end"
            return
        rank, after, size = mark or (0,0,16)
        stream = slots(rank,after)
        while seeds := list(islice(stream, size)):
            owners = {(r[1],r[2]) for r in seeds}
            last, run, _ = seeds[-1]
            size = min(512, size*4)
            yield expand(store.db,[r[0] for r in seeds]), owners, (ranks[run] if by_run else 0, last, size)

    return windows


def standalone_trace(db, obs_id):
    """Use a point lookup only if the occurrence has no possible external edges."""
    if obs_id is None:
        return None
    hits = db.execute("""SELECT o.run_id,l.mid,l.namespace,o.rowid FROM mobile_observations o
        JOIN mobile_lookup l ON l.seq=o.rowid JOIN mobile_runs r ON r.run_id=o.run_id
        WHERE o.obs_id=? AND r.active=1 LIMIT 2""", (obs_id,)).fetchall()
    if len(hits) != 1:
        return None
    run, mid, ns, seq = hits[0]
    if not ns or ns == "unknown" or mid is None:
        return None
    if db.execute("SELECT 1 FROM mobile_lookup WHERE namespace=? AND run_id<>? LIMIT 1", (ns, run)).fetchone():
        return None
    if db.execute("SELECT 1 FROM mobile_lookup WHERE run_id=? AND linked=1 LIMIT 1", (run,)).fetchone():
        return None
    if db.execute("SELECT 1 FROM mobile_relations WHERE run_id=? LIMIT 1", (run,)).fetchone():
        return None
    active = _active(json.loads(r[0]) for r in db.execute("SELECT body FROM mobile_decisions ORDER BY version"))
    if sum(r["action"]=="confirm_mapping" for r in active.values()) > 1 or any(
            r["action"]=="confirm_mapping" and isinstance(r.get("value"), str) for r in active.values()):
        return None
    return expand(db,[seq])
