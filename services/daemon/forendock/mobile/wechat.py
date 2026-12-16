"""Readable WeChat SQLite layouts. Distinguish physical rows, typed IDs, drafts and index evidence."""
from __future__ import annotations

import re
from collections import Counter, defaultdict

from ..protocol import Fault, encode
from .formats import safe_xml
from .observations import pick

DRAFT = {"draft", "drafts", "message_draft", "msgdraft"}
MEMBERS = {"chatroommember", "chatroom_member", "chatroom_members"}
MAIN = {"message", "messages", "msg", "chatmsg"}
INDEX = re.compile(r"fts(?:[345])?(?:index)?(?:message|msg|_message|_msg)(?:_?\d+)?", re.I)
MEDIA = {"3": "image", "34": "voice", "43": "video", "62": "video", "47": "emoji",
         "48": "location", "image": "image", "video": "video", "voice": "voice", "file": "file"}
XML_MEDIA = ("img", "videomsg", "voicemsg", "location")
XML_GROUPS = ("refermsg", "wcpayinfo", "appattach", "recorditem", "patmsg")
XML_CARD = ("title", "url", "des", "type", "thumburl", "sourcedisplayname", *XML_GROUPS)
XML_NODES, XML_DEPTH = 4096, 32


def _project(root):
    """Index every element in document order. Repeated siblings have a zero-based path component."""
    nodes = []
    remaining = 2 * 1024**2

    def visit(node, path, depth):
        nonlocal remaining
        if depth > XML_DEPTH or len(nodes) >= XML_NODES:
            raise Fault("微信 XML 层数或节点超出预算")
        entry = dict(xml_path=path, text=node.text, tail=node.tail, attributes=dict(node.attrib))
        nodes.append(entry)
        children = node
        if not len(node) and node.text and node.tag in ("recorditem", "content"):
            # Forwarded records and quoted cards may be escaped text or CDATA, not child elements.
            payload = node.text.strip()
            if re.match(r"<(?:\?xml\s|(?:recordinfo|refermsg|msg|appmsg)(?:\s|>))", payload):
                try:
                    children = [safe_xml(payload.encode(), max_nodes=XML_NODES-len(nodes))]
                    entry["embedded"] = True
                except Fault as exc:
                    entry["issue"] = str(exc)
        remaining -= len(encode(entry))
        if remaining < 0:
            raise Fault("微信 XML 路径和字段展开超出预算")
        if not len(children):
            return {"text": node.text} if node.tag in XML_GROUPS else node.text
        counts = Counter(child.tag for child in children)
        values = {}
        for child in children:
            tag = child.tag
            if counts[tag] > 1:
                occurrences = values.setdefault(tag, [])
                occurrences.append(visit(child, [*path, tag, len(occurrences)], depth+1))
            else:
                values[tag] = visit(child, [*path, tag], depth+1)
        return values

    return visit(root, [root.tag], 1), nodes


def _payment_state(pay, kind):
    if not isinstance(pay, dict) or kind not in (None, "2000", "2001"):
        return "unknown"
    subtype, status = pay.get("paysubtype"), pay.get("paystatus")
    if isinstance(subtype, (list, dict)) or isinstance(status, (list, dict)):
        return "unknown"
    if kind == "2001" or kind is None and subtype == "10001":
        return "red_packet"
    if status in ("expired", "已过期"):
        return "expired" if subtype in (None, "1", "4") else "unknown"
    return {"1": "initiated", "3": "receipt_confirmed", "4": "returned"}.get(subtype, "unknown")


def _payment(fields):
    # Only direct, unique business fields can describe this card. A receipt is still chat evidence.
    pay = fields["wcpayinfo"]
    state = _payment_state(pay, fields.get("type"))
    voucher = dict(kind="voucher", source_kind="message", channel="wechat")
    if state in ("initiated", "receipt_confirmed"):
        if isinstance(pay.get("transferid"), str):
            voucher["tx_id"] = pay["transferid"]
        amount = pay.get("feedesc")
        if isinstance(amount, str) and re.fullmatch(r"[¥￥][0-9]{1,64}(?:\.[0-9]{1,2})?", amount):
            voucher.update(currency="CNY", unit="yuan", amount=amount[1:])
    fields.update(payment_state=state, settlement_confirmed=False, ledger_voucher=voucher)


