"""Dispatch static mobile artifacts into one publication batch per registered source."""
from __future__ import annotations

import io
import sqlite3
from pathlib import PurePosixPath

from ..protocol import Fault
from . import android, chats, enterprise_im, exports, ios_harmony, ios_system, mattermost, mobile_stores, telegram_postbox
from . import harmony as ohos
from .app_tables import Tables
from .context import report_path
from .custom_rules import discover_candidate_tables
from .formats import parse_json_stream
from .observations import Batch
from .routing import TableSelection, plan

IM_HANDLERS = {"mattermost": mattermost.parse, "telegram": chats.telegram, "whatsapp": chats.whatsapp,
               "telegram_postbox": telegram_postbox.parse,
               "wechat": chats.wechat, "qq": chats.qq, **dict.fromkeys(enterprise_im.FAMILIES, enterprise_im.parse)}


def file_kind(node, context, head=b"", *, probe_backup=True):
    path = PurePosixPath(node["relative"].lower())
    name, suffix = path.name, path.suffix
    dirs = set(path.parent.parts)
    if node.get("report_hint"):
        return "export"
    if (suffix == ".plist" or head.startswith(b"bplist00")
            or b"<plist" in head[:2048] and head.lstrip().startswith((b"<?xml",b"<plist"))):
        return "plist"
    if (probe_backup and context.get("source_role")!="package"
            and node.get("size",len(head))<=ohos.META_BYTES
            and (name in {"backup_info","backupinfo.json","backup.json"}
                 or name.startswith("backup_info") and suffix==".json"
                 or head.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"{") and b'"backupVersion"' in head)):
        if not head or node.get("size",len(head))>len(head):
            return "backup_probe"
        if ohos.backup_document(name,head) is not None:
            return "backup_info"
    if context["platform"]=="harmony":
        if name in ohos.MODULES:
            return "harmony_module"
        if "preferences" in dirs and head.lstrip().startswith(b"<"):
            return "preferences"
        if head.lstrip().startswith((b"{",b"[")):
            return "harmony"
        if suffix==".rdb" or ("kvstore" in dirs and not suffix and head):
            return "harmony_binary"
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
    if kind in {"backup_probe","backup_info"}:
        raw = stream.read(ohos.META_BYTES+1)
        doc = ohos.backup_document(name,raw)
        if doc is not None:
            return ohos.backup(batch,doc)
        stream.seek(0)
        kind = file_kind(batch.node,batch.context,raw[:65536],probe_backup=False)
    if kind == "plist":
        data = stream.read(8*1024**2+1)
        return ios_harmony.plist(batch, data, clue)
    if kind == "export":
        if hint := batch.node.get("report_hint"):
            batch.summary.update(format_hint=hint)
            name = "detected."+hint["format"]
        exports.export_file(batch, stream, name)
    elif kind == "clue":
        for rec in parse_json_stream(stream)["records"]:
            value = rec["value"]
            loc = {k: rec[k] for k in ("json_pointer", "line") if rec.get(k) is not None}
            ios_harmony.clue(batch, clue, loc, value if isinstance(value, dict) else {"value": value})
    elif kind in ("harmony","preferences","harmony_module","harmony_binary"):
        return ohos.read_file(batch,stream,kind)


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
    try:
        _dispatch(batch, tables, db, harmony)
    finally:
        batch.coverage = tables.coverage()
        if hasattr(batch,"routes"):
            from .im import describe
            describe(batch,batch.coverage)


def _dispatch(batch, tables, db, harmony):
    names = tables.names.keys()
    path = batch.node["relative"].lower()
    groups = plan(tables, batch, harmony)
    handlers = {**IM_HANDLERS, "ios_backup": ios_harmony.manifest, "ios_photos": ios_harmony.photos,
                "superapp_activity": mobile_stores.parse_activity}
    for parser, keys in groups.items():
        selected = TableSelection(tables, keys)
        initial = batch.context
        if initial["mixed_roles"] or (parser == "telegram_postbox" and len(groups) > 1):
            batch.context = initial.copy()
            if parser == "report":
                batch.context.update(source_role="vendor_report", platform="report")
            elif initial["source_role"] == "vendor_report":
                batch.context.update(source_role="raw_db", platform="unknown")
        try:
            if parser.startswith("android_"):
                android.table_records(batch,selected,parser)
                if not initial["mixed_roles"] and initial["platform"]=="unknown":
                    initial["platform"]="android"
                continue
            if parser.startswith("ios_") and parser not in handlers:
                ios_system.table_records(batch,selected,parser)
                if not initial["mixed_roles"] and initial["platform"]=="unknown":
                    initial["platform"]="ios"
                continue
            if parser in handlers:
                handlers[parser](batch, selected)
                continue
            for table in selected.names:
                for loc, row in selected.rows(table):
                    if parser == "harmony":
                        ohos.row(batch,loc,row)
                    elif parser == "report":
                        exports.report(batch, row, loc)
                    else:
                        ios_harmony.clue(batch, parser, loc, row)
        finally:
            batch.context = initial
    if not batch.ordinal and (batch.context["platform"] in {"android", "ios", "report"}
                                   or "mobile" in PurePosixPath(path).parts or any(t.startswith("msg_") for t in names)):
        # Review suggestions are scoped to this snapshot and never counted as chat records.
        batch.summary["candidate_tables"] = discover_candidate_tables(db, check=batch.check)


def parse_sqlite(db, name, *, context=None):
    """Parse an isolated, immutable SQLite connection; no filesystem discovery."""
    node = dict(name=PurePosixPath(name).name, relative=name, kind="sqlite")
    batch = Batch(node, context=context)
    read_database(batch, db)
    return batch.result()
