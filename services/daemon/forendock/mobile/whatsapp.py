"""Readable WhatsApp SQLite layouts. Preserve typed identities and actual category evidence."""
from __future__ import annotations

from collections import Counter
from contextlib import closing

from .android import _geo
from .im import Keys,add,attachments,column,flag,key,member
from .observations import blob,pick

IOS = "WhatsApp ZWA / 1"
ANDROID = "WhatsApp msgstore / 2"
LEGACY = "WhatsApp messages / 1"
FAMILY = "whatsapp"
ROLES = {"user_message":"post","system_event":"system","revoked_placeholder":"revoked",
         "deleted_row":"removed","unclassified":"unknown"}
EXTRA = {
    "group_participants": ({"gjid","group_jid"},{"jid","participant_jid"}),
    "group_participant_user": ({"group_jid_row_id"},{"user_jid_row_id"}),
    "message_media": ({"message_row_id"},{"file_path","file_size","mime_type","media_name","file_name"}),
    "message_quoted": ({"message_row_id"},{"key_id","text_data","sender_jid_row_id"}),
    "message_location": ({"message_row_id"},{"latitude","longitude","lat","lng","lon","address","place_name","url"}),
    "message_vcard": ({"message_row_id"},{"vcard","vcard_data","vcard_text","display_name","contact_name"}),
    "message_edit_info": ({"message_row_id"},{"edit_timestamp","edited_timestamp","last_edit_timestamp",
                          "edit_timestamp_ms","edit_time","timestamp","edit_version","original_text","text_data"}),
    "call_log": ({"jid_row_id"},{"timestamp","timestamp_ms","call_timestamp","call_time","duration",
                                "duration_seconds","call_duration","video_call","is_video_call","call_result"}),
    "messages_quotes": ({"_id"},{"key_id","key_remote_jid","data"}),
    "zwamessage": ({"z_pk"},{"zchatsession","zstanzaid","zfromjid","ztojid"}),
    "zwachatsession": ({"z_pk"},{"zcontactjid","zpartnername"}),
    "zwagroupmember": ({"z_pk"},{"zmemberjid","zcontactjid"}),
    "zwamediaitem": ({"z_pk"},{"zmessage","zmedialocalpath","zfileurl"}),
}


def route(table,c,known):
    if table not in EXTRA:
        return False
    left,right = EXTRA[table]
    return bool(c & left and c & right and (known or table.startswith("zwa") or
                table in ("group_participants","group_participant_user")))


def _identity(index,kind,row,direct,fk,edges,issues):
    source = column(row,*direct)
    explicit = row.get(source)
    target = column(row,*fk)
    entry = index.resolve(kind,row.get(target),edges,issues,target,optional=True)
    derived = entry.get("jid") if entry else None
    if derived is not None and explicit is not None and key(derived)!=key(explicit):
        issues.append(dict(error="conflicting_jid",field=source,value=explicit,joined=derived))
    if entry and key(derived) is None:
        issues.append(dict(error="missing_jid",field=target))
    return explicit if explicit is not None else derived


def _identities(batch,tables,index):
    for table in ("jid","wa_contacts","chat","zwachatsession","zwagroupmember"):
        for loc,row in tables.rows(table):
            ios = table.startswith("zwa")
            layout = IOS if ios else ANDROID
            edges,issues = [],[]
            pk = pick(row,"_id","id","z_pk",default=loc.get("rowid"))
            jid = _identity(index,"jid",row,("raw_string","jid","key_remote_jid","zmemberjid","zcontactjid"),
                            ("jid_row_id",) if table=="chat" else (),edges,issues)
            label = pick(row,"display_name","wa_name","given_name","subject","zpartnername","zcontactname")
            if key(jid) is None:
                issues.append(dict(error="missing_jid"))
            role = {"wa_contacts":"contact","chat":"dialog","zwachatsession":"dialog"}.get(table,"identity")
            if table=="zwagroupmember" and column(row,"zchatsession"):
                chat = _identity(index,"zwachatsession",row,(),("zchatsession",),edges,issues)
                item = member(batch,FAMILY,layout,loc,row,chat,jid,edges=edges,issues=issues)
            else:
                is_person = role=="contact" or table=="zwagroupmember"
                item = add(batch,FAMILY,layout,role,loc,row,chat_id=None if is_person else jid,
                           chat_name=None if is_person else label,sender_id=jid if is_person else None,
                           sender_name=label if is_person else None,activity_preview=label or jid,
                           source_kind="identity_table",event_type=table,fields=dict(raw_jid=jid),
                           issues=issues,edges=edges)
            if role!="contact":
                index.register(table,pk,item,jid=jid)
    for table in ("group_participants","group_participant_user"):
        for loc,row in tables.rows(table):
            edges,issues = [],[]
            chat = _identity(index,"jid",row,("gjid","group_jid"),("group_jid_row_id",),edges,issues)
            user = _identity(index,"jid",row,("jid","participant_jid"),("user_jid_row_id",),edges,issues)
            member(batch,FAMILY,ANDROID,loc,row,chat,user,edges=edges,issues=issues)


