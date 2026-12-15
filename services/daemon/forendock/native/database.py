"""Read-only SQLite with fail-closed authorization and integer minor-unit arithmetic."""
from __future__ import annotations

import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from ..protocol import Fault, encode, page, result
from ..workspace import fingerprint, key, now
from .media import protected_name

FUNCTIONS = frozenset("""
abs coalesce count date datetime dense_rank ifnull instr length lower max min nullif rank
round row_number strftime substr substring sum time trim typeof unixepoch upper fd_money
""".split())
AGGREGATES = frozenset({"count", "sum", "min", "max", "fd_money"})
REDACT = re.compile(r"(?i)(?:^|_)(?:pwd|pass|hash|salt|credential|auth|session|private)(?:_|$)")
METRICS = re.compile(r"(?i)(?:(?:file|image|artifact|content|source|block|document)_hash|hash_algorithm"
                     r"|session_(?:count|duration|start|end|stats)|auth_method|private_mode)")
MAX_TABLES = 8192
IDENTIFIER_BYTES = 1024


def private(value):
    return protected_name(value) or (REDACT.search(value) and not METRICS.fullmatch(value))


def quote_name(name):
    if (not isinstance(name, str) or not name or len(encode(name)) > IDENTIFIER_BYTES
            or "\0" in name or private(name)):
        raise Fault("表名或字段无效")
    return '"' + name.replace('"', '""') + '"'


def minor_units(value, unit="yuan"):
    if unit not in ("yuan", "cents"):
        raise Fault("金额单位应为 yuan 或 cents")
    if type(value) not in (str, int):
        raise Fault("金额须为整数或十进制文本，不能使用空值或浮点数")
    text = str(value).strip()
    match = re.fullmatch(r"([+-]?)([0-9]{1,26})(?:\.([0-9]{1,2}))?", text)
    if not match or (unit == "cents" and match[3]):
        raise Fault("金额格式错误，请核对小数位与单位")
    cents = int(match[2]) if unit == "cents" else int(match[2])*100 + int((match[3] or "").ljust(2, "0"))
    return -cents if match[1] == "-" else cents


def money(cents):
    return f"{'-' if cents < 0 else ''}{abs(cents)//100}.{abs(cents)%100:02d}"


class ExactSum:
    def __init__(self):
        self.total = 0

    def step(self, value):
        self.total += minor_units(value)

    def finalize(self):
        return money(self.total)


def check_sidecars(path):
    for ext in ("-wal", "-journal"):
        side = Path(str(path) + ext)
        if side.is_symlink() or (side.exists() and side.stat().st_size):
            raise Fault("检测到 WAL 或回滚日志，需提供一致的只读快照后再核算")


def ordinary_tables(db, alias):
    # Use SQLite's own classification, including shadow tables and quoted identifiers.
    # Aliases here are either "main" or validated before ATTACH.
    names = []
    cursor = db.execute(f'PRAGMA "{alias}".table_list')
    if not cursor.description:
        raise Fault("读取普通表需要支持 table_list 的 SQLite")
    for _, name, kind, *_ in cursor:
        if kind != "table" or name.lower().startswith("sqlite_") or private(name):
            continue
        if len(names) >= MAX_TABLES or len(encode(name)) > IDENTIFIER_BYTES:
            raise Fault("表清单或单个标识符超过只读预算")
        names.append(name)
    return sorted(names)


@contextmanager
def database(path: Path, seconds=4.0, attachments=None):
    if not path.is_absolute() or path.resolve() != path:
        raise Fault("无效数据库路径")
    before = fingerprint(path.lstat())
    check_sidecars(path)
    db = None
    try:
        db = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=1,
                             cached_statements=0, isolation_level=None)
        db.executescript("PRAGMA trusted_schema=OFF; PRAGMA query_only=ON; PRAGMA temp_store=MEMORY;")
        extra = {}
        if attachments and len(attachments) > 3:
            raise Fault("单次查询最多关联三个只读库")
        for alias, other in (attachments or {}).items():
            if not re.fullmatch("[a-z][a-z0-9_]{0,20}", alias) or alias in ("main", "temp"):
                raise Fault("关联库别名无效")
            if not other.is_absolute() or other.resolve() != other:
                raise Fault("关联库路径无效")
            check_sidecars(other)
            extra[alias] = (other, fingerprint(other.lstat()))
            db.execute(f'ATTACH DATABASE ? AS "{alias}"', (other.as_uri()+"?mode=ro&immutable=1",))
        limits = {
            "LENGTH": 1024*1024, "SQL_LENGTH": 4096, "COLUMN": 256, "EXPR_DEPTH": 48,
            "COMPOUND_SELECT": 8, "ATTACHED": 0, "VARIABLE_NUMBER": 128, "VDBE_OP": 50000,
            "LIKE_PATTERN_LENGTH": 256, "WORKER_THREADS": 0,
        }
        for name, value in limits.items():
            db.setlimit(getattr(sqlite3, "SQLITE_LIMIT_" + name), value)
        db.create_aggregate("fd_money", 1, ExactSum)
        until = time.monotonic() + seconds
        db.set_progress_handler(lambda: int(time.monotonic() >= until), 1000)
        tables = ordinary_tables(db, "main")
        permitted = {"main": frozenset(tables)}
        for alias in extra:
            permitted[alias] = frozenset(ordinary_tables(db, alias))
        used = set()

        def authorize(action, arg1, arg2, source, via):
            if via:
                return sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_SELECT:
                return sqlite3.SQLITE_OK
            if (action == sqlite3.SQLITE_READ and arg1 in permitted.get(source or "main", ()) and not private(arg2 or "")):
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() in FUNCTIONS:
                used.add(arg2.lower())
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        db.set_authorizer(authorize)
        yield db, tables, used
        for other, stamp in extra.values():
            check_sidecars(other)
            if fingerprint(other.lstat()) != stamp:
                raise Fault("关联库已变化")
        check_sidecars(path)
        if fingerprint(path.lstat()) != before:
            raise Fault("数据库已变更")
    except (sqlite3.Error, MemoryError, OverflowError) as exc:
        raise Fault("只读查询被拒绝或超时，请核对表列、金额类型与查询范围") from exc
    finally:
        if db is not None:
            db.close()


