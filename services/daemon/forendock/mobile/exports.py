"""Telegram Desktop exports and independently attributed report observations."""
from __future__ import annotations

import io
import re

from ..protocol import Fault
from . import delimited
from .custom_rules import decoy_table
from .formats import _columns, parse_json_stream, parse_static_html, parse_xlsx
from .observations import pick, pointer
from .stream_json import Records, read_json


def embedded(value):
    """A bounded optional JSON payload. The caller always retains the original column."""
    if not isinstance(value, str) or not value.lstrip().startswith(("{", "[")):
        return value
    try:
        result = parse_json_stream(io.BytesIO(value.encode()), max_records=2048, max_bytes=1024**2)
    except Fault:
        return value
    return result["document"] if result["format"] == "json" else value


def _located(rows):
    if isinstance(rows, Records):
        return rows.located()
    return ((row, {}, {}) for row in rows)


def _json_positions(loc, coords):
    return {key: dict(part, json_pointer=loc["json_pointer"] + "/" + pointer(key),
                      coordinates="json_value") for key, part in coords.items()}


def _usable(raw, loc):
    omitted = loc.get("deferred_fields")
    if not omitted:
        return raw
    excluded = set(omitted)
    return {k:v for k,v in raw.items() if k not in excluded}


def _direct(columns, positions):
    return {name: dict(positions[key], column=positions[key].get("column",key)) for name,key in columns.items()
            if key in positions and positions[key].get("coordinates") in ("json_value","delimited_value","xlsx_cell",
                                                                         "html_cell","html_attribute","html_text")}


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


def mapping(columns, dictionary=None):
    names = {c.strip().casefold(): c for c in columns}
    auto = {key: next(names[a.casefold()] for a in aliases if a.casefold() in names)
            for key, aliases in ALIASES.items() if any(a.casefold() in names for a in aliases)}


    if dictionary:
        auto.update(dictionary)
    return {key: value for key, value in auto.items() if value in columns}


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
    original = raw
    raw = _usable(original, locator)
    columns = mapping(raw, batch.context.get("field_dictionary"))
    if hasattr(batch, "quality"):
        batch.quality(raw, columns, locator, extra)
    values = {k: raw[v] for k, v in columns.items()}
    fields = {k: values.pop(k) for k in REPORT_FIELDS if k in values}
    positions = dict(positions or {})
    projections = _direct(columns, positions)
    positions.update({("raw_fields", key): pos for key, pos in positions.items()})
    for key in fields:
        col = columns[key]
        if "json_pointer" in locator:
            positions["fields", key] = {**positions.get(col, {}),
                                         "json_pointer": locator["json_pointer"] + "/" + pointer(col)}
        else:
            positions["fields", key] = positions.get(col, {"column": col})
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
                    positions["fields", key] = {**positions.get(col, {"column": col}), "nested_path": [*path, inner]}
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
            positions["fields", "url"] = {**hrefs[0].get("position",{}),"attribute":"href",
                                                "cell_index":hrefs[0].get("cell_index")}
    family = pick(raw, "app_family", "app", "application")
    if (batch.context.get("handoff_id") or not isinstance(family, str)
            or family.casefold() not in {"telegram", "wechat", "qq", "whatsapp"}):
        family = batch.context["app_family"]
    family = "report" if family == "unknown" else family.casefold()
    event = "report_record"
    if "card_title" in fields or extra and extra.get("block", {}).get("kind") == "card":
        event = "web_card"
    elif "body_text" in values and ({"chat_id", "msg_id", "sender_id"} & values.keys()):
        event = "user_message"
    positions = {k:v for k,v in positions.items() if isinstance(k,tuple)}
    item = batch.add(family, locator, original, fields=fields, source_kind="vendor_report",
                     source_role="vendor_report", input_form="report", locations=positions,
                     event_type=event, **({"source_fields": projections} if projections else {}), **values)
    if "logical_row" in locator:
        if len(extra["values"])!=len(batch.summary["headers"]) and not hasattr(batch,"quality"):
            batch.unknown(item,queue="coverage_queue",error="delimited_width_mismatch",
                          expected=len(batch.summary["headers"]),actual=len(extra["values"]))
        for coord in extra.get("extra_positions",{}).values():
            if "deferred" in coord:
                batch.unknown(item,queue="coverage_queue",error="deferred_delimited_field",
                              locator={**{k:v for k,v in locator.items() if k!="deferred_fields"},**coord},reason=coord["deferred"])
    batch.attach(item, fields.get("attachment_path"))
    for link in links:
        batch.attach(item, link, "relative_link")
    return item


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
    if suffix in ("csv", "tsv", "bcp"):
        spec = getattr(batch, "spec", {"format": suffix})
        for raw, loc, positions, extra in delimited.rows(stream, batch, spec):
            report(batch, raw, loc, positions=positions, extra=extra)
            if hasattr(batch, "step"):
                batch.step(loc)
    elif suffix == "xlsx":
        if hasattr(batch,"step"):
            from .sheets import publish
            publish(batch,stream)
        else:
            _xlsx(batch,parse_xlsx(stream))
    elif suffix in ("htm", "html"):
        if hasattr(batch,"step"):
            from .report_html import publish
            return publish(batch,stream)
        doc = parse_static_html(stream)
        batch.summary.update(encoding=doc["encoding"], relative_links=doc["relative_links"])
        for table in doc["tables"]:
            spec = getattr(batch, "spec", {})
            if not table["headers"] and table["rows"] and (spec.get("header") or spec.get("columns")):
                table["headers"] = table["rows"].pop(0)["values"] if spec.get("header") else spec["columns"]
                if not isinstance(table["headers"], list) or not all(isinstance(k, str) for k in table["headers"]):
                    raise Fault("HTML 列清单格式无效")
                for row in table["rows"]:
                    row.update(_columns(table["headers"], row["values"]))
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
        if hasattr(batch, "step"):
            from .desktop_json import context_hint
            with read_json(stream,batch.check,lines=suffix=="jsonl",desktop=context_hint(batch)) as doc:
                _json(batch,doc)
                if doc.get("issue"):
                    _unparsed(batch,doc["issue"])
        else:
            _json(batch,parse_json_stream(stream))


