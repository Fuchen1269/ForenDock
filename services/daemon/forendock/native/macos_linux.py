"""Read-only macOS and Linux desktop evidence, with source-specific clocks and coordinates."""
from __future__ import annotations

import io
import ipaddress
import math
import plistlib
import re
import sqlite3
import struct
import zlib
from bisect import bisect_right
from datetime import datetime
from decimal import Decimal
from pathlib import PurePosixPath
from urllib.parse import unquote

from ..mobile.formats import _PLIST_DTD, inspect_plist, safe_xml
from ..protocol import Fault, encode
from ..timeline import source_clock, time_fields
from .database import database, lossless_text, quote_name
from .members import verified_stream

TRACK = "computer"
MIB = 1024**2
MAX_STREAM = 16*MIB
MAX_RECORDS = 4096
MAX_DATABASE = 2048
MAX_OUTPUT = 16*MIB
CHUNK = 65536
GZIP = b"\x1f\x8b"
PAGE_WIDTHS = {b"1SLD": 12, b"2SLD": 20, b"3SLD": 24}
# Little-endian disk-log masks differ from the public FSEventStream callback flags.
EVENT_FLAGS = {
    0x01: "Created", 0x02: "Removed", 0x04: "InodeMetaMod", 0x08: "Renamed", 0x10: "Modified",
    0x20: "Exchange", 0x40: "FinderInfoMod", 0x80: "DirectoryCreated", 0x100: "ChangeOwner",
    0x200: "XAttrMod", 0x400: "XAttrRemoved", 0x800: "DocIDCreated", 0x1000: "DocIDChanged",
    0x2000: "UnmountPending", 0x4000: "Cloned", 0x10000: "Clone", 0x20000: "TruncatedPath",
    0x40000: "RemoteDirEvent", 0x80000: "LastHardLinkRemoved", 0x100000: "IsHardLink",
    0x400000: "IsSymlink", 0x800000: "IsFile", 0x1000000: "IsDir", 0x2000000: "Mount",
    0x4000000: "Unmount", 0x20000000: "EndOfTransaction",
}


def _read(ctx, limit):
    with verified_stream(ctx.ws, ctx.node, ctx.check) as stream:
        return stream.read(limit)


def _inflate(stream, size, check):
    """Keep gzip member origins even if a page spans several members."""
    raw = bytearray()
    members = []
    limit = min(MAX_STREAM, max(MIB, size*200))
    pending, decoder = b"", None
    while pending or stream.tell() < size:
        check()
        if len(raw) >= limit:
            return raw, members, "解压字节或膨胀比超限"
        if not pending:
            left = min(size, 2*MAX_STREAM)-stream.tell()
            if left <= 0:
                return raw, members, "压缩输入超过预算"
            pending = stream.read(min(CHUNK, left))
            if not pending:
                return raw, members, "gzip 输入截断"
        if decoder is None:
            if len(members) >= MAX_RECORDS:
                return raw, members, "gzip 成员数量超限"
            members.append((len(raw), stream.tell()-len(pending)))
            decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            raw.extend(decoder.decompress(pending, min(CHUNK, limit-len(raw))))
        except zlib.error:
            return raw, members, "gzip 格式或校验失败"
        if len(raw) >= 4 and bytes(raw[:4]) not in PAGE_WIDTHS:
            return raw, members, "未识别 FSEvents 页头"
        if decoder.eof:
            pending, decoder = decoder.unused_data, None
        else:
            pending = decoder.unconsumed_tail
    return raw, members, "gzip 尾部截断" if decoder else None


