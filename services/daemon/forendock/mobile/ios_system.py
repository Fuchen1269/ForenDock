"""Physical iOS provider records. Only join typed keys from the same verified SQLite snapshot."""
from __future__ import annotations

import re

from .activity import artifact, point
from .android import position_fields, residual_fields, system_route
from .observations import pick


def route(table,c,context,path):
    if context["platform"] in {"android","harmony","report","desktop_export"}:
        return
    ios = context["platform"]=="ios"
    if ios and (role := system_route(table, c)):
        return "ios_"+role
    sms = ios or "/library/sms/" in "/"+path or table=="message" and {"is_from_me","guid","handle_id"}<=c
    if sms:
        if table=="message" and "is_from_me" in c and c & {"text","attributedbody","guid","handle_id","service"}:
            return "ios_sms"
        if table=="handle" and "id" in c and c & {"country","service","uncanonicalized_id","person_centric_id"}:
            return "ios_handle"
        if table=="chat" and c & {"chat_identifier","display_name","service_name"}:
            return "ios_chat"
        if table=="attachment" and c & {"filename","transfer_name","mime_type","uti"}:
            return "ios_attachment"
    associations = {
        "chat_message_join": {"chat_id","message_id"},
        "chat_handle_join": {"chat_id","handle_id"},
        "message_attachment_join": {"message_id","attachment_id"},
    }
    if table in associations and associations[table]<=c and (sms or table=="message_attachment_join"):
        return "ios_"+table
    if table=="abperson" and c & {"first","last","organization","creationdate","modificationdate"}:
        return "ios_contact"
    if table=="abmultivalue" and {"record_id","value"}<=c:
        return "ios_contact_value"
    if table in {"abmultivaluelabel","abmultivalueentry","abgroup","abgroupmembers"} and c & {
            "value","name","parent_id","member_id","group_id","label","record_id"}:
        return "ios_"+table
    if table=="zcallrecord" and c & {"zaddress","zdate","zduration","zoriginated","zanswered"}:
        return "ios_call"
    if table=="call" and ios and "address" in c and c & {"date","flags","duration"}:
        return "ios_legacy_call"
    if table=="history_visits" and "history_item" in c and c & {"visit_time","title","load_successful"}:
        return "ios_safari_visit"
    if table=="history_items" and "url" in c and c & {"id","visit_count","domain_expansion"}:
        return "ios_safari_item"
    if table=="bookmarks" and (ios or "safari" in path) and c & {"url","title"} and c & {"parent","type","external_uuid"}:
        return "ios_bookmark"
    if table=="ziccloudsyncingobject" and c & {"ztitle1","ztitle","zsnippet","znotedata","ztitle2","zname"}:
        return "ios_note_object"
    if table=="zicnotedata" and c & {"znote","zdata"}:
        return "ios_note_data"
    if table=="znote" and c & {"ztitle","zbody","zsummary","zmodificationdate"}:
        return "ios_note"
    if table=="znotebody" and c & {"zcontent","zowner"}:
        return "ios_note_body"
    if table=="zobject" and "zstreamname" in c and c & {"zvaluestring","zstartdate","zenddate"}:
        return "ios_usage"
    if table=="zuseractivity" and c & {"zbundleid","zstartdate","zactivitytype"}:
        return "ios_user_activity"
    if ios and table in {"reading_history","reading_events","book_events","download_history"} and c & {
            "title","book_id","article_id","resource_id"} and c & {
            "event","action","read_at","download_at","read_time","download_time","is_preload"}:
        return "ios_reading"


