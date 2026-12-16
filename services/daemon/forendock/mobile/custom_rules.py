"""Reviewable mappings for unknown SQLite applications.

A rule selects a whole table name, e.g. ^msg_(?P<account>[A-Za-z0-9_]+)$.
Column references are base columns or Table.Column. A join is a left lookup
{"table":"Post","left":"File.PostId","right":"Post.Id"}. No part of a rule
is SQL. Only the ordinary-table reader ever selects evidence rows.
"""
from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from pathlib import Path

from ..dependencies import check_rollback_journal, sqlite_companions, wal_companion
from ..native.database import check_sidecars
from ..protocol import Fault, encode
from . import inference
from .formats import inspect_plist, parse_json_stream, safe_xml
from .history import MAX_SNAPSHOT_ROWS, _quote
from .sample_index import sampled
from .observations import Batch, blob, portable
from .sqlite_wal import sqlite_group

SAMPLE = 128
PREVIEW = 20
OUTPUT_BYTES = 16 * 1024**2
SCALES = {"s": 1, "ms": 1000, "us": 10**6, "ns": 10**9}
FIELDS = {"msg_id", "chat_id", "sender_id", "sender_name", "sent_ts", "body_text", "attachment_path", "extra"}


@contextmanager
def _snapshot(path, wal, *, expected=(None, None), check=lambda: None, location=None):
    """Allow the processing pipeline to reuse its already-verified isolated snapshot."""
    try:
        if isinstance(path, sqlite3.Connection):
            if (wal is not None or not path.execute("PRAGMA query_only").fetchone()[0]
                    or path.execute("PRAGMA trusted_schema").fetchone()[0]
                    or path.getlimit(sqlite3.SQLITE_LIMIT_LENGTH) > 4 * 1024**2):
                raise Fault("模板仅接受只读快照")
            yield path
            return
        path = Path(path)
        validate = check_sidecars if wal is None else check_rollback_journal
        validate(path)
        with sqlite_group(path, wal, expected=expected, check=check) as group:
            if group.info["partial"] or (wal is not None and group.wal is None):
                raise Fault("WAL 不完整，不能将历史前缀作为当前消息")
            group.advance(len(group.info["commits"]))
            if location is not None and group.index:
                location.update(group.commit_location(group.index))
            with group.connection() as db:
                yield db
        validate(path)
    except (sqlite3.Error, UnicodeError, OverflowError, MemoryError) as exc:
        raise Fault("模板读取失败或超过 SQLite 快照预算") from exc


def _integer(value):
    if type(value) is int:
        return value
    if isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]{1,20}", value):
        return int(value)
    return None


def _timestamp(value):
    number = _integer(value)
    if number is not None:
        for scale in SCALES.values():
            if 946684800 * scale <= number < 4102444800 * scale:
                return number // scale
    return None


def _key(row, columns):
    values = [row.values.get(column) for column in columns]
    # Never infer equality between a text identifier with leading zeros and an integer.
    if None in values:
        return None
    # JSON keeps integer, real, text, BLOB and malformed text distinct.
    # A deferred pointer is not an ordinary join value.
    if any(isinstance(v,dict) and ("sqlite_ref" in v or "sqlite_error" in v) for v in values):
        return None
    return encode([0.0 if type(v) is float and v==0 else v for v in values])


def _foreign_keys(db, name, info, samples):
    # Composite constraints count once. A sampled parent cannot prove that a key is absent.
    groups = defaultdict(list)
    for index, (ident, seq, parent, child, target, *_) in enumerate(
            db.execute(f"PRAGMA main.foreign_key_list({_quote(name)})")):
        if index >= 128:
            raise Fault("外键数量超过发现预算")
        groups[ident, parent].append((seq, child, target))
    matched = checked = 0
    for (_, parent), entries in groups.items():
        target = samples.tables.get(parent)
        if not target or target["issue"]:
            continue
        pairs = sorted(entries)
        left, right = [e[1] for e in pairs], [e[2] for e in pairs]
        if all(column is None for column in right):
            right = target["primary_key"]
        if len(left) != len(right) or not set(right) <= set(target["columns"]):
            continue
        keys = {_key(row, right) for row in samples.rows(parent)}
        for row in info["rows"]:
            if (value := _key(row, left)) is not None:
                checked += 1
                matched += value in keys
    return dict(foreign_key_match_rate=matched / checked if checked else None,
                foreign_keys_checked=checked, foreign_keys_matched=matched)


