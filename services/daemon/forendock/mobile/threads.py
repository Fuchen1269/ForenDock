"""An indexed, chronological reader for source observations, separate from reconciliation."""
from __future__ import annotations

import hashlib
import json

from ..protocol import Fault, encode
from . import lookup, matches
from .paging import indexed_page
from .reconcile import timestamp
from .store import CURRENT
from .thread_index import LAYERS, physical_key

CATALOG=f"""FROM mobile_threads t JOIN mobile_runs r ON r.run_id=t.run_id
             JOIN nodes n ON n.uri=r.source_uri WHERE {CURRENT}"""
SCOPE="t.run_id,r.source_uri,n.relative,json_extract(r.body,'$.context') context"
VALUES=("msg_id","chat_id","sender_id","sender_name","direction","event_type","record_status",
        "evidence_state","source_kind","version_tag","media_type","edit_ts","local_msg_id","server_msg_id",
        "parent_msg_id","reply_to_msg_id","chat_name","sender_conflict","attachment_path")


def _source(row):
    ctx=json.loads(row["context"])
    return dict(source_uri=row["source_uri"], relative=row["relative"], run_id=row["run_id"],
                device=ctx.get("device"),platform=ctx.get("platform"),account_id=ctx.get("account_id"),
                app_package=ctx.get("app_package"),source_role=ctx.get("source_role"),
                app_family=row["family"] or ctx.get("app_family"),user_space=row["space"] or ctx.get("user_space"))


def _directory(db,section,run_id,app_family,user_space,text):
    where,args="",[]
    for value,column in ((run_id,"t.run_id"),(app_family,"t.family"),(user_space,"t.space")):
        if value is not None:
            where+=f" AND {column}=?"
            args.append(value)
    if section=="sources":
        sql=f"""SELECT {SCOPE}, t.family, t.space, count(*) AS threads, sum(t.records) AS records,
                       sum(t.conflicts) AS conflicts, sum(t.undated) AS undated,
                       sum(t.primary_rows) AS primary_rows
                {CATALOG}{where} GROUP BY t.run_id, t.family,t.space
                ORDER BY n.relative,t.family,t.space,t.run_id"""
    else:
        sql=f"""SELECT {SCOPE}, t.* {CATALOG}{where}
                ORDER BY t.last_sec IS NULL,t.last_sec DESC,t.last_nano DESC,t.first_seq"""
    needle=text.casefold()
    def entries(begin):
        pos=0
        for row in db.execute(sql,args):
            doc=_source(row)
            for name in ("records","primary_rows","undated","conflicts"):
                doc[name]=row[name]
            if section=="sources":
                doc["threads"]=row["threads"]
            else:
                fields=json.loads(row["body"])
                doc.update({k:v for k,v in fields.items() if v is not None and k!="namespace"})
                doc.update(thread_id=row["id"], identity=row["identity"],chat_id=fields["chat_id"],
                           chat_name=row["title"],title_changed=bool(row["title_changed"]),
                           last_sec=row["last_sec"],last_nano=row["last_nano"])
            if needle and not any(needle in str(doc[k]).casefold() for k in (
                    "relative","device","app_family","user_space","account_id","app_package","chat_name","chat_id")
                                  if doc.get(k) is not None):
                continue
            if pos>=begin:
                yield pos,encode(doc).decode()
            pos+=1
    return entries


def _position(db,thread_id,obs_id):
    row=db.execute("""SELECT m.seq,m.sec,m.nano,o.body FROM mobile_observations o
                      CROSS JOIN mobile_thread_rows m ON m.seq=o.rowid
                      WHERE m.thread=? AND o.obs_id=?""",(thread_id,obs_id)).fetchone()
    if not row:
        raise Fault("原始观察不在此会话中")
    return row


def _rank(db,thread_id,anchor,descending):
    row=_position(db,thread_id,anchor)
    cmp=">" if descending else "<"
    if row["sec"] is None:
        before=f"(sec IS NOT NULL OR seq{cmp}?)"
        params=(row["seq"],)
    else:
        before=f"(sec,nano,seq){cmp}(?,?,?)"
        params=(row["sec"],row["nano"],row["seq"])
    return db.execute(f"SELECT count(*) FROM mobile_thread_rows WHERE thread=? AND {before}",
                      (thread_id,*params)).fetchone()[0]


