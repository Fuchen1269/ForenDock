"""Freeze just the mobile dependencies of an answer, preserving earlier submissions."""
from __future__ import annotations

import json

from ..dependencies import SQLITE_SIDECARS
from ..protocol import Fault, encode
from .store import CURRENT


def _references(ws, answer):
    # A retired node still identifies its parents. Resolving its path here would
    # abort publication exactly when an input has been replaced.
    uris, sidecars = set(), set()
    for ref in (answer, *answer.get("related", ())):
        uri = ref["uri"]
        while uri and uri not in uris:
            uris.add(uri)
            node = ws.node(uri)
            if node["name"].endswith(SQLITE_SIDECARS):
                sidecars.add(uri)
            uri = node["source"]
    # A paired WAL has no independent publication. A citation directly to
    # the WAL must follow its owning database run when that run is replaced.
    if sidecars and ws.get("mobile_meta", "state_version", 0):
        uris.update(row[0] for row in ws.db.execute("""SELECT r.source_uri FROM mobile_runs r
            JOIN json_each(r.body,'$.inputs') i WHERE r.active=1
            AND json_extract(i.value,'$.uri') IN (SELECT value FROM json_each(?))""",
                                                     (encode(sorted(sidecars)).decode(),)))
    return uris


def _active_runs(ws, references, checked_runs):
    # Cache verification only for this locked report snapshot. A large set
    # of attachments may support many answers in the same export.
    runs = {}
    for uri in sorted(references):
        if checked_runs is not None and uri in checked_runs:
            runs[uri] = checked_runs[uri]
            continue
        row = ws.db.execute(f"""SELECT r.run_id,({CURRENT}),json_extract(r.body,'$.inputs')
            FROM mobile_runs r JOIN nodes n ON n.uri=r.source_uri
            WHERE r.active=1 AND r.source_uri=?""", (uri,)).fetchone()
        if not row:
            continue
        run_id, current, inputs = row
        if not current:
            raise Fault("移动来源已变化，请重新解析并复核后提交")
        # Until a changed WAL is reimported its indexed digest is still valid.
        for entry in json.loads(inputs):
            ws.resolve(entry["uri"])
        runs[uri] = run_id
        if checked_runs is not None:
            checked_runs[uri] = run_id
    return runs


def mobile_snapshot(ws, question, answer, *, references=None, checked_runs=None):
    """Called under the case lock. Unrelated runs may advance state_version."""
    version = ws.get("mobile_meta", "state_version", 0)
    runs, decisions = {}, 0
    if version:
        references = references or _references(ws, answer)
        runs = _active_runs(ws, references, checked_runs)
        refs = encode(sorted(references)).decode()
        decisions = ws.db.execute("""WITH refs(uri) AS (SELECT value FROM json_each(?))
            SELECT coalesce(max(d.version),0) FROM mobile_decisions d
            WHERE d.source_uri IN refs OR d.target_id IN refs
            OR (d.source_uri IS NULL AND d.target_id IN (?,?))
            OR EXISTS (SELECT 1 FROM json_each(d.body,'$.source_uris') WHERE value IN refs)""",
                                  (refs, question["qid"], answer.get("entity"))).fetchone()[0]
    if runs or decisions or question["track"] == "mobile":
        return {"state_version": version, "runs": runs, "decisions_version": decisions}
    return None


def stale_reason(ws, question, answer, *, checked_runs=None):
    if question.get("stale_reason") or question["state"] == "STALE":
        return question.get("stale_reason") or "已过期"
    saved = answer.get("mobile_snapshot")
    if saved is None:
        return None
    references = _references(ws, answer)
    try:
        current = mobile_snapshot(ws, question, answer, references=references, checked_runs=checked_runs)
    except (Fault, OSError):
        return "移动来源或伴随文件已变化或不可用"
    if not isinstance(saved, dict) or not current or saved.get("runs") != current["runs"]:
        return "移动来源的解析运行已变化"
    if saved.get("decisions_version") != current["decisions_version"]:
        return "关联移动裁决已变化"
    # An explicit template rollback can restore an old run id. Check only
    # revisions of the bound sources, even after a change and a change back.
    version = saved.get("state_version")
    if (type(version) is not int or not 0 <= version <= current["state_version"]
            or any(ws.get("mobile_revision", uri, 0) > version for uri in references)):
        return "移动来源或模板版本已变化"
    return None


def invalidate_stale_questions(ws, *, changed_uris=None, changed_targets=None):
    """Invalidate current bindings inside the publishing transaction, never edit an answer."""
    sources = {changed_uris} if isinstance(changed_uris, str) else set(changed_uris or ())
    targets = {changed_targets} if isinstance(changed_targets, str) else set(changed_targets or ())
    stale = []
    with ws.transaction():
        checked_runs = {}
        if sources and not targets:
            version = ws.get("mobile_meta", "state_version", 0)
            for uri in sources:
                ws.put("mobile_revision", uri, version)
        for question in ws.docs("question"):
            if (question["state"] not in ("SUBMITTED", "WAITING_HUMAN")
                    or not question.get("answer_id") or question.get("stale_reason")):
                continue
            qid = question["qid"]
            answer = ws.require("answer", question["answer_id"])
            if changed_uris is None and changed_targets is None:
                reason = stale_reason(ws, question, answer, checked_runs=checked_runs)
                if not reason:
                    continue
            else:
                references = _references(ws, answer)
                references.update(answer.get("mobile_snapshot", {}).get("runs", {}))
                if sources:
                    affected = sources & references
                else:
                    affected = targets & (references | {qid, answer.get("entity")})
                if not affected:
                    continue
                reason = "关联移动裁决已变化" if targets else "移动来源或模板版本已变化"
            question["stale_reason"] = reason
            if question["state"] == "SUBMITTED":
                question["state"] = "STALE"
            ws.put("question", qid, question)
            ws.emit("QUESTIONS_CHANGED", {"qid": qid, "state": question["state"], "stale_reason": reason})
            stale.append(qid)
    return stale
