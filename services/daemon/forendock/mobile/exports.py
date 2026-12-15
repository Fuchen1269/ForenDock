"""Telegram Desktop exports and independently attributed report observations."""
from __future__ import annotations

import io
import re

from ..protocol import Fault
from .custom_rules import decoy_table
from .formats import parse_delimited, parse_json_stream, parse_static_html, parse_xlsx
from .observations import pick, pointer


def embedded(value):
    """A bounded optional JSON payload. The caller always retains the original column."""
    if not isinstance(value, str) or not value.lstrip().startswith(("{", "[")):
        return value
    try:
        result = parse_json_stream(io.BytesIO(value.encode()), max_records=2048, max_bytes=1024**2)
    except Fault:
        return value
    return result["document"] if result["format"] == "json" else value


def _rich(message):
    text = message.get("text", message.get("text_entities"))
    links = {}
    for key in ("text", "text_entities"):
        values = message.get(key)
        if isinstance(values, list):
            for index, part in enumerate(values):
                if not isinstance(part, dict):
                    continue
                kind = part.get("type")
                if kind not in ("text_link", "link", "url"):
                    continue
                field = "href" if kind == "text_link" else "text"
                url = part.get(field)
                if isinstance(url, str):
                    links.setdefault(url, f"/{key}/{index}/{field}")
    if isinstance(text, list):
        parts = [v.get("text") if isinstance(v, dict) else v for v in text]
        text = "".join(p for p in parts if isinstance(p, str))
    return text, links


def desktop(batch, doc):
    if not isinstance(doc, dict):
        return False
    if (isinstance(doc.get("messages"), list)
            and (batch.node["name"].lower() == "result.json" or batch.context["app_family"] == "telegram"
                 or "id" in doc and "type" in doc)):
        chats = [("", doc)]
    elif isinstance(doc.get("chats"), dict) and isinstance(doc["chats"].get("list"), list):
        chats = [(f"/chats/list/{i}", c) for i, c in enumerate(doc["chats"]["list"])]
    else:
        return False
    batch.context.update(platform="desktop_export", source_role="desktop_export", app_family="telegram")
    batch.summary["chats"] = []
    for base, chat in chats:
        if not isinstance(chat, dict) or not isinstance(chat.get("messages"), list):
            raise Fault("Telegram 会话缺少消息列表")
        meta = {k: v for k, v in chat.items() if k != "messages"}
        batch.summary["chats"].append({"json_pointer": base, "metadata": meta})
        for index, raw in enumerate(chat["messages"]):
            if not isinstance(raw, dict):
                raise Fault("Telegram 消息结构无效")
            text, links = _rich(raw)
            parent = raw.get("reply_to_message_id")
            system = "action" in raw or raw.get("type") == "service"
            unknown = not system and raw.get("type") not in (None, "message")
            loc = {"json_pointer": f"{base}/messages/{index}"}
            locations = {}
            fields = {"links": list(links), "chat_type": chat.get("type")}
            if links:
                url = fields["url"] = next(iter(links))
                locations["fields", "url"] = {"json_pointer": loc["json_pointer"] + links[url]}
            if system:
                fields["action"] = raw.get("action")
            event = "system_event" if system else "user_message"
            if unknown:
                event = "unknown_message" if text is not None else "unparsed_message"
            item = batch.add("telegram", loc, raw, fields=fields, locations=locations, source_kind="desktop_export",
                             event_type=event, record_status="partial" if unknown else "present",
                             chat_id=chat.get("id"), chat_name=chat.get("name"), msg_id=raw.get("id"),
                             sender_id=pick(raw, "from_id", "actor_id"), sender_name=pick(raw, "from", "actor"),
                             parent_msg_id=parent, body_text=text,
                             sent_ts=raw.get("date_unixtime"), edit_ts=raw.get("edited_unixtime"))
            if unknown:
                batch.unknown(item, queue="version_queue", error="unknown_message_type", value=raw["type"])
            if parent is not None:
                batch.relation(item, "reply_to", chat_id=item["chat_id"], msg_id=parent)
            for key in ("file", "photo", "thumbnail"):
                if key in raw:
                    batch.attach(item, raw[key], key, json_pointer=loc["json_pointer"] + "/" + key)
    return True


