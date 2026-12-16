"""Case-local input changes and publication tickets, serialized by the case transaction."""
from __future__ import annotations

import json

from ..dependencies import FILE_ID, check_sqlite_inputs, mmkv_owners, sqlite_owners
from ..protocol import Fault
from ..workspace import now


def generation(ws, uri):
    return ws.get("mobile_generation", uri, 0)


def check_generation(ws, uri, expected):
    if expected is not None and generation(ws, uri) != expected:
        raise Fault("移动来源代次已更新，已拒收迟到的解析结果")


def advance_generation(ws, uri):
    ws.put("mobile_generation", uri, generation(ws, uri) + 1)


def problem(ws, uri, reason, state="FAILED"):
    old = ws.get("mobile_problem", uri)
    if not old or (old["reason"], old["state"]) != (reason, state):
        ws.put("mobile_problem", uri, dict(source_uri=uri, state=state, reason=reason, updated=now()))


def clear_problem(ws, uri):
    if ws.get("mobile_problem", uri):
        ws.delete("mobile_problem", uri)


def withdraw(ws, uri, reason, state="PENDING"):
    """Keep the old immutable batch and indexes for audit. Never roll back to an earlier approval."""
    from .invalidation import invalidate_stale_questions

    active = ws.db.execute("UPDATE mobile_runs SET active=0 WHERE source_uri=? AND active=1", (uri,)).rowcount
    advance_generation(ws, uri)
    problem(ws, uri, reason, state)
    analysis = ws.get("analysis", uri)
    if analysis:
        analysis.update(revision=None, stale_reason=reason)
        ws.put("analysis", uri, analysis)
    if active:
        ws.put("mobile_meta", "state_version", ws.get("mobile_meta", "state_version", 0) + 1)
    invalidate_stale_questions(ws, changed_uris=[uri], reason=reason)
    ws.emit("INDEX_UPDATED", {"withdrawn": uri, "state": state})
    return bool(active)


