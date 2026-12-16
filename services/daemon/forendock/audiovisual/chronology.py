"""Merge two ordered indexes without materializing a full timeline for each cursor."""
from __future__ import annotations

import heapq
import json
from decimal import Decimal,InvalidOperation

from ..entities import CURRENT_ENTITY
from ..mobile.activity import _date
from ..mobile.paging import indexed_page
from ..mobile.store import CURRENT
from ..native.pcap import seconds
from ..protocol import Fault,SPEC,encode
from ..timeline import instant

MINIMUM = (-62135596800,0)
MAXIMUM = (253402300799,999999999)
PHOTO_EVENTS = ("android_media","photo_asset","photo_history")


def bounds(since,until):
    lower=instant(since.strip()) if since else MINIMUM
    upper=instant(until.strip()) if until else MAXIMUM
    if lower>upper:
        raise Fault("起始时间晚于截止时间")
    return lower,upper


def declaration(doc,key,raw):
    if key=="gps_utc":
        return encode([doc.get("gps_date"),doc.get("gps_time")]).decode()
    zones={"original_time_iso":"utc_offset","digitized_time_iso":"digitized_offset","local_time_iso":"local_offset"}
    if key in zones:
        fields=[key[:-4],zones[key]]+(["original_subsecond"] if key=="original_time_iso" else [])
        return encode({k:doc[k] for k in fields if k in doc}).decode()
    return raw


def _facts(ws,track,uri,filter,scope,lower,upper,anchor):
    where=["n.is_current=1",CURRENT_ENTITY,"(t.sec,t.nano) BETWEEN (?,?) AND (?,?)"]
    params=[*lower,*upper]
    if track:
        where.append("t.track=?")
        params.append(track)
    if uri:
        where.append("n.uri=?")
        params.append(uri)
    if scope=="media":
        where.append("e.kind IN ('media_times','exif')")
    if filter:
        where.append("""(instr(lower(n.relative),lower(?)) OR instr(lower(t.label),lower(?))
                     OR instr(lower(t.field),lower(?)) OR instr(t.raw,?) OR fd_match(e.body,?))""")
        params.extend([filter]*5)
    if anchor:
        where.append("(t.sec,t.nano,0,t.rowid) >= (?,?,?,?)")
        params.extend(anchor)
    sql="""SELECT t.sec,t.nano,t.rowid,t.entity,t.track,t.field,t.label,t.raw,n.uri,n.name,n.relative,e.kind,e.body
           FROM clock_events t JOIN entities e ON t.entity=e.id JOIN nodes n ON n.uri=t.uri WHERE """
    for row in ws.db.execute(sql+" AND ".join(where)+" ORDER BY t.sec,t.nano,t.rowid",params):
        yield (row[0],row[1],0,row[2]),row


def _mobile(ws,uri,filter,scope,lower,upper,anchor):
    nano="coalesce(a.nano,t.nano,0)"
    where=[CURRENT,"m.sec BETWEEN ? AND ?",f"(m.sec,{nano}) BETWEEN (?,?) AND (?,?)"]
    params=[max(lower[0],anchor[0]) if anchor else lower[0],upper[0],*lower,*upper]
    if uri:
        where.append("n.uri=?")
        params.append(uri)
    if scope=="media":
        where.append("a.event IN (?,?,?)")
        params.extend(PHOTO_EVENTS)
    if filter:
        where.append("(instr(o.search,?) OR instr(lower(n.relative),lower(?)) OR instr(lower(a.event),lower(?)))")
        params.extend([filter.casefold(),filter,filter])
    if anchor:
        where.append(f"(m.sec,{nano},1,m.seq) >= (?,?,?,?)")
        params.extend(anchor)
    # The sorted subqueries only carry row IDs. Read full JSON for the visible page afterwards.
    sql=f"""SELECT m.sec,{nano} AS nano,m.seq,o.obs_id,o.run_id,n.uri,n.name,n.relative,a.event
        FROM mobile_lookup m INDEXED BY mobile_sec
        CROSS JOIN mobile_observations o ON o.rowid=m.seq
        CROSS JOIN mobile_runs r ON r.run_id=m.run_id
        CROSS JOIN nodes n ON n.uri=r.source_uri
        LEFT JOIN mobile_subsecond t ON t.seq=m.seq
        LEFT JOIN mobile_activity a ON a.seq=m.seq
        WHERE """
    for row in ws.db.execute(sql+" AND ".join(where)+f" ORDER BY m.sec,{nano},m.seq",params):
        yield (row[0],row[1],1,row[2]),row


