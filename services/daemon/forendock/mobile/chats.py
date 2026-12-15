"""Application-specific chat layouts. Every physical occurrence remains independently addressable."""
from __future__ import annotations

import re

from ..protocol import Fault, encode
from . import telegram_tl
from .exports import embedded
from .formats import safe_xml
from .observations import blob, pick

FTS_TABLE = re.compile(r"(?:^|_)fts(?:[345]|5?index|meta)?(?:_|\d|$)|^fts5index", re.I)


def telegram(batch, tables):
    names = {}
    for table in ("users", "chats", "dialogs"):
        for loc, row in tables.rows(table):
            data = blob(pick(row, "data"))
            identity = telegram_tl.decode_identity(data) if data is not None and table != "dialogs" else {}
            uid = pick(row, "uid", "did", "id")
            peer = identity.get("peer")
            if not peer and uid is not None:
                kind = pick(row, "peer_type", default={"users": "user", "chats": "chat"}.get(table, "dialog"))
                peer = f"{kind}:{uid}"
            name = pick(row, "title", "name", "username") or identity.get("title") or " ".join(
                identity.get(k, "") for k in ("first_name", "last_name")).strip() or None
            if peer and name and table != "dialogs":
                names[peer] = name
            item = batch.add("telegram", loc, row, fields=identity, event_type=table[:-1],
                             chat_id=peer, chat_name=name, source_kind="identity_table")
            for error in identity.get("unknowns", ()):
                batch.unknown(item, **error)

    for table in ("messages_v2", "messages", "media_v2"):
        if table == "messages" and table in tables.names and {"talker", "strtalker"} & {c.lower() for c in tables.columns(table)}:
            continue
        for loc, row in tables.rows(table):
            is_media = table == "media_v2"
            data = blob(pick(row, "data"))
            tl = (telegram_tl.decode_media if is_media else telegram_tl.decode_message)(data) if data is not None else {}
            errors = list(tl.get("unknowns", []))
            mid = pick(row, "mid", "id", default=tl.get("id"))
            uid = pick(row, "uid", "did", "dialog_id")
            peer = tl.get("peer")
            if peer is None and uid is not None:
                # A negative dialog ID alone doesn't distinguish a group from a channel.
                peer = f"user:{uid}" if type(uid) is int and uid > 0 else f"dialog:{uid}"
            if tl.get("id") is not None and not is_media and str(mid) != str(tl["id"]):
                errors.append(dict(queue="layout_queue", error="message_id_mismatch"))
            conflict = False
            if tl.get("peer") and type(uid) is int and tl["peer"].startswith(("chat:", "channel:")):
                conflict = str(-uid) != tl["peer"].split(":", 1)[1]
                if conflict:
                    errors.append(dict(queue="layout_queue", error="dialog_peer_mismatch"))
            sender = tl.get("from_id", pick(row, "sender_id", "from_id"))
            reply = tl.get("reply_to", {}).get("reply_to_msg_id")
            media = tl.get("media", {})
            fields = {"tl": tl, "dialog_id": uid}
            fields.update(media.get("webpage", {}))
            if "title" in fields:
                fields["card_title"] = fields["title"]
            for key in ("filename", "entities", "fwd_from", "action"):
                if key in media or key in tl:
                    fields[key] = media.get(key, tl.get(key))
            if data is None and not is_media and pick(row, "message", "text", "body") is None:
                errors.append(dict(queue="coverage_queue", error="missing_message_data"))
            body = tl.get("text", pick(row, "message", "text", "body"))
            event = ("media_reference" if is_media else "system_event" if tl.get("kind") == "messageService"
                     else "unparsed_message" if body is None and errors else "user_message")
            item = batch.add("telegram", loc, row, chat_id=peer, chat_name=None if conflict else names.get(peer), msg_id=mid,
                             sender_id=sender, sender_name=names.get(sender) if isinstance(sender, str) else None,
                             body_text=body, event_type=event,
                             sent_ts=tl.get("date", pick(row, "date")), edit_ts=tl.get("edit_date"),
                             parent_msg_id=reply, record_status="partial" if errors else "present",
                             source_kind="media_index" if is_media else "primary_table", fields=fields,
                             locations={("fields", k): {"column": "data"} for k in fields if k != "dialog_id"})
            for error in errors:
                batch.unknown(item, **error)
            if reply is not None:
                batch.relation(item, "reply_to", chat_id=peer, msg_id=reply)
            if media.get("type") in {"document", "photo"}:
                batch.attach(item, media.get("filename") or media.get("path"), media["type"],
                             media_id=media.get("id"))
                batch.relation(item, "media_reference", media=media)