def _versions(db,run_id,key):
    """Known changes to this physical key. Reuse of a key is not proof of message continuity."""
    def entries(begin):
        if key is None:
            return
        found=db.execute("""SELECT o.obs_id,o.body FROM mobile_thread_versions v
                     JOIN mobile_observations o ON o.rowid=v.seq
                     WHERE v.run_id=? AND v.identity=? ORDER BY v.seq LIMIT -1 OFFSET ?""",(run_id,key,begin))
        for pos,(obs_id,body) in enumerate(found,begin):
            item=json.loads(body)
            if not item.get("verified_commit") or physical_key(item["locator"])!=key:
                raise Fault("提交键与当前原始记录不一致")
            doc={k:item[k] for k in ("event","commit_index","locator","diff","evidence_state",
                                     "prior_line","prior_rowid","verified_commit") if k in item}
            yield pos,encode(dict(doc,obs_id=obs_id,run_id=run_id)).decode()
    return entries


def _shortlist(store,text):
    # Use raw posting IDs, not expanded message aliases. Only the selected run is in scope.
    if len(text)==2 and lookup.PAIR.match(text):
        sql,args="SELECT seq FROM mobile_pairs WHERE pair IN ('',?)",(text,)
    elif store.fts and len(text)>=3:
        needle=encode(text).decode()[1:-1].casefold()
        sql,args="SELECT rowid FROM mobile_obs_fts WHERE mobile_obs_fts MATCH ?",(lookup.trigrams(needle),)
    else:
        return None
    hits=[r[0] for r in store.db.execute(sql+" LIMIT ?",(*args,lookup.SPARSE+1))]
    return None if len(hits)>lookup.SPARSE else hits


def _messages(store,scope,thread_id,layer,sender,text,since,until,descending,anchor,version):
    db=store.db
    where="m.thread=?"
    args=[thread_id]
    if layer is not None:
        if layer not in LAYERS.values():
            raise Fault("会话证据层无效")
        where+=" AND m.layer=?"
        args.append(layer)
    lower=timestamp(since,strict=True) if since is not None else None
    upper=timestamp(until,strict=True) if until is not None else None
    if lower is not None and upper is not None and lower>upper:
        raise Fault("起始时间晚于截止时间")
    for sign,value in ((">=",lower),("<=",upper)):
        if value is not None:
            where+=f" AND (m.sec,m.nano){sign}(?,?)"
            args.extend(divmod(value,10**9))
    prefix=""
    if text:
        focus=_shortlist(store,text)
        if focus is not None:
            prefix="json_each(?) j CROSS JOIN "
            args.insert(0,encode(focus).decode())
            where+=" AND m.seq=j.value"
        where+=" AND instr(o.search,?)>0"
        args.append(encode(text).decode()[1:-1].casefold())
    rank=None
    if anchor:
        if any(v is not None for v in (since,until,layer,sender)) or text:
            raise Fault("查看上下文前请清除会话过滤条件")
        rank=_rank(db,thread_id,anchor,descending)
    start=max(0,(rank or 0)-10)
    order="DESC" if descending else "ASC"
    relation=f"""FROM {prefix}mobile_thread_rows m CROSS JOIN mobile_observations o ON o.rowid=m.seq
                 WHERE {where}"""
    token=hashlib.sha256(encode([version,thread_id,layer,sender,text,since,until,descending,anchor])).digest()

    def rows(begin):
        # Scan the same covering index in either direction. Untimed rows come last even
        # in reverse, without putting the entire conversation into a temporary sort.
        point=store.thread_anchors.get((token,begin))
        skip=0 if point else start+begin
        for unknown in (False,True):
            if unknown and (lower is not None or upper is not None):
                return
            if point and point[0] is None and not unknown:
                continue
            clause=" AND m.sec IS NULL" if unknown else " AND m.sec IS NOT NULL"
            params=args.copy()
            if skip and not unknown:
                count=(scope["records"]-scope["undated"] if not text and layer is None
                        and lower is None and upper is None else
                        db.execute("SELECT count(*) "+relation+clause,args).fetchone()[0])
                if skip>=count:
                    skip-=count
                    continue
            if point and unknown==(point[0] is None):
                op="<=" if descending else ">="
                if unknown:
                    clause+=f" AND m.seq{op}?"
                    params.append(point[2])
                else:
                    clause+=f" AND (m.sec,m.nano,m.seq){op}(?,?,?)"
                    params.extend(point)
            if skip and not text:
                # Skip narrow index entries, not entire observation bodies. This also
                # bounds a deep page reopened without its in-memory continuation key.
                ref=db.execute(f"""SELECT m.seq FROM mobile_thread_rows m WHERE {where}{clause}
                                 ORDER BY m.sec {order},m.nano {order},m.seq {order} LIMIT 1 OFFSET ?""",
                              (*params,skip)).fetchone()
                if ref is None:
                    return
                op="<=" if descending else ">="
                if unknown:
                    clause+=f" AND m.seq{op}?"
                else:
                    clause+=f" AND (m.sec,m.nano,m.seq){op}(SELECT sec,nano,seq FROM mobile_thread_rows WHERE seq=?)"
                params.append(ref[0])
                skip=0
            query=f"""SELECT m.seq,m.layer,m.sec,m.nano,o.obs_id,o.body {relation}{clause}
                      ORDER BY m.sec {order},m.nano {order},m.seq {order} LIMIT -1 OFFSET ?"""
            yield from db.execute(query,(*params,skip))
            skip=0

    def entries(begin):
        for pos,row in enumerate(rows(begin),begin):
            item=json.loads(row["body"])
            if sender is not None:
                names=[item.get(k) for k in ("sender_name","sender_id")]
                names.extend(c.get("value") for conflict in item.get("row_conflicts") or ()
                             if conflict.get("field") in ("sender_id","sender_name") for c in conflict.get("candidates",()))
                if not any(type(v) in (int,str) and str(v)==sender for v in names):
                    continue
            ref=dict(run_id=scope["run_id"],source_uri=scope["source_uri"],obs_id=row["obs_id"])
            doc={k:item[k] for k in VALUES if item.get(k) is not None}
            doc.update(ref,thread_id=thread_id,layer=row["layer"],sec=row["sec"],nano=row["nano"],
                       conflicts=[c["field"] for c in item.get("row_conflicts") or ()])
            if text:
                hits=matches.find({**item,**ref},text,db)
                if not hits:
                    continue
                doc["hits"]=hits
            body=item.get("body_text")
            if isinstance(body,str) and len(body)>640:
                doc.update(body_preview=body[:640],body_characters=len(body),full_record="activity.get")
            else:
                doc["body_text"]=body
            store.thread_anchors[token,pos]=(row["sec"],row["nano"],row["seq"])
            if len(store.thread_anchors)>512:
                del store.thread_anchors[next(iter(store.thread_anchors))]
            yield pos,encode(doc).decode()
    return entries,rank,start


