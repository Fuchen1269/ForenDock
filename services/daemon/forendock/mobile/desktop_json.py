"""Telegram Desktop JSON. Keep each physical message and each address-book entry separate."""
from __future__ import annotations

from pathlib import PurePosixPath

from .exports import _direct, _json_positions, _located, _usable
from .observations import pointer
from .stream_json import ADDRESS_BOOKS, CHAT_GROUPS, BrokenChat, Records

_ARRAY = (list,Records)
_MEDIA = ("file","photo","thumbnail")
_ATTRIBUTES = ("action","via_bot","forwarded_from","forwarded_from_id","saved_from","saved_from_id",
               "reply_to_peer_id","reply_to_story_id","reactions","media_type","mime_type","duration_seconds")


def context_hint(batch):
    if batch.context.get("handoff_id"):
        return False
    if batch.node["name"].lower()=="result.json" or batch.context.get("app_family")=="telegram":
        return True
    return None


def rich_text(value):
    """Do not join across unread elements. A discontinuous prefix and suffix are not a quotation."""
    if isinstance(value,str):
        return value
    if isinstance(value,list):
        parts = [part.get("text") if isinstance(part,dict) else part for part in value]
        if all(isinstance(part,str) for part in parts):
            return "".join(parts)


def _path(loc, key):
    return loc["json_pointer"]+"/"+pointer(key)


def _locations(loc, coords):
    positions = _json_positions(loc,coords)
    return positions, {("raw_fields", k): pos for k,pos in positions.items()}


def _step(batch, loc):
    if hasattr(batch,"step"):
        batch.step(loc)


def _invalid(batch, loc, raw, error):
    loc = {k:v for k,v in loc.items() if k!="reason"}
    fields = {} if raw is None else {"value":raw}
    positions = {}
    if "byte_range" in loc:
        positions["raw_fields","value"] = dict(coordinates="json_value",synthetic_column=True)
    item = batch.add("telegram",loc,fields,event_type="unparsed_region",source_kind="unparsed",
                     locations=positions,record_status="unparsed",parse_error=error)
    batch.unknown(item,queue="coverage_queue",error=error)
    batch.summary["partial"] = True
    _step(batch,loc)


def _text(raw, loc, positions, fields, locations):
    candidates, invalid, links = [], [], {}
    for key in ("text","text_entities"):
        if key not in raw:
            continue
        path = _path(loc,key)
        data = raw[key]
        value = rich_text(data)
        if value is None:
            invalid.append(key)
        else:
            candidates.append(dict(positions.get(key,{}), origin=key, column=key, value=value,
                                   json_pointer=path, path=["raw_fields", key]))
        if isinstance(data,list):
            for i,part in enumerate(data):
                if not isinstance(part,dict) or part.get("type") not in ("text_link","link","url"):
                    continue
                prop = "href" if part["type"]=="text_link" else "text"
                if isinstance(part.get(prop),str):
                    links.setdefault(part[prop],f"{path}/{i}/{prop}")
    for key in ("web_page","webpage"):
        card = raw.get(key)
        if not isinstance(card,dict):
            continue
        path = _path(loc,key)
        if isinstance(card.get("url"),str):
            links.setdefault(card["url"],path+"/url")
        if isinstance(card.get("title"),str):
            fields["card_title"] = card["title"]
            locations["fields","card_title"] = dict(json_pointer=path+"/title")
    fields["links"] = list(links)
    if len(links)==1:
        fields["url"], path = next(iter(links.items()))
        locations["fields","url"] = dict(json_pointer=path)
    conflicts = []
    if len(candidates)>1 and candidates[0]["value"]!=candidates[1]["value"]:
        conflicts.append(dict(field="body_text",candidates=candidates,display_origin=candidates[0]["origin"]))
    return (candidates[0] if candidates else {}), conflicts, invalid


def _media(batch, item, raw, positions):
    for key in _MEDIA:
        if not isinstance(raw.get(key),str):
            continue
        origin = dict(positions.get(key,{}),json_pointer=_path(item["locator"],key))
        size = raw.get(key+"_size")
        if type(size) in (str,int) and str(size).isdecimal():
            origin["declared_size"] = size
        batch.attach(item,raw[key],key,**origin)