def _wechat_card(body):
    result = {}
    if not isinstance(body, str) or "<appmsg" not in body:
        return result
    if len(body.encode()) > 1024**2:
        raise Fault("微信卡片过大")
    root = safe_xml(body.encode())
    card = root if root.tag == "appmsg" else root.find(".//appmsg")
    if card is None:
        return result
    for tag in ("title", "url", "des", "type"):
        if card.find(tag) is not None:
            result[tag] = card.findtext(tag)
    for tag in ("refermsg", "wcpayinfo"):
        if (node := card.find(tag)) is not None:
            result[tag] = {el.tag: el.text for el in node}
    return result


def _flag(row, *keys):
    return str(pick(row, *keys)).casefold() in {"1", "true", "yes"}


def wechat(batch, tables):
    primary, index = {}, []
    contacts = {}
    for table in ("rcontact", "contact", "chatroom"):
        for loc, row in tables.rows(table):
            user = pick(row, "username", "chatroomname", "wxid")
            name = pick(row, "nickname", "conremark", "displayname")
            if isinstance(user, str):
                contacts[user] = name
            batch.add("wechat", loc, row, event_type=table, source_kind="identity_table",
                      chat_id=user, chat_name=name)
    pc = bool(re.search(r"(?:^|[/_-])(?:pc|pcbackup|windows)(?:[/_.-]|$)", batch.node["relative"], re.I))
    for table in tables.names:
        fts = table in tables.fts or bool(FTS_TABLE.search(table))
        if not fts and table not in ("message", "messages", "msg", "chatmsg") and not table.startswith("chat_"):
            continue
        for loc, row in tables.rows(table):
            mid = pick(row, "msgid", "msg_id", "localid", "meslocalid", "entity_id", "docid", "id", "msgsvrid")
            chat = pick(row, "talker", "strtalker", "chat_id", "username", "aux_index")
            body = pick(row, "content", "strcontent", "message", "body", "text", "content_text")
            sender = pick(row, "sender", "sender_id", "fromuser", "fromusername")
            if isinstance(chat, str) and chat.endswith("@chatroom") and isinstance(body, str):
                match = re.match(r"([^:\r\n]{1,256}):\r?\n", body)
                if match:
                    sender, body = match[1], body[match.end():]
            error = False
            try:
                fields = _wechat_card(body)
            except Fault:
                fields, error = {}, True
            event = ("payment_card" if "wcpayinfo" in fields else "quote_reply" if "refermsg" in fields else
                     "app_card" if fields else "system_event" if str(pick(row, "type")) in {"10000", "10002"}
                     else "user_message")
            if event == "payment_card":
                fields["settlement_confirmed"] = False
            # A source deletion flag says nothing about the actor or a recall.
            deleted = _flag(row, "deleted", "is_deleted", "isdeleted")
            if deleted:
                event = "deleted_row"
            reply = fields.get("refermsg", {}).get("svrid")
            item = batch.add("wechat", loc, row, fields=fields, chat_id=chat, msg_id=mid,
                             chat_name=contacts.get(chat) if isinstance(chat, str) else None,
                             sender_id=sender, sender_name=contacts.get(sender) if isinstance(sender, str) else None,
                             sent_ts=pick(row, "createtime", "sent_ts", "time", "timestamp"), body_text=body,
                             parent_msg_id=reply, event_type=event, source_kind="fts_index" if fts else "primary_table",
                             input_form="pc_backup" if pc else "readable_sqlite",
                             record_status="deleted_row" if deleted else "partial" if error else "present")
            if error:
                batch.unknown(item, queue="layout_queue", error="invalid_appmsg")
            if reply is not None:
                batch.relation(item, "quote_reply", msg_id=reply, chat_id=chat)
            batch.attach(item, pick(row, "imgpath", "attachment_path", "filepath"))
            # No nickname or text-only matching. Missing keys leave separate observations.
            key = encode([chat, mid]) if chat is not None and mid is not None else item["obs_id"]
            if fts:
                index.append((key, item))
            else:
                primary.setdefault(key, []).append(item)
    supplemental = set()
    for key, item in index:
        matches = primary.get(key, [])
        if len(matches) == 1:
            batch.relation(item, "indexes", target_obs_id=matches[0]["obs_id"])
        elif not matches:
            supplemental.add(key)
    count = sum(map(len, primary.values()))
    batch.summary.update(primary_count=count, fts_count=len(index), fts_supplemental_count=len(supplemental),
                         deduplicated_count=len(primary) + len(supplemental))