ALIASES = {
    "chat_id": ("chat_id", "chatid", "chat", "group_id", "groupid", "peer_id", "dialog_id", "uid", "talker", "talkerid", "chatroomid",
                "会话ID", "群号", "群ID", "会话编号", "群组ID"),
    "chat_name": ("chat_name", "chatname", "group_name", "groupname", "群名", "群名称", "会话名称"),
    "msg_id": ("msg_id", "msgid", "message_id", "messageid", "mid", "msgsvrid", "msg", "消息ID", "消息编号", "id"),
    "sender_id": ("sender_id", "senderid", "from_id", "fromid", "发件人ID", "发送者ID", "发送人ID"),
    "sender_name": ("sender_name", "sendername", "sender", "from", "发件人", "发送者", "发送人"),
    "body_text": ("body_text", "body", "message", "text", "content", "msgcontent", "消息内容", "正文", "内容"),
    "sent_ts": ("sent_ts", "date_unixtime", "time", "date", "timestamp", "sendtime", "发送时间", "时间"),
    "edit_ts": ("edit_ts", "edited_unixtime", "edit_date", "编辑时间"),
    "url": ("url", "link", "web_url", "weburl", "链接", "网址"),
    "card_title": ("card_title", "cardtitle", "web_title", "webtitle", "title", "标题", "卡片标题", "网页标题"),
    "attachment_path": ("attachment_path", "file", "photo", "path", "附件", "文件路径"),
}
REPORT_FIELDS = {"card_title", "url", "attachment_path"}


def mapping(columns):
    names = {c.strip().casefold(): c for c in columns}
    return {key: next(names[a.casefold()] for a in aliases if a.casefold() in names)
            for key, aliases in ALIASES.items() if any(a.casefold() in names for a in aliases)}


def report_table(name, columns, role):
    fields = mapping(columns)
    if decoy_table(name):
        return False
    signature = re.fullmatch(r"(?:data_\d+_\d+_)?chat_?log", name, re.I)
    return bool(("msg_id" in fields or "chat_id" in fields) and
                (signature or ({"url", "card_title"} & fields.keys() and "chat_id" in fields)
                 or (role == "vendor_report" and "body_text" in fields)))


def report(batch, raw, locator, *, positions=None, extra=None, links=()):
    batch.context.update(source_role="vendor_report", platform="report")
    columns = mapping(raw)
    values = {k: raw[v] for k, v in columns.items()}
    fields = {k: values.pop(k) for k in REPORT_FIELDS if k in values}
    positions = dict(positions or {})
    positions.update({("raw_fields", key): pos for key, pos in positions.items()})
    for key in fields:
        col = columns[key]
        if "json_pointer" in locator:
            positions[key] = {"json_pointer": locator["json_pointer"] + "/" + pointer(col)}
        else:
            positions[key] = positions.get(col, {"column": col})
    for col, value in raw.items():
        if col.casefold() not in {"card", "webpage", "web_page", "payload", "content", "extra", "data", "media"}:
            continue
        nested = embedded(value)
        path = []
        for _ in range(4):
            if not isinstance(nested, dict):
                break
            for key, inner in mapping(nested).items():
                if key in REPORT_FIELDS and key not in fields:
                    fields[key] = nested[inner]
                    positions[key] = {**positions.get(col, {"column": col}), "nested_path": [*path, inner]}
            child = next((k for k in ("webpage", "web_page", "card", "media") if k in nested), None)
            if not child:
                break
            path.append(child)
            nested = nested[child]
    if extra:
        fields.update(extra)
        refs = extra.get("references", extra.get("block", {}).get("references", []))
        hrefs = [r for r in refs if r["attribute"] == "href" and r["value"].lower().startswith(("https://", "http://"))]
        if len(hrefs) == 1 and "url" not in fields:
            fields["url"] = hrefs[0]["value"]
            positions["fields", "url"] = {"attribute": "href", "cell_index": hrefs[0].get("cell_index")}
    family = pick(raw, "app_family", "app", "application")
    if not isinstance(family, str) or family.casefold() not in {"telegram", "wechat", "qq", "whatsapp"}:
        family = batch.context["app_family"]
    family = "report" if family == "unknown" else family.casefold()
    event = "report_record"
    if "card_title" in fields or extra and extra.get("block", {}).get("kind") == "card":
        event = "web_card"
    elif "body_text" in values and ({"chat_id", "msg_id", "sender_id"} & values.keys()):
        event = "user_message"
    item = batch.add(family, locator, raw, fields=fields, source_kind="vendor_report",
                     source_role="vendor_report", locations=positions,
                     event_type=event, **values)
    batch.attach(item, fields.get("attachment_path"))
    for link in links:
        batch.attach(item, link, "relative_link")


