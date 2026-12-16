"""Indexed observations with explicit time bases, stable provenance and nanosecond order."""
from __future__ import annotations

import json
import re
from decimal import Decimal

from .gate import epoch
from .microtools import CLOCKS, clock
from .native.pcap import seconds
from .protocol import SPEC, Fault, page, result

# Only fields with a defined time base qualify. Never infer a zone from the examiner's host.
FIELDS = {
    "shortcut": (("created_utc", "快捷方式 · 目标创建", "iso"), ("modified_utc", "快捷方式 · 目标修改", "iso"),
                 ("accessed_utc", "快捷方式 · 目标访问", "iso")),
    "jumplist_entry": (("last_modified_utc", "JumpList · 条目最后修改", "iso"),),
    "srum_network_usage": (("timestamp_utc", "SRUM · 网络流量", "iso"),),
    "srum_app_resource": (("timestamp_utc", "SRUM · 应用资源", "iso"),),
    "prefetch_entry": (("last_run_utc", "Prefetch · 最后执行", "iso"),),
    "recycle_bin_entry": (("deleted_utc", "回收站 · 删除", "iso"),),
    "registry": (("last_write", "注册表 · 最后写入", "iso"),),
    "registry_value": (("last_write", "注册表 · 所属键最后写入", "iso"),),
    "registry_run": (("last_write", "启动项 · 所属键最后写入", "iso"),),
    "amcache_file": (("key_modified_utc", "Amcache · 文件清单键写入（非执行时间）", "iso"),),
    "amcache_program": (("key_modified_utc", "Amcache · 程序清单键写入（非执行时间）", "iso"),),
    "typed_path": (("key_modified_utc", "TypedPaths · 所属键最后写入", "iso"),),
    "recent_doc": (("key_modified_utc", "RecentDocs · 所属键最后写入", "iso"),),
    "shellbag_entry": (("key_modified_utc", "ShellBag · 所属键最后写入", "iso"),),
    "sam_rid": (("last_write", "本地用户 · 所属键最后写入", "iso"),),
    "windows_event": (("epoch", "Windows 事件", "unix"),),
    "usn_record": (("epoch", "NTFS · USN 变更", "unix"),),
    "vss_snapshot": (("creation_utc", "NTFS · 卷影创建", "iso"),),
    "volume_topology": (("created_utc", "卷管理器 · 创建", "iso"),
                        ("updated_utc", "卷管理器 · 更新", "iso")),
    "macos_knowledgec": (("start_utc", "KnowledgeC · 活动开始", "iso"),
                         ("end_utc", "KnowledgeC · 活动结束", "iso"),
                         ("created_utc", "KnowledgeC · 记录创建", "iso")),
    "macos_quarantine": (("timestamp_utc", "Quarantine · 下载隔离记录", "iso"),),
    "linux_login_record": (("timestamp_utc", "Linux · 登录审计", "iso"),),
    "linux_auth_event": (("timestamp_utc", "Linux · 认证事件", "iso"),),
    "linux_recent_file": (("added_utc", "最近文档 · 添加", "iso"),
                          ("modified_utc", "最近文档 · 修改", "iso"),
                          ("visited_utc", "最近文档 · 访问", "iso")),
    "linux_trash_entry": (("timestamp_utc", "回收站 · 删除", "iso"),),
    "email_message": (("timestamp_utc", "邮件 · 信头时间", "iso"),),
    "pst_message": (("client_submit_utc", "PST · 客户端提交", "iso"),
                    ("message_delivery_utc", "PST · 邮件投递", "iso")),
    "usbstor": (("last_write", "USBSTOR · 设备键最后写入", "iso"),),
    "mounted_device": (("last_write", "MountedDevices · 所属键最后写入", "iso"),),
    "userassist": (("last_execution_utc", "UserAssist · 最后执行", "iso"),),
    "bam": (("last_execution_utc", "BAM · 最后执行", "iso"),),
    "dam": (("last_execution_utc", "DAM · 最后执行", "iso"),),
    "shimcache": (("modified_utc", "ShimCache · 文件修改", "iso"),),
    "remote_session": (("epoch", "远控 · 会话记录", "unix"), ("end_epoch", "远控 · 会话结束", "unix")),
    "remote_transfer": (("epoch", "远控 · 文件传输", "unix"),),
    "panel_log": (("epoch", "面板 · 操作审计", "unix"),),
    "web_access_log": (("timestamp_utc", "Web · 访问", "iso"),),
    "docker_image": (("timestamp_utc", "Docker · 镜像创建声明", "iso"),),
    "panel_login": (("epoch", "面板 · 登录审计", "unix"),),
    "panel_crontab": (("epoch", "面板 · 计划任务创建", "unix"),),
    "ai_chat_message": (("epoch", "AI · 会话消息", "unix"),),
    "redis_key": (("expires_epoch", "Redis · 声明过期", "unix"),),
    "mysql_query": (("epoch", "MySQL · SQL 事件", "unix"),),
    "mysql_rows": (("epoch", "MySQL · 行变更事件", "unix"),),
    "mysql_xid": (("epoch", "MySQL · 事务提交事件", "unix"),),
    "postgres_control": (("updated_epoch", "PostgreSQL · 控制文件更新", "unix"),),
    "browser_visit": (("visit_epoch", "浏览器 · 访问", "unix"),),
    "browser_download": (("start_epoch", "浏览器 · 下载开始", "unix"),
                         ("end_epoch", "浏览器 · 下载结束", "unix")),
    "browser_download_annotation": (("created_epoch", "Firefox · 下载注解创建", "unix"),
                                    ("end_epoch", "Firefox · 下载结束", "unix")),
    "browser_login": (("created_epoch", "浏览器 · 登录记录创建", "unix"),
                      ("last_used_epoch", "浏览器 · 登录记录最后使用", "unix")),
    "browser_bookmark": (("added_epoch", "浏览器 · 书签添加", "unix"),),
    "wallet_transaction": (("epoch", "钱包 · 本地交易记录", "unix"),),
    "office": (("properties.created", "文档 · 创建", "iso"), ("properties.modified", "文档 · 修改", "iso")),
    "pe": (("linker_utc", "PE · 链接时间声明", "iso"),),
    "history": (("first_utc", "命令历史 · 首条", "unix"), ("last_utc", "命令历史 · 末条", "unix")),
    "history_entry": (("epoch", "命令历史 · 执行记录", "unix"),),
    "ledger": (("first_booked", "流水 · 最早记录", "unix"), ("last_booked", "流水 · 最晚记录", "unix")),
    "android_boot": (("epoch_ms", "Android · 启动", "ms"),),
    "mobile_wifi_config": (("timestamp_utc", "Android · Wi-Fi 配置记录", "iso"),),
    "capture": (("first_epoch", "抓包 · 首包", "unix"), ("last_epoch", "抓包 · 末包", "unix")),
    "tcp": (("start_epoch", "TCP 方向 · 最早", "unix"), ("end_epoch", "TCP 方向 · 最晚", "unix")),
    "exif": (("gps_utc","EXIF · GPS 时间","iso"),("original_time_iso","EXIF · 原始拍摄声明","iso"),
             ("digitized_time_iso","EXIF · 数字化声明","iso"),("local_time_iso","EXIF · 修改声明","iso")),
    "media_times": (("filesystem_mtime", "介质 · 文件修改", "iso"),),
}
ISO = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d(?:[.,]\d{1,9})?)?"
                 r"(?:Z|[+-](?:[01]\d|2[0-3]):?[0-5]\d)")
