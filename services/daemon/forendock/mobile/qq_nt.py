"""Readable NTQQ SQLite layouts. All identity and index joins are snapshot-local and typed."""
from __future__ import annotations

import json
import re
from contextlib import closing

from ..protocol import encode
from .im import Keys,add,attachments,column,flag,key,membership
from .observations import pick
from .qq import FAMILY,_time,emit_children

LAYOUT = "NTQQ / 1"
MESSAGES = {"c2c_msg_table","group_msg_table","buddy_msg","group_msg"}
IDENTITIES = {"profile_info","buddy_list","group_member","nt_uid_mapping_table","uid_mapping","uid_uin_map"}
IDS = {"msg_id","msgid","40001"}
PEERS = {"peer_uid","peeruid","40021","group_id","group_code","group_uin"}
UIDS = {"uid","nt_uid","user_uid","member_uid","buddy_uid","48902"}
SENDERS = {"sender_uid","senderuid","40020"}
PAYLOAD = {"elements","40800","msg_elements","msg_data","msgdata","body","text","content","msg_content",
           "multimsg","multi_msg","children","merged_forward"}
INDEX = re.compile(r"(?:^|_)fts[345]?(?:_|$|msg|message|index)")


def routes(columns,fts,name,known):
    """Require a message signature or an NT-specific scope before taking auxiliary tables."""
    named = name in {"nt_msg.db","buddy_msg_fts.db","group_msg_fts.db"}
    targets = {t for t,c in columns.items() if t in MESSAGES and c & IDS
               and (c & (SENDERS|PEERS|{"40800"}) or (named or known) and c & {"elements","msg_elements"})
               and c & (PAYLOAD|{"msg_time","40050","msg_seq","40003"})}
    nt = bool(targets) or named
    for table,c in columns.items():
        if (table in IDENTITIES and c & UIDS and
                (nt or known or table=="nt_uid_mapping_table" and {"48902","1002"} <= c)):
            targets.add(table)
        if table not in fts and not INDEX.search(table):
            continue
        if c & {"talker","strtalker"} or table.startswith("fts5indexmessage"):
            continue
        if nt or (known or table.startswith(("buddy_msg_fts","group_msg_fts"))) and c & IDS:
            targets.add(table)
    return targets


COLUMNS = {
    "msg_id": ("msg_id","msgid","40001"),
    "msg_random": ("msg_random","msgrandom","40002"),
    "msg_seq": ("msg_seq","msgseq","40003"),
    "chat_type": ("chat_type","chattype","40010"),
    "sender_uid": ("sender_uid","senderuid","40020"),
    "peer_uid": ("peer_uid","peeruid","40021"),
    "uid": ("uid","nt_uid"),
    # An in-row declaration is not a UID directory. Never publish it as a verified mapping.
    "declared_sender_uin": ("sender_uin","senderuin","40033"),
    "msg_time": ("msg_time","msgtime","40050"),
    "send_nick_name": ("send_nick_name","sendnickname","40093"),
    "reply_msg_id": ("reply_msg_id","replymsgid","reply_to_msg_id"),
}


def _map(row,aliases,issues):
    """Do not resolve disagreeing named and numeric columns by whichever was visited first."""
    fields,locations = {},{}
    for field,names in aliases.items():
        present = [col for col in row if col.lower() in names and row[col] is not None]
        if not present:
            continue
        first = present[0]
        if any(encode(row[k])!=encode(row[first]) for k in present[1:]):
            issues.append(dict(error="conflicting_columns",field=field,columns=present))
        else:
            fields[field] = row[first]
            locations["fields",field] = dict(column=first)
    return fields,locations


def _valid_uin(value):
    return type(value) in (int,str) and str(value).isascii() and str(value).isdigit() and bool(str(value).strip("0"))


def _conflict(issues,*fields):
    return any(issue["error"]=="conflicting_columns" and issue["field"] in fields for issue in issues)