def _event(table,row,issues):
    source = column(row,"event_type","message_type","media_wa_type","type","zmessagetype")
    raw = row.get(source)
    kind = str(raw).casefold()
    rules = []
    for label,names,kinds in (
            ("deleted_row",("deleted","is_deleted","isdeleted","zisdeleted"),("deleted","deleted_row")),
            ("revoked_placeholder",("revoked","is_revoked"),("revoked","revoked_placeholder")),
            ("system_event",("is_system","system"),("system","system_event"))):
        keys = []
        for name in names:
            field = column(row,name)
            if field is not None:
                state = flag(row[field])
                if state is None:
                    issues.append(dict(error="unexpected_flag",field=field))
                elif state:
                    keys.append(field)
        if kind in kinds:
            keys.append(source)
        if label=="deleted_row" and table=="deleted_messages":
            keys.append("deleted_messages")
        if table!="zwamessage":
            if (label=="revoked_placeholder" and kind=="15" or label=="system_event" and kind=="7"):
                keys.append(source)
            if label=="system_event" and str(pick(row,"status"))=="6":
                keys.append(column(row,"status"))
        if keys:
            rules.append(dict(category=label,basis=keys))
    if rules:
        if len(rules)>1:
            issues.append(dict(error="multiple_category_markers",categories=[r["category"] for r in rules]))
        return rules[0]["category"],rules
    if kind in ("0","text","user","user_message","image","audio","video","document") or (
            table!="zwamessage" and kind in ("1","2","3","4","5","9","13","20")):
        return "user_message",[dict(category="user_message",basis=[source])]
    if raw is None and column(row,"text_data","data","body","ztext") is not None:
        issues.append(dict(error="inferred_from_body_no_type"))
        return "user_message",[dict(category="user_message",basis=["body_present"],inferred=True)]
    issues.append(dict(error="unspecified_event_type" if raw is None else "unknown_message_type",field=source))
    return "unclassified",[]


def _message(batch,index,table,loc,row,pk):
    ios = table=="zwamessage"
    layout = IOS if ios else LEGACY if table=="messages" else ANDROID
    edges,issues = [],[]
    event,basis = _event(table,row,issues)
    chat = _identity(index,"zwachatsession" if ios else "chat",row,
                     ("key_remote_jid","remote_jid","jid","chat_jid"),("zchatsession","chat_row_id"),edges,issues)
    from_me = pick(row,"from_me","key_from_me","zisfromme")
    outgoing = flag(from_me)
    if from_me is not None and outgoing is None:
        issues.append(dict(error="unknown_direction"))
    if ios and chat is None and outgoing is not None:
        chat = pick(row,"ztojid" if outgoing else "zfromjid")
    sender = _identity(index,"zwagroupmember" if ios else "jid",row,
                       ("remote_resource","sender_jid","participant","zfromjid"),("zgroupmember","sender_jid_row_id"),
                       edges,issues)
    if key(chat) is None:
        issues.append(dict(error="missing_conversation"))
    mid = pick(row,"key_id","msg_id","zstanzaid")
    if key(mid) is None:
        issues.append(dict(error="no_native_message_id"))
    fields = dict(primary_key=pk,raw_jid=chat,category_basis=basis,from_me=outgoing,
                  recipient_jid=pick(row,"ztojid","recipient_jid"),local_id=pk)
    for name in ("raw_data","message_payload","zmetadata"):
        if field:=column(row,name):
            issues.append(dict(error="uninterpreted_object",field=field))
    clock = column(row,"timestamp","zmessagedate","sent_ts")
    unit = {"zmessagedate":"cocoa_s","sent_ts":"unix_s"}.get((clock or "").lower(),"unix_ms")
    item = add(batch,FAMILY,layout,ROLES[event],loc,row,chat_id=chat,sender_id=sender,msg_id=mid,
               local_msg_id=pk,fields=fields,event_type=event,body_text=pick(row,"text_data","data","body","ztext"),
               record_status=event if event in ("deleted_row","revoked_placeholder") else "present",
               direction="UNKNOWN" if outgoing is None else "SENT" if outgoing else "RECEIVED",
               edges=edges,issues=issues,time=(clock,unit))
    if table!="deleted_messages":
        index.register(table,pick(row,"_id","id","z_pk",default=pk),item,jid=chat,sender=sender,mid=mid)
        for target,fk in (("zwamediaitem","zmediaitem"),("messages_quotes","quoted_row_id")):
            if f:=column(row,fk):
                batch.relation(item,"foreign_key",scope="same_snapshot",field=f,value=row[f],
                               target_table=target,target_field="Z_PK" if ios else "_id")
    attachments(batch,item,row,"media")
    return event


