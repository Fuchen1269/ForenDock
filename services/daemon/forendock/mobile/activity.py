"""Physical device records and clock comparisons. A timestamp match does not imply causality."""
from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation, localcontext

from ..microtools import clock
from ..protocol import Fault, encode
from ..timeline import instant
from .paging import indexed_page
from .store import CURRENT

BASES = {"unix_s":(0,9),"unix_ms":(0,6),"unix_us":(0,3),"unix_ns":(0,0),
         "cocoa_s":(978307200,9),"cocoa_ns":(978307200,0),"webkit_us":(-11644473600,3),
         "android_hex_ms":(0,6),"relative_ms":(0,6)}
NANO = 10**9


def point(raw,unit,field,*,base_ms=None):
    value = dict(raw=raw,unit=unit,field=field)
    if raw is None:
        return value
    if isinstance(raw,float):
        value["ieee754"] = raw.hex()
    try:
        with localcontext() as ctx:
            ctx.prec = 60
            epoch,power = BASES[unit]
            if unit=="android_hex_ms":
                if not isinstance(raw,str) or not re.fullmatch(r"[0-9A-Fa-f]{1,16}",raw):
                    raise ValueError
                ns = int(raw,16)*10**6
            else:
                if not re.fullmatch(r"-?[0-9]{1,22}(?:\.[0-9]{1,18})?",str(raw)):
                    raise ValueError
                ticks = Decimal(str(raw)).scaleb(power)
                if ticks!=int(ticks):
                    raise ValueError
                ns = int(ticks)
            if unit=="relative_ms":
                if type(base_ms) is not int:
                    value["issue"] = "缺少相对毫秒的区间起点"
                    return value
                value["base_ms"] = base_ms
                ns += base_ms*10**6
            sec,nano = divmod(ns+epoch*NANO,NANO)
            if not -62135596800<=sec<253402300800:
                raise ValueError
            value.update(sec=sec,nano=nano)
    except (ValueError,InvalidOperation,OverflowError):
        value["issue"] = "时间原值不符合声明单位、纳秒精度或日历范围"
    return value


def artifact(batch,platform,event,loc,raw,*,fields=None,when=None,package=None,space=None,body=None,
             family=None,source="system_record",layout=None,issues=(),**values):
    metadata = dict(fields or {})
    issues = list(issues)
    if package is not None and not isinstance(package,str):
        issues.append("应用包标识不是文本，保留原字段")
        package = None
    if when is not None:
        metadata["time"] = when
        if "sec" in when:
            values.update(sent_ts=when["sec"],sent_ns=when["nano"])
        if when.get("issue"):
            issues.append(when["issue"])
    if layout:
        metadata["layout"] = layout
    context = batch.context
    if space is not None:
        batch.context = dict(context,user_space=space)
    try:
        record = batch.add(family or platform,loc,raw,fields=metadata,source_kind=source,event_type=event,
                           body_text=body if isinstance(body,str) else None,artifact=True,
                           device=context["device"],app_package=package or context.get("app_package",""),
                           evidence_state=values.pop("evidence_state","OBSERVED"),
                           record_status=values.pop("record_status","partial" if issues else "present"),**values)
        record["platform"] = platform
    finally:
        batch.context = context
    for issue in issues:
        batch.unknown(record,queue="system_record",reason=issue)
    return record


def _date(sec,nano,zone):
    if sec is None:
        return {}
    raw = format(Decimal(sec)+Decimal(nano).scaleb(-9),"f")
    result = dict(sec=sec,nano=nano,utc=clock(raw,zone="UTC+00:00"),zone=zone)
    try:
        result["local"] = clock(raw,zone=zone)
    except (ValueError,OverflowError):
        result["local"] = None
    return result


SYSTEM = """SELECT a.seq,a.platform,a.device,a.user_space,a.package,a.event,a.sec,a.nano
       FROM mobile_activity a"""