def _children(value, tagged):
    node = embedded(value)
    if not tagged and isinstance(node, list):
        return None
    if not tagged and isinstance(node, dict) and pick(node, "multimsg", "multi_msg", "children") is None:
        return None
    for _ in range(4):
        if isinstance(node, list):
            return node
        if isinstance(node, dict):
            node = pick(node, "MultiMsg", "multi_msg", "messages", "children", "items", "records", "msg")
        else:
            break
    if isinstance(value, str) and value.lstrip().startswith("<") and "multimsg" in value.lower():
        root = safe_xml(value.encode())
        return [{**el.attrib, **{c.tag: c.text for c in el}} for el in root.iter()
                if el.tag.casefold() in {"msg", "message", "item"}]
    return None


def qq(batch, tables):
    top = expanded = 0
    for table in tables.names:
        if table not in {"msg", "messages", "troop", "multimsg"} and not table.startswith("mr_"):
            continue
        for loc, row in tables.rows(table):
            chat = pick(row, "frienduin", "troopuin", "group_id", "chat_id", "target_chat", "peeruid")
            if table == "troop":
                batch.add("qq", loc, row, chat_id=chat, chat_name=pick(row, "troopname", "name"),
                          event_type="troop", source_kind="identity_table")
                continue
            mid = pick(row, "msgid", "msg_id", "msguid", "msgseq", "id", "_id")
            sender = pick(row, "senderuin", "sender_id", "sender", "forwarder", "senderuid")
            body = pick(row, "msg", "body", "text", "content", "msgdata")
            payload = pick(row, "multimsg", "multi_msg", "children", "forward_json", "multimsg_json")
            raw = payload if payload is not None else body
            binary = blob(raw)
            if binary is not None:
                try:
                    raw = binary.decode("utf-8")
                except UnicodeError:
                    raw = None
            kind = str(pick(row, "msgtype", "type", "event_type")).casefold()
            tagged = table == "multimsg" or payload is not None or kind in {"multimsg", "merged_forward", "multi_msg"}
            try:
                children = _children(raw, tagged)
            except Fault:
                children = None
            if children is not None and len(children) > 2048:
                raise Fault("合并转发子记录超出预算")
            merged = children is not None or tagged
            common = dict(forwarder=sender, target_chat=chat)
            count = len(children) if children is not None else None
            parent = batch.add("qq", loc, row, chat_id=chat, msg_id=mid, sender_id=sender, body_text=body,
                               sent_ts=pick(row, "time", "timestamp", "sent_ts"), forward_child_count=count,
                               event_type="merged_forward" if merged else "user_message",
                               fields=dict(common, forward_child_count=count) if merged else {})
            batch.attach(parent, pick(row, "filepath", "file", "path"))
            top += 1
            if merged and children is None:
                batch.unknown(parent, queue="layout_queue", error="unreadable_multimsg")
            for i, child in enumerate(children or ()):
                child = child if isinstance(child, dict) else {"text": child}
                author = pick(child, "original_sender", "sender", "senderuin", "sender_id", "from", "uin")
                item = batch.add("qq", dict(loc, child_index=i), child, event_type="forward_child",
                                 parent_msg_id=mid, msg_id=pick(child, "id", "msg_id", "msgid"), chat_id=chat,
                                 sender_id=author, original_sender=author, **common,
                                 body_text=pick(child, "body", "text", "content", "msg"),
                                 sent_ts=pick(child, "time", "timestamp"), source_kind="embedded_forward",
                                 fields=dict(common, original_sender=author))
                batch.relation(item, "forward_child_of", target_obs_id=parent["obs_id"])
                expanded += 1
    batch.summary.update(top_level_count=top, expanded_child_count=expanded)