def _event_pages(raw, members, problem, check):
    rows = []
    summary = dict(records=0, pages=0, magics=[], compressed=bool(members), gzip_members=len(members),
                   stream_bytes=len(raw), timestamps_present=False, partial=False)

    def incomplete(reason, at):
        if not summary["partial"]:
            summary.update(partial=True, reason=reason, first_unread_stream_offset=at)

    page, budget = 0, MAX_OUTPUT
    while page < len(raw):
        check()
        if len(raw)-page < 12 or summary["pages"] == MAX_RECORDS:
            incomplete("页头截断或页数超限", page)
            break
        magic, _, length = struct.unpack_from("<4sII", raw, page)
        if magic not in PAGE_WIDTHS or length < 12:
            incomplete("无效页头或长度", page)
            break
        summary["pages"] += 1
        if magic.decode() not in summary["magics"]:
            summary["magics"].append(magic.decode())
        pos, end = page+12, min(page+length, len(raw))
        width = PAGE_WIDTHS[magic]
        while pos < end:
            check()
            if len(rows) >= MAX_RECORDS:
                incomplete("事件数量超限", pos)
                break
            nul = raw.find(b"\0", pos, min(end, pos+CHUNK+1))
            if nul < 0 or nul+1+width > end:
                incomplete("路径过长或事件越过页尾", pos)
                break
            path = raw[pos:nul]
            event, flags = struct.unpack_from("<QI", raw, nul+1)
            data = dict(path=path.decode("utf8", "replace"), event_id=event, flags=flags,
                        flag_names=[name for mask, name in EVENT_FLAGS.items() if flags & mask],
                        magic=magic.decode(), page_offset=page, page_length=length,
                        stream_offset=pos, timestamps_present=False)
            if data["path"].encode() != path:
                data["path_hex"] = path.hex()
            if width >= 20:
                data["node_id"], = struct.unpack_from("<Q", raw, nul+13)
            for key in ("event_id", "node_id"):
                if data.get(key, 0) >= 2**53:
                    data[key+"_decimal"] = str(data[key])
            if members:
                # Only the member, not the uncompressed record, has a physical file offset.
                start, physical = members[bisect_right(members, (pos, 2**63))-1]
                data.update(gzip_member_offset=physical, member_stream_offset=pos-start)
            else:
                physical = pos
            budget -= len(encode(data))
            if budget < 0:
                incomplete("事件展开字节超限", pos)
                break
            rows.append((data, physical))
            pos = nul+1+width
        if page+length > len(raw):
            incomplete("页长度超出已读流", pos)
        if len(rows) >= MAX_RECORDS and end < len(raw):
            incomplete("事件数量超限", end)
        if budget < 0 or len(rows) >= MAX_RECORDS:
            break
        page = end
    if problem or not raw:
        incomplete(problem or "缺少事件页", len(raw))
    summary["records"] = len(rows)
    return summary, rows


def _fsevents(ctx, hinted):
    node, size = ctx.node, ctx.node["size"]
    members, problem = [], None
    if ctx.head.startswith(GZIP):
        # Most gzip inputs are unrelated. Avoid two full verification passes on those.
        if not hinted:
            try:
                magic = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(ctx.head, 4)
            except zlib.error:
                return False
            if len(magic) == 4:
                if magic not in PAGE_WIDTHS:
                    return False
                hinted = True
        with verified_stream(ctx.ws, node, ctx.check) as stream:
            raw, members, problem = _inflate(stream, size, ctx.check)
        if not hinted and bytes(raw[:4]) not in PAGE_WIDTHS:
            return False
    else:
        # The archive expander also schedules its unpacked payload. Its events are
        # already attributed to the original compressed evidence in this analysis.
        if ctx.head[:4] in PAGE_WIDTHS and node.get("source") and ctx.ws.node(node["source"])["kind"] == "gzip":
            return True
        raw = _read(ctx, MAX_STREAM)
        if size > MAX_STREAM:
            problem = "事件流字节超限"
    summary, rows = _event_pages(raw, members, problem, ctx.check)
    ctx.add(TRACK, "macos_fsevents_summary", summary)
    for data, offset in rows:
        ctx.add(TRACK, "macos_fsevent", data, offset=offset)
    if summary["partial"]:
        ctx.flag("FSEvents 未完整解析，"+summary["reason"])
    return True