def _relations(batch, item, raw):
    def add(kind, column, **target):
        batch.relation(item,kind, json_pointer=_path(item["locator"],column), **target)
    parent = raw.get("reply_to_message_id")
    if parent is not None:
        add("reply_to","reply_to_message_id",msg_id=parent,chat_id=raw.get("reply_to_peer_id",item["chat_id"]))
    if raw.get("reply_to_story_id") is not None:
        add("reply_to_story","reply_to_story_id",story_id=raw["reply_to_story_id"],peer_id=raw.get("reply_to_peer_id"))
    for key in ("forwarded_from","saved_from"):
        other = key+"_id"
        if raw.get(key) is not None or raw.get(other) is not None:
            add(key,other if other in raw else key,peer_id=raw.get(other),label=raw.get(key))
    if raw.get("action")=="pin_message" and raw.get("message_id") is not None:
        add("pin_message","message_id",chat_id=item["chat_id"],msg_id=raw["message_id"])


def _message(batch, chat, group, original, loc, coords):
    if not isinstance(original,dict):
        return _invalid(batch,loc,original,loc.get("reason","invalid_desktop_message"))
    raw = _usable(original,loc)
    positions, locations = _locations(loc,coords)
    fields = {"chat_type":chat.get("type")}
    if group:
        fields["chat_collection"] = group
    columns = dict(msg_id="id",sent_ts="date_unixtime",edit_ts="edited_unixtime",parent_msg_id="reply_to_message_id")
    for name, keys in (("sender_id",("from_id","actor_id")),("sender_name",("from","actor"))):
        if (key:=next((k for k in keys if raw.get(k) is not None),None)) is not None:
            columns[name] = key
    values = {name:raw.get(k) for name,k in columns.items() if k in raw}
    for key in _ATTRIBUTES:
        if key in raw:
            columns[key] = key
            fields[key] = raw[key]
            locations["fields",key] = positions.get(key,dict(json_pointer=_path(loc,key)))
    selected, conflicts, invalid = _text(raw,loc,positions,fields,locations)
    if selected:
        columns["body_text"] = selected["column"]
        values["body_text"] = selected["value"]
    projections = _direct({k:v for k,v in columns.items() if v in raw},positions)
    if "body_text" in projections and isinstance(raw[columns["body_text"]],list):
        projections["body_text"]["transformation"] = "telegram_rich_text"
    system = "action" in raw or raw.get("type")=="service"
    unknown = not system and raw.get("type") not in (None,"message")
    event = "system_event" if system else "user_message"
    if unknown:
        event = "unknown_message" if selected else "unparsed_message"
    if conflicts:
        values["row_conflicts"] = conflicts
    status = "partial" if unknown or invalid else "conflict" if conflicts else "present"
    item = batch.add("telegram",loc,original,fields=fields,locations=locations,source_kind="desktop_export",
                     input_form="desktop_json",source_fields=projections,event_type=event,record_status=status,
                     chat_id=chat.get("id"),chat_name=chat.get("name"),**values)
    if unknown:
        batch.unknown(item,queue="version_queue",error="unknown_message_type",value=raw["type"])
    for key in invalid:
        batch.unknown(item,queue="coverage_queue",error="incomplete_desktop_text",column=key,
                      locator={**loc,**positions.get(key,{}),"json_pointer":_path(loc,key)})
    _relations(batch,item,raw)
    _media(batch,item,raw,positions)
    _step(batch,loc)


def _identity(section, raw):
    """A frequent chat has a peer category. Never compare group numbers to user numbers."""
    if section=="frequent_contacts":
        if raw.get("type")!="user":
            return {}
        ident = raw.get("id")
    else:
        ident = raw.get("user_id")
    label = raw.get("name")
    if not isinstance(label,str):
        label = " ".join(raw[k] for k in ("first_name","last_name") if isinstance(raw.get(k),str)) or None
    values = dict(sender_name=label)
    if type(ident) in (int,str) and str(ident).isascii() and str(ident).isdecimal() and str(ident).strip("0"):
        values["sender_id"] = "user"+str(ident)
    return values


def _section(batch, section, original, loc, coords, issue=None, **values):
    if not isinstance(original,dict):
        return _invalid(batch,loc,original,loc.get("reason","invalid_desktop_section"))
    raw = _usable(original,loc)
    positions, locations = _locations(loc,coords)
    kind = "desktop_export"
    if section in ("personal_information","contacts","frequent_contacts"):
        kind = "identity_table"
        values.update(_identity(section,raw))
    if section=="profile_pictures":
        values.update(sent_ts=raw.get("date_unixtime"),source_fields=_direct({"sent_ts":"date_unixtime"},positions))
    item = batch.add("telegram",loc,original,source_kind=kind,event_type=section,locations=locations,
                     input_form="desktop_json",record_status="partial" if issue else "present",**values)
    if issue:
        batch.unknown(item,queue="coverage_queue",error=issue)
    if section=="profile_pictures":
        _media(batch,item,raw,positions)
    _step(batch,loc)