def decoy_table(name):
    """Recognize audit/log/metric table tokens, including camelCase; keep named report layouts separate."""
    if re.fullmatch(r"(?:data_\d+_\d+_)?chat_?log", name, re.I):
        return False
    words = re.sub(r"([a-z])([A-Z])", r"\1_\2", name).lower()
    return bool(re.search(r"(?:^|[\W_])(?:metrics?|logs?|audits?)(?:$|[\W_0-9])", words))


def discover_candidate_tables(db_path, wal_path=None, *, check=lambda:None, progress=None):
    """Describe at most 128 rows per ordinary table for manual review.

    Count a row once if any string has 32+ characters or a Unix timestamp
    falls in [2000, 2100). FK rates use declared keys and complete parent
    samples only. Discovery never creates a message.
    """
    candidates = []
    with _snapshot(db_path, wal_path, check=check) as db, sampled(db,SAMPLE,_key,check,progress) as samples:
        for point,name in enumerate(samples.names):
            check()
            if progress and point%16==0:
                progress(point,len(samples.names),"profile")
            rows = samples.rows(name)
            info = dict(samples.tables[name], rows=rows)
            columns = info["columns"]
            ids = info["primary_key"] or [c for c in columns if c.lower() in
                                           {"id", "mid", "msg_id", "message_id", "msgid"}][:1]
            distinct = {_key(row, ids) for row in rows} - {None} if ids else set()
            times, long_text = [], 0
            for row in rows:
                values = row.values.values()
                ts = next((t for value in values if (t := _timestamp(value)) is not None), None)
                if ts is not None:
                    times.append(ts)
                long_text += any(isinstance(x, str) and len(x) >= 32 for x in values)
            count = len(rows)
            candidates.append(dict(
                table=name, columns=columns, sample_count=count, partial=bool(info["issue"]), reason=info["issue"],
                tag="decoy_log_or_metric" if decoy_table(name) else "candidate", id_columns=ids,
                id_uniqueness=len(distinct) / count if count and ids else None,
                timestamp_ratio=len(times) / count if count else None,
                timestamp_range=[min(times), max(times)] if times else None,
                long_text_ratio=long_text / count if count else None,
                **inference.profiles(info, *samples.overlaps(name,rows,_key,check)),
                **_foreign_keys(db, name, info, samples)))
        if progress:
            progress(len(candidates),len(candidates),"profile")
    return candidates


def _pattern(value):
    # Bounded subset of fullmatch: literal prefix/suffix and one variable-width
    # atom, optionally captured. No alternation, backreferences or nested repeats.
    literal = r'(?:[\w " -]|\\[.()\[\]+*$^?]){0,160}'
    atom = r"(?:\[[\w\\-]+\]|\\[wd]|\.|\w)(?:[+*?]|\{[0-9]{1,3}(?:,[0-9]{0,3})?\})?"
    variable = rf"(?:{atom}|\(\?P<[a-zA-Z_]\w{{0,31}}>{atom}\))?"
    if not isinstance(value, str) or not 1 <= len(value) <= 160 or not re.fullmatch(
            rf"\^?{literal}{variable}{literal}\$?", value):
        raise Fault("表名规则仅支持字面量和单个受限匹配段")
    try:
        return re.compile(value)
    except re.error as exc:
        raise Fault("表名匹配段无效") from exc


def _identifier(name):
    if not isinstance(name, str) or not re.fullmatch(r'[\w" -]{1,128}', name) or "--" in name:
        raise Fault("模板只接受表名和列名")
    return name