def _card(row):
    # Only the summary is bounded here. The physical field stays in raw_fields / sqlite_ref.
    value = pick(row, "vcard", "vcard_data", "vcard_text")
    if not isinstance(value, str):
        data = blob(value)
        if data is None:
            return dict(display_name=pick(row, "display_name", "contact_name"), unavailable=True)
        value = data[:16385].decode("utf-8", "replace")
    fields = {}
    partial = len(value) > 16384
    for line in value[:16384].replace("\r\n ", "").replace("\r\n\t", "").splitlines():
        key, sep, text = line.partition(":")
        tag = key.partition(";")[0].rsplit(".", 1)[-1].upper()
        if sep and tag in ("FN", "N", "TEL", "EMAIL", "ORG"):
            items = fields.setdefault(tag, [])
            if len(items) < 3:
                items.append(text[:192])
                partial |= len(text) > 192
            else:
                partial = True
    name = pick(row, "display_name", "contact_name", default=(fields.get("FN") or fields.get("N") or [None])[0])
    return dict(display_name=name[:192] if isinstance(name, str) else None, properties=fields,
                partial=partial or isinstance(name, str) and len(name) > 192)


def _supplement(batch, tables, index):
    for table in ("message_location", "message_vcard", "message_edit_info", "call_log"):
        for loc, row in tables.rows(table):
            edges, issues = [], []
            if table == "call_log":
                jid = _identity(index, "jid", row, ("jid", "raw_string"), ("jid_row_id",), edges, issues)
                if key(jid) is None:
                    issues.append(dict(error="missing_jid"))
                outgoing = flag(pick(row, "from_me", "is_outgoing", "outgoing"))
                incoming = flag(pick(row, "is_incoming", "incoming"))
                if incoming is not None:
                    if outgoing == incoming:
                        issues.append(dict(error="conflicting_direction"))
                        outgoing = None
                    else:
                        outgoing = not incoming
                direction = "UNKNOWN" if outgoing is None else "OUTGOING" if outgoing else "INCOMING"
                duration = pick(row, "duration", "duration_seconds", "call_duration")
                video = pick(row, "video_call", "is_video_call")
                if video is not None and flag(video) is None:
                    issues.append(dict(error="unexpected_flag", field="video_call"))
                fields = dict(jid=jid, jid_row_id=pick(row, "jid_row_id"), duration=duration, direction=direction,
                              video_call=flag(video), result=pick(row, "call_result", "result", "status"),
                              call_id=pick(row, "call_id", "_id"))
                clock = column(row, "timestamp_ms", "timestamp", "call_timestamp", "call_time")
                add(batch, FAMILY, ANDROID, "call", loc, row, source_kind="call_log", event_type=table,
                    fields=fields, chat_id=jid, activity_preview=jid, direction=direction,
                    time=(clock, "unix_ms"), edges=edges, issues=issues)
                continue
            fk = column(row, "message_row_id")
            parent = index.resolve("message", row.get(fk), edges, issues, fk) or {}
            fields = dict(message_row_id=row.get(fk), message_key=parent.get("mid"))
            time = None
            if table == "message_location":
                role = "location"
                fields.update(place_name=pick(row, "place_name", "name", "location_name"),
                              address=pick(row, "address"), url=pick(row, "url", "place_url"))
                if coords := _geo(row):
                    fields.update(coords, coordinates=coords)
                else:
                    issues.append(dict(error="invalid_coordinates"))
                preview = fields["place_name"] or fields["address"]
            elif table == "message_vcard":
                role = "vcard"
                fields["vcard_summary"] = _card(row)
                preview = fields["vcard_summary"]["display_name"]
            else:
                role = "edit"
                clock = column(row, "edit_timestamp_ms", "edit_timestamp", "edited_timestamp",
                               "last_edit_timestamp", "edit_time", "timestamp")
                time = (clock, "unix_ms")
                fields.update(edit_timestamp=row.get(clock), edit_version=pick(row, "edit_version", "version"),
                              original_text=pick(row, "original_text"), edited_text=pick(row, "text_data", "edited_text"))
                preview = fields["edited_text"] or fields["original_text"]
            item = add(batch, FAMILY, ANDROID, role, loc, row, source_kind=table, event_type=table,
                       fields=fields, activity_preview=preview, parent_msg_id=parent.get("mid"),
                       chat_id=parent.get("jid"), sender_id=parent.get("sender"),
                       edges=edges, issues=issues, time=time)
            if role == "edit":
                item["edit_ts"] = item["sent_ts"]
                item["edit_ns"] = item.get("sent_ns")