def _xml(body):
    if not isinstance(body, str) or "<" not in body or not any(
            "<"+k in body for k in ("appmsg", *XML_MEDIA, *XML_GROUPS)):
        return {}
    data = body.encode()
    if len(data) > 1024**2:
        raise Fault("微信卡片超过单项解析预算")
    root = safe_xml(data, max_nodes=XML_NODES)
    tree, nodes = _project(root)
    fields = dict(xml_nodes=nodes)
    outer = tree if root.tag in ("msg", "sysmsg") and isinstance(tree, dict) else {root.tag: tree}
    card = outer.get("appmsg")
    if isinstance(card, list):
        fields["appmsg"] = card
    elif isinstance(card, dict):
        fields.update({tag: card[tag] for tag in XML_CARD if tag in card})
        # Keep unrecognized business fields separate from derived keys, even for name collisions.
        extra = {tag: value for tag, value in card.items() if tag not in XML_CARD}
        if extra:
            fields["appmsg_extra"] = extra
    else:
        fields.update({tag: outer[tag] for tag in XML_GROUPS if tag in outer})
    media = defaultdict(list)
    for node in nodes:
        path = node["xml_path"]
        tag = path[-2] if isinstance(path[-1], int) else path[-1]
        if tag in XML_MEDIA and not any(t in XML_GROUPS for t in path):
            media[tag].append(dict(attributes=node["attributes"], text=node["text"]))
    for tag, values in media.items():
        fields[tag] = values[0] if len(values) == 1 else values
    if "wcpayinfo" in fields:
        _payment(fields)
    return fields


def _xml_locations(fields, column):
    nodes = fields.get("xml_nodes")
    if not nodes:
        return {}
    paths = defaultdict(list)
    root = nodes[0]["xml_path"]
    card = [*root, "appmsg"] if root[0] in ("msg", "sysmsg") else root
    selected = card if any(n["xml_path"] == card for n in nodes) else root
    for node in nodes:
        path = node["xml_path"]
        names = path[:-1] if isinstance(path[-1], int) else path
        tag = names[-1]
        if (names == root or names[:-1] == selected
                or tag in XML_MEDIA and not any(t in XML_GROUPS for t in path)):
            paths[tag].append(path)
    paths["xml_nodes"] = [root]
    paths["appmsg_extra"] = [selected]
    locations = {}
    for name in fields:
        tag = "wcpayinfo" if name in ("payment_state", "settlement_confirmed", "ledger_voucher") else name
        matches = paths[tag]
        if len(matches) == 1:
            locations["fields", name] = dict(column=column, xml_path=matches[0])
        else:
            locations["fields", name] = dict(column=column, xml_paths=matches)
    return locations


def _key(value):
    return str(value) if type(value) in (int, str) and str(value) not in ("", "0", "-1") else None


def _column(row, *names):
    columns = {key.lower(): key for key in row}
    return next((columns[k] for k in names if k in columns and row[columns[k]] is not None), None)


SOCIAL = {"snsinfo": "social_feed", "snscomment": "social_comment", "faviteminfo": "favorite_item"}
SOCIAL_KEYS = {"sns_id": ("snsid", "sns_id", "feedid", "feed_id"),
               "comment_id": ("commentid", "comment_id"),
               "favorite_id": ("favid", "fav_id", "favoriteid", "favorite_id", "favitemid")}