# These relationships do not expand a source row. The UI looks up all forward/reverse targets on demand.
FK = {
    "ios_sms":(("handle_id","handle","ROWID"),),
    "ios_chat_message_join":(("chat_id","chat","ROWID"),("message_id","message","ROWID")),
    "ios_chat_handle_join":(("chat_id","chat","ROWID"),("handle_id","handle","ROWID")),
    "ios_message_attachment_join":(("message_id","message","ROWID"),("attachment_id","attachment","ROWID")),
    "ios_contact_value":(("record_id","ABPerson","ROWID"),("label","ABMultiValueLabel","ROWID")),
    "ios_abmultivalueentry":(("parent_id","ABMultiValue","UID"),),
    "ios_abgroupmembers":(("member_id","ABPerson","ROWID"),("group_id","ABGroup","ROWID")),
    "ios_safari_visit":(("history_item","history_items","id"),("redirect_source","history_visits","id")),
    "ios_bookmark":(("parent","bookmarks","id"),),
    "ios_note_object":(("ZNOTEDATA","ZICNOTEDATA","Z_PK"),("ZFOLDER","ZICCLOUDSYNCINGOBJECT","Z_PK")),
    "ios_note_data":(("ZNOTE","ZICCLOUDSYNCINGOBJECT","Z_PK"),),
    "ios_note":(("ZBODY","ZNOTEBODY","Z_PK"),),
    "ios_note_body":(("ZOWNER","ZNOTE","Z_PK"),),
}
BACK = {
    "ios_sms":(("ROWID","chat_message_join","message_id"),("ROWID","message_attachment_join","message_id")),
    "ios_chat":(("ROWID","chat_message_join","chat_id"),("ROWID","chat_handle_join","chat_id")),
    "ios_contact":(("ROWID","ABMultiValue","record_id"),),
    "ios_safari_item":(("id","history_visits","history_item"),),
}
LAYOUT = {
    "ios_sms":"SMS message / handle", "ios_call":"CallHistory CoreData", "ios_legacy_call":"CallHistory call",
    "ios_contact":"AddressBook", "ios_contact_value":"AddressBook", "ios_safari_visit":"Safari History",
    "ios_safari_item":"Safari History", "ios_usage":"Knowledge stream", "ios_note":"Notes legacy",
    "ios_note_body":"Notes legacy", "ios_note_object":"NoteStore", "ios_note_data":"NoteStore",
}
WHEN = {
    "ios_contact":("CreationDate","ModificationDate"), "ios_call":("ZDATE",),
    "ios_safari_visit":("visit_time",),"ios_usage":("ZSTARTDATE","ZENDDATE"),
    "ios_user_activity":("ZSTARTDATE","ZENDDATE"),"ios_note":("ZMODIFICATIONDATE","ZCREATIONDATE"),
    "ios_note_object":("ZMODIFICATIONDATE1","ZMODIFICATIONDATE","ZCREATIONDATE1","ZCREATIONDATE"),
    "ios_bookmark":("date_added",),
}
TEXT = {
    "ios_sms":("text","subject"),"ios_chat":("display_name","chat_identifier"),"ios_handle":("id",),
    "ios_attachment":("transfer_name","filename"),"ios_contact":("First","Last","Organization"),
    "ios_contact_value":("value",),"ios_call":("ZADDRESS","ZNAME"),"ios_legacy_call":("address",),
    "ios_safari_item":("url",),"ios_safari_visit":("title",),"ios_bookmark":("title","url"),
    "ios_note":("ZTITLE","ZSUMMARY"),"ios_note_object":("ZTITLE1","ZTITLE","ZTITLE2","ZSNIPPET","ZNAME"),
    "ios_note_body":("ZCONTENT",),"ios_usage":("ZVALUESTRING","ZSTREAMNAME"),"ios_user_activity":("ZBUNDLEID",)
}


def sms_clock(raw,key):
    if raw in (None,"",0,"0"):
        return dict(field=key,raw=raw,unit="unset")
    digits = str(raw).lstrip("-").split(".")[0]
    if not re.fullmatch(r"[0-9]+",digits) or 10<len(digits)<17:
        return dict(field=key,raw=raw,unit="undetermined",issue="短信日期无法区分 Cocoa 秒、纳秒或其他单位")
    unit = "cocoa_ns" if len(digits)>=17 else "cocoa_s"
    return dict(point(raw,unit,key),basis="SMS date magnitude",inferred=True)


