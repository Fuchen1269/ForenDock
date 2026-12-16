"""Physical, bounded database observations. Never start a server or replay a statement."""
from __future__ import annotations

import re
import struct
import zlib
from collections import Counter

from ..protocol import encode
from ..timeline import source_clock
from .crc32c import crc32c
from .members import verified_stream
from .nested import json_value

MIB = 1024**2
STREAM_LIMIT = 32*MIB
OUTPUT_LIMIT = 12*MIB
MAX_ROWS = 4096
MAX_ITEMS = 16384
MAX_PAGES = 4096
HEAP_SIZE = 8192
FIL_PAGE_SDI = 17853
FIL_PAGE_INDEX = 17855


class Invalid(Exception):
    """A local format failure. Cancellation and source-integrity errors must propagate."""


class Budget(Invalid):
    pass


class Report:
    def __init__(self, kind, size, check):
        self.kind, self.size, self.check = kind, size, check
        self.summary = dict(size=size, partial=False)
        self.rows = []
        self.remaining = OUTPUT_LIMIT

    def issue(self, offset, reason, **where):
        self.summary["partial"] = True
        issues = self.summary.setdefault("issues", [])
        if len(issues) < 24:
            issues.append(dict(offset=offset, reason=str(reason), **where))
        self.summary["issue_count"] = self.summary.get("issue_count", 0)+1

    def add(self, kind, data, offset, line=None):
        if len(self.rows) >= MAX_ROWS or (cost := len(encode(data))) > self.remaining:
            self.summary["next_offset"] = offset
            raise Budget("实体数量或展开字节达到预算")
        self.remaining -= cost
        self.rows.append((kind, data, offset, line))


class Cursor:
    def __init__(self, raw, pos=0):
        self.raw, self.pos = raw, pos

    def take(self, size):
        end = self.pos+size
        if size < 0 or end > len(self.raw):
            raise Invalid("字段截断或长度越界")
        start, self.pos = self.pos, end
        return self.raw[start:end]

    def number(self, size, order="little", *, signed=False):
        return int.from_bytes(self.take(size), order, signed=signed)

    def byte(self):
        return self.take(1)[0]

    def rest(self):
        return self.take(len(self.raw)-self.pos)


def _text(value):
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError:
        return {"hex": value.hex()}


# Redis uses reflected CRC-64/Jones with a zero initial state, unlike the ECMA tool.
def _crc_entry(n):
    for _ in range(8):
        n = (n >> 1) ^ (0x95AC9329AC4BC9B5 if n & 1 else 0)
    return n


_CRC = tuple(map(_crc_entry, range(256)))


def redis_crc64(raw, check):
    value = 0
    for start in range(0, len(raw), 65536):
        check()
        for byte in raw[start:start+65536]:
            value = _CRC[(value ^ byte) & 255] ^ (value >> 8)
    return value