SOCIAL_IDS = {"faviteminfo": ("favorite_id",), "snscomment": ("sns_id", "comment_id"), "snsinfo": ("sns_id",)}
LOCAL_IDS = ("localid", "local_id", "rowid", "id")
SOCIAL_FIELDS = {
    "author": ("author", "username", "user_name", "talker", "authorid", "author_id"),
    "source_account": ("fromuser", "from_user", "fromusername", "sourceuser", "sourceusername",
                       "source_account", "source_user"),
    "create_time": ("createtime", "create_time", "timestamp", "time"),
    "update_time": ("updatetime", "update_time"),
    "source_time": ("sourcetime", "source_time"),
    "body_text": ("content", "contentdesc", "comment", "commenttext", "body", "text", "description",
                  "desc", "title", "xml", "favxml", "itemxml"),
    "url": ("url", "sourceurl", "weburl", "link", "source_url"),
    "attachment_md5": ("attachmentmd5", "attachment_md5", "filemd5", "file_md5", "datamd5", "md5"),
}
SOCIAL_COLUMNS = {**SOCIAL_KEYS, **SOCIAL_FIELDS, "local_id": LOCAL_IDS}


def social_route(table, columns, known):
    if table not in SOCIAL:
        return False
    specific = any(columns.intersection(SOCIAL_KEYS[key]) for key in SOCIAL_IDS[table])
    signals = sum(not columns.isdisjoint(names) for names in SOCIAL_FIELDS.values())
    return bool((specific and signals) or (known and columns.intersection(LOCAL_IDS) and signals >= 2))


def _social(batch, tables, layers):
    from .activity import artifact

    for table, event in SOCIAL.items():
        for loc, row in tables.rows(table):
            fields, locations = {}, {}
            for field, aliases in SOCIAL_COLUMNS.items():
                if col := _column(row, *aliases):
                    fields[field] = row[col]
                    locations["fields", field] = {"column": col}
            author = fields.get("author", fields.get("source_account"))
            sent = fields.get("create_time")
            body = fields.pop("body_text", None)
            source = {"body_text": locations["fields", "body_text"]} if isinstance(body, str) else {}
            # These native IDs have no chat namespace. Keep them out of message ID joins.
            if table in tables.fts:
                batch.add("wechat", loc, row, fields=fields, source_kind="fts_index", event_type="index_record",
                          indexed_source_kind=event, body_text=body if isinstance(body, str) else None,
                          locations=locations, source_fields=source, record_status="indexed")
                layers["social_index"] += 1
                continue
            item = artifact(batch, batch.context["platform"], event, loc, row, family="wechat", source=event,
                            body=body, fields=fields, locations=locations, source_fields=source,
                            sender_id=author if type(author) in (int, str) else None,
                            sent_ts=sent if type(sent) in (int, str) else None)
            if path := pick(row, "filepath", "file_path", "attachment_path", "localpath", "imgpath"):
                batch.attach(item, path, declared_md5=fields.get("attachment_md5"))
            layers[event] += 1


def _members(batch, tables, names):
    for table in ("chatroom", *sorted(MEMBERS)):
        for loc, row in tables.rows(table):
            room = pick(row, "chatroomname", "roomid", "room_id", "roomname", "username")
            label = pick(row, "roomname", "nickname", "display_name")
            list_col = _column(row, "memberlist", "member_list")
            explicit = pick(row, "memberid", "member_id", "membername", "member_username")
            if table == "chatroom":
                batch.add("wechat", loc, row, source_kind="identity_table", event_type="chatroom", chat_id=room,
                          chat_name=label or names.get(_key(room)), fields={"owner": pick(row, "roomowner", "owner")})
            if explicit is not None:
                members = [explicit]
            elif list_col and isinstance(row[list_col], str):
                members = re.split(r"[;\x07]", row[list_col])
            else:
                if table != "chatroom":
                    item = batch.add("wechat", loc, row, source_kind="group_member", event_type="member",
                                     chat_id=room, record_status="partial")
                    batch.unknown(item, queue="layout_queue", error="missing_group_member_id")
                continue
            for i, who in enumerate(members):
                if _key(who) is None:
                    continue
                ref = {**loc, "member_index": i}
                if list_col:
                    ref["column"] = list_col
                # Reuse the parent raw row for lists. Do not copy an entire roster into each child.
                origin = {"member": who} if list_col else row
                member = batch.add("wechat", ref, origin, source_kind="group_member", event_type="member",
                                   sender_id=who, sender_name=names.get(_key(who)), chat_id=room,
                                   fields={"member_index": i, "room_owner": pick(row, "roomowner", "owner")})
                batch.relation(member, "member_of", chat_id=room, member_id=who)