def _identity(batch,index,table,loc,row):
    issues = []
    directory = table=="nt_uid_mapping_table"
    aliases = {"uid": ("uid","nt_uid","user_uid","member_uid","buddy_uid") + (("48902",) if directory else ()),
               "uin": ("uin","user_uin","member_uin","buddy_uin") + (("1002",) if directory else ())}
    fields,positions = _map(row,aliases,issues)
    uid,uin = fields.get("uid"),fields.get("uin")
    if not key(uid):
        issues.append(dict(error="missing_uid"))
    if uin is not None and not _valid_uin(uin):
        issues.append(dict(error="invalid_uin",field=positions["fields","uin"]["column"]))
    name = pick(row,"nick_name","nickname","name","remark","member_name","card_name")
    chat = None
    if table=="group_member":
        role = membership(row)
        source,event = "group_member","membership"
        chat = pick(row,"group_id","group_code","group_uin","group_uid","peer_uid")
        fields.update(membership=role,member_id=uid)
        if not key(chat):
            issues.append(dict(error="missing_membership_key"))
        if role=="uncertain":
            issues.append(dict(error="unknown_membership_state"))
    else:
        source,event = "identity_table",table
        role = "contact" if table in {"profile_info","buddy_list"} else "identity"
    item = add(batch,FAMILY,LAYOUT,role,loc,row,source_kind=source,event_type=event,chat_id=chat,
               sender_id=uid,sender_name=name,activity_preview=name,fields=fields,locations=positions,issues=issues)
    if key(uid) and _valid_uin(uin):
        # One physical witness per distinct typed pair. Repeated declarations do not erase conflicts.
        witness = dict(obs_id=item["obs_id"],locator=item["locator"],uid_column=positions["fields","uid"]["column"],
                       uin_column=positions["fields","uin"]["column"])
        index.db.execute("INSERT OR IGNORE INTO pairs VALUES(?,?,?)",(key(uid),key(uin),encode(witness).decode()))


def _link(index,who,fields,positions,edges,issues):
    uid = fields.get(who+"_uid")
    if not key(uid) or _conflict(issues,"declared_"+who+"_uin"):
        return
    pairs = index.db.execute("SELECT uin,witness FROM pairs WHERE uid=? LIMIT 2",(key(uid),)).fetchall()
    if not pairs:
        return
    if len(pairs)>1:
        issues.append(dict(error="ambiguous_uid_uin",field=who+"_uid",value=uid))
        return
    uin,witness = (json.loads(raw) for raw in pairs[0])
    claimed = fields.get("declared_"+who+"_uin")
    if claimed is not None and str(claimed)!=str(uin):
        issues.append(dict(error="conflicting_uid_uin",field=who+"_uid",value=uid,witness=witness))
        return
    fields[who+"_uin"] = uin
    fields[who+"_uin_basis"] = witness
    positions["fields",who+"_uin"] = dict(witness["locator"],column=witness["uin_column"])
    edges.append(dict(relation="uid_uin",field=positions["fields",who+"_uid"]["column"],uid=uid,uin=uin,
                      scope="same_snapshot",status="MATCHED",target_obs_id=witness["obs_id"],
                      target_locator=witness["locator"]))


def _time_column(row,positions):
    col = positions.get(("fields","msg_time"),{}).get("column")
    if col=="40050":
        return col,"unix_s"
    return _time(row,col) if col else _time(row)


def _conversation(fields,row):
    return fields.get("peer_uid",pick(row,"group_id","group_uin","group_code","group_uid","chat_id"))


def _keyed(chat,mid):
    return encode([chat,mid]).decode() if key(chat) and key(mid) else None


def _index(batch,index,loc,row):
    issues,edges = [],[]
    fields,positions = _map(row,COLUMNS,issues)
    mid,chat = fields.get("msg_id"),_conversation(fields,row)
    field = positions.get(("fields","msg_id"),{}).get("column")
    if not key(mid):
        issues.append(dict(error="no_index_message_id"))
    elif not _conflict(issues,"peer_uid","chat_type"):
        # A contradicted peer cannot be treated as an absent peer for a message-only join.
        kind,value = ("message",mid) if chat is None else ("conversation",_keyed(chat,mid))
        ref = index.resolve(kind,value,edges,issues,field)
        edge = edges[-1]
        edge.update(relation="indexes",key_type="typed_msg_id",msg_id=mid,chat_id=chat)
        if ref and fields.get("chat_type") is not None and ref["chat_type"] is not None and (
                key(fields["chat_type"])!=key(ref["chat_type"])):
            edges.clear()
            issues.append(dict(error="conflicting_index_chat_type"))
    add(batch,FAMILY,LAYOUT,"index",loc,row,source_kind="fts_index",event_type="index_record",
        record_status="indexed",msg_id=mid,chat_id=chat,sender_id=fields.get("sender_uid"),
        body_text=pick(row,"41701","text","content","body","msg_content","message","elements"),
        fields=fields,locations=positions,time=_time_column(row,positions),issues=issues,edges=edges)


