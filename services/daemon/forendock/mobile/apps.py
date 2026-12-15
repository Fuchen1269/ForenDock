"""Dispatch static mobile artifacts into one publication batch per registered source."""
from __future__ import annotations

import io
import sqlite3
from pathlib import PurePosixPath

from ..protocol import Fault
from . import chats, exports, ios_harmony
from .app_tables import Tables
from .context import report_path
from .custom_rules import discover_candidate_tables
from .formats import parse_json_stream
from .observations import Batch


def file_kind(node, context):
    path = PurePosixPath(node["relative"].lower())
    name, suffix = path.name, path.suffix
    dirs = set(path.parent.parts)
    if suffix == ".plist":
        return "plist"
    if name.startswith("backup_info"):
        return "backup_info"
    if suffix == ".xml" and "preferences" in dirs:
        return "preferences"
    if name == "result.json":
        return "export"
    if suffix in {".json", ".jsonl"}:
        if context["platform"] == "harmony" or dirs.intersection({"el1", "el2", "kv", "kvstore"}):
            return "harmony"
        if ios_harmony.clue_kind(str(path)):
            return "clue"
    return "export" if report_path(node, context) else None


def read_file(batch, stream, kind):
    name = batch.node["name"].lower()
    clue = ios_harmony.clue_kind(batch.node["relative"])
    if kind == "plist":
        data = stream.read(8*1024**2+1)
        return ios_harmony.plist(batch, data, clue)
    if kind == "export":
        exports.export_file(batch, stream, name)
    elif kind == "clue":
        for rec in parse_json_stream(stream)["records"]:
            value = rec["value"]
            loc = {k: rec[k] for k in ("json_pointer", "line") if rec.get(k) is not None}
            ios_harmony.clue(batch, clue, loc, value if isinstance(value, dict) else {"value": value})
    elif kind in ("harmony", "backup_info", "preferences"):
        batch.context.update(platform="harmony")
        if kind == "preferences":
            data = stream.read(2**20+1)
            if len(data) > 2**20:
                raise Fault("偏好设置超过读取预算")
            ios_harmony.preferences(batch, data)
        else:
            ios_harmony.harmony_json(batch, stream, kind == "backup_info")


def parse_export(stream, name="result.json", *, context=None):
    node = dict(relative=name, name=PurePosixPath(name).name)
    if isinstance(stream, bytes):
        stream = io.BytesIO(stream)
    batch = Batch(node, context=context)
    read_file(batch, stream, file_kind(node, batch.context) or "export")
    return batch.result()


def read_database(batch, db, *, harmony=False):
    """Accept only the P1 query-only snapshot supplied by the analyzer."""
    if (not db.execute("PRAGMA query_only").fetchone()[0] or db.execute("PRAGMA trusted_schema").fetchone()[0]
            or db.getlimit(sqlite3.SQLITE_LIMIT_LENGTH) > 4 * 1024**2):
        raise Fault("移动解析需要只读快照")
    tables = Tables(db, batch)
    names = tables.names.keys()
    name = batch.node["name"].lower()
    family = batch.context["app_family"]
    path = batch.node["relative"].lower()
    if name == "manifest.db" and "files" in names:
        ios_harmony.manifest(batch, tables)
        return
    if "zasset" in names:
        before = len(batch.observations)
        ios_harmony.photos(batch, tables)
        if len(batch.observations) > before and not (
                names & {"messages_v2", "message", "messages", "msg", "chatmsg", "wa_contacts", "troop", "multimsg"}
                or any(t in tables.fts or chats.FTS_TABLE.search(t) or t.startswith(("chat_", "mr_")) for t in names)):
            return
    if harmony or batch.context["platform"] == "harmony":
        for table in names:
            for loc, row in tables.rows(table):
                ios_harmony.harmony_row(batch, loc, row)
        return
    clue = ios_harmony.clue_kind(path)
    if clue:
        for table in names:
            for loc, row in tables.rows(table):
                ios_harmony.clue(batch, clue, loc, row)
        return
    role = batch.context["source_role"]
    reports = [table for table, original in tables.names.items()
               if (role == "vendor_report" or "chatlog" in table.replace("_", ""))
               and exports.report_table(original, tables.columns(table), role)]
    if reports:
        for table in reports:
            for loc, row in tables.rows(table):
                exports.report(batch, row, loc)
        return
    wechat_tables = names & {"message", "msg", "messages", "chatmsg", "rcontact", "chatroom"}
    has_wechat = (("micromsg" in name or "wechat" in path or family == "wechat")
                  and (wechat_tables or any(t in tables.fts or chats.FTS_TABLE.search(t) or t.startswith("chat_") for t in names))
                  or any({"talker", "strtalker"} & {c.lower() for c in tables.columns(t)} for t in wechat_tables)
                  or any(t.startswith("fts5indexmessage") for t in names))
    if "messages_v2" in names or name == "cache4.db" or family == "telegram" and "messages" in names:
        before = len(batch.observations)
        chats.telegram(batch, tables)
        if len(batch.observations) > before and not has_wechat:
            return
    if (name in {"msgstore.db", "wa.db"} or family == "whatsapp" and names & {"message", "messages", "jid"}
            or "wa_contacts" in names
            or any("key_remote_jid" in {c.lower() for c in tables.columns(t)} for t in names & {"message", "messages"})):
        before = len(batch.observations)
        chats.whatsapp(batch, tables)
        if len(batch.observations) > before and not has_wechat:
            return
    if has_wechat:
        before = len(batch.observations)
        chats.wechat(batch, tables)
        if len(batch.observations) > before:
            return
    if (family == "qq" and names & {"msg", "messages"} or "troop" in names or "multimsg" in names or any(n.startswith("mr_") for n in names)
            or "msg" in names and {"frienduin", "senderuin", "multimsg", "msgtype"} &
            {c.lower() for c in tables.columns("msg")}):
        chats.qq(batch, tables)
        return
    for table in names:
        kind = ios_harmony.clue_kind(table)
        if kind:
            for loc, row in tables.rows(table):
                ios_harmony.clue(batch, kind, loc, row)
        elif exports.report_table(tables.names[table], tables.columns(table), role):
            for loc, row in tables.rows(table):
                exports.report(batch, row, loc)
    if not batch.observations and (batch.context["platform"] in {"android", "ios", "report"}
                                   or "mobile" in PurePosixPath(path).parts or any(t.startswith("msg_") for t in names)):
        # Review suggestions are scoped to this snapshot and never counted as chat records.
        batch.summary["candidate_tables"] = discover_candidate_tables(db)


def parse_sqlite(db, name, *, context=None):
    """Parse an isolated, immutable SQLite connection; no filesystem discovery."""
    node = dict(name=PurePosixPath(name).name, relative=name, kind="sqlite")
    batch = Batch(node, context=context)
    read_database(batch, db)
    return batch.result()