def parse(batch, tables):
    contacts = defaultdict(list)
    pc = bool(re.search(r"(?:^|[/_-])(?:pc|pcbackup|windows)(?:[/_.-]|$)", batch.node["relative"], re.I))
    for table in ("rcontact", "contact"):
        for loc, row in tables.rows(table):
            user = pick(row, "username", "wxid")
            name = pick(row, "nickname", "conremark", "displayname")
            if _key(user):
                contacts[_key(user)].append(name)
            batch.add("wechat", loc, row, event_type="contact", source_kind="identity_table", chat_id=user,
                      chat_name=name, fields={"alias": pick(row, "alias"), "remark": pick(row, "conremark")})
    names = {key: labels[0] for key, labels in contacts.items() if len(labels) == 1}
    _members(batch, tables, names)
    primary, server = defaultdict(list), defaultdict(list)
    indexes, quotes = [], []
    layers = Counter()
    # Primary keys are populated before secondary rows. Preserve schema order within a layer.
    for table in sorted(tables.names, key=lambda t: t in DRAFT or t in tables.fts or bool(INDEX.fullmatch(t))):
        if table in SOCIAL:
            continue
        is_index = table in tables.fts
        draft = table in DRAFT
        candidate = not is_index and INDEX.fullmatch(table) is not None
        if not (draft or is_index or candidate or table in MAIN or table.startswith("chat_")):
            continue
        for loc, row in tables.rows(table):
            local_col = _column(row, "msgid", "msg_id", "localid", "meslocalid", "entity_id", "docid", "id")
            server_col = _column(row, "msgsvrid", "messvrid", "msg_server_id", "serverid", "svrid")
            body_col = _column(row, "content", "strcontent", "message", "body", "text", "content_text", "draft")
            local, remote, original = row.get(local_col), row.get(server_col), row.get(body_col)
            mid = local if local is not None else remote
            chat = pick(row, "talker", "strtalker", "chat_id", "username", "aux_index")
            raw_sender = pick(row, "sender", "sender_id", "fromuser", "fromusername")
            flag = str(pick(row, "issend", "is_send", "issender", "is_sender"))
            direction = {"1": "SENT", "0": "RECEIVED"}.get(flag, "UNKNOWN")
            prefix = None
            body = original if isinstance(original, str) else None
            if isinstance(chat, str) and chat.endswith("@chatroom") and isinstance(body, str):
                if match := re.match(r"([^:\r\n]{1,256}):\r?\n", body):
                    prefix, body = match[1], body[match.end():]
            candidates = [s for s in (prefix, raw_sender) if _key(s)]
            if len(candidates) == 2 and encode(candidates[0]) == encode(candidates[1]):
                candidates.pop()
            sender = candidates[0] if candidates else None
            try:
                fields, error = _xml(body), None
            except Fault as exc:
                fields, error = {}, str(exc)
            quote = fields.get("refermsg")
            reply = quote.get("svrid") if isinstance(quote, dict) else None
            if isinstance(quote, list) or isinstance(reply, (list, dict)):
                reply, error = None, "引用或服务端号存在多个候选，未建立唯一引用"
            if isinstance(fields.get("appmsg"), list):
                error = "同一行含多个 appmsg，未选择主卡片"
            if any("issue" in node for node in fields.get("xml_nodes", ())):
                error = "内嵌 XML 未完整解析，保留原字段和节点错误"
            kind = str(pick(row, "type", "message_type", "mestype", "localtype")).casefold()
            file_card = fields.get("type") == "6" or ("appattach" in fields and not fields.get("type")
                        and not any(k in fields for k in ("wcpayinfo", "patmsg", "refermsg", "recorditem")))
            media = "file" if file_card else MEDIA.get(kind)
            event = ("payment_card" if "wcpayinfo" in fields else "quote_reply" if "refermsg" in fields else
                     "pat_message" if "patmsg" in fields else "merged_forward" if "recorditem" in fields else
                     "system_event" if kind in ("10000", "10002") else "file_message" if media == "file" else
                     "app_card" if fields and not media else "user_message")
            deleted = str(pick(row, "deleted", "is_deleted", "isdeleted")).lower() in ("1", "true", "yes")
            role = "draft" if draft else "fts_index" if is_index else "index_candidate" if candidate else "primary_table"
            status = "partial" if error else "present"
            if role != "primary_table":
                event, direction = ("draft" if draft else "index_record"), "UNKNOWN"
                status = "draft" if draft else "indexed" if is_index else "candidate"
                reply = None
            elif deleted:
                status = event = "deleted_row"
            layers[role] += 1
            locations = _xml_locations(fields, body_col)
            for name, column in (("local_msg_id", local_col), ("server_msg_id", server_col)):
                if column:
                    fields[name] = row[column]
                    locations["fields", name] = {"column": column}
            source_fields = {"body_text": {"column": body_col, "prefix_chars": len(original)-len(body)
                                          if prefix else 0}} if body_col and body is not None else {}
            if prefix:
                source_fields["sender_id"] = {"column": body_col, "part": "group_prefix"}
            item = batch.add("wechat", loc, row, fields=fields, chat_id=chat, msg_id=mid,
                             local_msg_id=local, server_msg_id=remote, chat_name=names.get(_key(chat)),
                             sender_id=sender, sender_name=names.get(_key(sender)), direction=direction,
                             sender_candidates=candidates, sender_conflict=len(candidates) > 1,
                             sent_ts=pick(row, "createtime", "sent_ts", "time", "timestamp"), body_text=body,
                             parent_msg_id=reply, event_type=event, source_kind=role, media_type=media,
                             input_form="pc_backup" if pc else "readable_sqlite",
                             record_status=status, locations=locations, source_fields=source_fields)
            if error:
                batch.unknown(item, queue="layout_queue", error="invalid_appmsg", reason=error)
            if candidate:
                batch.unknown(item, queue="layout_queue", error="unverified_index_structure")
            if reply is not None:
                quotes.append(({"obs_id": item["obs_id"]}, chat, reply))
            attachment = pick(row, "imgpath", "attachment_path", "filepath", "file_path", "videopath", "voicepath")
            if attachment:
                batch.attach(item, attachment, media or "file",
                             declared_sha256=pick(row, "sha256", "attachment_sha256", "file_sha256"),
                             declared_size=pick(row, "filesize", "file_size"))
            if thumbnail := pick(row, "thumbpath", "thumbnail_path", "thumb_path"):
                batch.attach(item, thumbnail, "thumbnail")
            if fields.get("appattach") and media == "file" and not attachment:
                batch.attach(item, fields.get("title"), "file", reference="card_title")
            typed = encode([chat, mid]) if chat is not None and mid is not None else item["obs_id"]
            if is_index:
                indexes.append((typed, {"obs_id": item["obs_id"], "locator": item["locator"]}))
            elif role == "primary_table":
                primary[typed].append(item["obs_id"])
                if _key(remote) and _key(chat):
                    server[encode([chat, _key(remote)])].append(item["obs_id"])
    _social(batch, tables, layers)
    supplemental = set()
    for key, item in indexes:
        matches = primary.get(key, ())
        if len(matches) == 1:
            batch.relation(item, "indexes", target_obs_id=matches[0], key_type="typed_local_id")
        elif not matches:
            supplemental.add(key)
        else:
            batch.unknown(item, queue="layout_queue", error="ambiguous_primary_key")
    for item, chat, reply in quotes:
        matches = server.get(encode([chat, _key(reply)]), ())
        target = {"target_obs_id": matches[0]} if len(matches) == 1 else {}
        batch.relation(item, "quote_reply", msg_id=reply, chat_id=chat, key_type="server_msg_id",
                       resolution="RESOLVED" if target else "AMBIGUOUS" if matches else "MISSING", **target)
    batch.summary.update(primary_count=layers["primary_table"], fts_count=len(indexes),
                         draft_count=layers["draft"], fts_supplemental_count=len(supplemental),
                         deduplicated_count=len(primary)+len(supplemental), wechat_layers=dict(layers))