def _value(value):
    """Project plist and SQLite types without replacing a source key or dropping a BLOB."""
    if isinstance(value, bytes):
        return {"blob_hex": value.hex()}
    if isinstance(value, float) and not math.isfinite(value):
        return {"real": str(value)}
    if isinstance(value, plistlib.UID):
        return {"uid": value.data}
    if isinstance(value, datetime):
        return {"plist_date": value.isoformat()+"Z"}
    if isinstance(value, dict):
        return {k: _value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_value(v) for v in value]
    return value


def _cocoa(raw, prefix=""):
    if raw is None:
        return {}
    invalid = {prefix+"invalid_time": True}
    if type(raw) not in (float, str, int) or len(str(raw)) > 48:
        return invalid
    if not re.fullmatch(r"[+-]?[0-9]{1,12}(?:\.[0-9]{1,15})?(?:[eE][+-]?[0-9]{1,2})?", str(raw)):
        return invalid
    # Add the Cocoa origin after converting fractional seconds to integer nanoseconds.
    ns = Decimal(str(raw)).scaleb(9)
    if ns != int(ns):
        return invalid
    stamp = source_clock(int(ns)+978307200*10**9, "unix_ns", prefix)
    if prefix+"invalid_time" in stamp:
        return invalid
    stamp[prefix+"time_basis"] = "cocoa"
    stamp.pop(prefix+"ticks", None)
    return stamp


def _columns(db, table):
    return {c[0].lower() for c in db.execute(f"SELECT * FROM {quote_name(table)} LIMIT 0").description}


def _rows(cursor, check):
    names = [c[0] for c in cursor.description]
    for values in cursor:
        check()
        row = {k: _value(v) for k, v in zip(names, values, strict=True)}
        yield row, {k.lower(): v for k, v in row.items()}


def _links(db, table, keys, check, issues):
    """Match only unique Core Data keys, never the first of several duplicate rows."""
    if not keys or not table or "z_pk" not in _columns(db, table):
        return {}
    result, budget = {}, 4*MIB
    for start in range(0, len(keys), 96):
        batch = keys[start:start+96]
        slots = ",".join("?" for _ in batch)
        query = f'SELECT * FROM {quote_name(table)} AS t WHERE t."Z_PK" IN ({slots}) LIMIT ?'
        cursor = db.execute(query, (*batch, MAX_DATABASE+1))
        for i, (row, fields) in enumerate(_rows(cursor, check), 1):
            budget -= len(encode(row))
            if i > MAX_DATABASE or budget < 0:
                issues.append(dict(table=table, reason="关联行数或展开字节超限"))
                return {}
            key = fields["z_pk"]
            if type(key) in (int, str):
                result[key] = row if key not in result else None
    if any(row is None for row in result.values()):
        issues.append(dict(table=table, reason="关联主键重复，未采用歧义行"))
    return result


def _knowledge(entries, db, names, check, issues):
    links = {}
    for ref in ("zsource", "zstructuredmetadata"):
        keys = dict.fromkeys(v[ref] for _, v in entries if type(v.get(ref)) in (int, str))
        try:
            links[ref] = _links(db, names.get(ref), list(keys), check, issues)
        except sqlite3.Error as exc:
            # Optional metadata must not suppress otherwise readable events.
            issues.append(dict(table=names[ref], reason=type(exc).__name__))
            links[ref] = {}
    for row, fields in entries:
        data = dict(stream_name=fields["zstreamname"], value_string=fields["zvaluestring"],
                    **_cocoa(fields["zstartdate"], "start_"), **_cocoa(fields["zenddate"], "end_"),
                    **_cocoa(fields.get("zcreationdate", fields.get("zcreatedate")), "created_"))
        if "start_epoch" in data:
            data["epoch"] = data["start_epoch"]
        for ref, label in (("zsource", "source"), ("zstructuredmetadata", "structured_metadata")):
            key = fields.get(ref)
            linked = links[ref].get(key) if type(key) in (int, str) else None
            if linked:
                data[label], data[label+"_table"] = linked, names[ref]
                for k, value in linked.items():
                    if value is None:
                        continue
                    name = k.lower().split("__")[-1].removeprefix("z")
                    if name in ("bundleid", "bundleidentifier"):
                        data.setdefault("bundle_id", value)
                    elif name in ("deviceid", "deviceidentifier"):
                        data.setdefault("device_id", value)
        yield data, row