def _expose(ws,pos,row,zone):
    sec,nano,group,seq=pos
    value=dict(type="timeline",name=row["name"],uri=row["uri"],relative=row["relative"])
    if group:
        obs=json.loads(ws.db.execute("SELECT body FROM mobile_observations WHERE rowid=?",(seq,)).fetchone()[0])
        fields=obs.get("fields") or {}
        code=row["event"] or obs.get("event_type","message")
        basis=fields.get("time") or {}
        path,raw=["sent_ts"],obs.get("sent_ts")
        if raw is None:
            path,raw=["extra_fields","sent_ts"],(obs.get("extra_fields") or {}).get("sent_ts")
        if raw is None:
            path,raw=["fields","sent_ts"],fields.get("sent_ts")
        if "raw" in basis:
            path=["fields","time","raw"]
        field=basis.get("field","sent_ts")
        stamp=basis.get("raw",raw)
        if stamp is None or isinstance(stamp,(dict,list)):
            path=None
            stamp=encode(stamp).decode()
        if obs.get("source_kind") in ("page_residual","wal_history") or obs.get("record_status") in ("historical","candidate"):
            path=None
        data=dict(kind=code,label=(obs.get("app_family") or "移动")+" · "+code,field=field,path=path,
                  raw=str(stamp),unit=basis.get("unit","移动时间投影"),run_id=row["run_id"],obs_id=row["obs_id"],
                  locator=obs["locator"],source_kind=obs["source_kind"],evidence_state=obs.get("evidence_state"),
                  sent_ns=obs.get("sent_ns"),origin="mobile")
        value.update(id=row["run_id"]+"-"+row["obs_id"],track="mobile",offset=obs["locator"].get("offset",0))
    else:
        obj=json.loads(row["body"])
        data=dict(kind=row["kind"],label=row["label"],field=row["field"],origin="entity",
                  raw=declaration(obj["data"],row["field"],row["raw"]),normalized=row["raw"])
        value.update(id=row["entity"],track=row["track"],offset=obj.get("offset",0))
        if "line" in obj:
            value["line"]=obj["line"]
    data.update(_date(sec,nano,zone),epoch=seconds(sec*10**9+nano))
    return dict(value,data=data)


def combined(timeline,scope,track,uri,filter,since,until,cursor):
    if scope not in ("all","mobile","media") or track and track not in SPEC["tracks"]:
        raise Fault("未知时间线范围或赛道")
    ws=timeline.ws
    if uri:
        uri=ws.node(uri)["uri"]
        ws.resolve(uri)
    zone=timeline.settings.current()["timezone"]
    lower,upper=bounds(since,until)
    with ws.lock:
        query=(scope,track,uri,filter,lower,upper,ws.get("mobile_meta","state_version",0),ws.get("search_meta","entities",0))
        def rows(begin):
            anchor=timeline.anchors.get((query,begin))
            streams=[]
            if scope!="mobile":
                streams.append(_facts(ws,track,uri,filter,scope,lower,upper,anchor))
            if not track or track=="mobile":
                streams.append(_mobile(ws,uri,filter,scope,lower,upper,anchor))
            for seq,(pos,row) in enumerate(heapq.merge(*streams,key=lambda r:r[0]),begin if anchor else 0):
                if seq<begin:
                    continue
                timeline.anchors[query,seq]=pos
                if len(timeline.anchors)>512:
                    timeline.anchors.pop(next(iter(timeline.anchors)))
                value=_expose(ws,pos,row,zone)
                ws.resolve(value["uri"])
                yield seq,encode(value).decode()
        return indexed_page("案件时间线与移动观察",rows,cursor,scope=scope,zone=zone)