def _unparsed(batch, issue):
    issue = {k:v for k,v in issue.items() if k not in ("value", "positions")}
    locator = {k:v for k,v in issue.items() if k not in ("reason","complete_prefix")}
    item = batch.add(batch.context["app_family"], locator, {}, event_type="unparsed_region",
                     source_kind="unparsed", record_status="unparsed", parse_error=issue)
    batch.unknown(item,queue="coverage_queue",error="invalid_json",reason=issue["reason"])
    batch.summary.update(partial=True)


def _json(batch, doc):
    from .desktop_json import desktop
    batch.summary.update(encoding=doc["encoding"], format=doc["format"])
    if doc["format"] == "json" and not batch.context.get("handoff_id") and desktop(batch, doc["document"]):
        return
    for rec in doc["records"]:
        if "reason" in rec:
            _unparsed(batch,rec)
            continue
        val = rec["value"]
        loc = {k: rec[k] for k in ("json_pointer", "line", "encoding", "offset", "byte_range", "deferred_fields")
               if k in rec}
        positions = _json_positions(loc, rec.get("positions", {}))
        arrays = [k for k in ("rows", "records", "messages") if isinstance(val,dict)
                  and isinstance(val.get(k),(list,Records))]
        if not arrays and isinstance(val,dict) and not mapping(val) and batch.context["platform"] in {"android","ios"}:
            batch.add(batch.context["app_family"], loc, val, event_type="configuration", source_kind="config",
                      locations={("raw_fields", k): part for k, part in positions.items()})
        elif arrays:
            batch.summary.setdefault("containers", []).append({k:v for k,v in val.items() if k not in arrays})
            for inner in arrays:
                for i, (row, origin, coords) in enumerate(_located(val[inner])):
                    pos = dict(loc, **origin, json_pointer=loc["json_pointer"] + f"/{inner}/{i}")
                    if not origin and "byte_range" in pos:
                        pos["coordinates"] = "json_container"
                    _json_row(batch, row, pos, _json_positions(pos, coords))
                    if hasattr(batch,"step"):
                        batch.step(pos)
        else:
            _json_row(batch, val, loc, positions)
        if hasattr(batch,"step"):
            batch.step(loc)


def _json_row(batch, value, loc, positions):
    if "reason" in loc:
        _unparsed(batch, loc)
        return
    if not isinstance(value, dict):
        value = {"value": value}
        # The synthetic column wraps the value itself. There is no /value member in the source.
        positions = {"value": {"json_pointer": loc["json_pointer"]}}
        if "byte_range" in loc and loc.get("coordinates") != "json_container":
            positions["value"].update(coordinates="json_value", synthetic_column=True)
    report(batch, value, loc, positions=positions)