def _wa_event(row):
    kind = str(pick(row, "event_type", "message_type", "media_wa_type", "type")).casefold()

    if _flag(row, "deleted", "is_deleted", "isdeleted") or kind in {"deleted", "deleted_row"}:
        return "deleted_row"
    if _flag(row, "revoked", "is_revoked") or kind in {"15", "revoked", "revoked_placeholder"}:
        return "revoked_placeholder"
    if (_flag(row, "is_system", "system") or kind in {"7", "system", "system_event"}
            or str(pick(row, "status")) == "6"):
        return "system_event"
    return "user_message"


def whatsapp(batch, tables):
    jids, chats = {}, {}
    for table in ("jid", "wa_contacts", "chat"):
        for loc, row in tables.rows(table):
            jid = pick(row, "raw_string", "jid", "key_remote_jid")
            if table == "chat":
                jid = jids.get(encode(pick(row, "jid_row_id")), jid)
            mapping = chats if table == "chat" else jids
            if table != "wa_contacts":
                mapping[encode(pick(row, "_id", "id", default=loc["rowid"]))] = jid
            batch.add("whatsapp", loc, row, chat_id=jid, source_kind="identity_table",
                      event_type=table, fields={"raw_jid": jid})
    groups = {key: [] for key in ("user_message", "system_event", "revoked_placeholder", "deleted_row")}
    for table in ("message", "messages", "deleted_messages"):
        for loc, row in tables.rows(table):
            category = "deleted_row" if table == "deleted_messages" else _wa_event(row)
            pk = next(iter(loc["key"].values())) if len(loc["key"]) == 1 else loc["key"]
            if not tables.catalog[tables.names[table]]["primary_key"]:
                pk = pick(row, "_id", "id", default=pk)
            groups[category].append(pk)
            jid = pick(row, "key_remote_jid", "remote_jid", "jid", "chat_jid",
                       default=chats.get(encode(pick(row, "chat_row_id"))))
            sender = pick(row, "remote_resource", "sender_jid", "participant",
                          default=jids.get(encode(pick(row, "sender_jid_row_id"))))
            batch.add("whatsapp", loc, row, chat_id=jid, sender_id=sender,
                      msg_id=pick(row, "key_id", "msg_id", default=pk), event_type=category,
                      sent_ts=pick(row, "timestamp", "sent_ts"), body_text=pick(row, "text_data", "data", "body"),
                      fields={"primary_key": pk, "raw_jid": jid}, record_status=category if category in
                      {"deleted_row", "revoked_placeholder"} else "present")
    batch.summary["category_ids"] = groups
    batch.summary["category_counts"] = {k: len(v) for k, v in groups.items()}