def _quarantine(entries):
    columns = dict(event_identifier="eventidentifier", agent_bundle_identifier="agentbundleidentifier",
                   agent_name="agentname", data_url="dataurlstring", origin_url="originurlstring",
                   sender_name="sendername")
    for row, fields in entries:
        data = {key: fields.get("lsquarantine"+name) for key, name in columns.items()}
        data.update(_cocoa(fields.get("lsquarantinetimestamp")))
        yield data, row


def _sqlite(ctx):
    # ctx.path is the current immutable snapshot, even when a WAL supplies the rows.
    targets = {"zobject", "lsquarantineevent"}
    for fact in getattr(ctx, "facts", ()):
        if fact["type"] == "database" and fact["data"].get("partial") is False:
            if not any(table.lower() in targets for table in fact["data"]["tables"]):
                return
            break
    snapshot = getattr(ctx, "coverage", {}).get("snapshot")
    results, issues, remaining = [], [], MAX_OUTPUT
    with database(ctx.path) as (db, tables, _):
        names = {t.lower(): t for t in tables}
        if not names.keys() & targets:
            return
        db.text_factory = lossless_text
        with verified_stream(ctx.ws, ctx.node, ctx.check):
            for name, kind in (("zobject", "macos_knowledgec"), ("lsquarantineevent", "macos_quarantine")):
                if not (table := names.get(name)):
                    continue
                try:
                    required = {"zstreamname", "zstartdate", "zenddate", "zvaluestring"}
                    if name == "zobject" and not required <= _columns(db, table):
                        continue
                    limit = MAX_DATABASE-len(results)
                    cursor = db.execute(f"SELECT * FROM {quote_name(table)} NOT INDEXED LIMIT ?", (limit+1,))
                    entries, budget = [], 8*MIB
                    for line, (row, fields) in enumerate(_rows(cursor, ctx.check), 1):
                        budget -= len(encode(row))
                        if line > limit or budget < 0:
                            issues.append(dict(table=table, next_line=line, reason="行数或字节超限"))
                            break
                        entries.append((row, fields))
                    rows = (_knowledge(entries, db, names, ctx.check, issues) if name == "zobject"
                            else _quarantine(entries))
                    for line, (data, row) in enumerate(rows, 1):
                        data.update(table=table, row=row)
                        if snapshot:
                            data["wal_snapshot"] = snapshot
                        remaining -= len(encode(data))
                        if remaining < 0:
                            issues.append(dict(table=table, next_line=line, reason="关联记录展开超限"))
                            break
                        results.append((kind, data, line))
                except sqlite3.Error as exc:
                    issues.append(dict(table=table, reason=type(exc).__name__))
    for kind, data, line in results:
        ctx.add(TRACK, kind, data, line=line)
    if issues:
        ctx.add(TRACK, "macos_database_partial", dict(partial=True, issues=issues))


def _guard_xml(raw):
    if re.search(rb"<!\s*(?:DOCTYPE|ENTITY)\b", raw.replace(b"\0", b""), re.I):
        raise Fault("XML 禁止 DTD 与实体声明")