def _xlsx(batch, doc):
    batch.summary["sheets"] = []
    for sheet in doc["sheets"]:
        rows = iter(sheet["rows"])
        first = next(rows, {"cells": []})
        headers = {c["column"]: c["display"] for c in first["cells"]}
        batch.summary["sheets"].append(dict(name=sheet["name"], headers=first, merged_cells=sheet["merged_cells"]))
        for row in rows:
            raw, positions, extras = {}, {}, {}
            for cell in row["cells"]:
                col = cell["column"]
                key = headers.get(col)
                if not isinstance(key, str) or not key or key in raw:
                    extras[col] = cell["display"]
                    continue
                raw[key] = cell["display"]
                positions[key] = {"coordinate": cell["coordinate"], "column": col,
                                  "precision_loss": cell["precision_loss"]}
            info = dict(cells=row["cells"], extra_fields=extras,
                        precision_loss=any(c["precision_loss"] for c in row["cells"]))
            report(batch, raw, dict(sheet=sheet["name"], row=row["row"]), positions=positions, extra=info)


def export_file(batch, stream, name):
    suffix = name.rsplit(".", 1)[-1]
    if suffix in ("csv", "tsv"):
        parsed = parse_delimited(stream)
        batch.summary.update({k: parsed[k] for k in ("encoding", "delimiter", "headers", "duplicate_headers")})
        positions = {}
        for i, key in enumerate(parsed["headers"], 1):
            positions.setdefault(key, {"column": key, "column_index": i})
        for row in parsed["rows"]:
            loc = {k: row[k] for k in ("logical_row", "start_line", "end_line")}
            report(batch, row["fields"], loc, positions=positions,
                   extra=dict(extra_fields=row["extra_fields"], values=row["values"]))
    elif suffix == "xlsx":
        _xlsx(batch, parse_xlsx(stream))
    elif suffix in ("htm", "html"):
        doc = parse_static_html(stream)
        batch.summary.update(encoding=doc["encoding"], relative_links=doc["relative_links"])
        for table in doc["tables"]:
            positions = {}
            for i, key in enumerate(table["headers"], 1):
                positions.setdefault(key, {"cell_index": i, "column": key})
            for row in table["rows"]:
                loc = dict(table_index=table["table_index"], row_index=row["row_index"])
                report(batch, row["fields"], loc, positions=positions, links=row["relative_links"],
                       extra=dict(extra_fields=row["extra_fields"], values=row["values"],
                                  references=row.get("references", [])))
        for block in doc["blocks"]:
            attrs = {k.removeprefix("data-").replace("-", "_"): v for k, v in block["attrs"].items()}
            report(batch, {**attrs, "text": block["text"]}, {"block_index": block["block_index"]},
                   links=block["relative_links"], extra={"block": block})
    else:
        doc = parse_json_stream(stream)
        batch.summary.update(encoding=doc["encoding"], format=doc["format"])
        if doc["format"] == "json" and desktop(batch, doc["document"]):
            return
        for rec in doc["records"]:
            val = rec["value"]
            loc = {k: rec[k] for k in ("json_pointer", "line") if rec.get(k) is not None}
            inner = next((k for k in ("rows", "records", "messages") if isinstance(val, dict)
                          and isinstance(val.get(k), list)), None)
            if not inner and isinstance(val, dict) and not mapping(val) and batch.context["platform"] in {"android", "ios"}:
                batch.add(batch.context["app_family"], loc, val, event_type="configuration", source_kind="config")
            elif inner:
                batch.summary.setdefault("containers", []).append({k: v for k, v in val.items() if k != inner})
                for i, row in enumerate(val[inner]):
                    report(batch, row if isinstance(row, dict) else {"value": row},
                           dict(loc, json_pointer=loc["json_pointer"] + f"/{inner}/{i}"))
            else:
                report(batch, val if isinstance(val, dict) else {"value": val}, loc)
