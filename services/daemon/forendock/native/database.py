"""Read-only SQLite with fail-closed authorization and integer minor-unit arithmetic."""
from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from ..protocol import Fault, encode, page, result
from ..workspace import fingerprint, key, now

FUNCTIONS = frozenset("""
abs coalesce count date datetime dense_rank ifnull instr length lower max min nullif rank
round row_number strftime substr substring sum time trim typeof unixepoch upper fd_money
""".split())
AGGREGATES = frozenset({"count", "sum", "min", "max", "fd_money"})
CATALOG_BYTES = 4*1024**2


def quote_name(name):
    if not isinstance(name, str) or "\0" in name:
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
    remaining = CATALOG_BYTES
    for _, name, kind, *_ in cursor:
        if kind != "table" or name.lower().startswith("sqlite_"):
            continue
        remaining -= 96+len(name.encode())
        if remaining < 0:
            raise Fault("只读授权目录超过内存预算，请从覆盖中的表记录定位")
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
            "LENGTH": 1024*1024, "SQL_LENGTH": 100000, "EXPR_DEPTH": 48,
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
            if action == sqlite3.SQLITE_READ and arg1 in permitted.get(source or "main", ()):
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
        return {"table_count": len(tables), "tables": tables, "partial": False}


def lossless_text(raw):
    """TEXT affinity can contain arbitrary bytes. Keep the row and identify the storage class."""
    try:
        return raw.decode("utf8")
    except UnicodeDecodeError:
        return {"text_hex": raw.hex(), "encoding": "invalid_utf8"}


def table_page(path, table, offset=0, limit=50):
    """Local data-plane helper for offline clients. Never registered as an RPC method."""
    if type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= 100:
        raise Fault("分页范围无效")
    with database(path) as (db, tables, _):
        if table not in tables:
            raise Fault("表不在只读清单")
        from ..mobile.history import storage_rows
        from ..mobile.sqlite_wal import _connection
        from ..sqlite_values import _usage
        from ..workspace import digest
        quoted=quote_name(table)
        projected=db.execute(f"SELECT * FROM {quoted} LIMIT 0")
        columns=[c[0] for c in projected.description]
        before=digest(path)
        rows=[]
        next_offset=None
        budget=4*1024**2
        # Only the projection approved above is opened in the fixed-query reader.
        with _connection(path) as raw:
            without=next(r[4] for r in raw.execute(f"PRAGMA main.table_list({quoted})") if r[1]==table)
            names={c.lower() for c in columns}
            alias=None if without else next((k for k in ("rowid","_rowid_","oid") if k not in names),None)
            raw.text_factory=lossless_text
            stream=storage_rows(raw,quoted,alias,len(columns),offset=offset,limit=limit+1)
            try:
                for row in stream:
                    values=tuple(row[1:] if alias else row)
                    size=sum(_usage(value)+16 for value in values)
                    if len(rows)==limit or (rows and size>budget):
                        next_offset=offset+len(rows)
                        break
                    rows.append(values)
                    budget-=size
            finally:
                stream.close()
        if digest(path)!=before:
            raise Fault("读取期间数据库内容发生变化")
        return {"columns":columns,"rows":rows,"next":next_offset}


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
        # Decimal strings avoid rounding an INTEGER when read by a JS client.
        large = [[i, j] for i, row in enumerate(rows) for j, cell in enumerate(row)
                 if type(cell) is int and abs(cell) >= 2**53]
        data = {"columns": [c[0] for c in cursor.description], "rows": [list(row) for row in rows]}
        if large:
            data["integer_strings"] = large
            for i, j in large:
                data["rows"][i][j] = str(rows[i][j])
        if len(encode(data)) > 3200:
            raise Fault("汇总过长，请缩小范围")
        return data


