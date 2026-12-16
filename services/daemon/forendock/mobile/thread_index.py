"""Physical conversation index. Its rows become visible only with the source's active run."""
from __future__ import annotations

import hashlib
import json

from ..protocol import encode
from .reconcile import timestamp

LAYERS = {"primary_table":"primary", "desktop_export":"export", "vendor_report":"report",
          "custom_template":"template", "draft":"draft", "fts_index":"index", "index_candidate":"index_candidate",
          "notification_only":"notification", "cache_only":"cache", "media_index":"media_index",
          "embedded_forward":"embedded", "quoted_record":"quoted", "media_record":"media", "system_record":"system"}

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS mobile_threads(
        id TEXT PRIMARY KEY, run_id TEXT, family TEXT, space TEXT, identity TEXT,
        body TEXT, title TEXT, title_changed INTEGER,
        records INTEGER, primary_rows INTEGER, undated INTEGER, conflicts INTEGER,
        last_sec INTEGER, last_nano INTEGER, first_seq INTEGER) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS thread_run ON mobile_threads(run_id,family,space)",
    """CREATE TABLE IF NOT EXISTS mobile_thread_rows(
        seq INTEGER PRIMARY KEY, thread TEXT NOT NULL, layer TEXT NOT NULL, sec INTEGER, nano INTEGER)""",
    "CREATE INDEX IF NOT EXISTS thread_chrono ON mobile_thread_rows(thread,sec,nano,seq)",
    """CREATE TABLE IF NOT EXISTS mobile_thread_versions(
        run_id TEXT, identity BLOB, seq INTEGER, PRIMARY KEY(run_id,identity,seq)) WITHOUT ROWID""",
)


def physical_key(locator):
    table, key = locator.get("table"), locator.get("key")
    if not table or not isinstance(key,dict) or not key or any(k is None or isinstance(k,dict)
             and ("sqlite_error" in k or "sqlite_ref" in k) for k in key.values()):
        return None
    return hashlib.sha256(encode([table,sorted(key.items())])).digest()


def _record(item):
    kind = item.get("source_kind")
    if not isinstance(kind,str) or kind not in LAYERS:
        return False
    if kind=="system_record" and item.get("event_type") not in ("ios_sms","android_sms","android_pdu"):
        return False
    return (item.get("chat_id") is not None or item.get("msg_id") is not None
            or item.get("event_type") in ("user_message","unparsed_message","system_event","draft",
                                           "ios_sms","android_sms","android_pdu"))


def _identity(item):
    if any(c.get("field")=="chat_id" for c in item.get("row_conflicts") or () if isinstance(c,dict)):
        return "conflict"
    key=item.get("chat_id")
    return "native" if type(key) in (int,str) and str(key).strip() else "unknown"


def _scope(run,item):
    identity=_identity(item)
    chat=item.get("chat_id") if identity=="native" else None
    data={k:item.get(k) for k in ("namespace","app_family","user_space","device","app_package","account_id")}
    data["chat_id"]=chat
    body=encode(data)
    digest=hashlib.sha256(encode([run,identity])+body).hexdigest()
    return digest,identity,body.decode()


def _name(value):
    return value if isinstance(value,str) and value else None


def add(db,run,items,check):
    """One summary write per room per segment. Include repeated display names only as labels."""
    summaries={}
    rows=[]
    changes=[]
    for seq,item in items:
        check()
        if item.get("source_kind")=="wal_history" and item.get("verified_commit"):
            key=physical_key(item.get("locator",{}))
            if key is not None:
                changes.append((run,key,seq))
        if not _record(item):
            continue
        thread,identity,scope=_scope(run,item)
        title=_name(item.get("chat_name"))
        layer=LAYERS[item["source_kind"]]
        when=timestamp(item.get("sent_ts"),item.get("sent_ns",0))
        sec,nano=(None,None) if when is None else divmod(when,10**9)
        rows.append((seq,thread,layer,sec,nano))
        if thread not in summaries:
            summaries[thread]=dict(id=thread,run=run,family=_name(item.get("app_family")),
                                   space=_name(item.get("user_space")),identity=identity,
                                   body=scope,title=title,changed=0,first=seq,
                                   count=0,primary=0,undated=0,conflicts=0,sec=None,nano=None)
        group=summaries[thread]
        if title is not None:
            group["title"]=group["title"] or title
            group["changed"]|=int(title!=group["title"])
        group["count"]+=1
        group["primary"]+=int(layer=="primary")
        group["undated"]+=int(when is None)
        group["conflicts"]+=int(bool(item.get("row_conflicts") or item.get("sender_conflict")))
        if when is not None and (group["sec"] is None or (sec,nano)>(group["sec"],group["nano"])):
            group.update(sec=sec,nano=nano)
    if not rows and not changes:
        return
    db.executemany("INSERT INTO mobile_thread_versions VALUES(?,?,?)",changes)
    db.executemany("INSERT INTO mobile_thread_rows VALUES(?,?,?,?,?)",rows)
    newer="""(last_sec IS NULL OR (excluded.last_sec,excluded.last_nano)>(last_sec,last_nano))"""
    db.executemany(f"""INSERT INTO mobile_threads VALUES(
        :id,:run,:family,:space,:identity,:body,:title,:changed,:count,:primary,:undated,:conflicts,:sec,:nano,:first)
        ON CONFLICT(id) DO UPDATE SET
        title=coalesce(title,excluded.title),
        title_changed=title_changed OR excluded.title_changed OR coalesce(title<>excluded.title,0),
        records=records+excluded.records, primary_rows=primary_rows+excluded.primary_rows,
        undated=undated+excluded.undated, conflicts=conflicts+excluded.conflicts,
        last_sec=CASE WHEN {newer} THEN excluded.last_sec ELSE last_sec END,
        last_nano=CASE WHEN {newer} THEN excluded.last_nano ELSE last_nano END""",summaries.values())


def initialize(ws):
    for statement in SCHEMA:
        ws.db.execute(statement)
    if ws.get("schema","mobile_threads")==1:
        return
    # Migrate an existing case in the same transaction as the schema marker.
    rows=[]
    size=0
    current=None
    for seq,run,body in ws.db.execute("SELECT rowid,run_id,body FROM mobile_observations ORDER BY rowid"):
        if rows and (run!=current or size>=4*1024**2 or len(rows)>=512):
            add(ws.db,current,rows,lambda:None)
            rows.clear()
            size=0
        current=run
        rows.append((seq,json.loads(body)))
        size+=len(body)
    if rows:
        add(ws.db,current,rows,lambda:None)
    ws.put("schema","mobile_threads",1)