def _metadata(batch, obj, base, exclude, section="export_metadata", issue=None, **values):
    fields = {k:v for k,v in obj.items() if k not in exclude}
    if fields or issue or section!="export_metadata":
        coords = {k:v for k,v in getattr(obj,"positions",{}).items() if k in fields}
        _section(batch,section,fields,dict(getattr(obj,"origin",{}),json_pointer=base),coords,issue,**values)


def _list(batch, section, rows, base):
    for i,(original,origin,coords) in enumerate(_located(rows)):
        _section(batch,section,original,dict(origin,json_pointer=f"{base}/{i}"),coords)


def _chat(batch, chat, base, group):
    if isinstance(chat,BrokenChat):
        return _invalid(batch,chat.origin,chat.value,"invalid_desktop_chat")
    if not isinstance(chat,dict):
        return _invalid(batch,{"json_pointer":base},chat,"invalid_desktop_chat")
    rows = chat.get("messages")
    complete = isinstance(rows,_ARRAY)
    meta = {k:v for k,v in chat.items() if k!="messages" and not isinstance(v,Records)}
    positions = {k:v for k,v in getattr(chat,"positions",{}).items() if k in meta}
    batch.summary["chats"].append(dict(json_pointer=base,metadata=meta,positions=positions))
    if complete:
        for i,(original,origin,coords) in enumerate(_located(rows)):
            _message(batch,chat,group,original,dict(origin,json_pointer=f"{base}/messages/{i}"),coords)
    count = rows.count if isinstance(rows,Records) else len(rows) if complete else 0
    if not count or set(meta)-{"id","name","type"}:
        exclude = {k for k,v in chat.items() if isinstance(v,Records)}
        if complete:
            exclude.add("messages")
        _metadata(batch,chat,base,exclude,"chat_profile",
                  None if complete else "missing_desktop_messages",chat_id=chat.get("id"),chat_name=chat.get("name"))
    for name, data in chat.items():
        if name!="messages" and isinstance(data,Records):
            _list(batch,"export_metadata",data,base+"/"+pointer(name))


def desktop(batch,doc):
    if not isinstance(doc,dict):
        return False
    single = isinstance(doc.get("messages"),_ARRAY) and (context_hint(batch) or "id" in doc and "type" in doc)
    groups = [k for k in CHAT_GROUPS if isinstance(doc.get(k),dict) and isinstance(doc[k].get("list"),list)]
    profile = doc.get("personal_information")
    side = isinstance(profile,dict) or any(k in doc for k in (*ADDRESS_BOOKS,"profile_pictures"))
    if not (single or groups or side and context_hint(batch)):
        return False
    from .routing import attribution
    proof = attribution(batch.context,"telegram","Desktop JSON 消息集合" if single or groups else "Desktop JSON 资料集合")
    if any(p.lower()=="telegram" for p in PurePosixPath(batch.node["relative"]).parts[:-1]):
        proof.update(state="PATH",basis=[*proof["basis"],"Telegram 目录"])
    batch.context.update(platform="desktop_export",source_role="desktop_export",app_family="telegram",attribution=proof)
    account_issue = None
    if isinstance(profile,dict) and type(profile.get("user_id")) in (int,str):
        account = str(profile["user_id"])
        if account and batch.context.get("account_id") and account!=str(batch.context["account_id"]):
            account_issue = "desktop_account_mismatch"
            batch.summary["account_conflict"] = dict(context=batch.context["account_id"],personal_information=account)
        elif account:
            batch.context["account_id"] = account
    batch.summary["chats"] = []
    if single and not groups and not side:
        _chat(batch,doc,"",None)
        return True
    handled = set()
    if single:
        handled.update(("id","name","type","messages"))
        _chat(batch,{k:doc[k] for k in handled if k in doc},"",None)
    for group in groups:
        handled.add(group)
        container = doc[group]
        for i,chat in enumerate(container["list"]):
            _chat(batch,chat,f"/{group}/list/{i}",group)
        _metadata(batch,container,"/"+group,{"list"})
    if isinstance(profile,dict):
        handled.add("personal_information")
        _metadata(batch,profile,"/personal_information",set(),"personal_information",account_issue)
    for name in ADDRESS_BOOKS:
        book = doc.get(name)
        if isinstance(book,dict) and isinstance(book.get("list"),_ARRAY):
            handled.add(name)
            _list(batch,name,book["list"],f"/{name}/list")
            _metadata(batch,book,"/"+name,{"list"})
    for name,value in doc.items():
        if name not in handled and (isinstance(value,Records) or name=="profile_pictures" and isinstance(value,list)):
            handled.add(name)
            _list(batch,name if name=="profile_pictures" else "export_metadata",value,"/"+pointer(name))
    _metadata(batch,doc,"",handled)
    return True