def registered(ws, node, prior):
    """Called *inside* register, before the node or its event becomes visible."""
    if prior and prior["uri"] == node["uri"] and all(
            prior[f] == node[f] for f in ("stamp", "relative", "kind")):
        return
    ws.put("coverage_meta", "version", ws.get("coverage_meta", "version", 0)+1)
    affected = set()
    from ..disk.source import withdraw as retire_images
    if retire_images(ws,node):
        affected.update(r[0] for r in ws.db.execute("""SELECT r.source_uri FROM mobile_runs r
                         JOIN nodes n ON n.uri=r.source_uri WHERE r.active=1 AND n.is_current=0
                         UNION SELECT n.uri FROM docs d JOIN nodes n ON n.uri=json_extract(d.body,'$.uri')
                         WHERE d.topic='answer' AND n.is_current=0"""))
    if prior:
        if prior["kind"] == "sqlite" or ws.get("mobile_generation", prior["uri"]) is not None:
            affected.add(prior["uri"])
        # Also retire consumers of replaced attachments and descendants of an archive.
        affected.update(r[0] for r in ws.db.execute("""SELECT DISTINCT r.source_uri
            FROM mobile_runs r JOIN json_each(r.body,'$.inputs') i
            JOIN nodes n ON n.uri=json_extract(i.value,'$.uri')
            WHERE r.active=1 AND (n.is_current=0 OR n.uri=?)""", (prior["uri"],)))
    owners = list(sqlite_owners(ws,node))
    affected.update(owner["uri"] for owner in mmkv_owners(ws, node))
    changed_roots = {owner["uri"] for owner in owners}
    # A newly registered manifest (or a sidecar) can turn a previously standalone hash-named
    # document into a governed payload. Withdraw its old attribution before any parser runs.
    for manifest in (node,*owners):
        if manifest["name"].lower()=="manifest.db" and manifest["kind"]=="sqlite":
            from .ios_backup import root_key
            root = root_key(manifest)
            for row in ws.db.execute("""SELECT * FROM nodes WHERE source IS ? AND is_current=1 AND length(name)=40""",
                                     (manifest["source"],)).fetchall():
                if FILE_ID.fullmatch(row["name"]) and root_key(row)==root:
                    affected.add(row["uri"])
                    if ws.get("ios_unlisted",row["uri"]):
                        ws.delete("ios_unlisted",row["uri"])
    if prior:
        changed_roots.add(prior["uri"])
    affected.update(changed_roots)
    # A newly added sidecar was absent from the old image's supplemental inputs.
    for base in changed_roots:
        for image, in ws.db.execute("""SELECT n.uri FROM nodes n JOIN docs d ON d.id=n.uri
                AND d.topic='db_snapshot' WHERE n.source=? AND n.is_current=1""", (base,)).fetchall():
            ws.retire(image)
    logical = set()
    if FILE_ID.fullmatch(node["name"]):
        from .ios_backup import root_key
        logical.update(r[0] for r in ws.db.execute("""SELECT artifact FROM ios_watches w
            JOIN nodes n ON w.artifact=n.uri WHERE root=? AND file_id=? AND n.is_current=1""",
            (root_key(node), node["name"].lower())))
    for source in changed_roots:
        logical.update(r[0] for r in ws.db.execute("""SELECT n.uri FROM nodes n JOIN docs d
            ON d.id=n.uri AND d.topic='ios_binding' WHERE n.source=? AND n.is_current=1""", (source,)))
    for uri in logical:
        ws.retire(uri)
    affected.update(logical)
    for uri in sorted(affected):
        if (ws.get("analysis", uri) or ws.get("mobile_generation", uri) is not None
                or ws.db.execute("SELECT 1 FROM mobile_runs WHERE source_uri=? AND active=1", (uri,)).fetchone()
                or ws.db.execute("SELECT 1 FROM docs WHERE topic='answer' AND json_extract(body,'$.uri')=?",
                                 (uri,)).fetchone()
                or ws.db.execute("""SELECT 1 FROM docs d JOIN json_each(d.body,'$.refs') r
                    WHERE d.topic='calculation' AND json_extract(r.value,'$.uri')=? LIMIT 1""",(uri,)).fetchone()):
            withdraw(ws, uri, "来源或关联文件已变化，等待重新建立一致快照")
        else:
            advance_generation(ws, uri)


def reconcile_inputs(ws, *, opening=False):
    """Recheck legacy runs on open and source identities once per locked query snapshot."""
    with ws.lock:
        if not ws.get("mobile_meta", "state_version", 0):
            return
        problems = []
        rows = ws.db.execute("""SELECT source_uri, json_extract(body,'$.inputs'), json_extract(body,'$.context.relative')
            FROM mobile_runs WHERE active=1""")
        checked = set()
        for uri, raw, relative in rows:
            try:
                refs = json.loads(raw) if raw else []
                if not refs or refs[0].get("uri") != uri:
                    raise Fault("旧运行缺少来源清单，需重新复核")
                if opening:
                    main = ws.node(uri)
                    if relative != main["relative"]:
                        raise Fault("登记逻辑路径已变化，请复核")
                    check_sqlite_inputs(ws, main, refs)
                for ref in refs:
                    key = ref["uri"], ref["sha256"]
                    if key in checked:
                        continue
                    ws.resolve(ref["uri"])
                    if ws.node(ref["uri"])["sha256"] != ref["sha256"]:
                        raise Fault("移动来源摘要与运行输入不符")
                    checked.add(key)
            except (OSError, Fault, KeyError, ValueError, TypeError, AttributeError) as exc:
                problems.append((uri, str(exc) if isinstance(exc, Fault) else "无法确认旧运行的输入身份"))
        if problems:
            with ws.transaction():
                for uri, reason in problems:
                    withdraw(ws, uri, reason, "REVIEW")