def finance(path, table, column, status=None, unit="cents", currency="CNY", currency_column=None, field="net"):
    if field not in ("income","expense","count","net","net_cents") or not currency.strip():
        raise Fault("请选择收支题型与计价币种")
    if unit not in ("cents", "yuan"):
        raise Fault("单位应为 cents 或 yuan")
    with database(path, seconds=30) as (db, tables, _):
        if table not in tables:
            raise Fault("表名不在只读清单")
        # A table-qualified identifier fails on an unknown column, even with SQLite DQS.
        fields = db.execute(f"SELECT * FROM {quote_name(table)} LIMIT 0").description
        if currency_column is None:
            currency_column = next((c[0] for c in fields if c[0].lower()=="currency"),None)
        sql = f"SELECT ledger.{quote_name(column)} FROM {quote_name(table)} AS ledger NOT INDEXED"
        conditions, values = [], []
        if currency_column is not None:
            conditions.append(f'ledger.{quote_name(currency_column)} COLLATE BINARY = ?')
            values.append(currency)
        if status is not None:
            if len(status.encode()) > 96:
                raise Fault("状态值过长")
            conditions.append('ledger."status" COLLATE BINARY = ?')
            values.append(status)
        if conditions:
            sql += " WHERE "+" AND ".join(conditions)
        income = outgo = count = 0
        trace = hashlib.sha256()
        for (value,) in db.execute(sql, values):
            cents = minor_units(value, unit)
            trace.update(encode(value)+b"\n")
            if cents >= 0:
                income += cents
            else:
                outgo -= cents
            count += 1
    return {"table": table, "column": column, "unit": unit, "status": status, "count": count,
            "field": field, "currency": currency, "currency_column": currency_column,
            "input_digest": trace.hexdigest(), "income": money(income), "expense": money(outgo), "net": money(income-outgo),
            "net_cents": str(income-outgo), "sql": sql, "params": values}


def check_receipt(ws, proof, *, repeat=True):
    from ..sqlite_view import materialize
    if proof["method"] == "ledger":
        from ..mobile.ledger_proof import replay
        replay(ws,proof)
        return
    node = ws.node(proof["uri"])
    expected = proof.get("snapshot")
    target = node["uri"]
    if not expected:
        check_sidecars(ws.resolve(target))
    else:
        actual = materialize(ws, node, expected["commit_index"])
        if actual != expected:
            raise Fault("核算的提交版本或关联来源已变化，请重新核对")
        target = actual["data_uri"]
    path = ws.resolve(target)
    if repeat and proof["method"]=="finance":
        from ..workspace import digest
        current = finance(path,**proof["args"])
        if (digest(path) != ws.node(target)["sha256"] or
                any(current.get(k)!=v for k,v in proof["result"].items()) or
                ("policy" in proof and current != proof["result"]) or
                ("policy" not in proof and current["currency_column"] is not None)):
            raise Fault("收支凭证的明细与复算结果不符，请重新核算")
        ws.resolve(target)