def _reading(row,table):
    action = str(pick(row,"event","action",default="")).casefold()
    if pick(row,"is_preload") in ("1",1) or action in ("preload","prefetch"):
        event = "preload_cache"
    elif action in ("cache","cached"):
        event = "cache_only"
    elif action in ("open","read","opened") or not action and table=="reading_history":
        event = "verified_read_event"
    elif action in ("download","downloaded") or not action and table=="download_history":
        event = "download_event"
    else:
        event = "reading_unclassified"
    names = {"verified_read_event":("read_at","read_time"),"download_event":("download_at","download_time")}
    clock = None
    for key in (*names.get(event,()),"timestamp_ms","cocoa_time","at"):
        if (raw:=pick(row,key)) is not None:
            clock = point(raw,{"cocoa_time":"cocoa_s","timestamp_ms":"unix_ms"}.get(key,"unix_s"),key)
            break
    if not action and not clock and event in names:
        event = "reading_unclassified"
    return event,clock,action


def relations(batch,item,row,loc,event):
    for many,items in ((False,FK),(True,BACK)):
        for field,table,target in items.get(event,()):
            if many and table.lower() not in {k.lower() for k in batch.routes}:
                continue
            key = pick(row,field,default=loc.get("rowid") if field=="ROWID" else None)
            if key is None or key==0 and field in ("handle_id","parent","redirect_source"):
                continue
            batch.relation(item,"foreign_key",field=field,target_table=table,target_field=target,
                           value=key,scope="same_snapshot",many=many)


