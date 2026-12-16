"""Compare membership declarations to attributable authors in one current snapshot and conversation."""
from __future__ import annotations

import json
from pathlib import PurePosixPath

from ..protocol import Fault,encode
from .im import key
from .paging import indexed_page
from .store import CURRENT


def _parent(node):
    path = node["relative"] if node["source"] else node["path"]
    return node["source"],PurePosixPath(path).parent


def contacts(ws,run,uri,context,item):
    actor = key(item.get("sender_id"))
    if actor is None or item.get("im_role") not in {"post","member","former","removed","uncertain","file","revoked"}:
        return
    # Lookups are made against the active runs on every request. The message never inherits contact fields.
    root = _parent(ws.node(uri))
    family = item.get("im_scope",item["app_family"])
    sql = f"""SELECT x.run_id,o.obs_id,r.source_uri,json_extract(r.body,'$.context'),
                     json_extract(o.body,'$.locator'),json_extract(o.body,'$.sender_name')
              FROM mobile_im x JOIN mobile_observations o ON o.rowid=x.seq
              JOIN mobile_runs r ON r.run_id=x.run_id JOIN nodes n ON n.uri=r.source_uri
              WHERE x.family=? AND x.actor=? AND x.role='contact' AND {CURRENT}
              ORDER BY x.seq"""
    def matches():
        for rid,obs,other,raw,loc,name in ws.db.execute(sql,(family,actor)):
            missing = []
            if rid!=run:
                if _parent(ws.node(other))!=root:
                    continue
                scope = json.loads(raw)
                attrs = ("device","user_space","app_package","account_id","platform")
                if any(context.get(k)!=scope.get(k) for k in attrs):
                    continue
                missing = [k for k in attrs if context.get(k) in (None,"","unknown")]
            yield dict(relation="contact_key",value=item["sender_id"],scope="same_snapshot" if rid==run else "same_directory",
                       uncertain_scope=missing,typed=True,
                       target=dict(run_id=rid,obs_id=obs,uri=other,locator=json.loads(loc),name=name))
    total = sum(1 for _ in matches())
    for row in matches():
        status = "AMBIGUOUS" if total>1 else "CANDIDATE" if row["uncertain_scope"] else "MATCHED"
        yield dict(row,status=status,matches=total)


GROUPS = """WITH actors AS (
    SELECT actor,
           sum(role='member') AS present, sum(role='former') AS former, sum(role='uncertain') AS uncertain,
           sum(role='post') AS posts, sum(role='removed') AS removed, sum(role='revoked') AS revoked,
           min(CASE WHEN role='member' THEN seq END) AS current_ref,
           min(CASE WHEN role='former' THEN seq END) AS former_ref,
           min(CASE WHEN role='uncertain' THEN seq END) AS uncertain_ref,
           min(CASE WHEN role='post' THEN seq END) AS post_ref,
           min(CASE WHEN role='removed' THEN seq END) AS removed_ref,
           min(CASE WHEN role='revoked' THEN seq END) AS revoked_ref
    FROM mobile_im WHERE run_id=? AND family=? AND chat=? AND actor IS NOT NULL
        AND role IN ('member','former','uncertain','post','removed','revoked')
    GROUP BY actor)"""


MODES = {"all":"1","members":"present>0","posters":"posts>0","former":"former>0",
         "only_posters":"posts>0 AND present=0","silent":"present>0 AND posts=0",
         "conflicts":"(former>0 AND present>0) OR uncertain>0","markers":"removed>0 OR revoked>0"}


def participants(service,run_id,obs_id,mode,cursor):
    if mode not in MODES:
        raise Fault("不支持这种会话对照范围")
    with service.store.read():
        db = service.ws.db
        selected = db.execute(f"""SELECT x.family,x.chat,n.uri,json_extract(r.body,'$.context.im_coverage'),
                          json_extract(o.body,'$.app_family')
            FROM mobile_im x
            JOIN mobile_observations o ON o.rowid=x.seq JOIN mobile_runs r ON r.run_id=x.run_id
            JOIN nodes n ON n.uri=r.source_uri WHERE x.run_id=? AND o.obs_id=? AND {CURRENT}""",
                           (run_id,obs_id)).fetchone()
        if not selected or selected[1] is None:
            raise Fault("没有同一快照的可复核会话键")
        im_scope,chat,uri,coverage,family = selected
        coverage = json.loads(coverage or "{}").get(im_scope,{})
        service.ws.resolve(uri)
        scope = (run_id,im_scope,chat)
        counts = db.execute(GROUPS+""" SELECT count(*) AS identities, sum(present>0) AS members,
                  sum(posts>0) AS posters,sum(former>0) AS former,sum(uncertain>0) AS uncertain,
                  sum(posts>0 AND present=0) AS posters_without_membership,
                  sum(present>0 AND posts=0) AS members_without_posts,
                  sum(former>0 AND present>0) AS conflicts,
                  sum(removed>0 OR revoked>0) AS other_authors FROM actors""",scope).fetchone()
        summary = {k:int(v or 0) for k,v in dict(counts).items()}
        summary["without_actor"] = db.execute("""SELECT count(*) FROM mobile_im WHERE run_id=? AND family=? AND chat=?
            AND actor IS NULL AND role IN ('member','former','uncertain','post','removed','revoked')""",scope).fetchone()[0]

        def rows(begin):
            query = GROUPS+" SELECT * FROM actors WHERE "+MODES[mode]+" ORDER BY actor LIMIT 51 OFFSET ?"
            for i,row in enumerate(db.execute(query,(*scope,begin)),begin):
                values = dict(row)
                values["actor"] = json.loads(values["actor"])
                refs = {}
                for field in ("current","former","uncertain","post","removed","revoked"):
                    if seq:=values.pop(field+"_ref"):
                        ref, = db.execute("SELECT obs_id FROM mobile_observations WHERE rowid=?",(seq,)).fetchone()
                        refs[field] = dict(run_id=run_id,obs_id=ref)
                yield i,encode(dict(values,refs=refs)).decode()

        return indexed_page("同一会话内的成员声明和发言者，各按带类型的账号去重",rows,cursor,
                            summary=summary,mode=mode,coverage=coverage,run_id=run_id,obs_id=obs_id,uri=uri,family=family,
                            state_version=service.store.version())