def _launchd(ctx, hinted):
    if ctx.node["size"] > MIB:
        if hinted:
            ctx.flag("launchd plist 超过 1 MiB")
        return hinted
    raw = _read(ctx, MIB)
    try:
        if not raw.startswith(b"bplist"):
            # Remove the exact inert plistlib prologue. No DTD reaches either parser.
            raw = _PLIST_DTD.sub(rb"\1\2", raw, 1)
            _guard_xml(raw)
        # inspect_plist bounds binary references, depth and expansion before/after plistlib.loads.
        doc = inspect_plist(raw, max_nodes=16384)["document"]
    except Fault as exc:
        if hinted:
            ctx.flag("launchd "+str(exc))
        return hinted
    if not isinstance(doc, dict):
        return False
    match = "Label" in doc and bool(doc.keys() & {"Program", "ProgramArguments"})
    if not hinted and not match:
        return False
    keys = dict(label="Label", program="Program", program_arguments="ProgramArguments",
                run_at_load="RunAtLoad", keep_alive="KeepAlive", start_interval="StartInterval",
                working_directory="WorkingDirectory", user_name="UserName")
    properties = _value(doc)
    data = {k: properties.get(v) for k, v in keys.items()}
    data.update(properties=properties, partial=not match)
    if len(encode(data)) > MAX_OUTPUT:
        ctx.flag("launchd 属性展开超过预算")
    else:
        ctx.add(TRACK, "macos_launchd", data)
    return True


UTMP = struct.Struct("<h2xi32s4s32s256s4xiii16s20x")
UT_TYPES = ("EMPTY", "RUN_LVL", "BOOT_TIME", "NEW_TIME", "OLD_TIME", "INIT_PROCESS",
            "LOGIN_PROCESS", "USER_PROCESS", "DEAD_PROCESS", "ACCOUNTING")


def _logins(ctx, name):
    total, tail = divmod(ctx.node["size"], UTMP.size)
    if not total or tail or struct.unpack_from("<h", ctx.head)[0] not in range(len(UT_TYPES)):
        return False
    raw = _read(ctx, UTMP.size*MAX_RECORDS)
    failed = name.startswith("btmp")
    records = []
    invalid = 0
    for index, (kind, pid, line, ident, user, host, session, sec, usec, addr) in enumerate(UTMP.iter_unpack(raw)):
        ctx.check()
        address = addr[:4] if not any(addr[4:]) else addr
        data = dict(ut_type=kind, type_name=UT_TYPES[kind] if 0 <= kind < len(UT_TYPES) else "UNKNOWN",
                    ut_pid=pid, ut_session=session, ut_tv=dict(sec=sec, usec=usec), failed_attempt=failed,
                    ut_addr_v6=str(ipaddress.ip_address(address)) if any(address) else None, address_hex=addr.hex(),
                    offset=index*UTMP.size)
        for key, field in (("ut_line", line), ("ut_id", ident), ("ut_user", user), ("ut_host", host)):
            data[key] = lossless_text(field.partition(b"\0")[0])
        if not 0 <= usec < 10**6:
            data["invalid_time"] = True
        elif kind or sec or usec:
            data.update(source_clock(sec*10**6+usec, "unix_us"))
        if data.get("invalid_time") or data["type_name"] == "UNKNOWN":
            invalid += 1
        records.append(data)
    summary = dict(records=len(records), total_records=total, record_size=UTMP.size, failed_attempt=failed,
                   invalid_records=invalid, partial=total > len(records) or bool(invalid),
                   next_offset=len(raw) if len(records) < total else None)
    ctx.add(TRACK, "linux_login_summary", summary)
    for data in records:
        ctx.add(TRACK, "linux_login_record", data, offset=data["offset"])
    return True


SYSLOG = re.compile(
    r"^(?:<\d{1,3}>(?:1 )?)?(?P<time>[A-Za-z]{3} +\d{1,2} \d\d:\d\d:\d\d|"
    r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:[.,]\d+)?(?: ?(?:Z|[+-]\d\d:?\d\d))?)(?=\s)"
)
SERVICE = re.compile(r"\s*(?:(\S+)(?<!:)\s+)?(sshd(?:-session)?|sudo)(?:\[(\d{1,10})\])?:\s*")
SSH = re.compile(
    r"(?:(Accepted|Failed) (password|publickey) for (invalid user )?|Invalid user )"
    r"(\S+) from (\S+)(?: port ([0-9]{1,5})\b)?"
)
SESSION = re.compile(r"(?:^|\s)session (opened|closed) for user ([^\s(]+)")


