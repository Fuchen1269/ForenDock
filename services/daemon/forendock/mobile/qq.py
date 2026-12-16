"""QQ compatible SQLite messages and readable merged forwards. Keep each child tied to its source field."""
from __future__ import annotations

from ..protocol import Fault
from .formats import MAX_NODES,parse_json_stream,safe_xml
from .im import add,attachments,column,flag,key,member
from .observations import blob,pick,pointer

FAMILY = "qq"
LAYOUT = "QQ msg / mr / 2"
MEMBERS = {"troopmemberinfo","troop_member","troopmember","troop_members"}
CONTACTS = {"friends","friend","friendsinfo"}


def route(table,c,known):
    if table in MEMBERS:
        return bool(c & {"troopuin","group_id"} and c & {"memberuin","member_uid","member_id","uin"})
    if table in CONTACTS:
        return bool(c & {"uin","frienduin","uid"} and c & {"name","remark","nickname","nick"}
                    and (known or "frienduin" in c))


def _children(text,tagged):
    """Return (items, encoding, array_pointer) only for a declared or recognizable multi-message object."""
    if text is None:
        return
    prefix = text.lstrip()
    if prefix.startswith(("{","[")):
        if not tagged and not any(k in prefix.lower() for k in ('"multimsg"','"multi_msg"','"children"')):
            return
        doc = parse_json_stream(text.encode(),max_records=MAX_NODES,max_bytes=4*1024**2)
        if doc["format"]!="json":
            raise Fault("合并转发不是单个 JSON 容器")
        node,path = doc["document"],""
        while isinstance(node,dict):
            names = ("multimsg","multi_msg","children")
            if tagged or path:
                names += ("messages","items","records","msg")
            field = column(node,*names)
            if not field:
                return
            node = node[field]
            path += "/"+pointer(field)
        if isinstance(node,list):
            return node,"json",path
    elif prefix.startswith("<") and (tagged or "multimsg" in prefix.lower()):
        root = safe_xml(text.encode())
        children = []
        for el in root.iter():
            if el.tag.rsplit("}",1)[-1].lower() not in ("msg","message","item"):
                continue
            child = dict(el.attrib)
            if el.text:
                child.setdefault("text",el.text)
            # Repeated names remain a list and are never overwritten by the last child.
            for node in el:
                name = node.tag.rsplit("}",1)[-1]
                if name in child:
                    if not isinstance(child[name],list):
                        child[name]=[child[name]]
                    child[name].append(node.text)
                else:
                    child[name]=node.text
            children.append(child)
        if children or root.tag.rsplit("}",1)[-1].lower() in ("multimsg","multi_msg"):
            return children,"xml",None


def _time(row,*other):
    name = column(row,*other,"time","timestamp","sent_ts")
    if name and str(row[name]).lstrip("-").isdecimal() and len(str(row[name]).lstrip("-"))==13:
        return name,"unix_ms"
    return name,"unix_s"


def _message(batch,table,loc,row,chat):
    errors = []
    mid = pick(row,"msgid","msg_id","msguid","msgseq","id","_id")
    sender = pick(row,"senderuin","sender_id","sender","forwarder","senderuid")
    if key(chat) is None:
        errors.append(dict(error="missing_conversation"))
    if key(mid) is None:
        errors.append(dict(error="no_message_id"))
    body_field = column(row,"msg","body","text","content","msgdata")
    payload = column(row,"multimsg","multi_msg","children","forward_json","multimsg_json")
    body = row.get(body_field)
    source = payload or body_field
    raw = row.get(source)
    binary = blob(raw)
    decoded = None
    if binary is not None:
        try:
            raw = decoded = binary.decode("utf-8")
        except UnicodeError as exc:
            errors.append(dict(error="uninterpreted_object",field=source,byte_offset=exc.start))
            raw = None
    kind = str(pick(row,"msgtype","type","event_type",default="")).casefold()
    tagged = table=="multimsg" or payload is not None or kind in ("multimsg","merged_forward","multi_msg")
    data = None
    try:
        data = _children(raw if isinstance(raw,str) else None,tagged)
    except Fault as exc:
        errors.append(dict(error="invalid_forward_container",field=source,reason=str(exc)))
    merged = data is not None or tagged
    if tagged and data is None:
        errors.append(dict(error="unreadable_multimsg",field=source))
    children,codec,path = data or (None,None,None)
    count = len(children) if children is not None else None
    common = dict(forwarder=sender,target_chat=chat)
    outgoing = flag(pick(row,"issend","is_send","is_sender"))
    fields = dict(local_id=pick(row,"_id","id"),sequence=pick(row,"msgseq"),uid=pick(row,"msguid"),
                  from_me=outgoing,source_field=source)
    event,role,status = "user_message","post","present"
    if merged:
        event = "merged_forward"
        fields.update(common,forward_child_count=count,forward_encoding=codec,array_pointer=path)
    elif kind in ("system","system_event"):
        event,role = "system_event","system"
    elif kind not in ("","text","-1000","user_message","image","audio","video","file","0"):
        event,role = "unclassified","unknown"
        errors.append(dict(error="unknown_message_type",value=kind))
    if flag(pick(row,"deleted","is_deleted","isdeleted")):
        status,event,role = "deleted_row","deleted_row","removed"
    elif flag(pick(row,"revoked","is_revoked")):
        status,event,role = "revoked_placeholder","revoked_placeholder","revoked"
    if binary is not None and not payload:
        if decoded is not None:
            fields["utf8_candidate"]=decoded
        body = decoded if kind in ("-1000","text") or data is not None else None
        if not merged and body is None and decoded is not None:
            errors.append(dict(error="unconfirmed_binary_content",field=source))
    if not merged and body is None and role=="post" and column(row,"filepath","file","path") is None:
        errors.append(dict(error="missing_readable_content"))
        event,role = "unparsed_message","unknown"
    reply = pick(row,"reply_to_msg_id","replymsgid","quote_msgid")
    parent = add(batch,FAMILY,LAYOUT,role,loc,row,chat_id=chat,msg_id=mid,sender_id=sender,body_text=body,
                 time=_time(row),forward_child_count=count,event_type=event,record_status=status,
                 fields=fields,reply_to_msg_id=reply,issues=errors,
                 direction="UNKNOWN" if outgoing is None else "SENT" if outgoing else "RECEIVED")
    attachments(batch,parent,row)
    if key(reply):
        batch.relation(parent,"reply_to",msg_id=reply,chat_id=chat)
    if children:
        emit_children(batch,parent,children,source,codec,path,LAYOUT)
    return count or 0


