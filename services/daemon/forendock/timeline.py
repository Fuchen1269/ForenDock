"""Indexed observations with explicit time bases, stable provenance and nanosecond order."""
from __future__ import annotations

import json
import re
from decimal import Decimal

from .gate import epoch
from .microtools import clock
from .protocol import SPEC, Fault, page, result

# Only fields with a defined time base qualify. Never infer a zone from the examiner's host.
FIELDS = {
    "shortcut": (("created_utc", "快捷方式 · 目标创建", "iso"), ("modified_utc", "快捷方式 · 目标修改", "iso"),
                 ("accessed_utc", "快捷方式 · 目标访问", "iso")),
    "registry": (("last_write", "注册表 · 最后写入", "iso"),),
    "registry_value": (("last_write", "注册表 · 所属键最后写入", "iso"),),
    "registry_run": (("last_write", "启动项 · 所属键最后写入", "iso"),),
    "sam_rid": (("last_write", "本地用户 · 所属键最后写入", "iso"),),
    "windows_event": (("epoch", "Windows 事件", "unix"),),
    "office": (("properties.created", "文档 · 创建", "iso"), ("properties.modified", "文档 · 修改", "iso")),
    "pe": (("linker_utc", "PE · 链接时间声明", "iso"),),
    "history": (("first_utc", "命令历史 · 首条", "unix"), ("last_utc", "命令历史 · 末条", "unix")),
    "history_entry": (("epoch", "命令历史 · 执行记录", "unix"),),
    "ledger": (("first_booked", "流水 · 最早记录", "unix"), ("last_booked", "流水 · 最晚记录", "unix")),
    "android_boot": (("epoch_ms", "Android · 启动", "ms"),),
    "capture": (("first_epoch", "抓包 · 首包", "unix"), ("last_epoch", "抓包 · 末包", "unix")),
    "tcp": (("start_epoch", "TCP 方向 · 最早", "unix"), ("end_epoch", "TCP 方向 · 最晚", "unix")),
    "media_times": (("filesystem_mtime", "介质 · 文件修改", "iso"),),
}
ISO = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d(?:[.,]\d{1,9})?)?(?:Z|[+-]\d\d:?\d\d)")
NUMBER = re.compile(r"-?\d{1,19}(?:\.\d{1,9})?")
NANO = 10**9
INSERT = "INSERT INTO clock_events(entity,uri,track,field,label,raw,sec,nano) VALUES(?,?,?,?,?,?,?,?)"


def instant(raw, scale="auto"):
    if scale in ("iso", "auto") and ISO.fullmatch(raw):
        value = epoch(raw)
    elif scale != "iso" and NUMBER.fullmatch(raw):
        value = epoch(raw) if scale == "auto" else Decimal(raw).scaleb(-3 if scale == "ms" else 0)
    else:
        raise Fault("时间请填写含时区的 ISO 8601 时间或 Unix 时间戳")
    # Keep separate integer parts for dates outside the int64 nanosecond epoch.
    ns = value * NANO
    if ns != int(ns) or not -62135596800 <= value < 253402300800:
        raise Fault("时间超出日历范围或纳秒精度")
    return divmod(int(ns), NANO)


def events(entity, uri, fact):
    data, kind = fact["data"], fact["type"]
    fields = list(FIELDS.get(kind, ()))
    if kind == "media_times":
        for key in data.get("metadata", {}):
            if key.lower() in {"createdate", "modifydate", "metadatadate", "datecreated", "local_time"}:
                fields.append(("metadata." + key, "媒体声明 · " + key, "iso"))
    for field, label, scale in fields:
        value = data
        for name in field.split("."):
            value = value.get(name) if isinstance(value, dict) else None
        if type(value) not in (int, str) or len(str(value)) > 64:
            continue
        try:
            sec, nano = instant(str(value), scale)
        except Fault:
            continue
        yield entity, uri, fact["track"], field, label, str(value), sec, nano