MESSAGES = """SELECT m.seq,coalesce(json_extract(o.body,'$.platform'),json_extract(r.body,'$.context.platform')),
       coalesce(json_extract(o.body,'$.device'),json_extract(r.body,'$.context.device')),
       coalesce(json_extract(o.body,'$.user_space'),json_extract(r.body,'$.context.user_space')),
       coalesce(json_extract(o.body,'$.app_package'),json_extract(r.body,'$.context.app_package')),
       json_extract(o.body,'$.event_type'),m.sec,coalesce(t.nano,0)
       FROM mobile_lookup m JOIN mobile_observations o ON o.rowid=m.seq
       JOIN mobile_runs r ON r.run_id=o.run_id AND r.active=1
       LEFT JOIN mobile_subsecond t ON t.seq=m.seq
       WHERE m.sec IS NOT NULL AND m.sec BETWEEN -62135596800 AND 253402300799
       AND json_extract(o.body,'$.source_kind') IN ('primary_table','desktop_export','vendor_report')
       AND json_extract(o.body,'$.msg_id') IS NOT NULL AND json_extract(o.body,'$.artifact') IS NULL
       AND json_extract(o.body,'$.im_role') IS NULL"""


class Activity:
    def __init__(self,ws,store,settings):
        self.ws,self.store,self.settings = ws,store,settings

    def _query(self,filters):
        bounds = [(op,instant(filters[name].strip())) for name,op in (("since",">="),("until","<="))
                  if filters.get(name)]
        if len(bounds)==2 and bounds[0][1]>bounds[1][1]:
            raise Fault("起始时间晚于截止时间")
        params = []
        union = SYSTEM
        if filters.get("with_messages"):
            union += " UNION ALL "+MESSAGES
            # Keep the indexed seconds predicate inside the message branch as well.
            for op,(sec,_) in bounds:
                union += f" AND m.sec{op}?"
                params.append(sec)
        query = f""" FROM ({union}) a JOIN mobile_observations o ON o.rowid=a.seq
                    JOIN mobile_runs r ON r.run_id=o.run_id JOIN nodes n ON n.uri=r.source_uri
                    WHERE {CURRENT}"""
        for field in ("platform","device","user_space","package","event"):
            if filters.get(field) is not None:
                query += f" AND a.{field}=?"
                params.append(filters[field])
        if filters.get("origin") is not None:
            query += " AND coalesce(json_extract(o.body,'$.fields.origin'),'')=?"
            params.append(filters["origin"])
        if filters.get("uri"):
            query += " AND n.uri=?"
            params.append(self.ws.node(filters["uri"])["uri"])
        if filters.get("text"):
            query += " AND instr(o.search,?)"
            params.append(filters["text"].casefold())
        for op,t in bounds:
            query += f" AND (a.sec,a.nano){op}(?,?)"
            params.extend(t)
        return query,params

    def _page(self,summary,cursor,groups,filters):
        zone = self.settings.current()["timezone"]
        with self.store.read():
            where,params = self._query(filters)
            if groups:
                sql = """SELECT a.platform,a.device,a.user_space,a.package,a.event,count(*) AS records,
                    count(DISTINCT r.source_uri) AS files,count(a.sec) AS timed,
                    coalesce(json_extract(o.body,'$.fields.origin'),'') AS origin,
                    count(DISTINCT json_extract(o.body,'$.fields.resource_key')) AS resources,
                    count(json_extract(o.body,'$.fields.resource_key')) AS keyed""" + where + """
                    GROUP BY a.platform,a.device,a.user_space,a.package,a.event,origin
                    ORDER BY a.platform,a.device,a.user_space,a.package,origin,a.event"""
            else:
                order = "DESC" if filters.get("descending") else "ASC"
                sql = """SELECT a.*,o.run_id,o.obs_id,n.uri,n.relative""" + where + f"""
                    ORDER BY a.sec IS NULL,a.sec {order},a.nano {order},n.relative,a.event,a.seq"""

            def rows(begin):
                for i,dbrow in enumerate(self.ws.db.execute(sql+" LIMIT 51 OFFSET ?",(*params,begin)),begin):
                    row = dict(dbrow)
                    if not groups:
                        seq = row.pop("seq")
                        item = json.loads(self.ws.db.execute("SELECT body FROM mobile_observations WHERE rowid=?",
                                                             (seq,)).fetchone()[0])
                        text = item.get("activity_preview",item.get("body_text"))
                        row.update(_date(row["sec"],row["nano"],zone))
                        row.update(locator=item["locator"],status=item["record_status"],kind=item["source_kind"],
                                   family=item["app_family"],evidence_state=item.get("evidence_state"),
                                   layout=item.get("fields",{}).get("layout"),msg_id=item.get("msg_id"),
                                   origin=item.get("fields",{}).get("origin",""),
                                   clock=item.get("fields",{}).get("time"),sender=item.get("sender_id"))
                        if isinstance(text,str):
                            row.update(preview=text[:180],characters=len(text))
                    yield i,encode(row).decode()

            return indexed_page(summary,rows,cursor,state_version=self.store.version(),zone=zone)

    def groups(self,cursor=0,**filters):
        return self._page("按设备、空间、包和事件类型核对观察数",cursor,True,filters)

    def events(self,cursor=0,**filters):
        return self._page("本案系统记录与消息的物理时间对照",cursor,False,filters)

    def roster(self,run_id,obs_id,mode="all",cursor=0):
        from .roster import participants
        return participants(self,run_id,obs_id,mode,cursor)

    def _links(self,run,link):
        if target:=link.get("target_obs_id"):
            if self.ws.db.execute("SELECT 1 FROM mobile_observations WHERE run_id=? AND obs_id=?",(run,target)).fetchone():
                yield dict(link,target=dict(run_id=run,obs_id=target))
            else:
                yield dict(link,status="UNRESOLVED")
            return
        value = link.get("value")
        if link.get("relation")=="plist_uid":
            target = self.ws.db.execute("""SELECT obs_id FROM mobile_observations WHERE run_id=?
                             AND json_extract(body,'$.locator.key_path')=?""",
                             (run,encode(link["target_path"]).decode())).fetchone()
            if target:
                yield dict(link,status="MATCHED",target=dict(run_id=run,obs_id=target[0]))
            else:
                yield dict(link,status="UNRESOLVED")
            return
        if link.get("relation")!="foreign_key" or link.get("scope")!="same_snapshot" or type(value) not in (str,int):
            yield link
            return
        kind = "integer" if type(value) is int else "text"
        if kind=="integer" and not -(2**63)<=value<2**63:
            yield dict(link,status="UNRESOLVED",reason="键超出 SQLite 整数范围")
            return
        # Match actual column types, never display names, substrings or adjacent rows.
        found = False
        # Implicit SQLite ROWID is a physical key, never a result ordinal. An explicit ROWID column wins.
        if link["target_field"]=="ROWID":
            predicate = """(EXISTS (SELECT 1 FROM json_each(o.body,'$.raw_fields') j
                     WHERE lower(j.key)='rowid' AND j.type=? AND j.value=?)
                 OR (NOT EXISTS (SELECT 1 FROM json_each(o.body,'$.raw_fields') j WHERE lower(j.key)='rowid')
                     AND json_type(o.body,'$.locator.rowid')=? AND json_extract(o.body,'$.locator.rowid')=?))"""
            keys = (kind,value,kind,value)
        else:
            predicate = """EXISTS (SELECT 1 FROM json_each(o.body,'$.raw_fields') j
                         WHERE lower(j.key)=lower(?) AND j.type=? AND j.value=?)"""
            keys = (link["target_field"],kind,value)
        rows = self.ws.db.execute(f"""SELECT p.obs_id,p.table_name,p.line,count(*) OVER()
            FROM mobile_positions p JOIN mobile_observations o USING(run_id,obs_id)
            WHERE p.run_id=? AND lower(p.table_name)=lower(?) AND {predicate}
            ORDER BY p.line""",(run,link["target_table"],*keys))
        for obs,table,line,total in rows:
            found = True
            yield dict(link,status="MATCHED" if total==1 or link.get("many") else "AMBIGUOUS",matches=total,
                       target=dict(run_id=run,obs_id=obs,table=table,line=line))
        if not found:
            yield dict(link,status="UNRESOLVED",reason="同快照内无同类型同值的目标键")

    def get(self,run_id,obs_id,cursor=0,view="full",entry=None,expected_version=None):
        if view not in ("full","inspect","item") or (view=="item")!=(entry is not None) or (
                entry is not None and (type(entry) is not int or entry<0)):
            raise Fault("请选择完整记录、字段概览或指定明细编号")
        with self.store.read():
            if expected_version is not None and expected_version!=self.store.version():
                raise Fault("来源记录已变化，请重新核对字段")
            record = self.ws.db.execute(f"""SELECT o.body,r.source_uri,n.sha256,r.parser_version,r.inputs_sha256,
                       json_extract(r.body,'$.context') FROM mobile_observations o JOIN mobile_runs r USING(run_id)
                       JOIN nodes n ON n.uri=r.source_uri WHERE o.run_id=? AND o.obs_id=? AND {CURRENT}""",
                                        (run_id,obs_id)).fetchone()
            if not record:
                raise Fault("没有找到当前可复核的运行和记录")
            self.ws.resolve(record[1])

            item = json.loads(record[0])
            if item.get("artifact") and item.get("platform")=="android":
                for key in ("xml_uri","event_index"):
                    if uri:=item["locator"].get(key):
                        self.ws.resolve(uri)

            def entries():
                yield dict(section="record",value=item)
                yield dict(section="source",value=dict(run_id=run_id,obs_id=obs_id,uri=record[1],sha256=record[2],
                           parser_version=record[3],inputs_sha256=record[4],context=json.loads(record[5])))
                if item.get("im_role"):
                    from .roster import contacts
                    for contact in contacts(self.ws,run_id,record[1],json.loads(record[5]),item):
                        yield dict(section="relations",value=contact)
                for section in ("unknowns","relations","attachments","field_values"):
                    for raw, in self.ws.db.execute(f"""SELECT body FROM mobile_{section}
                        WHERE run_id=? AND obs_id=? ORDER BY rowid""",(run_id,obs_id)):
                        row = json.loads(raw)
                        if section=="attachments":
                            from .links import apply
                            reviewed,=apply(self.store,[dict(row,run_id=run_id)])
                            if "review" in reviewed:
                                row=dict(reviewed,original_attachment=row)
                        values = self._links(run_id,row) if section=="relations" else (row,)
                        for detail in values:
                            yield dict(section=section,value=detail)

            def rows(begin):
                for seq,detail in enumerate(entries()):
                    if entry is not None and seq!=entry:
                        continue
                    pos=0 if entry is not None else seq
                    if pos<begin:
                        continue
                    payload=encode(detail)
                    if view=="inspect" and len(payload)>2048:
                        value=detail["value"]
                        # The row always keeps the source coordinates and the exact
                        # ordinal for an explicit, fully paged read of the same entry.
                        keys=("event_type","activity_event","source_kind","evidence_state","locator","im_role",
                              "record_status","field","path","mapped_uri","sha256","status","relation",
                              "run_id","obs_id","uri","parser_version","inputs_sha256","target")
                        header={key:value[key] for key in keys if key in value}
                        for key in ("row_conflicts","sender_candidates","tl_status"):
                            if key in value and len(encode(value[key]))<=1024:
                                header[key]=value[key]
                        if isinstance(value.get("context"),dict):
                            header["context"]={key:value["context"][key] for key in
                                ("user_space","device","account_id","wal_snapshot","source_role") if key in value["context"]}
                        payload=encode(dict(section=detail["section"],value=header,
                                            deferred=dict(entry=seq,bytes=len(payload))))
                    yield pos,payload.decode()
                    if entry is not None:
                        return
                if entry is not None:
                    raise Fault("该记录没有此明细编号")
            return indexed_page("原始字段、解释、位置和关联",rows,cursor,state_version=self.store.version(),
                                uri=record[1],obs_id=obs_id,run_id=run_id)