def _literal(name):
    # Equal to a catalog entry, never interpolated as an expression.
    if not isinstance(name, str) or "\0" in name or len(name)>16*1024:
        raise Fault("精确名称应为不含 NUL 的表名或列名")
    return name


def _selector(rule):
    if "table_name" in rule:
        return re.compile(re.escape(_literal(rule["table_name"])))
    return _pattern(rule["table_pattern"])


def _ref(value, default=None):
    if isinstance(value,dict) and set(value) in ({"column"},{"column","table"}):
        table = _literal(value["table"]) if "table" in value else default
        return table, _literal(value["column"])
    if not isinstance(value, str):
        raise Fault("列引用应为表名.列名或列名")
    table, separator, column = value.partition(".")
    return (_identifier(table), _identifier(column)) if separator else (default, _identifier(table))


def _path(kind, path):
    if not isinstance(path, str) or not 1 <= len(path) <= 512:
        raise Fault("路径必须为受限字符串")
    if kind == "protobuf_path":
        return inference.protobuf_path(path)
    if kind == "json_path" and path.startswith("$."):
        if not re.fullmatch(r"\$(?:\.[\w-]+|\[[0-9]{1,6}\])+", path):
            raise Fault("JSON 路径不允许表达式")
        parts = re.findall(r"[\w-]+", path)
    elif path.startswith("/"):
        parts = path[1:].split("/")
        if kind in {"json_path", "plist_path"}:
            if re.search(r"~(?![01])", path):
                raise Fault("JSON Pointer 转义无效")
            parts = [p.replace("~1", "/").replace("~0", "~") for p in parts]
        elif any(not re.fullmatch(r"@?[\w:-]+", p) or (i < len(parts)-1 and p.startswith("@"))
                 for i, p in enumerate(parts)):
            raise Fault("XML 路径仅允许直接子项和末端属性")
    else:
        raise Fault("路径应从根节点开始")
    if not 1 <= len(parts) <= 12 or any(part in ("", ".", "..", "*") for part in parts):
        raise Fault("字段路径深度或路径段无效")
    return parts


def _columns(rule):
    for field, spec in rule["columns"].items():
        if field == "extra" and isinstance(spec, dict) and "column" not in spec:
            if not 1 <= len(spec) <= 32:
                raise Fault("额外映射数量无效")
            for key, source in spec.items():
                yield f"extra.{_identifier(key)}", source
        else:
            yield field, spec


def _spec(spec):
    if isinstance(spec, str) or isinstance(spec,dict) and set(spec) in ({"column"},{"column","table"}):
        return _ref(spec), None, None
    paths = {"json_path", "xml_path", "plist_path", "protobuf_path"}
    if not isinstance(spec, dict) or len(spec) != 2 or "column" not in spec or not paths.intersection(spec):
        raise Fault("字段仅支持列名或单一路径提取")
    kind = next(iter(paths.intersection(spec)))
    return _ref(spec["column"]), kind, _path(kind, spec[kind])


