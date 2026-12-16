"""Open a selected, verified SQLite snapshot using registered inputs only."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager

from .dependencies import check_rollback_journal, check_sqlite_inputs, sqlite_companions, wal_companion
from .mobile.sqlite_wal import sqlite_group
from .native.database import check_sidecars, ordinary_tables, quote_name
from .protocol import Fault


@contextmanager
def view(ws, node, *, commit=None, check=lambda: None):
    if node["kind"] != "sqlite":
        raise Fault("请选择已登记的 SQLite 数据库")
    path = ws.resolve(node["uri"])
    sides = sqlite_companions(ws, node)
    check_sqlite_inputs(ws, node, sides)
    wal = wal_companion(node, sides)
    verify = check_rollback_journal if wal else check_sidecars
    verify(path)
    for ref in sides:
        ws.resolve(ref["uri"])
    wal_path = ws.resolve(wal["uri"]) if wal else None
    expected = node["sha256"], wal["sha256"] if wal else None
    try:
        with sqlite_group(path, wal_path, expected=expected, check=check) as group:
            total = len(group.info["commits"])
            if commit is None and group.info["partial"]:
                raise Fault("WAL 未完整确认，拒绝把有效前缀作为当前快照")
            index = total if commit is None else commit
            if type(index) is not int or not 0 <= index <= total:
                raise Fault("提交版本不存在")
            if index < total and index < group._baseline():
                raise Fault("主库含后续回写页，无法证明该历史提交")
            group.advance(index)
            info = {"commit_index": index, "verified_commits": total, "current": index == total and not group.info["partial"],
                    "wal_status": group.info["wal_status"], "partial": group.info["partial"],
                    "inputs": [{k: n[k] for k in ("uri", "sha256")} for n in [node, *sides]]}
            if index:
                info.update(wal_uri=wal["uri"], **group.commit_location(index))
            yield group, info
    except sqlite3.Error as exc:
        raise Fault(f"快照读取失败，{getattr(exc, 'sqlite_errorname', type(exc).__name__)}") from exc
    verify(path)
    ws.resolve(node["uri"])
    check_sqlite_inputs(ws, node, sides)
    for ref in sides:
        ws.resolve(ref["uri"])


def record(ws, node, table, line, column=None, *, commit=None):
    """Use the same NOT INDEXED storage order as the desktop and mobile parsers."""
    from .mobile.history import _text, _value, storage_rows
    if line is not None and (type(line) is not int or not 1 <= line < 2**63):
        raise Fault("数据库行号必须是正整数")
    table_sql = quote_name(table)
    if selected := ws.get("db_snapshot", node["uri"]):
        ws.resolve(node["uri"])
        if commit is not None and commit != selected["commit_index"]:
            raise Fault("派生库提交编号不符")
        node, commit = ws.node(selected["source_uri"]), selected["commit_index"]
    with view(ws, node, commit=commit) as (group, info), group.connection() as db:
        if table not in ordinary_tables(db, "main"):
            raise Fault("本次快照中不存在指定的普通表")
        proof = {"table": table, "snapshot": info}
        if line is None:
            if column is not None:
                raise Fault("按列核对时必须指定行号")
            return proof, None
        fields = list(db.execute(f"PRAGMA main.table_xinfo({table_sql})"))
        names = [field[1] for field in fields if field[6] != 1]
        pk = [field[1] for field in sorted(fields, key=lambda f: f[5]) if field[5]]
        if column is not None and column not in names:
            raise Fault("数据表中不存在该原始列")
        without = next(r[4] for r in db.execute("PRAGMA main.table_list") if r[1] == table)
        alias = None if without else next((k for k in ("rowid", "_rowid_", "oid")
                                           if k not in {c.lower() for c in names}), None)
        db.text_factory = _text
        raw = next(storage_rows(db,table_sql,alias,len(names),offset=line-1,limit=1),None)
        if raw is None:
            raise Fault("行号超出当前数据库表")
        values = dict(zip(names, map(_value, raw[1:] if alias else raw), strict=True))
        proof.update(line=line, rowid=raw[0] if alias else None,
                     key={name: values[name] for name in pk} if pk and all(values[k] is not None for k in pk)
                     else {alias: raw[0]} if alias else None)
        from .sqlite_cells import locate
        root = db.execute("SELECT rootpage FROM main.sqlite_schema WHERE name=? AND type='table'", (table,)).fetchone()
        chunks, state = locate(group, info, root[0] if root else None, proof["rowid"], line, bool(without))
        proof.update(chunks=chunks, physical_status=state)
        if column is not None:
            proof["column"] = column
        return proof, values


def materialize(ws, node, commit=None):
    """Produce one registered immutable image per exact input set and selected WAL commit."""
    import hashlib
    import shutil
    from .protocol import encode
    from .workspace import reader

    ws.resolve(node["uri"])
    if node["kind"] != "sqlite":
        raise Fault("仅可选择本案 SQLite 来源的提交")
    if commit is not None and (type(commit) is not int or commit < 0):
        raise Fault("请使用非负提交编号")
    selected = ws.get("db_snapshot", node["uri"])
    if selected:
        if commit is not None and commit != selected["commit_index"]:
            raise Fault("该派生库固定在指定提交，请从其原库选择版本")
        original = ws.node(selected["source_uri"])
        check_sqlite_inputs(ws, original, selected["inputs"])
        check_rollback_journal(ws.resolve(original["uri"]))
        return selected
    sides = sqlite_companions(ws, node)
    check_sqlite_inputs(ws, node, sides)
    path = ws.resolve(node["uri"])
    wal = wal_companion(node, sides)
    if not wal or not wal["size"]:
        if commit not in (None, 0):
            raise Fault("主库无对应 WAL 提交")
        check_sidecars(path)
        for side in sides:
            ws.resolve(side["uri"])
        return dict(source_uri=node["uri"], data_uri=node["uri"], sha256=node["sha256"],
                    current=True, commit_index=0, verified_commits=0, partial=False, wal_status="empty_wal",
                    inputs=[{k: ref[k] for k in ("uri", "sha256")} for ref in [node, *sides]])
    check_rollback_journal(path)
    signature = hashlib.sha256(encode([[n["uri"], n["stamp"], n["sha256"]] for n in [node, *sides]])).hexdigest()
    name = signature+"/"+("current" if commit is None else str(commit))
    if (previous := ws.get("db_snapshot_key", name)) and ws.node(previous)["is_current"]:
        ws.resolve(previous)
        return ws.require("db_snapshot", previous)

    def copy(output):
        with reader(group.path) as source:
            shutil.copyfileobj(source, output, 1024**2)

    with ws.transaction(), view(ws, node, commit=commit) as (group, info):
        # Never publish the copy if a second digest or a companion check fails on context exit.
        with group.connection() as db:
            ordinary_tables(db, "main")
        index = info["commit_index"]
        metadata = dict(info, operation="sqlite_snapshot", source_uri=node["uri"], page_size=group.info["page_size"])
        image = ws.derive(node["uri"], f"commit-{index}.sqlite", copy, "sqlite", metadata=metadata,
                          namespace=signature[:32])
        ws.bind_inputs(image["uri"], [(s["name"].rsplit("-", 1)[-1], s) for s in sides])
        data = dict(metadata, data_uri=image["uri"], sha256=image["sha256"])
        ws.put("db_snapshot", image["uri"], data)
        ws.put("db_snapshot_key", signature+"/"+str(index), image["uri"])
        if info["current"]:
            ws.put("db_snapshot_key", signature+"/current", image["uri"])
        return data


def summary(data):
    return {k: data[k] for k in ("source_uri", "data_uri", "sha256", "current", "commit_index",
                                 "verified_commits", "partial", "wal_status", "wal_uri", "commit_frame",
                                 "commit_page", "commit_byte_range", "page_size") if k in data}


def commits(ws, node, cursor):
    from .protocol import page, result
    from .mobile.sqlite_wal import _inputs, _Group
    if node["kind"] != "sqlite":
        raise Fault("请选择 SQLite 数据库")
    if existing := ws.get("db_snapshot", node["uri"]):
        ws.resolve(node["uri"])
        node = ws.node(existing["source_uri"])
    path = ws.resolve(node["uri"])
    sides = sqlite_companions(ws, node)
    check_sqlite_inputs(ws, node, sides)
    wal = wal_companion(node, sides)
    validate = check_rollback_journal if wal else check_sidecars
    validate(path)
    for side in sides:
        ws.resolve(side["uri"])
    wal_path = ws.resolve(wal["uri"]) if wal else None
    expected = node["sha256"], wal["sha256"] if wal else None
    start = max(0,cursor-1)

    def render(rows,total,baseline,status,partial,cached):
        current = None if partial else total

        def marked():
            if cursor == 0:
                yield dict(commit_index=0,selectable=baseline==0,current=current==0,
                           reason="checkpoint" if baseline else None)
            for i,row in enumerate(rows,start+1):
                if i != row["commit_index"]:
                    raise Fault("WAL 提交编号不连续")
                yield dict(row,selectable=i>=baseline,current=current==i,reason="checkpoint" if i<baseline else None)

        return result("已校验提交及可比边界",dict(page(marked(),cursor,budget=3200),source_uri=node["uri"],
                      verified_commits=total,wal_status=status,first_comparable_commit=baseline,
                      partial=partial,current_commit=current,catalog_cached=cached))

    response = None
    if wal:
        from .mobile.history_catalog import entries
        from .mobile.store import CURRENT
        import json
        # Reuse only a published catalog for this exact source group. Opening a
        # selected snapshot always revalidates the inputs or its derived image.
        with ws.lock:
            ready = ws.db.execute("SELECT 1 FROM sqlite_schema WHERE name='mobile_runs'").fetchone()
            previous = ready and ws.db.execute("SELECT r.summary FROM mobile_runs r JOIN nodes n ON n.uri=r.source_uri "
                                               "WHERE r.source_uri=? AND "+CURRENT,(node["uri"],)).fetchone()
            if previous:
                saved = json.loads(previous[0])
                if (saved.get("wal_uri") == wal["uri"] and "wal_partial" in saved and
                        (saved.get("db_sha256"),saved.get("wal_sha256")) == expected and
                        saved.get("history_catalog",{}).get("boundaries",{}).get("total") == saved.get("commits")):
                    rows = (row for _,row in entries(ws.db,saved,"boundaries",start))
                    response = render(rows,saved["commits"],saved["first_comparable_commit"],saved["wal_status"],
                                      saved["wal_partial"],True)
    if response is None:
        with _inputs(path, wal_path, expected) as (main, stream, info, size):
            baseline = _Group.baseline(main,stream,info,size,lambda:None)
            bounds = info["commits"]
            rows = bounds.between(start,len(bounds)) if bounds else ()
            response = render(rows,len(bounds),baseline,info["wal_status"],info["partial"],False)
    validate(path)
    check_sqlite_inputs(ws, node, sides)
    ws.resolve(node["uri"])
    return response