def _message(batch,index,table,loc,row,has_indexes):
    from .qq_nt_elements import elements
    issues,edges = [],[]
    fields,positions = _map(row,COLUMNS,issues)
    mid,chat = fields.get("msg_id"),_conversation(fields,row)
    sender = fields.get("sender_uid")
    if not key(mid):
        issues.append(dict(error="no_message_id"))
    if not key(chat):
        issues.append(dict(error="missing_conversation"))
    if "declared_sender_uin" in fields and not _valid_uin(fields["declared_sender_uin"]):
        issues.append(dict(error="invalid_uin",field=positions["fields","declared_sender_uin"]["column"]))
    _link(index,"sender",fields,positions,edges,issues)
    if (table in {"buddy_msg","c2c_msg_table"} and str(fields.get("chat_type",1))=="1"
            and not _conflict(issues,"chat_type")):
        _link(index,"peer",fields,positions,edges,issues)

    body,files,forwards,tagged = elements(row,fields,positions,issues)
    outgoing = flag(pick(row,"is_send","issend","is_sender","from_me"))
    count = sum(len(group[0]) for group in forwards) if forwards else None
    event,role = "user_message","post"
    if tagged:
        event = "merged_forward"
        fields.update(forwarder=sender,target_chat=chat,forward_child_count=count)
    elif body is None and not files and column(row,"file_path","filepath","path") is None:
        issues.append(dict(error="missing_readable_content"))
        event,role = "unparsed_message","unknown"
    if flag(pick(row,"deleted","is_deleted")):
        event,role = "deleted_row","removed"
    elif flag(pick(row,"revoked","is_revoked")):
        event,role = "revoked_placeholder","revoked"
    reply = fields.get("reply_msg_id")
    if key(reply):
        edges.append(dict(relation="reply_to",chat_id=chat,msg_id=reply,key_type="msg_id"))
    parent = add(batch,FAMILY,LAYOUT,role,loc,row,event_type=event,msg_id=mid,chat_id=chat,
                 record_status=event if role in {"removed","revoked"} else "present",
                 body_text=body,sender_id=sender,sender_name=fields.get("send_nick_name",pick(row,"40090")),
                 direction="UNKNOWN" if outgoing is None else "SENT" if outgoing else "RECEIVED",
                 reply_to_msg_id=reply,parent_msg_id=reply,forward_child_count=count,
                 time=_time_column(row,positions),fields=fields,locations=positions,issues=issues,edges=edges)
    if has_indexes and key(mid) and not _conflict(issues,"peer_uid","chat_type"):
        index.register("message",mid,parent,chat_type=fields.get("chat_type"))
        index.register("conversation",_keyed(chat,mid),parent,chat_type=fields.get("chat_type"))
    attachments(batch,parent,row)
    for part in files:
        attachments(batch,parent,part,"element_file")
    offset = 0
    for children,source,codec,path in forwards:
        emit_children(batch,parent,children,source,codec,path,LAYOUT,start=offset)
        offset += len(children)
    return offset


def parse(batch,tables,names):
    identities = [k for k in names if k in IDENTITIES and k not in tables.fts]
    messages = [k for k in names if k in MESSAGES and k not in tables.fts]
    indexes = [k for k in names if k not in messages and k not in identities]
    top = expanded = indexed = 0
    with closing(Keys()) as index:
        index.db.execute("CREATE TABLE pairs(uid TEXT,uin TEXT,witness TEXT,PRIMARY KEY(uid,uin)) WITHOUT ROWID")
        for table in identities:
            for loc,row in tables.rows(table):
                _identity(batch,index,table,loc,row)
        for table in messages:
            for loc,row in tables.rows(table):
                expanded += _message(batch,index,table,loc,row,bool(indexes))
                top += 1
        for table in indexes:
            for loc,row in tables.rows(table):
                _index(batch,index,loc,row)
                indexed += 1
    batch.summary["ntqq"] = dict(top_level_count=top,expanded_child_count=expanded,fts_count=indexed)
    batch.summary.setdefault("fts_count",indexed)
    return top,expanded