def validate_template(template):
    """Reject executable expressions, forward references and undeclared options."""
    required = {"name", "version", "columns"}
    selectors = {"table_pattern", "table_name"}
    if (not isinstance(template, dict) or not required <= template.keys()
            or len(template.keys() & selectors) != 1
            or template.keys() - required - selectors - {"joins", "time_scale", "optional_columns", "schema_sha256"}):
        raise Fault("模板结构不完整或含未知选项")
    if "schema_sha256" in template and (not isinstance(template["schema_sha256"], str)
                                         or not re.fullmatch("[a-f0-9]{64}", template["schema_sha256"])):
        raise Fault("模板表结构摘要无效")
    version = template["version"]
    if (not isinstance(template["name"], str) or not re.fullmatch(r"[^\x00-\x1f]{1,80}", template["name"])
            or not (type(version) is int and 1 <= version <= 2**31-1 or
                    isinstance(version, str) and re.fullmatch(r"[\w.-]{1,40}", version))):
        raise Fault("模板名称或版本无效")
    columns, joins = template["columns"], template.get("joins", [])
    scale = template.get("time_scale", "s")
    if (not isinstance(columns, dict) or not columns or columns.keys() - FIELDS
            or not isinstance(joins, list) or len(joins) > 3
            or not (isinstance(scale, str) and scale in SCALES or type(scale) is int and scale in SCALES.values())):
        raise Fault("字段、联表数量或时间单位无效")
    optional = template.get("optional_columns", [])
    if (not isinstance(optional, list) or len(optional) > len(columns)
            or any(not isinstance(f, str) or f not in columns for f in optional)):
        raise Fault("可选列应声明已映射字段")
    pattern = _selector(template)
    available = {"base"}
    for join in joins:
        if not isinstance(join, dict) or set(join) != {"table", "left", "right"}:
            raise Fault("关联必须明确目标表与两侧列")
        target = _literal(join["table"])
        source, _ = _ref(join["left"], "base")
        right, _ = _ref(join["right"], target)
        if (target in available or target == source or right != target
                or source not in available and not pattern.fullmatch(source)):
            raise Fault("联表必须从已知来源指向新表")
        available.add(target)
    for _, spec in _columns(template):
        (table, _), _, _ = _spec(spec)
        if table is not None and table not in available and not pattern.fullmatch(table):
            raise Fault("字段引用了未关联表")
    try:
        size = len(encode(template))
    except UnicodeError as exc:
        raise Fault("模板含非法 Unicode") from exc
    if size > 16 * 1024:
        raise Fault("模板超过大小预算")
    return template


def _extract(value, kind, parts, location):
    if not kind or value is None:
        return value
    data = value.encode() if isinstance(value, str) else blob(value)
    if not data or len(data) > 65536:
        raise Fault("嵌套字段为空、类型不符或超过 64 KiB")
    if kind == "protobuf_path":
        return inference.wire_value(data, parts, location)
    if kind in {"json_path", "plist_path"}:
        parsed = inspect_plist(data) if kind == "plist_path" else parse_json_stream(data)
        if kind == "json_path" and parsed["format"] != "json":
            raise Fault("字段不是单个 JSON 文档")
        current = parsed["document"]
        for part in parts:
            if isinstance(current, dict) and part in current:
                current = current[part]
            elif (isinstance(current, list) and re.fullmatch(r"0|[1-9][0-9]{0,5}", part)
                  and int(part) < len(current)):
                current = current[int(part)]
            else:
                raise Fault("嵌套路径未命中")
        if kind == "plist_path":
            current = portable(current)
        # Unpaired surrogate escapes cannot be round-tripped through UTF-8.
        try:
            encode(current)
        except UnicodeError as exc:
            raise Fault("JSON 路径值不是有效 Unicode") from exc
        return current
    node = safe_xml(data)
    if parts[0] != node.tag:
        raise Fault("XML 根节点不符")
    for part in parts[1:]:
        if part.startswith("@") and part[1:] in node.attrib:
            return node.attrib[part[1:]]
        children = [child for child in node if child.tag == part]
        if len(children) != 1:
            raise Fault("XML 路径不存在或不唯一")
        node = children[0]
    if len(node):
        raise Fault("XML 路径未指向文本叶子")
    return node.text or ""


def _locate(name, row):
    return dict(table=name, key=row.key, rowid=row.rowid, line=row.line) if row else dict(table=name, key=None)