def _lzf(raw, size, check):
    if size > MIB or size > 100*len(raw):
        raise Invalid("LZF 展开长度或膨胀比超限")
    src, out = Cursor(raw), bytearray()
    next_check = 0
    while src.pos < len(raw):
        if len(out) >= next_check:
            check()
            next_check = len(out)+4096
        code = src.byte()
        if code < 32:
            out.extend(src.take(code+1))
        else:
            count = code >> 5
            if count == 7:
                count += src.byte()
            count += 2
            distance = ((code & 31) << 8)+src.byte()+1
            if distance > len(out) or len(out)+count > size:
                raise Invalid("LZF 引用距离或目标长度越界")
            start = len(out)-distance
            pattern = out[start:start+min(count, distance)]
            out.extend((pattern*((count+distance-1)//distance))[:count])
        if len(out) > size:
            raise Invalid("LZF 字面量越界")
    if len(out) != size:
        raise Invalid("LZF 声明长度不符")
    return bytes(out)


_RDB_TYPES = {0: "string", 1: "list", 2: "set", 3: "zset", 4: "hash", 5: "zset",
              10: "list", 11: "set", 12: "zset", 13: "hash", 14: "list",
              16: "hash", 17: "zset", 18: "list", 20: "set"}


class Rdb(Cursor):
    def __init__(self, raw, check):
        super().__init__(raw)
        self.check, self.left = check, 8*MIB

    def length(self, first=None):
        first = self.byte() if first is None else first
        if first < 64:
            return first
        if first < 128:
            return ((first & 63) << 8) | self.byte()
        if first in (128, 129):
            return self.number(4 if first == 128 else 8, "big")
        raise Invalid("RDB 长度编码无效")

    def string(self):
        first = self.byte()
        if 192 <= first <= 194:
            width = 1 << (first-192)
            return str(self.number(width, signed=True)).encode(), f"int{8*width}"
        compressed = first == 195
        length = self.length() if compressed else self.length(first)
        size = self.length() if compressed else length
        if size > MIB or size > self.left or length > MIB:
            raise Budget("RDB 字符串或累计展开量超限")
        self.left -= size
        body = self.take(length)
        return (_lzf(body, size, self.check), "lzf") if compressed else (body, "raw")

    def value(self):
        return _text(self.string()[0])

    def score(self, code):
        if code == 5:
            return repr(struct.unpack("<d", self.take(8))[0])
        length = self.byte()
        if length > 252:
            return {253: "nan", 254: "+inf", 255: "-inf"}[length]
        raw = self.take(length)
        if not re.fullmatch(rb"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?", raw):
            raise Invalid("RDB 有序集合分数无效")
        return raw.decode()

    def object(self, code):
        if code == 0:
            value, encoding = self.string()
            return dict(value=_text(value), encoding=encoding, count=1)
        if code >= 10:
            return self.packed(code)
        count = self.length()
        if count > MAX_ITEMS:
            raise Budget("RDB 集合条数超限")
        items = []
        for i in range(count):
            if not i % 256:
                self.check()
            value = self.value()
            if code == 4:
                value = dict(field=value, value=self.value())
            elif code in (3, 5):
                value = dict(member=value, score=self.score(code))
            items.append(value)
        return dict(count=count, entries=items)

    def packed(self, code):
        count = self.length() if code in (14, 18) else 1
        if count > MAX_ITEMS:
            raise Budget("RDB quicklist 节点数超限")
        items = []
        for _ in range(count):
            self.check()
            container = self.length() if code == 18 else 2
            block, _ = self.string()
            if container == 1:
                items.append(_text(block))
            elif container != 2:
                raise Invalid("quicklist 容器标记未知")
            elif code == 11:
                src = Cursor(block)
                width, n = src.number(4), src.number(4)
                if width not in (2, 4, 8) or n > MAX_ITEMS or len(block) != 8+n*width:
                    raise Invalid("intset 宽度或长度不符")
                items.extend(str(src.number(width, signed=True)) for _ in range(n))
            else:
                items.extend(_packed_entries(block, code >= 16, self.check))
            if len(items) > MAX_ITEMS:
                raise Budget("RDB 紧凑集合条数超限")
        if code in (12, 13, 16, 17):
            if len(items) % 2:
                raise Invalid("RDB 键值对未闭合")
            items = [dict(field=k, value=v) if code in (13, 16) else dict(member=k, score=v)
                     for k, v in zip(items[::2], items[1::2], strict=True)]
        return dict(count=len(items), entries=items, encoding={
            10: "ziplist", 11: "intset", 12: "ziplist", 13: "ziplist", 14: "quicklist",
            16: "listpack", 17: "listpack", 18: "quicklist2", 20: "listpack"}[code])


def _pack_item(src, code):
    if code < 128:
        return str(code)
    if code < 192:
        return _text(src.take(code & 63))
    if code < 224:
        value = ((code & 31) << 8) | src.byte()
        return str(value-8192 if value & 4096 else value)
    if code < 240:
        return _text(src.take(((code & 15) << 8) | src.byte()))
    if code == 240:
        return _text(src.take(src.number(4)))
    if code <= 244:
        return str(src.number((2, 3, 4, 8)[code-241], signed=True))
    raise Invalid("listpack 编码无效")


def _zip_item(src, code):
    if code < 64:
        return _text(src.take(code))
    if code < 128:
        return _text(src.take(((code & 63) << 8) | src.byte()))
    if code == 128:
        return _text(src.take(src.number(4, "big")))
    if 241 <= code <= 253:
        return str(code-241)
    width = {192: 2, 208: 4, 224: 8, 240: 3, 254: 1}.get(code)
    if not width:
        raise Invalid("ziplist 编码无效")
    return str(src.number(width, signed=True))


def _packed_entries(block, listpack, check):
    src = Cursor(block)
    if src.number(4) != len(block):
        raise Invalid("紧凑集合长度不符")
    tail = None if listpack else src.number(4)
    count, previous, total = src.number(2), 0, 0
    last = src.pos
    while src.pos < len(block)-1:
        if total >= MAX_ITEMS:
            raise Budget("紧凑集合条数超限")
        if not total % 256:
            check()
        last = src.pos
        code = src.byte()
        if listpack:
            value = _pack_item(src, code)
            size = src.pos-last
            width = 1 if size <= 127 else 2 if size < 16383 else 3
            expected = bytes(((size >> (7*i)) & 127) | (0 if i == width-1 else 128)
                             for i in reversed(range(width)))
            if src.take(width) != expected:
                raise Invalid("listpack 反向长度不符")
        else:
            if (src.number(4) if code == 254 else code) != previous:
                raise Invalid("ziplist 前项长度不符")
            value = _zip_item(src, src.byte())
        previous = src.pos-last
        total += 1
        yield value
    if src.take(1) != b"\xff" or count not in (65535, total) or tail not in (None, last):
        raise Invalid("紧凑集合结束符、末项位置或数量不符")


def _rdb_tail(src, report, hybrid):
    raw, at = src.raw, src.pos
    trailer = raw[at:at+8]
    length = len(trailer) if hybrid else report.size-at
    report.summary.update(eof_offset=at-1, crc64_hex=trailer.hex(), trailer_length=length,
                          trailer_length_valid=length == 8)
    if length != 8 or len(trailer) != 8:
        raise Invalid("RDB 结束符后 CRC64 长度不符")
    expected = int.from_bytes(trailer, "little")
    if expected and redis_crc64(memoryview(raw)[:at], src.check) != expected:
        report.summary["checksum_status"] = "mismatch"
        raise Invalid("RDB CRC64 不匹配")
    report.summary.update(checksum_status="verified" if expected else "disabled", rdb_bytes=at+8)
    return at+8


def _rdb(raw, report, hybrid):
    src = Rdb(raw, report.check)
    counts, pending = Counter(), {}
    db = offset = 0
    try:
        header = src.take(9)
        if not re.fullmatch(rb"REDIS[0-9]{4}", header) or not 5 <= int(header[5:]) <= 12:
            raise Invalid("RDB 标志或版本不支持")
        report.summary.update(version=header[5:].decode(), databases=[])
        for _ in range(MAX_ROWS*4):
            report.check()
            offset = src.pos
            code = src.byte()
            if pending and code >= 250:
                raise Invalid("RDB 键元数据缺少对应键")
            if code == 255:
                return _rdb_tail(src, report, hybrid)
            if code == 254:
                db = src.length()
                report.add("redis_select", {"db": db}, offset)
                if db not in report.summary["databases"]:
                    report.summary["databases"].append(db)
            elif code == 251:
                report.add("redis_resize", dict(db=db, keys=src.length(), expires=src.length()), offset)
            elif code == 250:
                report.add("redis_aux", dict(key=src.value(), value=src.value()), offset)
            elif code in (253, 252):
                if "expires_raw" in pending:
                    raise Invalid("RDB 重复过期时间")
                ms = code == 252
                expiry = src.number(8 if ms else 4, signed=True)
                pending.update(expires_raw=expiry, expires_offset=offset+1,
                               **source_clock(expiry, "unix_ms" if ms else "unix", "expires_"))
            elif code in (248, 249):
                pending["idle" if code == 248 else "frequency"] = src.length() if code == 248 else src.byte()
            elif code in _RDB_TYPES:
                key = src.value()
                payload = src.object(code)
                name = _RDB_TYPES[code]
                data = dict(db=db, key=key, type=name, type_code=code, end_offset=src.pos, **pending, **payload)
                report.add("redis_key", data, offset)
                counts[name] += 1
                pending = {}
            else:
                raise Budget(f"未支持的 RDB 类型或操作码 0x{code:02x}，停止于记录起点")
        raise Budget("RDB 操作码数量超限")
    except Invalid as exc:
        report.issue(offset, exc, field_offset=src.pos)
        report.summary["next_offset"] = offset
        if isinstance(exc, Budget) or len(raw) < report.size and src.pos >= len(raw)-8:
            report.summary["checksum_status"] = "unverified_prefix"
            for kind, data, *_ in report.rows:
                data["unverified_prefix"] = True
        else:
            # A damaged trailer does not authenticate any key or its expiry.
            report.summary["quarantined_keys"] = sum(counts.values())
            report.rows.clear()
    finally:
        report.summary.update(parsed_keys=sum(counts.values()), types=dict(counts))


def _resp_number(src, marker):
    if src.byte() != marker:
        raise Invalid("RESP 类型标记无效")
    end = src.raw.find(b"\r\n", src.pos, src.pos+13)
    if end < 0 or not re.fullmatch(rb"[0-9]{1,10}", src.raw[src.pos:end]):
        raise Invalid("RESP 长度行无效")
    value = int(src.raw[src.pos:end])
    src.pos = end+2
    return value


def _resp(src):
    count = _resp_number(src, 42)
    if not 1 <= count <= 1024:
        raise Invalid("RESP 参数数量超限")
    args, ranges = [], []
    start = src.pos
    for _ in range(count):
        size = _resp_number(src, 36)
        if size > MIB or src.pos+size-start > 2*MIB:
            raise Budget("RESP 单条或参数长度超限")
        ranges.append([src.pos, src.pos+size])
        args.append(src.take(size))
        if src.take(2) != b"\r\n":
            raise Invalid("RESP 参数结束符缺失")
    if not re.fullmatch(rb"[a-zA-Z0-9_:.|-]{1,128}", args[0]):
        raise Invalid("RESP 命令名无效")
    return args, ranges


_WRITES = {"SET", "SETNX", "SETEX", "PSETEX", "GETSET", "APPEND", "LPUSH", "RPUSH",
           "SADD", "ZADD", "HSET", "HMSET", "HSETNX", "INCR", "INCRBY", "DECR", "DECRBY"}
_DELETES = {"DEL", "UNLINK", "HDEL", "SREM", "ZREM"}


def _command(args, ranges, db):
    command = args[0].decode().upper()
    argv = [_text(arg) for arg in args]
    data = dict(command=command, argv=argv, argument_ranges=ranges, db=db)
    marks = []
    if command == "CONFIG" and len(args) >= 4 and args[1].upper() == b"SET":
        for key in args[2:-1:2]:
            if key.lower() in (b"dir", b"dbfilename"):
                marks.append("config_set_"+key.decode().lower())
    if command in ("SLAVEOF", "REPLICAOF"):
        marks.append("replication_change")
    if command == "MODULE" and len(args) >= 3 and args[1].upper() in (b"LOAD", b"LOADEX"):
        marks.append("module_load")
    if command in _WRITES and len(argv) >= 2:
        data.update(operation="write", key=argv[1])
        if command in ("SET", "SETNX", "GETSET", "APPEND") and len(argv) >= 3:
            data["value"] = argv[2]
        elif command in ("PSETEX", "SETEX") and len(argv) >= 4:
            data["value"] = argv[3]
        else:
            data["values"] = argv[2:]
    elif command in ("MSET", "MSETNX") and len(argv) >= 3 and len(argv) % 2:
        data.update(operation="write", pairs=list(zip(argv[1::2], argv[2::2], strict=True)))
    elif command in _DELETES and len(argv) >= 2:
        data.update(operation="delete", key=argv[1], keys=argv[1:] if command in ("DEL", "UNLINK") else argv[1:2])
    if data.get("operation") == "write" or command == "CONFIG":
        for arg in args[1:]:
            lower = arg.lower()
            if b"authorized_keys" in lower or b"ssh-ed25519 " in lower or b"ssh-rsa " in lower:
                marks.append("authorized_keys")
            if b"/var/spool/cron" in lower or b"/etc/cron" in lower or b"@reboot " in lower:
                marks.append("cron_path_or_schedule")
    data.update(risk_indicators=list(dict.fromkeys(marks)), high_risk=bool(marks))
    return data


def _aof(raw, report, start=0):
    src = Cursor(raw, start)
    line, db = 1+raw.count(b"\n", 0, start), 0
    counts, related, flagged = Counter(), {}, 0
    while src.pos < len(raw):
        report.check()
        offset = src.pos
        try:
            if raw[offset:offset+4] == b"#TS:":
                end = raw.find(b"\r\n", offset, offset+28)
                if end < 0 or not raw[offset+4:end].isdigit():
                    raise Invalid("AOF 时间注解截断")
                src.pos = end+2
                report.add("redis_annotation", dict(timestamp_raw=raw[offset+4:end].decode()), offset, line)
            else:
                args, ranges = _resp(src)
                data = _command(args, ranges, db)
                if data["command"] == "SELECT" and len(args) == 2 and re.fullmatch(rb"[0-9]{1,10}", args[1]):
                    db = data["db"] = int(args[1])
                if data["high_risk"]:
                    data["prior_config_offsets"] = sorted(related.values())
                    for tag in data["risk_indicators"]:
                        if tag.startswith("config_set_"):
                            related[tag] = offset
                report.add("redis_command", dict(data, end_offset=src.pos), offset, line)
                counts[data["command"]] += 1
                flagged += data["high_risk"]
        except Invalid as exc:
            report.issue(offset, exc, line=line, field_offset=src.pos)
            report.summary["next_offset"] = offset
            break
        line += raw.count(b"\n", offset, src.pos)
    report.summary.update(commands=dict(counts), command_count=sum(counts.values()), high_risk_count=flagged)


# MySQL binary logs, v4. Table IDs are scoped to the statement that established the map.
_BIN_HEADER = struct.Struct("<IBIIIH")
_ROWS = {23: "WRITE", 24: "UPDATE", 25: "DELETE", 30: "WRITE", 31: "UPDATE", 32: "DELETE"}
_EVENTS = {2: "QUERY_EVENT", 4: "ROTATE_EVENT", 15: "FORMAT_DESCRIPTION_EVENT",
           16: "XID_EVENT", 19: "TABLE_MAP_EVENT",
           **{n: f"{op}_ROWS_EVENT_V{1 if n < 30 else 2}" for n, op in _ROWS.items()}}


def _lenenc(src):
    code = src.byte()
    if code < 251:
        return code
    if code in (252, 253, 254):
        return src.number({252: 2, 253: 3, 254: 8}[code])
    raise Invalid("Binlog 长度编码无效")


def _name(src, length):
    body = src.take(length)
    if src.byte() or b"\0" in body:
        raise Invalid("Binlog 名称结束符无效")
    return _text(body)


def _check_sum(event, *, format_event=False):
    if len(event) < 23:
        raise Invalid("Binlog 校验字段截断")
    body = event[:-4]
    if format_event and body[17] & 1:
        # LOG_EVENT_BINLOG_IN_USE_F may be cleared after the FDE was written.
        body = body[:17]+bytes([body[17] & 254])+body[18:]
    if zlib.crc32(body) != int.from_bytes(event[-4:], "little"):
        raise Invalid("Binlog 事件 CRC32 不匹配")


def _format_event(event):
    src = Cursor(event, 19)
    version = src.number(2)
    server = src.take(50).split(b"\0", 1)[0]
    created, width = src.number(4), src.byte()
    if version != 4 or width != 19:
        raise Invalid("非 v4 Binlog 或通用头宽度不支持")
    rest = src.rest()
    marker = re.match(rb"([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})", server)
    checksum = None
    if marker and tuple(map(int, marker.groups())) >= (5, 6, 1):
        if len(rest) < 5 or rest[-5] not in (0, 1):
            raise Invalid("Binlog 校验算法字段缺失或不支持")
        checksum = rest[-5]
        rest = rest[:-5]
        if checksum or event[-4:] != bytes(4):
            _check_sum(event, format_event=True)
    if len(rest) > 255:
        raise Invalid("Binlog 事件类型表过长")
    return dict(binlog_version=version, server_version=_text(server), created=created,
                header_length=width, post_header_lengths=list(rest), checksum_algorithm=checksum,
                checksum={None: "unspecified", 0: "off", 1: "CRC32"}[checksum])


def _column_count(src):
    count = _lenenc(src)
    if not 1 <= count <= 4096:
        raise Invalid("Binlog 列数无效或超限")
    return count


def _query(src, offset):
    thread, duration, n, error, status_length = struct.unpack("<IIBHH", src.take(13))
    status = src.take(status_length)
    schema = _name(src, n)
    sql_offset = offset+19+src.pos
    if src.pos == len(src.raw):
        raise Invalid("QUERY_EVENT 缺少 SQL")
    return dict(schema=schema, thread_id=thread, execution_seconds=duration, error_code=error,
                status_vars_hex=status.hex(), sql_offset=sql_offset, sql=_text(src.rest()))


def _table_map(src):
    table_id, flags = src.number(6), src.number(2)
    schema, table = _name(src, src.byte()), _name(src, src.byte())
    count = _column_count(src)
    columns = src.take(count)
    metadata = src.take(_lenenc(src))
    nullable = src.take((count+7)//8)
    return dict(table_id=table_id, flags=flags, schema=schema, table=table, column_count=count,
                column_types=list(columns), column_metadata_hex=metadata.hex(),
                null_bitmap_hex=nullable.hex(), optional_metadata_hex=src.rest().hex())


def _row_event(src, event_type, offset, maps):
    table_id, flags = src.number(6), src.number(2)
    version = 2 if event_type >= 30 else 1
    extra = src.take(src.number(2)-2) if version == 2 else b""
    count = _column_count(src)
    width = (count+7)//8
    bitmaps = [src.take(width) for _ in range(2 if _ROWS[event_type] == "UPDATE" else 1)]
    if any(int.from_bytes(mask, "little") >> count or not any(mask) for mask in bitmaps):
        raise Invalid("行事件列位图无效")
    remaining = len(src.raw)-src.pos
    if remaining < sum((int.from_bytes(m, "little").bit_count()+7)//8 for m in bitmaps):
        raise Invalid("行事件缺少行映像")
    result = dict(table_id=table_id, flags=flags, version=version, operation=_ROWS[event_type],
                  column_count=count, columns_present_hex=[b.hex() for b in bitmaps], extra_hex=extra.hex(),
                  rows_offset=offset+19+src.pos, rows_bytes=remaining, linked=False)
    if mapping := maps.get(table_id):
        if count != mapping["column_count"]:
            raise Invalid("行事件与 TABLE_MAP 列数不一致")
        result.update(mapping, linked=True)
    return result


def _binlog(stream, report):
    if stream.read(4) != b"\xfebin":
        raise Invalid("MySQL Binlog 文件标志无效")
    counts, rows, maps = Counter(), Counter(), {}
    offset, checksum, examined = 4, None, 0
    while offset < report.size:
        report.check()
        if examined >= MAX_ITEMS or offset+19 > STREAM_LIMIT:
            report.issue(offset, "Binlog 扫描预算已用完")
            break
        examined += 1
        header = stream.read(19)
        if len(header) != 19:
            report.issue(offset, "Binlog 通用事件头截断")
            break
        when, code, server, size, next_pos, flags = _BIN_HEADER.unpack(header)
        end = offset+size
        if size < 19 or end > report.size or not code:
            report.issue(offset, "Binlog 事件头或长度越界", event_size=size)
            break
        if size > 4*MIB or end > STREAM_LIMIT:
            report.issue(offset, "Binlog 事件或字节预算超限", event_size=size)
            break
        event = header+stream.read(size-19)
        tag = _EVENTS.get(code, f"event_{code}")
        if next_pos and next_pos != end and not flags & 0x20:
            report.issue(offset, "声明下一位置与物理边界不同", next_position=next_pos, end_offset=end)
        info = dict(event_type=tag, event_code=code, event_size=size, server_id=server,
                    next_position=next_pos, header_flags=flags, timestamp=when)
        if when:
            info.update(source_clock(when, "unix"))
        try:
            if len(event) != size:
                raise Invalid("Binlog 事件体截断")
            if code == 15:
                maps.clear()
                desc = _format_event(event)
                checksum = desc["checksum_algorithm"]
                report.summary.update(checksum=desc["checksum"], server_version=desc["server_version"])
                report.add("mysql_format", dict(info, **desc), offset)
            else:
                if checksum:
                    _check_sum(event)
                src = Cursor(event[19:-4] if checksum else event[19:])
                info["crc32_verified"] = bool(checksum)
                if code == 2:
                    maps.clear()
                    report.add("mysql_query", dict(info, **_query(src, offset)), offset)
                elif code == 19:
                    table = _table_map(src)
                    report.add("mysql_table_map", dict(info, **table), offset)
                    maps[table["table_id"]] = dict(schema=table["schema"], table=table["table"],
                                                   column_count=table["column_count"], map_offset=offset)
                elif code in _ROWS:
                    row = _row_event(src, code, offset, maps)
                    report.add("mysql_rows", dict(info, **row), offset)
                    rows[row["operation"]] += 1
                    if not row["linked"]:
                        report.issue(offset, "行事件缺少本语句的 TABLE_MAP", table_id=row["table_id"])
                    if row["flags"] & 1:
                        maps.clear()
                elif code == 16:
                    maps.clear()
                    if len(src.raw) != 8:
                        raise Invalid("XID_EVENT 长度不符")
                    report.add("mysql_xid", dict(info, xid=str(src.number(8))), offset)
                elif code == 4:
                    maps.clear()
        except Invalid as exc:
            maps.clear()
            report.issue(offset, exc, event_type=tag)
            if isinstance(exc, Budget) or code == 15:
                break
        else:
            counts[tag] += 1
        offset = end
    report.summary.update(events=dict(counts), event_count=sum(counts.values()), row_events=dict(rows),
                          headers_examined=examined)
    if offset < report.size:
        report.summary["next_offset"] = offset


def _be(page, at, size=2):
    return int.from_bytes(page[at:at+size], "big")


def _page_width(head):
    # FSP_SPACE_FLAGS is relative to FIL_PAGE_DATA, and is only valid on an FSP_HDR.
    if _be(head, 24) != 8:
        return 16384, False
    flags = _be(head, 54, 4)
    size, compressed = (flags >> 6) & 15, (flags >> 1) & 15
    if size not in (0, 3, 4, 5, 6, 7) or compressed > 5:
        raise Invalid("InnoDB 页宽声明无效")
    width = 512 << (size or 5)
    if compressed and (512 << compressed) > width:
        raise Invalid("InnoDB 压缩页宽大于逻辑页宽")
    return (512 << compressed, True) if compressed else (width, False)


def _record_chains(page):
    slots, top, heap, free = struct.unpack_from(">4H", page, 38)
    compact, count = bool(heap & 0x8000), _be(page, 54)
    low, high, header = (99, 112, 5) if compact else (101, 116, 6)
    minimum = high+(8 if compact else 9)
    if not minimum <= top <= len(page)-8-2*slots or not count+2 <= (heap & 32767) <= len(page)//header:
        raise Invalid("InnoDB 页堆顶、目录或记录数越界")
    if page[low:low+7] != b"infimum" or page[high:high+8] != b"supremum" or _be(page, high-2):
        raise Invalid("InnoDB 系统记录损坏")

    def follow(pos):
        link = _be(page, pos-2)
        return (pos+link) & 65535 if compact and link else link

    seen = set()

    def walk(pos, stop):
        chain = []
        while pos != stop:
            if not minimum+header <= pos < top or pos in seen or len(seen) >= (heap & 32767)-2:
                raise Invalid("InnoDB 记录链越界、重叠或成环")
            if compact and (page[pos-3] & 7) not in (0, 1):
                raise Invalid("InnoDB 记录类型与位置不符")
            seen.add(pos)
            chain.append(pos)
            pos = follow(pos)
        return chain

    records = walk(follow(low), high)
    if len(records) != count:
        raise Invalid("InnoDB 记录链与 PAGE_N_RECS 不符")
    unused = walk(free, 0)
    positions = sorted(seen)
    if any(b-a < header+1 for a, b in zip(positions, positions[1:])):
        raise Invalid("InnoDB 记录头重叠")
    deleted = [pos for pos in records if page[pos-header] & 32]
    return records, deleted, unused


class InnoDB:
    def __init__(self, stream, report):
        self.stream, self.report = stream, report
        self.width, self.compressed = _page_width(stream.read(64))
        self.expand_left, self.blob_left, self.attempts = 8*MIB, 16*MIB, 1024
        self.stats = report.summary
        self.stats.update(page_size=self.width, compressed_pages=self.compressed, scanned_pages=0,
                          active_records=0, delete_marked=0, sdi_objects=0, free_candidates=0)

    def page(self, no):
        offset = self.width*no
        if offset+self.width > self.report.size:
            raise Invalid("InnoDB 页序号越界")
        self.stream.seek(offset)
        page = self.stream.read(self.width)
        if len(page) != self.width:
            raise Invalid("InnoDB 页被截断")
        return page

    def blob(self, ref, expected, space):
        # Uncompressed tablespaces use a chain of FIL_PAGE_SDI_BLOB pages.
        space_id, no, start, length = struct.unpack(">IIIQ", ref)
        if space != space_id or start != 38 or (length & ((1 << 62)-1)) != expected:
            raise Invalid("SDI 外部引用与表空间或长度不符")
        seen, content, ranges = set(), bytearray(), []
        while no != 0xffffffff:
            self.report.check()
            if no in seen or len(seen) >= 512 or self.blob_left < self.width:
                raise Invalid("SDI 溢出页链循环或超限")
            self.blob_left -= self.width
            seen.add(no)
            block = self.page(no)
            if _be(block, 24) != 18 or _be(block, 4, 4) != no or _be(block, 34, 4) != space:
                raise Invalid("SDI 溢出页标识不符")
            size, following = struct.unpack_from(">II", block, 38)
            if not 0 < size <= self.width-54 or len(content)+size > expected:
                raise Invalid("SDI 溢出片段范围无效")
            ranges.append([no*self.width+46, no*self.width+46+size])
            content.extend(block[46:46+size])
            no = following
        if len(content) != expected:
            raise Invalid("SDI 溢出链长度不符")
        return content, ranges

    def decode(self, raw, declared=None):
        self.attempts -= 1
        if self.attempts < 0 or self.expand_left <= 0:
            raise Budget("SDI 探测或展开预算用完")
        maximum = min(self.expand_left, 2*MIB, 200*len(raw))
        if declared is not None and not 0 < declared <= maximum:
            raise Invalid("SDI 声明展开量或压缩比超限")
        codec = zlib.decompressobj()
        try:
            body = codec.decompress(raw, (declared or maximum)+1)
        except zlib.error as exc:
            raise Invalid("SDI zlib 流异常") from exc
        self.expand_left -= len(body)
        used = len(raw)-len(codec.unused_data)
        if not codec.eof or len(body) > 200*used or len(body) > maximum:
            raise Invalid("SDI 压缩流截断或超限")
        if declared is not None and (len(body) != declared or used != len(raw)):
            raise Invalid("SDI 记录与 zlib 长度不符")
        try:
            doc = json_value(body)
        except (ValueError, RecursionError) as exc:
            raise Invalid("SDI 字典 JSON 无效") from exc
        if not isinstance(doc, dict):
            raise Invalid("缺少 SDI 字典对象")
        obj = doc.get("dd_object", doc)
        if not isinstance(obj, dict) or not isinstance(obj.get("name"), str):
            raise Invalid("缺少 SDI 名称")
        if not isinstance(doc.get("dd_object_type"), str) and not isinstance(obj.get("columns"), list):
            raise Invalid("未识别 SDI 字典类型")
        data = dict(object_type=doc.get("dd_object_type", "Table"), name=obj["name"],
                    schema=obj.get("schema_ref"), compressed_length=used, uncompressed_length=len(body))
        if data["object_type"] == "Table":
            if not isinstance(obj.get("columns"), list) or not isinstance(obj.get("indexes", []), list):
                raise Invalid("SDI 列或索引定义无效")
            data.update(table=obj["name"], columns=obj["columns"], indexes=obj.get("indexes", []))
        return data

    def dictionary(self, page, base, pos, boundary):
        data_at = pos+33
        if data_at > boundary:
            raise Invalid("SDI 记录头截断")
        length, size = struct.unpack_from(">II", page, pos+25)
        field = page[pos-6]
        stored = ((field & 63) << 8) + page[pos-7] if field & 128 else field
        if not 0 < size <= 2*MIB or not stored or data_at+stored > boundary:
            raise Invalid("SDI 压缩字段越界")
        external = field & 192 == 192
        local = stored-20 if external else stored
        if local < 0 or local > size or not external and local != size:
            raise Invalid("SDI 压缩字段长度与记录不符")
        raw = page[data_at:data_at+local]
        ranges = [[base+data_at, base+data_at+local]] if local else []
        if external:
            ref = page[data_at+local:data_at+stored]
            more, locations = self.blob(ref, size-local, _be(page, 34, 4))
            raw += more
            ranges.extend(locations)
        info = self.decode(raw, length)
        info.update(page=base//self.width, record_offset=base+pos, byte_ranges=ranges, source="record",
                    sdi_type=_be(page, pos, 4), sdi_id=str(_be(page, pos+4, 8)))
        self.report.add("innodb_sdi", info, ranges[0][0])
        self.stats["sdi_objects"] += 1

    def residual(self, page, base):
        # A valid zlib document outside a usable record chain is only a candidate.
        for i, match in enumerate(re.finditer(rb"\x78[\x01\x5e\x9c\xda]", page[38:-8])):
            if i >= 32:
                self.report.issue(base, "SDI 残留探测达到单页上限")
                break
            pos = match.start()+38
            try:
                info = self.decode(page[pos:-8])
            except Budget:
                raise
            except Invalid:
                continue
            info.update(page=base//self.width, source="residual", candidate=True,
                        byte_ranges=[[base+pos, base+pos+info["compressed_length"]]])
            self.report.add("innodb_sdi", info, base+pos)
            self.stats["sdi_objects"] += 1

    def inspect(self, page, kind, number):
        base = number*self.width
        info = dict(page=number, page_no=_be(page, 4, 4), page_type=kind, level=_be(page, 64),
                    page_n_recs=_be(page, 54), page_free=_be(page, 44), index_id=str(_be(page, 66, 8)),
                    compact=bool(page[42] & 128))
        name = "innodb_index_page" if kind == FIL_PAGE_INDEX else "innodb_sdi_page"
        if info["level"] or self.compressed:
            self.report.add(name, dict(info, leaf=not info["level"], chain_verified=False), base)
            if self.compressed:
                self.report.issue(base, "压缩页只统计物理页型")
            return
        try:
            records, deleted, free = _record_chains(page)
        except Invalid as exc:
            self.report.add(name, dict(info, chain_verified=False, partial=True), base)
            self.report.issue(base, exc)
            if kind == FIL_PAGE_SDI:
                self.residual(page, base)
            return
        header_size = 5 if info["compact"] else 6
        info.update(leaf=True, chain_verified=True, active_records=len(records)-len(deleted),
                    delete_marked=len(deleted), delete_offsets=[base+p for p in deleted],
                    delete_mark_offsets=[base+p-header_size for p in deleted],
                    free_offsets=[base+p for p in free])
        self.report.add(name, info, base)
        if kind == FIL_PAGE_INDEX:
            self.stats["active_records"] += info["active_records"]
            self.stats["delete_marked"] += len(deleted)
            self.stats["free_candidates"] += len(free)
        else:
            if not records:
                self.residual(page, base)
                return
            positions = sorted(records+free)
            ends = [x-(7 if page[x-6] & 128 else 6) for x in positions[1:]]+[_be(page, 40)]
            limits = dict(zip(positions, ends, strict=True))
            for pos in sorted(set(records)-set(deleted)):
                self.report.check()
                try:
                    self.dictionary(page, base, pos, limits[pos])
                except Budget:
                    raise
                except Invalid as exc:
                    self.report.issue(base+pos, exc)

    def scan(self):
        types = Counter()
        for number in range(min(self.report.size//self.width, MAX_PAGES)):
            self.report.check()
            page = self.page(number)
            kind = _be(page, 24)
            types[str(kind)] += 1
            self.stats["scanned_pages"] += 1
            if kind in (FIL_PAGE_INDEX, FIL_PAGE_SDI):
                try:
                    self.inspect(page, kind, number)
                except Budget as exc:
                    self.report.issue(number*self.width, exc)
                    self.stats.setdefault("next_offset", number*self.width)
                    break
        self.stats["page_types"] = dict(types)
        _page_tail(self.report, self.width)


def _page_tail(report, width):
    end = report.summary["scanned_pages"]*width
    if end < report.size:
        report.summary.setdefault("next_offset", end)
        report.issue(end, "尾页截断" if report.size-end < width else "剩余页超过预算",
                     unread_bytes=report.size-end)
    elif not report.size:
        report.issue(0, "文件为空")


def _pg_control(stream, report):
    if report.size != HEAP_SIZE:
        raise Invalid("pg_control 物理长度应为 8192 字节")
    raw = stream.read(HEAP_SIZE)
    ident, version, catalog, state, stamp, checkpoint = struct.unpack_from("<QIII4xqQ", raw)
    if version not in (1300, 1700, 1800):
        raise Invalid("未识别的小端 pg_control 版本")
    # 64-bit MAXALIGN=8 layouts. PostgreSQL 18 adds default_char_signedness.
    crc_at = 292 if version == 1800 else 288
    valid = crc32c(raw[:crc_at]) == int.from_bytes(raw[crc_at:crc_at+4], "little")
    report.summary.update(pg_control_version=version, crc32c_valid=valid, crc_offset=crc_at)
    if not valid:
        raise Invalid("pg_control CRC32C 不匹配")
    alignment, marker, block, segment, wal_block, wal_segment = struct.unpack_from("<Id4I", raw, 204)
    if state > 6 or alignment != 8 or marker != 1234567.0 or block not in (1024, 2048, 4096, 8192, 16384, 32768):
        raise Invalid("pg_control 状态或平台声明不支持")
    report.summary.update(system_identifier=str(ident), catalog_version_no=catalog, state=state,
                          checkpoint_lsn=f"{checkpoint >> 32:X}/{checkpoint & 0xffffffff:X}",
                          updated_raw=stamp, block_size=block, relseg_size=segment, wal_block_size=wal_block,
                          wal_segment_size=wal_segment, data_checksum_version=struct.unpack_from("<I", raw, 252)[0],
                          **source_clock(stamp, "unix", "updated_"))


def _pg_text(raw, base):
    """Schema-free candidate spans, not an assertion about an attribute's SQL type."""
    results = []
    # Strip a verifiable, length-delimited single varlena value if one fills this body.
    if raw and raw[0] & 1 and raw[0] >> 1 == len(raw):
        raw, base = raw[1:], base+1
    elif len(raw) >= 4 and int.from_bytes(raw[:4], "little") == len(raw)*4:
        raw, base = raw[4:], base+4
    for match in re.finditer(rb"[\x20-\x7e\x80-\xff]{2,}", raw):
        text = match[0].decode("utf8", "surrogateescape")
        position = base+match.start()
        for part in re.finditer(r"[^\udc80-\udcff]+|[\udc80-\udcff]+", text):
            length = len(part[0].encode("utf8", "surrogateescape"))
            if length >= 2 and part[0].isprintable():
                results.append(dict(text=part[0], byte_range=[position, position+length]))
                if len(results) == 32:
                    return results
            position += length
    return results


def _pg_tuple(page, base, pos, length):
    if length < 23:
        raise Invalid("Heap 元组固定头被截断")
    xmin, xmax, cid, high, low, index, mask2, mask, header = struct.unpack_from("<III5HB", page, pos)
    attributes = mask2 & 2047
    minimum = 23 + ((attributes+7)//8 if mask & 1 else 0) + (4 if mask & 8 else 0)
    if not minimum <= header <= length or header % 8 or attributes > 1600:
        raise Invalid("Heap 元组 t_hoff 或空位图越界")
    locked = bool(mask & 0x80) or (mask & 0x1050) == 0x40
    candidate = bool(xmin and xmax and not locked and not mask & 0x0800)
    return dict(t_xmin=xmin, t_xmax=xmax, t_cid=cid, t_ctid=[(high << 16) | low, index],
                t_infomask=mask, t_infomask2=mask2, t_hoff=header,
                xmax_lock_only=locked, xmax_invalid=bool(mask & 0x0800), xmax_multi=bool(mask & 0x1000),
                deleted_or_old_candidate=candidate, visibility_known=False,
                text_candidates=_pg_text(page[pos+header:pos+length], base+pos+header))


def _heap_page(page, number, report):
    base = number*HEAP_SIZE
    checksum, flags, lower, upper, special, layout, prune = struct.unpack_from("<6HI", page, 8)
    if (layout != HEAP_SIZE+4 or flags & ~7 or special != HEAP_SIZE or
            not 24 <= lower <= upper <= special or lower % 4 or upper % 8):
        raise Invalid("Heap 页版本、页界或指针数组无效")
    slots = []
    for at in range(24, lower, 4):
        word = int.from_bytes(page[at:at+4], "little")
        slots.append((word & 32767, (word >> 15) & 3, word >> 17))
    states = ("unused", "normal", "redirect", "dead")
    counts = Counter(states[tag] for _, tag, _ in slots)
    info = dict(page=number, pd_lower=lower, pd_upper=upper, pd_special=special, pd_prune_xid=prune,
                pd_pagesize_version=layout, pd_checksum=checksum, pd_flags=flags, pointers=dict(counts))
    report.add("postgres_heap_page", info, base)
    used = bytearray(HEAP_SIZE)
    for i, (pos, tag, length) in enumerate(slots, 1):
        report.check()
        at = base+24+4*(i-1)
        data = dict(page=number, item=i, pointer_offset=at, lp_off=pos, lp_len=length,
                    lp_flags=tag, state=states[tag])
        if tag == 2:
            if length or not 1 <= pos <= len(slots) or slots[pos-1][1] != 1:
                report.issue(at, "Heap 重定向目标无效", item=i)
                continue
            data["redirect_to"] = pos
        elif tag in (0, 3) and not length:
            if pos:
                report.issue(at, "无存储行指针偏移非零", item=i)
                continue
        elif tag in (1, 3) and length and upper <= pos and pos+length <= special and pos % 8 == 0:
            if any(used[pos:pos+length]):
                report.issue(at, "Heap 元组重叠", item=i)
                continue
            used[pos:pos+length] = b"\1"*length
            try:
                data.update(_pg_tuple(page, base, pos, length))
            except Invalid as exc:
                report.issue(at, exc, item=i)
                continue
            data["tuple_offset"] = base+pos
        else:
            report.issue(at, "Heap 行指针或元组范围无效", item=i)
            continue
        if tag:
            report.add("postgres_tuple" if length else "postgres_pointer", data, data.get("tuple_offset", at))
            if data.get("deleted_or_old_candidate"):
                report.summary["old_version_candidates"] += 1
    return counts


def _heap(stream, report):
    counts = Counter()
    report.summary.update(page_size=HEAP_SIZE, scanned_pages=0, old_version_candidates=0)
    for number in range(min(report.size//HEAP_SIZE, MAX_PAGES)):
        report.check()
        page = stream.read(HEAP_SIZE)
        if len(page) != HEAP_SIZE:
            break
        try:
            if any(page):
                counts.update(_heap_page(page, number, report))
            else:
                counts["zero_pages"] += 1
        except Budget as exc:
            report.issue(number*HEAP_SIZE, exc)
            break
        except Invalid as exc:
            report.issue(number*HEAP_SIZE, exc)
        report.summary["scanned_pages"] += 1
    report.summary["pointers"] = dict(counts)
    _page_tail(report, HEAP_SIZE)


def identify(name, head, relative, size):
    name = name.lower()
    if head.startswith(b"\xfebin"):
        return "mysql_binlog"
    if (re.match(rb"REDIS[0-9]{4}", head) or name == "dump.rdb"
            or name.endswith((".rdb", ".aof")) and head.startswith(b"REDIS")):
        return "redis_rdb"
    if name.endswith(".aof"):
        return "redis_aof"
    if name.endswith(".ibd"):
        return "innodb_tablespace"
    if name == "pg_control":
        return "postgres_control"
    if name.endswith((".heap", ".pgheap")):
        return "postgres_heap"
    if size >= HEAP_SIZE:
        if (re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", name)
                and re.search(r"(?:^|/)(?:base/[0-9]+|global)/", relative)):
            return "postgres_heap"
        for at in range(0, min(len(head), HEAP_SIZE*8)-23, HEAP_SIZE):
            if head[at+16:at+20] == b"\x00\x20\x04\x20":
                return "postgres_heap"


def parse(stream, kind, size, check, *, hybrid=False):
    report = Report(kind, size, check)
    try:
        if kind in ("redis_rdb", "redis_aof"):
            raw = stream.read(min(size, STREAM_LIMIT))
            if kind == "redis_rdb":
                end = _rdb(raw, report, hybrid)
                if hybrid and end and end < len(raw):
                    report.summary["aof_offset"] = end
                    _aof(raw, report, end)
            else:
                _aof(raw, report)
            if len(raw) < size:
                report.summary.setdefault("next_offset", len(raw))
                report.issue(len(raw), "Redis 输入超过读取预算")
        elif kind == "mysql_binlog":
            _binlog(stream, report)
        elif kind == "innodb_tablespace":
            InnoDB(stream, report).scan()
        elif kind == "postgres_control":
            _pg_control(stream, report)
        elif kind == "postgres_heap":
            _heap(stream, report)
        else:
            raise Invalid("未识别的数据库格式")
    except Invalid as exc:
        report.issue(0, exc)
    return report


def analyze(ctx):
    node = ctx.node
    kind = identify(node["name"], ctx.head, node["relative"], node["size"])
    if not kind:
        return False
    with verified_stream(ctx.ws, node, ctx.check) as stream:
        report = parse(stream, kind, node["size"], ctx.check, hybrid=node["name"].lower().endswith(".aof"))
    ctx.add("server", kind, report.summary)
    for label, data, offset, line in report.rows:
        ctx.add("server", label, data, offset=offset, line=line)
    return True