def schema(path):
    with database(path) as (db, tables, _):
        return {"table_count": len(tables), "tables": tables[:80], "partial": len(tables) > 80}


def table_page(path, table, offset=0, limit=50):
    """Local data-plane helper for offline clients. Never registered as an RPC method."""
    if type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= 100:
        raise Fault("分页范围无效")
    with database(path) as (db, tables, _):
        if table not in tables:
            raise Fault("表不在只读清单")
        # Match the table scan used to assign mobile evidence line numbers.
        cursor = db.execute(f"SELECT * FROM {quote_name(table)} NOT INDEXED LIMIT ? OFFSET ?", (limit+1, offset))
        rows = cursor.fetchall()
        return {"columns": [c[0] for c in cursor.description], "rows": rows[:limit],
                "next": offset + limit if len(rows) > limit else None}


def aggregate(path, sql, params=None, attachments=None):
    if not re.match(r"^\s*(?:SELECT|WITH)\b", sql, re.I):
        raise Fault("仅支持只读 SELECT 汇总")
    if params and any(type(p) not in (str, int, float, type(None)) for p in params):
        raise Fault("仅支持标量绑定参数")
    with database(path, attachments=attachments) as (db, tables, used):
        cursor = db.execute(sql, params or [])
        if not used.intersection(AGGREGATES) or not cursor.description or len(cursor.description) > 12:
            raise Fault("控制面仅提供聚合结果，逐行查看请使用桌面分页")
        rows = cursor.fetchmany(13)
        if len(rows) > 12:
            raise Fault("汇总结果超过 12 行，请进一步分组或过滤")
        for row in rows:
            for cell in row:
                if isinstance(cell, (float, bytes)) or (isinstance(cell, str) and len(cell.encode()) > 160):
                    raise Fault("汇总含浮点数、二进制或长文本，请使用精确金额函数与短标记")
        data = {"columns": [c[0] for c in cursor.description], "rows": [list(row) for row in rows]}
        if len(encode(data)) > 3200:
            raise Fault("汇总过长，请缩小范围")
        return data


def finance(path, table, column, status=None, unit="cents"):
    if unit not in ("cents", "yuan"):
        raise Fault("单位应为 cents 或 yuan")
    with database(path, seconds=30) as (db, tables, _):
        if table not in tables:
            raise Fault("表名不在只读清单")
        # A table-qualified identifier fails on an unknown column, even with SQLite DQS.
        sql = f"SELECT ledger.{quote_name(column)} FROM {quote_name(table)} AS ledger"
        values = []
        if status is not None:
            if len(status.encode()) > 96:
                raise Fault("状态值过长")
            sql += ' WHERE ledger."status" = ?'
            values.append(status)
        income = outgo = count = 0
        for (value,) in db.execute(sql, values):
            cents = minor_units(value, unit)
            if cents >= 0:
                income += cents
            else:
                outgo -= cents
            count += 1
    return {"table": table, "column": column, "unit": unit, "status": status, "count": count,
            "income": money(income), "expense": money(outgo), "net": money(income-outgo),
            "net_cents": str(income-outgo), "sql": sql, "params": values}


class DatabaseService:
    def __init__(self, ws):
        self.ws = ws

    def describe(self, uri, table=None, cursor=0):
        node = self.ws.node(uri)
        if node["kind"] != "sqlite":
            raise Fault("需要本案已登记的 SQLite 数据库")
        path = self.ws.resolve(uri)
        with database(path) as (db, tables, _):
            if table is None:
                return result("可用数据表", page(tables[cursor:], cursor))
            if table not in tables:
                raise Fault("数据表未登记")
            # Authorize the same SELECT projection as the native viewer, without reading any rows.
            probe = db.execute(f"SELECT * FROM {quote_name(table)} LIMIT 0")
            count = len(probe.description)
        self.ws.resolve(uri)
        return result("只读表结构已核验", {"stamp": node["stamp"], "columns": count, "table": table})

    def calculate(self, uri, operation, **params):
        node = self.ws.node(uri)
        if node["kind"] != "sqlite":
            raise Fault("需要登记的 SQLite 数据库")
        arguments = params.copy()
        if "attachments" in params:
            mapped = {}
            for alias, target in params["attachments"].items():
                if not isinstance(target, str) or self.ws.node(target)["kind"] != "sqlite":
                    raise Fault("仅支持已登记的 SQLite 关联库")
                mapped[alias] = self.ws.resolve(target)
            arguments["attachments"] = mapped
        data = operation(self.ws.resolve(uri), **arguments)
        self.ws.resolve(uri)
        proof = key()
        doc = {"id": proof, "uri": node["uri"], "sha256": node["sha256"], "ts": now(),
               "method": operation.__name__, "args": params, "result": data}
        reply = result("只读核算完成", dict(data, proof=proof))
        self.ws.put("calculation", proof, doc)
        return reply

    def query(self, uri, **params):
        return self.calculate(uri, aggregate, **params)

    def finance(self, uri, **params):
        return self.calculate(uri, finance, **params)