def _auth_message(service, message):
    if service == "sudo":
        user, sep, details = message.partition(":")
        command = re.search(r"(?:^|;)\s*COMMAND=", details)
        if not sep or not command or not user.strip():
            return
        fields = {}
        for item in details[:command.start()].split(";"):
            key, eq, value = item.strip().partition("=")
            if eq:
                fields[key] = value
        return dict(event="sudo", user=user.strip(), target_user=fields.get("USER"),
                    tty=fields.get("TTY"), pwd=fields.get("PWD"), command=details[command.end():])
    if match := SSH.match(message):
        action, method, invalid, user, address, port = match.groups()
        data = dict(event=action.lower() if action else "invalid_user", user=user,
                    method=method, invalid_user=bool(invalid or not action))
        try:
            data["source_ip"] = str(ipaddress.ip_address(address))
        except ValueError:
            data["source_host"] = address
        if port and int(port) <= 65535:
            data["port"] = int(port)
        return data
    if match := SESSION.search(message):
        return dict(event="session_"+match[1], user=match[2])


def _auth(ctx):
    from ..entities import MAX_FACTS

    raw = _read(ctx, 4*MIB)
    truncated = len(raw) < ctx.node["size"]
    offset, budget, found = 0, MAX_OUTPUT, False
    for line, record in enumerate(io.BytesIO(raw), 1):
        ctx.check()
        if line > 10000 or (truncated and not record.endswith(b"\n")):
            break
        start, offset = offset, offset+len(record)
        content = record.removesuffix(b"\n").removesuffix(b"\r")
        text = content.decode("utf8", "replace")
        stamp = SYSLOG.match(text)
        service = SERVICE.match(text, stamp.end() if stamp else 0)
        if not service or not (data := _auth_message(service[2], text[service.end():])):
            continue
        if stamp:
            data.update(time_fields(stamp["time"]))
        data.update(line=line, host=service[1], service=service[2], pid=int(service[3]) if service[3] else None,
                    text=text)
        if "\ufffd" in text and text.encode() != content:
            data["text_hex"] = content.hex()
        budget -= len(encode(data))
        if budget < 0 or len(ctx.facts) >= MAX_FACTS-2:
            offset = start
            break
        ctx.add(TRACK, "linux_auth_event", data, line=line, offset=start)
        found = True
    if offset < ctx.node["size"]:
        ctx.flag(f"认证日志达到扫描或记录预算，未读起点 {offset}")
    return found


def _bookmark_metadata(node):
    for child in node:
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "bookmark":
            continue
        yield tag, child
        yield from _bookmark_metadata(child)


def _bookmarks(ctx, raw):
    try:
        _guard_xml(raw)
        root = safe_xml(raw, max_nodes=65536)
    except Fault as exc:
        ctx.flag("XBEL "+str(exc))
        return
    if root.tag.rsplit("}", 1)[-1] != "xbel":
        return
    budget, count = MAX_OUTPUT, 0
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] != "bookmark":
            continue
        ctx.check()
        count += 1
        data = dict(href=node.get("href"), bookmark_index=count, applications=[], mime_type=None)
        for key in ("added", "modified", "visited"):
            if (value := node.get(key)) is not None:
                data[key] = value
                stamp = time_fields(value)
                data[key+"_timezone_explicit"] = stamp.get("timezone_explicit", False)
                if "epoch" in stamp:
                    data[key+"_utc"] = stamp["timestamp_utc"]
                    data[key+"_epoch"] = stamp["epoch"]
        for tag, child in _bookmark_metadata(node):
            if tag == "application":
                app = dict(child.attrib)
                if re.fullmatch(r"[0-9]{1,18}", app.get("count", "")):
                    app["count_raw"] = app["count"]
                    app["count"] = int(app["count"])
                data["applications"].append(app)
            elif tag == "mime-type":
                data["mime_type"] = child.get("type")
        budget -= len(encode(data))
        if count > MAX_RECORDS or budget < 0:
            ctx.flag(f"XBEL 达到记录或展开预算，未读书签序号 {count}")
            break
        ctx.add(TRACK, "linux_recent_file", data)