def coordinates(row,kind):
    if kind=="exif":
        values=row["gps_exact"]
        return dict(latitude=str(row["gps"][0]),longitude=str(row["gps"][1]),raw=values,
                    coordinate_system=row.get("gps_datum"),altitude_m=row.get("altitude_m"))
    if kind.startswith("android_"):
        values=row.get("coordinates")
        if not isinstance(values,dict):
            return
        return dict(values,raw=[values["latitude"],values["longitude"]])
    data=row.get("asset_info",{})
    raw=[data.get("ZLATITUDE"),data.get("ZLONGITUDE")]
    try:
        a,b=(Decimal(str(v)) for v in raw)
        if a.is_finite() and b.is_finite() and -90<=a<=90 and -180<=b<=180:
            return dict(latitude=str(a),longitude=str(b),raw=raw,coordinate_system=None)
    except (InvalidOperation,ValueError):
        return


def places(timeline,uri=None,since=None,until=None,filter="",cursor=0):
    ws=timeline.ws
    zone=timeline.settings.current()["timezone"]
    lower,upper=bounds(since,until)
    if uri:
        uri=ws.node(uri)["uri"]
        ws.resolve(uri)
    # A geotag without a zone remains visible as undated. Never substitute file mtime.
    sql=f"""SELECT e.id AS ref,n.uri,n.relative,e.kind,NULL AS run_id,NULL AS obs_id,
                    t.sec,t.nano,t.field,e.rowid AS seq,0 AS bucket
             FROM entities e JOIN nodes n ON n.uri=e.uri LEFT JOIN clock_events t ON t.entity=e.id AND t.field=(
                 SELECT f.field FROM clock_events f WHERE f.entity=e.id AND f.field IN ('gps_utc','original_time_iso')
                 ORDER BY f.field LIMIT 1)
             WHERE e.kind='exif' AND n.is_current=1 AND {CURRENT_ENTITY}
             AND json_type(e.body,'$.data.gps_exact')='array'
             UNION ALL
             SELECT o.obs_id,n.uri,n.relative,a.event,o.run_id,o.obs_id,a.sec,a.nano,NULL,a.seq,1
             FROM mobile_activity a JOIN mobile_observations o ON o.rowid=a.seq
             JOIN mobile_runs r ON r.run_id=o.run_id JOIN nodes n ON n.uri=r.source_uri
             WHERE a.event IN ('android_location','android_media','photo_asset','photo_history') AND {CURRENT}"""
    sql="SELECT * FROM ("+sql+") WHERE 1"
    args=[]
    if uri:
        sql+=" AND uri=?"
        args.append(uri)
    if filter:
        sql+=" AND (instr(lower(relative),lower(?)) OR instr(lower(kind),lower(?)))"
        args.extend([filter,filter])
    if since or until:
        sql+=" AND (sec,nano) BETWEEN (?,?) AND (?,?)"
        args.extend([*lower,*upper])
    sql+=" ORDER BY sec IS NULL,sec,nano,bucket,seq"
    def rows(begin):
        for i,record in enumerate(ws.db.execute(sql,args)):
            if i<begin:
                continue
            row=dict(record)
            table="mobile_observations" if row["bucket"] else "entities"
            data=json.loads(ws.db.execute(f"SELECT body FROM {table} WHERE rowid=?",(row.pop("seq"),)).fetchone()[0])
            if row.pop("bucket"):
                fields=data.get("fields",{})
                clock=fields.get("time") or {}
                row.update(locator=data.get("locator"),field=clock.get("field"),raw_time=clock.get("raw"),
                           device=data.get("device"),user_space=data.get("user_space"),source_kind=data.get("source_kind"),
                           state=data.get("evidence_state"),mapped_uri=fields.get("mapped_uri"))
            else:
                fields=data["data"]
                row.update(offset=data.get("offset",0),raw_time=declaration(fields,row["field"],fields.get("original_time")
                           or fields.get("local_time")),field=row["field"] or "未对齐")
            coord=coordinates(fields,row["kind"])
            if coord is None:
                if row["kind"]!="android_location" and not any(fields.get("asset_info",{}).get(k) is not None
                         for k in ("ZLATITUDE","ZLONGITUDE")):
                    continue
                row["issue"]="坐标缺失或越界，保留来源，不绘制"
            else:
                row.update(coord)
            ws.resolve(row["uri"])
            row.update(_date(row["sec"],row["nano"],zone))
            yield i,encode(row).decode()
    with ws.lock:
        return indexed_page("位置记录 · 仅显示原坐标，不换算坐标系",rows,cursor,zone=zone)