def emit_children(batch,parent,children,source,codec,path,layout,*,start=0):
    """One embedded observation per child. Content segments are never separate sends."""
    chat,mid,sender = (parent[k] for k in ("chat_id","msg_id","sender_id"))
    common = dict(forwarder=sender,target_chat=chat)
    for i,value in enumerate(children):
        raw_row = value if isinstance(value,dict) else {"text":value}
        extra = ("sender_uid","senderuid") if layout!=LAYOUT else ()
        author = pick(raw_row,"original_sender",*extra,"sender","senderuin","sender_id","from","uin")
        sub = dict(parent["locator"],child_index=start+i,column=source,embedded_format=codec)
        if codec=="json":
            sub["json_pointer"]=path+"/"+str(i)
        else:
            sub["element_index"]=i
        locations = {("raw_fields",k):dict(column=source,embedded_field=k) for k in raw_row}
        item = add(batch,FAMILY,layout,"forward",sub,raw_row,event_type="forward_child",
                   parent_msg_id=mid,msg_id=pick(raw_row,"id","msg_id","msgid"),chat_id=chat,
                   sender_id=author,original_sender=author,**common,
                   body_text=pick(raw_row,"body","text","content","msg"),
                   time=_time(raw_row,"msg_time") if layout!=LAYOUT else _time(raw_row),
                   source_kind="embedded_forward",locations=locations,
                   fields=dict(common,original_sender=author,original_chat=pick(raw_row,"source_chat","chat_id")),
                   issues=[] if key(author) else [dict(error="missing_original_sender")])
        batch.relation(item,"forward_child_of",target_obs_id=parent["obs_id"])
        attachments(batch,item,raw_row,"forward_file")


def parse(batch,tables):
    from . import qq_nt
    routes = getattr(batch,"routes",{})
    nt = [k for k,v in tables.names.items() if routes.get(v,{}).get("layout")==qq_nt.LAYOUT]
    top,expanded = qq_nt.parse(batch,tables,nt) if nt else (0,0)
    for table in tables.names:
        if table in nt:
            continue
        for loc,row in tables.rows(table):
            chat = pick(row,"frienduin","troopuin","group_id","chat_id","target_chat","peeruid")
            if table=="troop":
                name = pick(row,"troopname","name")
                add(batch,FAMILY,LAYOUT,"dialog",loc,row,chat_id=chat,chat_name=name,activity_preview=name,
                    event_type="troop",source_kind="identity_table")
            elif table in CONTACTS:
                user = pick(row,"uin","frienduin","uid")
                name = pick(row,"remark","name","nickname","nick")
                add(batch,FAMILY,LAYOUT,"contact",loc,row,sender_id=user,sender_name=name,activity_preview=name,
                    event_type="contact",source_kind="identity_table",
                    issues=[] if key(user) else [dict(error="no_user_id")])
            elif table in MEMBERS:
                member(batch,FAMILY,LAYOUT,loc,row,pick(row,"troopuin","group_id"),
                       pick(row,"memberuin","member_uid","member_id","uin"))
            else:
                expanded += _message(batch,table,loc,row,chat)
                top += 1
    batch.summary.update(top_level_count=top,expanded_child_count=expanded)