class DatabaseService:
    def __init__(self, ws):
        self.ws = ws

    def integrity(self, uri, commit=None, full=False, cursor=0):
        from ..sqlite_integrity import inspect
        return inspect(self.ws, uri, commit, full, cursor)

    def commits(self, uri, cursor=0):
        from ..sqlite_view import commits
        return commits(self.ws, self.ws.node(uri), cursor)

    def snapshot(self, uri, commit=None):
        from ..sqlite_view import materialize, summary
        return result("只读数据库版本", summary(materialize(self.ws, self.ws.node(uri), commit)))

    def extract(self, uri, line, **params):
        from ..sqlite_values import extract
        return extract(self.ws,uri,line,**params)

    def locate(self, uri, table=None, line=None, commit=None, cursor=0, table_index=None):
        from ..mobile.service import _page
        from ..sqlite_view import materialize, record
        if (table is None)==(table_index is None) or line is None:
            raise Fault("请指定表名或表序号之一和原始行号")
        node = self.ws.node(uri)
        if table_index is not None:
            selected = materialize(self.ws,node,commit)
            node = self.ws.node(selected["data_uri"])
            with database(self.ws.resolve(node["uri"])) as (_,tables,_):
                table = self._name(tables,table_index)
            commit = selected["commit_index"]
        proof, _ = record(self.ws,node,table,line,commit=commit)
        info = proof.pop("snapshot")
        if table_index is not None:
            proof["table_index"] = table_index
            if len(encode(table))>1024:
                proof.pop("table")
                proof["name_from"] = "sql.schema"
        parts = proof.pop("chunks")
        return _page("行所在物理单元与溢出页", parts, cursor, **proof, **info)

    @staticmethod
    def _name(tables,index):
        if type(index) is not int or not 0 <= index < len(tables):
            raise Fault("表序号超出该版本的普通表清单")
        return tables[index]

    def describe(self, uri, table=None, cursor=0, commit=None, table_index=None):
        from ..sqlite_view import materialize
        from ..mobile.service import _page
        if table is not None and table_index is not None:
            raise Fault("表名与表序号只能指定一项")
        selected = materialize(self.ws,self.ws.node(uri),commit)
        node = self.ws.node(selected["data_uri"])
        path = self.ws.resolve(node["uri"])
        with database(path) as (db,tables,_):
            if table_index is not None:
                table = self._name(tables,table_index)
            if table is None:
                reply = _page("可用数据表",tables,cursor,total=len(tables),data_uri=node["uri"])
            else:
                if table not in tables:
                    raise Fault("数据表未登记")
                if cursor > len(table):
                    raise Fault("表名读取起点越界")
                probe = db.execute(f"SELECT * FROM {quote_name(table)} LIMIT 0")
                data = dict(stamp=node["stamp"],columns=len(probe.description),
                            data_uri=node["uri"],table_index=tables.index(table))
                # Worst-case escaped control characters need six bytes each.
                end = min(len(table),cursor+480)
                if not cursor and len(encode(table))<3000:
                    end = len(table)
                data.update(table=table[cursor:end],start=cursor,next=end if end<len(table) else None)
                reply = result("只读表结构已核验",data)
        self.ws.resolve(node["uri"])
        return reply

    def calculate(self, uri, operation, commit=None, **params):
        from ..sqlite_view import materialize
        node = self.ws.node(uri)
        if node["kind"] != "sqlite":
            raise Fault("需要登记的 SQLite 数据库")
        selected = materialize(self.ws, node, commit)
        arguments, related = params.copy(), {}
        if "attachments" in params:
            if len(params["attachments"]) > 3:
                raise Fault("单次查询最多关联三个只读库")
            mapped = {}
            for alias, target in params["attachments"].items():
                if not isinstance(target, str) or self.ws.node(target)["kind"] != "sqlite":
                    raise Fault("仅支持已登记的 SQLite 关联库")
                related[alias] = materialize(self.ws, self.ws.node(target))
                mapped[alias] = self.ws.resolve(related[alias]["data_uri"])
            arguments["attachments"] = mapped
        data = operation(self.ws.resolve(selected["data_uri"]), **arguments)
        proof = key()
        doc = {"id": proof, "uri": node["uri"], "sha256": node["sha256"], "ts": now(),
               "method": operation.__name__, "args": params, "result": data, "snapshot": selected,
               "related_snapshots": related}
        if operation is finance:
            doc["policy"] = dict(version="signed-flow-1", currency=data["currency"], field=data["field"],
                                 output_unit={"net_cents":"cents","count":"count"}.get(data["field"],"yuan"),
                                 input_unit=data["unit"], dedup="all_matching_rows", refund="as_signed")
        stamp = {k: selected[k] for k in ("commit_index", "current", "sha256", "data_uri")}
        reply = result("只读核算完成", dict(data, proof=proof, snapshot=stamp))
        with self.ws.transaction():
            check_receipt(self.ws, doc, repeat=False)
            for ref in related.values():
                self.ws.resolve(ref["data_uri"])
            self.ws.put("calculation", proof, doc)
        return reply

    def query(self, uri, **params):
        return self.calculate(uri, aggregate, **params)

    def finance(self, uri, **params):
        return self.calculate(uri, finance, **params)
