"""Application-specific chat layouts. Every physical occurrence remains independently addressable."""
from __future__ import annotations

from . import telegram_fields, telegram_tl
from .qq import parse as qq
from .observations import blob, pick
from .wechat import parse as wechat
from .whatsapp import parse as whatsapp


def telegram(batch, tables):
    names = {}
    coverage = telegram_fields.Coverage(batch.context)
    if (hasattr(batch,"resume") and len(getattr(batch,"routes",{})) == 1 and
            len(tables.names)==1 and next(iter(tables.names)) in ("messages_v2","messages","media_v2")):
        batch.resume(next(iter(tables.names.values())),coverage)
    for table in ("users", "chats", "dialogs"):
        for loc, row in tables.rows(table):
            data = blob(pick(row, "data"))
            identity = telegram_tl.decode_identity(data) if data is not None and table != "dialogs" else {}
            if table != "dialogs":
                coverage.record(identity)
            uid = pick(row, "uid", "did", "id")
            peer = identity.get("peer")
            if not peer and uid is not None:
                kind = pick(row, "peer_type", default={"users": "user", "chats": "chat"}.get(table, "dialog"))
                peer = f"{kind}:{uid}"
            name = pick(row, "title", "name", "username") or identity.get("title") or " ".join(
                identity.get(k, "") for k in ("first_name", "last_name")).strip() or None
            if peer and name and table != "dialogs":
                names[peer] = name if peer not in names or name == names[peer] else None
            item = batch.add("telegram", loc, row, fields=identity, event_type=table[:-1],
                             chat_id=peer, chat_name=name, source_kind="identity_table", input_form=coverage.input_form,
                             tl_status=telegram_fields.describe(identity) or None,
                             record_status="partial" if identity.get("unknowns") else "present")
            for error in identity.get("unknowns", ()):
                batch.unknown(item, **error)

    for table in ("messages_v2", "messages", "media_v2"):
        if table == "messages" and table in tables.names and {"talker", "strtalker"} & {c.lower() for c in tables.columns(table)}:
            continue
        for loc, row in tables.rows(table):
            is_media = table == "media_v2"
            data = blob(pick(row, "data"))
            tl = (telegram_tl.decode_media if is_media else telegram_tl.decode_message)(data) if data is not None else {}
            coverage.record(tl)
            sources, differences = telegram_fields.compare(row, tl, is_media)
            coverage.conflicts += bool(differences)
            conflicts = {d["field"] for d in differences}
            errors = list(tl.get("unknowns", []))
            mid = pick(row, "mid", "id", default=tl.get("id"))
            uid = pick(row, "uid", "did", "dialog_id")
            peer = tl.get("peer")
            if peer is None and uid is not None:
                # A negative dialog ID alone doesn't distinguish a group from a channel.
                peer = f"user:{uid}" if type(uid) is int and uid > 0 else f"dialog:{uid}"
            if "msg_id" in conflicts:
                errors.append(dict(queue="layout_queue", error="message_id_mismatch"))
            conflict = "chat_id" in conflicts
            if conflict:
                errors.append(dict(queue="layout_queue", error="dialog_peer_mismatch"))
            sender = tl.get("from_id", pick(row, "sender_id", "from_id"))
            reply = tl.get("reply_to", {}).get("reply_to_msg_id", pick(row, "reply_to_msg_id", "reply_to_message_id"))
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
            direction = ("SENT" if tl["out"] else "RECEIVED") if "out" in tl else "UNKNOWN"
            data_col = telegram_fields.column(row, "data")
            locations = {("fields", k): {"column": data_col} for k in fields if k != "dialog_id" and data_col}
            locations["fields", "dialog_id"] = {"column": telegram_fields.column(row, "uid", "did", "dialog_id")}
            item = batch.add("telegram", loc, row, chat_id=peer, chat_name=None if conflict else names.get(peer), msg_id=mid,
                             sender_id=sender, sender_name=names.get(sender) if isinstance(sender, str) else None,
                             body_text=body, event_type=event,
                             sent_ts=tl.get("date", pick(row, "date")),
                             edit_ts=tl.get("edit_date", pick(row, "edit_date", "edit_ts")),
                             parent_msg_id=reply, record_status="partial" if errors else "conflict" if conflicts else "present",
                             source_kind="media_index" if is_media else "primary_table", fields=fields, locations=locations,
                             row_conflicts=differences, input_form=coverage.input_form, direction=direction,
                             source_fields=sources, tl_status=telegram_fields.describe(tl) or None)
            for error in errors:
                batch.unknown(item, **error)
            if reply is not None:
                batch.relation(item, "reply_to", chat_id=tl.get("reply_to", {}).get("reply_to_peer_id", peer),
                               msg_id=reply, key_type="reply_to_msg_id")
            if forward := tl.get("fwd_from"):
                batch.relation(item, "forward_from", forward=forward, evidence="data.fwd_from")
            if media.get("type") in {"document", "photo"}:
                batch.attach(item, media.get("filename") or media.get("path"), media["type"],
                             media_id=media.get("id"))
                batch.relation(item, "media_reference", media=media)
            if path := pick(row, "attachpath", "attach_path", "local_path", "file_path"):
                batch.attach(item, path, media.get("type", "file"), reference="sql_path")
    batch.summary["telegram"] = coverage.summary()