def table_records(batch,tables,layout):
    for table in tables.names:
        for loc,row in tables.rows(table):
            g = lambda *keys:pick(row,*keys)
            fields,values,issues = {},{},[]
            label = layout
            source = "system_record"
            body = g(*TEXT.get(layout,("name","value","title")))
            when = package = None
            clocks = [point(g(k),"cocoa_s",k) for k in WHEN.get(layout,()) if g(k) is not None]
            if clocks:
                when = clocks[0]
                if len(clocks)>1:
                    fields["other_clocks"] = clocks[1:]
            elif layout in WHEN and layout not in {"ios_bookmark","ios_note_object","ios_contact"}:
                issues.append("没有可定位的时间字段")
            if layout in {"ios_location", "ios_cell", "ios_clipboard", "ios_notification"}:
                for key, unit in (("timestamp_ms", "unix_ms"), ("utc_seconds", "unix_s"),
                                  ("ztimestamp", "cocoa_s"), ("zdate", "cocoa_s"), ("cocoa_time", "cocoa_s")):
                    if g(key) is not None:
                        when = point(g(key), unit, key)
                        break
                package = g("bundle_id", "bundleid", "zbundleid", "section_id")
                if layout in {"ios_location", "ios_cell"}:
                    label = "ios_"+position_fields(row, table, layout[4:], fields, issues)
                else:
                    source, body = residual_fields(row, layout[4:], fields, values)
            elif layout=="ios_sms":
                me = g("is_from_me")
                when = sms_clock(g("date"),"date")
                if when["unit"]=="unset":
                    issues.append("缺少短信时间或时间未设置")
                direction = {"0":"RECEIVED","1":"SENT"}.get(str(me),"UNKNOWN")
                message_key = g("ROWID") if g("ROWID") is not None else loc["rowid"]
                values.update(msg_id=g("guid") or message_key,local_msg_id=message_key,direction=direction)
                fields.update(handle=g("handle_id"),service=g("service"),subject=g("subject"),
                              read_flag=g("is_read"),delivered_flag=g("is_delivered"),
                              associated_guid=g("associated_message_guid"),attachment_flag=g("cache_has_attachments"),
                              other_clocks=[sms_clock(g(k),k) for k in ("date_read","date_delivered","date_played")
                                            if g(k) is not None])
                if direction=="UNKNOWN":
                    issues.append("收发方向缺失或标识不明")
                if g("text") is None and g("attributedBody") is not None:
                    issues.append("富文本载荷保留原始内容，未作纯文本推断")
                elif g("text","subject") is None and not g("cache_has_attachments"):
                    issues.append("未发现短信正文或附件声明")
                if g("is_deleted") in ("1",1):
                    values.update(evidence_state="EXPLICITLY_DELETED",record_status="deleted_row")
            elif layout in ("ios_handle","ios_chat"):
                fields.update(identifier=g("id","chat_identifier"),service=g("service","service_name"),
                              country=g("country"),display_name=g("display_name"))
            elif layout=="ios_attachment":
                fields.update(path=g("filename"),mime=g("mime_type"),size=g("total_bytes"),guid=g("guid"))
            elif layout=="ios_contact":
                fields.update(first=g("First"),last=g("Last"),organization=g("Organization"),
                              middle=g("Middle"),nickname=g("Nickname"))
            elif layout=="ios_contact_value":
                fields.update(property=g("property"),value=g("value"),label_id=g("label"))
                if g("record_id") is None:
                    issues.append("缺少联系人外键")
            elif layout in ("ios_call","ios_legacy_call"):
                if layout=="ios_legacy_call":
                    when = point(g("date"),"unix_s","date")
                fields.update(address=g("ZADDRESS","address"),duration_seconds=g("ZDURATION","duration"),
                              originated=g("ZORIGINATED"),answered=g("ZANSWERED"),call_type=g("ZCALLTYPE","flags"),
                              service=g("ZSERVICE_PROVIDER","ZSERVICEPROVIDER"))
                if fields["address"] is None:
                    issues.append("缺少通话地址")
            elif layout=="ios_safari_visit":
                fields.update(history_item=g("history_item"),load_successful=g("load_successful"),
                              title=g("title"),redirect_destination=g("redirect_destination"))
                if fields["history_item"] is None:
                    issues.append("缺少 Safari 历史外键")
            elif layout in {"ios_safari_item","ios_bookmark"}:
                fields.update(url=g("url"),declared_visit_count=g("visit_count"),title=g("title"))
            elif layout.startswith("ios_note"):
                fields.update(title=g("ZTITLE1","ZTITLE","ZTITLE2"),summary=g("ZSNIPPET","ZSUMMARY"),
                              entity=g("Z_ENT"),marked_for_deletion=g("ZMARKEDFORDELETION"),
                              protected=g("ZISPASSWORDPROTECTED"),folder=g("ZFOLDER"))
                if layout=="ios_note_object":
                    fields["object_role"] = "note_candidate" if g("ZNOTEDATA","ZSNIPPET") is not None else "unspecified"
                if layout=="ios_note_data" and g("ZDATA") is not None:
                    issues.append("备忘录载荷仍为二进制，未按纯文本认定")
            elif layout in ("ios_usage","ios_user_activity"):
                stream = g("ZSTREAMNAME")
                package = g("ZBUNDLEID")
                if stream in ("/app/usage","/app/inFocus","/app/intents"):
                    package = package or g("ZVALUESTRING")
                fields.update(stream=stream,activity=g("ZACTIVITYTYPE"),value=g("ZVALUESTRING"))
                values.update(evidence_state="USAGE_STREAM")
            elif layout=="ios_reading":
                label,when,action = _reading(row,table)
                fields.update(action=action,resource_id=g("book_id","article_id","resource_id"),
                              read_confirmed=label=="verified_read_event")
                if label=="reading_unclassified":
                    issues.append("没有独立的阅读或下载行为标识")
                if label in ("preload_cache","cache_only"):
                    source=label
                values["evidence_state"] = label.upper()
            if batch.context["source_role"]=="cache" and "evidence_layer" not in fields:
                fields.update(declared_event=label,read_confirmed=False)
                label = source = "cache_only"
                values["evidence_state"] = "CACHE_ONLY"
            item = artifact(batch,"ios",label,loc,row,fields=fields,body=body,source=source,when=when,
                            package=package,issues=issues,layout="iOS "+LAYOUT.get(layout,loc["table"])+" / 1",
                            **values)
            relations(batch,item,row,loc,layout)
            if layout=="ios_attachment" and isinstance(fields["path"],str):
                name = fields["path"].removeprefix("/private").removeprefix("~/Library/SMS/").removeprefix("/var/mobile/Library/SMS/")
                batch.attach(item,name,"sms_attachment",declared_size=fields["size"],original_path=fields["path"])