class Timeline:
    def __init__(self, ws, settings):
        self.ws, self.settings = ws, settings
        ws.db.executescript("""
            CREATE TABLE IF NOT EXISTS clock_events (
                entity TEXT, uri TEXT, track TEXT, field TEXT, label TEXT, raw TEXT,
                sec INTEGER NOT NULL, nano INTEGER NOT NULL, PRIMARY KEY(entity,field));
            CREATE INDEX IF NOT EXISTS clock_order ON clock_events(sec,nano,entity,field);
            CREATE INDEX IF NOT EXISTS clock_source ON clock_events(uri);
            CREATE INDEX IF NOT EXISTS clock_track ON clock_events(track,sec,nano,entity,field);
        """)
        if ws.get("schema", "timeline") != 2:
            with ws.transaction():
                ws.db.execute("DELETE FROM clock_events")
                for entity, uri, kind, body in ws.db.execute("SELECT id,uri,kind,body FROM entities"):
                    if kind in FIELDS:
                        ws.db.executemany(INSERT, events(entity, uri, json.loads(body)))
                ws.put("schema", "timeline", 2)

    def replace(self, uri, pairs):
        # Called inside the same transaction as publishing these entities.
        self.ws.db.execute("DELETE FROM clock_events WHERE uri=?", (uri,))
        self.ws.db.executemany(INSERT, (row for key, fact in pairs for row in events(key, uri, fact)))

    def search(self, *, track=None, uri=None, filter="", since=None, until=None, cursor=0):
        conditions, args = ["n.is_current=1"], []
        if track:
            if track not in SPEC["tracks"]:
                raise Fault("未知赛道")
            conditions.append("t.track=?")
            args.append(track)
        if uri:
            conditions.append("t.uri=?")
            args.append(self.ws.node(uri)["uri"])
        if filter:
            conditions.append("(instr(lower(n.relative),lower(?)) OR instr(lower(t.label),lower(?)) "
                              "OR instr(lower(t.field),lower(?)) OR instr(t.raw,?))")
            args.extend([filter]*4)
        if since:
            start = instant(since.strip())
            conditions.append("(t.sec,t.nano)>=(?,?)")
            args.extend(start)
        if until:
            end = instant(until.strip())
            if since and start > end:
                raise Fault("起始时间晚于截止时间")
            conditions.append("(t.sec,t.nano)<=(?,?)")
            args.extend(end)
        sql = """SELECT t.*,n.name,n.relative,e.kind,json_extract(e.body,'$.offset') AS offset,
                 json_extract(e.body,'$.line') AS line
                 FROM clock_events t JOIN nodes n ON t.uri=n.uri JOIN entities e ON e.id=t.entity WHERE """
        # Entity IDs incorporate a random case identity. Break simultaneous
        # events by stable evidence attributes before the case-local ID.
        sql += " AND ".join(conditions) + " ORDER BY t.sec,t.nano,e.kind,n.relative,t.field,t.entity LIMIT 51 OFFSET ?"
        zone = self.settings.current()["timezone"]
        with self.ws.lock:
            rows = self.ws.db.execute(sql, [*args, cursor]).fetchall()

        def expose(r):
            value = format(Decimal(r["sec"]) + Decimal(r["nano"]).scaleb(-9), "f").rstrip("0").rstrip(".")
            utc = clock(value, zone="UTC+00:00")
            try:
                local = clock(value, zone=zone)
            except (OverflowError, ValueError):
                local = None
            row = {"id": r["entity"], "uri": r["uri"], "name": r["name"][:120],
                   "track": r["track"], "type": "timeline", "offset": r["offset"], "relative": r["relative"][-120:],
                   "data": {"kind": r["kind"], "field": r["field"], "label": r["label"],
                            "raw": r["raw"], "utc": utc, "local": local, "zone": zone, "epoch": value}}
            if r["line"] is not None:
                row["line"] = r["line"]
            return row

        return result("案件时间线", page(map(expose, rows), cursor),
                      hints=["仅收录时间基准明确的字段。起止时间均含端点。以实体 ID 和 field 区分同源事件。"])