NUMBER = re.compile(r"-?\d{1,19}(?:\.\d{1,9})?")
NANO = 10**9
INSERT = "INSERT INTO clock_events(entity,uri,track,field,label,raw,sec,nano) VALUES(?,?,?,?,?,?,?,?)"


def source_clock(raw, basis, prefix=""):
    """Project integer source ticks exactly. The caller retains the original column/value."""
    if type(raw) is not int and not (isinstance(raw, str) and re.fullmatch(r"-?[0-9]{1,20}", raw)):
        return {}
    ticks = int(raw)
    if basis == "webkit" and ticks == 0:  # base::Time() is null.
        return {}
    shift, scale = CLOCKS[basis]
    ns = ticks*(NANO//scale) - shift*NANO
    if not -62135596800*NANO <= ns < 253402300800*NANO:
        return {prefix+"invalid_time": True}
    value = seconds(ns)
    stamp = clock(value, zone="UTC+00:00").removesuffix("+00:00")+"Z"
    fields = {prefix+"epoch": value, prefix+"time_basis": basis,
              (prefix+"utc" if prefix else "timestamp_utc"): stamp}
    if abs(ticks) >= 2**53:
        fields[prefix+"ticks"] = str(raw)  # Decimal lexeme for JavaScript clients.
    return fields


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


def time_fields(raw, *, unix_unit=None, normalized=None):
    """Keep the literal source. Only explicitly zoned dates and unambiguous Unix fields qualify."""
    if type(raw) not in (int, str, float) or len(str(raw)) > 80:
        return {}
    text = (normalized if normalized is not None else str(raw)).strip()
    if normalized is None:
        text = re.sub(r"\s+(Z|[+-]\d\d:?\d\d)$", r"\1", text)
    if ISO.fullmatch(text):
        scale = "iso"
    elif unix_unit in ("unix", "ms") and NUMBER.fullmatch(text):
        scale = unix_unit
    elif unix_unit == "auto" and re.fullmatch(r"-?[0-9]{9,10}(?:\.[0-9]{1,9})?", text):
        scale = "unix"
    elif unix_unit == "auto" and re.fullmatch(r"-?[0-9]{12,13}(?:\.[0-9]{1,6})?", text):
        scale = "ms"
    else:
        return {"local_time_raw": raw, "timezone_explicit": False}
    try:
        sec, nano = instant(text, scale)
    except Fault:
        return {"local_time_raw": raw, "timezone_explicit": False, "invalid_time": True}
    value = seconds(sec*NANO + nano)
    return {"timestamp_raw": raw, "time_basis": scale, "timezone_explicit": True, "epoch": value,
            "timestamp_utc": clock(value, zone="UTC+00:00").removesuffix("+00:00")+"Z"}


def time_columns(row, candidates):
    """Pick a dated column in schema order. A naive display time must not mask an explicit instant."""
    names = {k.lower().replace("_", ""): k for k in row}
    local = {}
    for key in candidates:
        name = names.get(key.replace("_", ""))
        if name is None or row[name] in (None, ""):
            continue
        unit = "ms" if key.endswith("_ms") else "unix" if key.endswith("epoch") else "auto"
        fields = time_fields(row[name], unix_unit=unit)
        if "epoch" in fields:
            return dict(fields, time_column=name)
        if fields and not local:
            local = dict(fields, time_column=name)
    return local


def events(entity, uri, fact):
    data, kind = fact["data"], fact["type"]
    if kind == "redis_key" and data.get("unverified_prefix"):
        # The physical key is useful, but this stream never reached a verifiable trailer.
        return
    fields = list(FIELDS.get(kind, ()))
    if kind == "media_times":
        for key in data.get("metadata", {}):
            if key.lower() in {"createdate", "modifydate", "metadatadate", "datecreated", "local_time"}:
                fields.append(("metadata." + key, "媒体声明 · " + key, "iso"))
    if kind == "mobile_wifi_config":
        # A configuration may have independent creation, update and connection clocks.
        for key, observation in data.get("timestamps", {}).items():
            if key != data.get("time_column") and observation.get("timezone_explicit") is True:
                fields.append((f"timestamps.{key}.timestamp_utc", "Android · Wi-Fi · "+key, "iso"))
    for field, label, scale in fields:
        if kind in ("remote_session", "remote_transfer"):
            flag = "end_timezone_explicit" if field == "end_epoch" else "timezone_explicit"
            if data.get(flag) is not True:
                continue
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
        self.anchors = {}
        ws.db.executescript("""
            CREATE TABLE IF NOT EXISTS clock_events (
                entity TEXT, uri TEXT, track TEXT, field TEXT, label TEXT, raw TEXT,
                sec INTEGER NOT NULL, nano INTEGER NOT NULL, PRIMARY KEY(entity,field));
            CREATE INDEX IF NOT EXISTS clock_order ON clock_events(sec,nano,entity,field);
            CREATE INDEX IF NOT EXISTS clock_source ON clock_events(uri);
            CREATE INDEX IF NOT EXISTS clock_track ON clock_events(track,sec,nano,entity,field);
        """)
        if ws.get("schema", "timeline") != 10:
            with ws.transaction():
                ws.db.execute("DELETE FROM clock_events")
                for entity, uri, kind, body in ws.db.execute("SELECT id,uri,kind,body FROM entities"):
                    if kind in FIELDS:
                        ws.db.executemany(INSERT, events(entity, uri, json.loads(body)))
                ws.put("schema", "timeline", 10)

    def replace(self, uri, pairs):
        # Called inside the same transaction as publishing these entities.
        self.ws.db.execute("DELETE FROM clock_events WHERE uri=?", (uri,))
        self.ws.db.executemany(INSERT, (row for key, fact in pairs for row in events(key, uri, fact)))

    def search(self, *, scope="facts", track=None, uri=None, filter="", since=None, until=None, cursor=0):
        if scope!="facts":
            from .audiovisual.chronology import combined
            return combined(self,scope,track,uri,filter,since,until,cursor)
        from .entities import CURRENT_ENTITY
        conditions, args = ["n.is_current=1", CURRENT_ENTITY], []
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