def _children(batch,tables,index):
    for table in ("message_media","message_quoted","messages_quotes","zwamediaitem"):
        for loc,row in tables.rows(table):
            edges,issues = [],[]
            ios = table=="zwamediaitem"
            fk = column(row,"message_row_id","zmessage")
            ref = index.resolve("zwamessage" if ios else "message",row.get(fk),edges,issues,fk,
                                optional=ios or table=="messages_quotes") or {}
            quote = table in {"message_quoted","messages_quotes"}
            path = pick(row,"file_path","zmedialocalpath","filename","file_name","media_name")
            fields = dict(message_key=ref.get("mid"),path=path,mime=pick(row,"mime_type","zmimetype"),
                          size=pick(row,"file_size","zfilesize"),quoted_key=pick(row,"key_id") if quote else None)
            if not quote and path is None:
                issues.append(dict(error="no_local_path"))
            item = add(batch,FAMILY,IOS if ios else ANDROID,"quote" if quote else "file",loc,row,
                       source_kind="quoted_record" if quote else "media_record",event_type=table,fields=fields,
                       activity_preview=pick(row,"text_data","data") if quote else path,
                       parent_msg_id=ref.get("mid"),chat_id=ref.get("jid"),sender_id=None if quote else ref.get("sender"),
                       edges=edges,issues=issues)
            if not quote:
                batch.attach(item,path,"media",declared_size=fields["size"],declared_sha256=pick(row,"sha256"))


def parse(batch,tables):
    counts = Counter({name:0 for name in ROLES if name!="unclassified"})
    # StreamBatch already has a paged source of every key. Keep lists only on the bounded in-memory API.
    groups = {name:[] for name in counts} if not hasattr(batch,"flush") else None
    with closing(Keys()) as index:
        _identities(batch,tables,index)
        for table in ("message","messages","deleted_messages","zwamessage"):
            for loc,row in tables.rows(table):
                pk = next(iter(loc["key"].values())) if len(loc["key"])==1 else loc["key"]
                if not tables.catalog[tables.names[table]]["primary_key"]:
                    pk = pick(row,"_id","id","z_pk",default=pk)
                category = _message(batch,index,table,loc,row,pk)
                counts[category] += 1
                if groups is not None:
                    groups.setdefault(category,[]).append(pk)
        _children(batch,tables,index)
        _supplement(batch,tables,index)
    if groups is not None:
        batch.summary["category_ids"] = groups
    else:
        batch.summary["category_ids_source"] = "activity.events / locator.key"
    batch.summary["category_counts"] = dict(counts)