def _boolean(value):
    return {"true": True, "false": False}.get(value.strip().lower()) if value is not None else None


def _desktop(ctx, raw, trash, autostart):
    section = "[Trash Info]" if trash else "[Desktop Entry]"
    pairs, properties = [], {}
    started = False
    source = raw.decode("utf-8-sig", "replace")
    for n, line in enumerate(io.StringIO(source, newline=None), 1):
        text = line.strip()
        if not started:
            if not trash and (not text or text.startswith("#")):
                continue
            if text != section:
                return False
            started = True
            continue
        if text.startswith("["):
            break
        if not text or text.startswith("#"):
            continue
        key, sep, value = line.rstrip("\n").partition("=")
        if sep and (key := key.strip()):
            if len(pairs) >= 16384:
                ctx.flag("桌面入口或回收站配置键数量超限")
                return True
            pairs.append(dict(key=key, value=value, line=n))
            properties.setdefault(key, value)
    if not started:
        return False
    data = dict(properties=properties)
    if "\ufffd" in source and source.encode() != raw.removeprefix(b"\xef\xbb\xbf"):
        data.update(raw_hex=raw.hex(), invalid_utf8=True)
    if len(pairs) != len(properties):
        data.update(occurrences=pairs, partial=True, duplicate_keys=True)
    if trash:
        if "Path" in properties:
            data["path"] = unquote(properties["Path"])
        if date := properties.get("DeletionDate"):
            data.update(deletion_date=date, **time_fields(date))
        ctx.add(TRACK, "linux_trash_entry", data)
    else:
        data.update(name=properties.get("Name"), exec=properties.get("Exec"), path=properties.get("Path"),
                    hidden=_boolean(properties.get("Hidden")), autostart=autostart,
                    gnome_autostart_enabled=_boolean(properties.get("X-GNOME-Autostart-enabled")))
        ctx.add(TRACK, "linux_desktop_entry", data)
    return True


def analyze(ctx):
    """Recognize only registered paths, signatures and approved read-only SQLite tables."""
    node, head = ctx.node, ctx.head
    name = node["name"].lower()
    dirs = set(PurePosixPath(node["relative"].replace("\\", "/").lower()).parts[:-1])
    if node["kind"] == "sqlite":
        if head.startswith(b"SQLite format 3\0"):
            _sqlite(ctx)
        return False
    if name == "fseventsd-uuid" or (name == "no_log" and not node["size"]):
        return False
    hinted = ".fseventsd" in dirs
    if hinted or head.startswith((GZIP, *PAGE_WIDTHS)):
        return _fsevents(ctx, hinted)
    if name in ("utmp", "wtmp", "btmp", "wtmp.1", "btmp.1"):
        return _logins(ctx, name)
    if name.startswith(("auth.log", "secure")) and b"\0" not in head and _auth(ctx):
        return True
    if name == "recently-used.xbel":
        if node["size"] <= 4*MIB:
            _bookmarks(ctx, _read(ctx, 4*MIB))
        else:
            ctx.flag("XBEL 超过 4 MiB")
        return True
    trash = name.endswith(".trashinfo")
    if trash or name.endswith(".desktop") and dirs & {"autostart", "desktop"}:
        if node["size"] > MIB:
            ctx.flag("桌面入口或回收站配置超过 1 MiB")
            return True
        return _desktop(ctx, _read(ctx, MIB), trash, "autostart" in dirs)
    launch = name.endswith(".plist") and bool(dirs & {"launchagents", "launchdaemons"})
    if name.endswith(".plist") or head.startswith(b"bplist") or b"<plist" in head[:4096].replace(b"\0", b""):
        return _launchd(ctx, launch)
    return False
