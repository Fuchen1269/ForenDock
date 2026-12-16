"""Content identity is SHA-256. A gradient hash is for review, never automatic attribution."""
from __future__ import annotations

import json
from pathlib import PurePosixPath

from ..entities import CURRENT_ENTITY
from ..mobile.links import THUMBS
from ..mobile.paging import indexed_page
from ..mobile.store import CURRENT
from ..protocol import Fault,encode


def distance(a,b):
    return (int(a,16)^int(b,16)).bit_count() if a and b else None


def rendition(path):
    return "thumbnail_path" if any(k.casefold() in THUMBS for k in PurePosixPath(path).parts[:-1]) else "file"


def similar(ws,node,threshold,cursor):
    if type(threshold)!=int or not 0<=threshold<=64:
        raise Fault("图像距离应为 0 到 64 个差异位")
    sha=node["sha256"]
    with ws.lock:
        row=ws.db.execute(f"""SELECT json_extract(e.body,'$.data.signature') FROM entities e
                          JOIN nodes n ON n.uri=e.uri WHERE e.uri=? AND e.kind='block_grid' AND {CURRENT_ENTITY}""",
                          (node["uri"],)).fetchone()
        ref=json.loads(row[0]) if row and row[0] else {}
        # A constant image produces a meaningless all-zero pattern. Still list exact byte copies.
        usable=ref.get("dhash") if ref.get("contrast",0)>0 else None
        query=f"""WITH candidates AS (
                 SELECT n.uri,n.relative,n.sha256,n.area,n.size,n.kind,n.sha256=? AS exact,
                        json_extract(e.body,'$.data.signature.dhash') AS dhash,
                        json_extract(e.body,'$.data.signature.contrast') AS contrast,
                        json_extract(e.body,'$.data.signature.brightness') AS brightness,
                        json_extract(e.body,'$.data.signature.method') AS method,
                        e.id AS entity
                 FROM nodes n LEFT JOIN entities e ON e.uri=n.uri AND e.kind='block_grid' AND {CURRENT_ENTITY}
                 WHERE n.is_current=1 AND (n.sha256=? OR n.kind IN ('jpeg','png','gif','tiff','bmp'))),
            compared AS (SELECT *,CASE WHEN exact THEN 0 WHEN contrast>0 AND method=?
                                 THEN fd_visual_distance(dhash,?) END AS distance FROM candidates)"""
        params=(sha,sha,ref.get("method"),usable)
        counts=ws.db.execute(query+""" SELECT count(*),count(DISTINCT sha256),sum(exact),
                       count(dhash),count(distance),sum(distance<=?) FROM compared""",(*params,threshold)).fetchone()
        sql=query+""" SELECT * FROM compared WHERE distance<=? ORDER BY exact DESC,distance,relative,uri
                      LIMIT 51 OFFSET ?"""
        def rows(start):
            for i,values in enumerate(ws.db.execute(sql,(*params,threshold,start)),start):
                item=dict(values)
                ws.resolve(item["uri"])
                item.update(state="IDENTICAL" if item["exact"] else "CANDIDATE",reference=item["uri"]==node["uri"],
                            rendition=rendition(item["relative"]))
                yield i,encode(item).decode()
        return indexed_page("按内容复查图片",rows,cursor,reference=ref,perceptual=bool(usable),threshold=threshold,
                            paths=counts[0],distinct_digests=counts[1],exact_paths=counts[2],
                            signatures=counts[3],compared=counts[4],matches=counts[5])


def events(ws,node,cursor):
    """List every recorded mobile reference without merging repeated requests or directory paths."""
    sql=f""" FROM mobile_attachments a
            JOIN mobile_runs r ON a.run_id=r.run_id JOIN nodes n ON n.uri=r.source_uri
            JOIN mobile_observations o ON o.run_id=a.run_id AND o.obs_id=a.obs_id
            JOIN nodes m ON m.uri=json_extract(a.body,'$.mapped_uri') AND m.is_current=1
            WHERE m.sha256=? AND json_extract(a.body,'$.sha256')=m.sha256 AND {CURRENT}"""
    with ws.lock:
        args=(node["sha256"],)
        counts=ws.db.execute("""SELECT count(*),count(DISTINCT m.uri),count(DISTINCT m.sha256),
                            count(DISTINCT o.rowid)"""+sql,args).fetchone()
        def rows(begin):
            for index,row in enumerate(ws.db.execute("""SELECT a.run_id,a.obs_id,n.uri,m.uri AS mapped_uri,m.sha256,
                    m.relative,a.body,o.body AS observation"""+sql+" ORDER BY a.rowid LIMIT 51 OFFSET ?",(*args,begin)),begin):
                item=dict(row)
                record=json.loads(item.pop("observation"))
                event=json.loads(item.pop("body"))
                ws.resolve(item["uri"])
                ws.resolve(item["mapped_uri"])
                item.update(event=record.get("event_type"),role=event.get("role"),path=event.get("path"),
                            locator=record["locator"],source_kind=record["source_kind"],
                            rendition=rendition(item["relative"]),clock=record.get("fields",{}).get("time"))
                yield index,encode(item).decode()
        return indexed_page("指向相同文件内容的附件引用",rows,cursor,references=counts[0],paths=counts[1],
                            distinct_digests=counts[2],observations=counts[3])