def _emit(batch, rule, base, captures, linked, specs):
    locator = _locate(base, linked[base])
    locator["joins"] = [_locate(name, row) for name, row in linked.items() if name != base]
    raw = {name: row.values for name, row in linked.items() if row}
    fields, mapped, locations, problems = {}, {}, {}, []
    remaining = OUTPUT_BYTES
    for name, row in linked.items():
        locations["raw_fields", name] = _locate(name, row)
        if not row:
            problems.append(dict(reason="orphan_fk", table=name))
    for field, ((table, column), kind, parts) in specs:
        source = base if table in (None, "base") else table
        row = linked.get(source)
        pos = dict(_locate(source, row), column=column)
        if kind:
            pos[kind] = parts
        locations["fields", field] = pos
        value = None
        if source not in linked or (row and column not in row.values):
            problems.append(dict(reason="missing_column", field=field, source=pos))
        elif row:
            try:
                original = row.values[column]
                if isinstance(original,dict) and ("sqlite_ref" in original or "sqlite_error" in original):
                    raise Fault("该列需从原始字节独立复读")
                value = _extract(original, kind, parts, pos)
                if field == "sent_ts" and value is not None:
                    number = _integer(value)
                    if number is None:
                        raise Fault("时间戳不是整数")
                    scale = rule.get("time_scale", "s")
                    divisor = SCALES.get(scale, scale)
                    value, remainder = divmod(number, divisor)
                    mapped["sent_ns"] = remainder * (10**9 // divisor)
                    pos["time_scale"] = scale
            except Fault as exc:
                value = None
                problems.append(dict(reason="invalid_field", field=field, source=pos, error=str(exc)))
        # The same large source value may be mapped to many extra fields.
        remaining -= len(encode(value)) + len(encode(pos))
        if remaining < 0:
            raise Fault("单行字段映射超过预算")
        fields[field] = value
        if field.startswith("extra."):
            mapped.setdefault("extra", {})[field[6:]] = value
        else:
            mapped[field] = value
    item = batch.add(rule["name"], locator, raw, fields=fields, locations=locations,
                     source_kind="custom_template", record_status="partial" if problems else "present",
                     account_id=batch.context["account_id"], captures=captures,
                     template_version=rule["version"], **mapped)
    for problem in problems:
        batch.unknown(item, queue="template", **problem)
    batch.attach(item, mapped.get("attachment_path"))
    for join in rule.get("joins", []):
        target = join["table"]
        if linked[target]:
            batch.relation(item, "template_join", join=join, target=_locate(target, linked[target]))


def _diagnostic(result, kind, item):
    result["_remaining"] -= len(encode(item))
    if result["_remaining"] < 0:
        raise Fault("预览诊断超过预算")
    result[kind].append(item)


def _join(links, result, base, linked, depth=0):
    """Walk left joins in order. A missing earlier row cannot seed a later lookup."""
    if depth == len(links):
        yield linked
        return
    join, index = links[depth]
    table, column = _ref(join["left"], "base")
    source = linked[base if table == "base" else table]
    matches = index.get(_key(source, [column]), ()) if source else ()
    if source and len(matches) != 1:
        kind = "counterexamples" if matches else "orphan_fks"
        if not matches:
            result["orphan_count"] += 1
        if len(result[kind]) < PREVIEW:
            example = dict(base=_locate(base, linked[base]), join=join,
                           value=source.values[column], matches=len(matches),
                           targets=[_locate(join["table"], row) for row in matches[:2]])
            _diagnostic(result, kind, example)
    if len(matches) > 1:
        # Keep the ambiguity and potential fan-out, never select a parent or multiply the preview.
        result["joined_count"] += len(matches)-1
    unique = matches[0] if len(matches) == 1 else None
    yield from _join(links, result, base, {**linked, join["table"]: unique}, depth+1)


def _run(db,rule,batch,preview,progress=None):
    with ExitStack() as cleanup:
        return _project(db,rule,batch,preview,cleanup,progress)


def _project(db,rule,batch,preview,cleanup,progress):
    from . import custom_stream
    pattern = _selector(rule)
    segmented=isinstance(batch,custom_stream.TemplateBatch)
    joins = rule.get("joins", [])
    targets = {j["table"] for j in joins}
    tables = custom_stream.catalog(db,lambda name:name in targets or pattern.fullmatch(name))
    bases = [name for name in tables if pattern.fullmatch(name)]
    if targets.intersection(bases):
        raise Fault("基表与联表目标不能重名")
    result = dict(_remaining=OUTPUT_BYTES, matched_tables=bases, missing_tables=sorted(targets - tables.keys()),
                  missing_columns=[],
                  base_count=0, joined_count=0, projected_count=0, schema_mismatches=[],
                  counterexamples=[], orphan_fks=[], orphan_count=0)
    specs = [(field, _spec(spec)) for field, spec in _columns(rule)]
    links = []
    visited=0
    if progress:
        total=sum(db.execute(f"SELECT count(*) FROM main.{_quote(name)}").fetchone()[0] for name in tables)
        progress(0,total,"index")
    for join in joins:
        target, column = _ref(join["right"], join["table"])
        index=custom_stream.Lookup()
        cleanup.callback(index.file.db.close)
        if target in tables and column in tables[target]["columns"]:
            linked_rows=custom_stream.rows(db,target,tables[target],batch.check)
            cleanup.callback(linked_rows.close)
            for row in linked_rows:
                index.add(_key(row,[column]),row)
                visited+=1
                if progress and visited%512==0:
                    progress(visited,total,"index")
        links.append((join, index))
    required = [(_ref(j["left"]), "join") for j in joins]
    required.extend((_ref(j["right"], j["table"]), "join") for j in joins)
    required.extend((ref, field) for field, (ref, _, _) in specs)
    original_account = batch.context["account_id"]
    if progress:
        progress(visited,total,"preview" if preview else "map")
    for base in bases:
        blocked = bool(result["missing_tables"])
        if rule.get("schema_sha256") and rule["schema_sha256"] != inference.schema_id(tables[base]):
            result["schema_mismatches"].append(dict(table=base, expected=rule["schema_sha256"],
                                                    actual=inference.schema_id(tables[base])))
            blocked = True
        for (table, column), field in required:
            source = base if table in (None, "base") else table
            if source not in {base, *targets} or source not in tables or column not in tables[source]["columns"]:
                optional = field.split(".")[0] in rule.get("optional_columns", [])
                detail = dict(table=source, column=column, field=field, optional=optional)
                _diagnostic(result, "missing_columns", detail)
                blocked |= not optional
        if blocked:
            result["base_count"]+=db.execute(f"SELECT count(*) FROM main.{_quote(base)}").fetchone()[0]
            continue
        if segmented and len(bases)==1:
            batch.resume(base,custom_stream.Counters(result))
        position=batch.position(base) if segmented else {}
        rows=custom_stream.rows(db,base,tables[base],batch.check,position)
        cleanup.callback(rows.close)
        captures = pattern.fullmatch(base).groupdict()
        batch.context["account_id"] = captures.get("account", original_account)
        for row in rows:
            result["base_count"]+=1
            if progress and result["base_count"]%512==0:
                progress(visited+result["base_count"],total,"preview" if preview else "map")
            for linked in _join(links, result, base, {base: row}):
                result["joined_count"] += 1
                result["projected_count"] += 1
                if not preview and not segmented and result["projected_count"]>MAX_SNAPSHOT_ROWS:
                    raise Fault("独立内存结果超出工作预算，请用已登记案件模板分段重算")
                if not preview and result["counterexamples"]:
                    raise Fault("联表出现一对多膨胀，请先核对反例")
                if not preview or len(batch.observations) < PREVIEW:
                    _emit(batch, rule, base, captures, linked, specs)
            if segmented:
                batch.step(dict(table=base,line=row.line,rowid=row.rowid))
    if segmented:
        batch.flush()
    if progress:
        progress(visited+result["base_count"],total,"verify")
    result["join_inflation"] = bool(result["counterexamples"])
    result["can_apply"] = bool(bases and not result["missing_tables"] and not result["join_inflation"]
                               and not result["schema_mismatches"]
                               and all(m["optional"] for m in result["missing_columns"]))
    del result["_remaining"]
    if len(bases) != 1:
        batch.context["account_id"] = original_account
    if not preview and result["schema_mismatches"]:
        raise Fault("模板基表结构已变化，请核对字段和主键")
    if not preview and not result["can_apply"]:
        raise Fault("模板未命中或缺少必需表列，请核对预览")
    if segmented:
        custom_stream.record_coverage(db, batch, set(bases), targets)
    batch.summary.update(result, template_name=rule["name"], template_version=rule["version"])
    if preview:
        return dict(result, rows=batch.observations)
    return dict(result, rows=batch.observations, **batch.result())


def _evaluate(db_path, template, wal_path, preview):
    rule = validate_template(template)
    name = "snapshot.sqlite" if isinstance(db_path, sqlite3.Connection) else Path(db_path).name
    with _snapshot(db_path, wal_path) as db:
        return _run(db, rule, Batch(dict(name=name, relative=name, kind="sqlite")), preview)


def preview_template(db_path, template, wal_path=None):
    """Return up to twenty examples, but check cardinality over the whole bounded input."""
    return _evaluate(db_path, template, wal_path, True)


def apply_template(db_path, template, wal_path=None):
    """Build one publication batch, without changing any stored observation."""
    return _evaluate(db_path, template, wal_path, False)


def save_template(store, template, expected_version, *, active=True):
    if type(active) is not bool:
        raise Fault("模板启用状态无效")
    rule = validate_template(template)
    return store.save_template(rule["name"], rule, expected_version, active=active)


def rollback_template(store, name, version, expected_version):
    """Restore an earlier store revision by appending a new one, retaining both."""
    for prior in store.templates(name, history=True):
        if (type(version) is int and prior["version"] == version
                and isinstance(prior["rule"], dict) and prior["rule"].get("name") == name):
            return save_template(store, prior["rule"], expected_version, active=prior["active"])
    raise Fault("找不到可恢复的模板版本")


def rerun_template(store, node, name, *, files=(), check=None, expected_version=None):
    """Apply exactly one approved revision to one registered group, then atomically publish it."""
    check = check or (lambda: None)
    revisions = store.templates(name)
    if not revisions or not revisions[0]["active"]:
        raise Fault("模板尚未启用")
    revision = revisions[0]
    staged=prepare(store,node,revision,files,check)
    with store.ws.transaction():
        if store.templates(name)!=revisions:
            raise Fault("重算期间模板已变更")
        if expected_version is not None and store.version()!=expected_version:
            raise Fault("重算期间研判版本已变化，未发布结果")
        return publish(store,staged)


def prepare(store,node,revision,files,check,progress=None):
    name=revision["name"]
    if not revision["active"]:
        raise Fault("模板尚未启用")
    rule = validate_template(revision["rule"])
    if rule["name"] != name:
        raise Fault("模板名称与登记不符")
    main = store._current_node(node)
    generation = store.ws.get("mobile_generation", main["uri"], 0)
    path = store.ws.resolve(main["uri"])
    companions = [store._current_node(item) for item in files]
    with store.ws.lock:
        sides = sqlite_companions(store.ws, main)
    if any(n["size"] and n["relative"].endswith("-journal") for n in sides):
        raise Fault("已登记非空回滚日志，无法确认一致快照")
    wal = wal_companion(main, companions)
    wal_path = store.ws.resolve(wal["uri"]) if wal else None
    expected = main["sha256"], wal["sha256"] if wal else None
    from . import custom_stream
    batch = custom_stream.TemplateBatch(store,main,companions,revision,check,generation,sides)
    location = {}
    with _snapshot(path, wal_path, expected=expected, check=check, location=location) as db:
        if wal and location:
            batch.context["wal_snapshot"] = dict(wal_uri=wal["uri"], **location)
        output = _run(db, rule, batch, False,progress)
    output["summary"]["template_revision"]=revision["version"]
    referenced=batch.references(output)
    referenced.update(n["uri"] for n in sides)
    inputs=[ref for ref in companions if ref["uri"] in referenced]
    payload={k:output[k] for k in ("observations","field_values","attachments","unknowns","relations",
                                   "context","summary","prepared") if k in output}
    return (batch,inputs,payload)


def publish(store,staged):
    batch,inputs,payload=staged
    revision=payload["summary"]["template_revision"]
    return store.publish_run(batch.node,files=inputs,check=batch.check,generation=batch.generation,
                             parser_version=f"custom-4/{revision}",inputs_sha256=batch.digest,**payload)