def page(store, *, section="rooms", run_id=None, thread_id=None, obs_id=None, app_family=None,
         user_space=None, layer=None, sender=None, text="", since=None, until=None, descending=False,
         anchor=None, expected_version=None, cursor=0):
    db=store.db
    with store.read():
        version=store.version()
        if expected_version is not None and version!=expected_version:
            raise Fault("会话来源已变化，请从目录重新核对")
        meta=dict(section=section,state_version=version)
        if section in ("rooms","sources"):
            if any(v is not None for v in (thread_id,obs_id,layer,sender,since,until,anchor)) or descending:
                raise Fault("会话目录仅支持来源、应用、用户空间和名称范围")
            entries=_directory(db,section,run_id,app_family,user_space,text)
            return indexed_page("按原始来源区分的会话目录",entries,cursor,**meta)
        if section not in ("messages","versions") or not thread_id or app_family is not None or user_space is not None:
            raise Fault("请选择会话及记录或历史")
        scope=db.execute(f"SELECT {SCOPE}, t.records,t.undated {CATALOG} AND t.id=?",(thread_id,)).fetchone()
        if not scope or run_id is not None and run_id!=scope["run_id"]:
            raise Fault("该会话已失效或来源不同")
        store.ws.resolve(scope["source_uri"])
        meta.update(thread_id=thread_id,run_id=scope["run_id"])
        if section=="versions":
            if not obs_id or text or descending or any(v is not None for v in (anchor,since,until,sender,layer)):
                raise Fault("请仅指定原始观察编号核对同键提交")
            row=_position(db,thread_id,obs_id)
            key=physical_key(json.loads(row["body"]).get("locator",{}))
            entries=_versions(db,scope["run_id"],key)
            return indexed_page("同一表键的已验证提交变化",entries,cursor,has_key=key is not None,**meta)
        if obs_id is not None:
            raise Fault("查看原始记录前后文请指定 anchor")
        entries,rank,start=_messages(store,scope,thread_id,layer,sender,text,since,until,descending,anchor,version)
        return indexed_page("会话中的来源记录",entries,cursor,records=scope["records"],
                            anchor_index=rank,start=start,**meta)
