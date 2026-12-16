"""Bounded WAL run summaries backed by paged, immutable per-run metadata."""
from __future__ import annotations

import json

from ..protocol import Fault, encode
from . import validity
from .paging import offset_page

SECTIONS = ("snapshots", "boundaries", "windows")
INLINE_BYTES = 128*1024


def _save(batch, rows):
    with batch.ws.transaction():
        batch.check()
        validity.check_generation(batch.ws,batch.node["uri"],batch.generation)
        batch.ws.resolve(batch.node["uri"])
        db = batch.ws.db
        for section, seq, text in rows:
            key = (batch.slot,section,seq)
            inserted = db.execute("INSERT OR IGNORE INTO mobile_history_catalog VALUES(?,?,?,?)", (*key,text))
            if not inserted.rowcount:
                saved = db.execute("SELECT body FROM mobile_history_catalog WHERE slot=? AND section=? AND seq=?",
                                   key).fetchone()
                if saved[0] != text:
                    raise Fault("本次 WAL 历史目录与已有断点不一致")
        batch.check()


def collect(batch, history):
    """Small catalogs remain inline for old callers. A large section is stored in its entirety."""
    summary = {}
    catalog = {}
    for section in SECTIONS:
        entries = history["commits" if section=="boundaries" else section]
        pending, size, spilled = [], 0, False
        for seq, row in enumerate(entries):
            batch.check()
            raw = encode(row)
            size += len(raw)
            pending.append((section,seq,raw.decode()))
            if size > INLINE_BYTES and hasattr(batch,"slot"):
                _save(batch,pending)
                pending, size, spilled = [], 0, True
        if spilled:
            if pending:
                _save(batch,pending)
            summary[section] = []
        else:
            summary[section] = [json.loads(text) for _,_,text in pending]
        catalog[section] = dict(total=len(entries), storage="paged" if spilled else "inline")
    if hasattr(batch,"slot") and any(v["storage"]=="paged" for v in catalog.values()):
        catalog["slot"] = batch.slot
    summary["history_catalog"] = catalog
    return summary


def page(store, anchors, section, uri, run_id, cursor):
    if section not in SECTIONS or not (uri or run_id):
        raise Fault("请为历史目录选择来源或运行编号及目录分区")
    runs = store.runs(source_uri=uri,run_id=run_id,history=bool(run_id))
    if len(runs) != 1:
        raise Fault("没有可唯一确认的历史运行")
    run, = runs
    summary = run["summary"]
    if section not in summary:
        raise Fault("本次解析没有 WAL 历史目录")
    current = "CURRENT" if run["active"] else "STALE"
    catalog = summary.get("history_catalog",{})
    info = catalog.get(section, {})
    meta = dict(source_uri=run["source_uri"], run_id=run["run_id"], run_status=current, section=section)
    total = info.get("total",len(summary[section]))

    def rows(start):
        for i,doc in entries(store.db,summary,section,start):
            index = doc.get("commit_index",doc.get("end"))
            first = summary.get("first_comparable_commit")
            selectable = bool(run["active"] and first is not None and index is not None
                              and first <= index <= summary.get("commits",0))
            yield i,encode({**doc,**meta,"selectable":selectable,"version_tag":f"commit:{index}"}).decode()

    version = store.version()
    return offset_page("WAL 解析目录",rows,cursor,anchors,("catalog",version,run["run_id"],section),
                       state_version=version, total=total, partial=summary.get("partial",False), **meta)

def entries(db, summary, section, start):
    catalog = summary.get("history_catalog",{})
    info = catalog.get(section,{})
    total = info.get("total",len(summary[section]))
    if info.get("storage") == "paged":
        docs = ((i,json.loads(text)) for i,text in db.execute(
            "SELECT seq,body FROM mobile_history_catalog WHERE slot=? AND section=? AND seq>=? ORDER BY seq",
            (catalog["slot"],section,start)))
    else:
        docs = enumerate(summary[section][start:],start)
    pos = start
    for i,doc in docs:
        if i != pos or i >= total:
            raise Fault("历史目录不连续，请重做解析")
        pos += 1
        yield i,doc
    if pos < total:
        raise Fault("历史目录不完整，请重做解析")
