"""Freeze just the mobile dependencies of an answer, preserving earlier submissions."""
from __future__ import annotations

import hashlib
import json

from ..dependencies import SQLITE_SIDECARS, check_sqlite_inputs, sqlite_companions, sqlite_owners
from ..protocol import Fault, encode
from .store import CURRENT


def _references(ws, answer):
    # A retired node still identifies its parents. Resolving its path here would
    # abort publication exactly when an input has been replaced.
    uris, sidecars = set(), set()
    refs = list(answer.get("related", ()))
    if "signature" in answer:
        refs.extend({"uri":uri} for (uri,) in ws.db.execute("""SELECT DISTINCT source FROM investigation_rows
            WHERE job=? AND section='candidates'""", (answer["signature"]["job"],)))
    if answer.get("rule",{}).get("kind") == "ledger":
        calculation = ws.require("calculation",answer["rule"]["proof"])
        for source in calculation["refs"]:
            refs.append(source)
            refs.extend(source.get("snapshot",{}).get("inputs",()))
            refs.extend(source.get("inputs",()))
    for ref in (answer, *refs):
        uri = ref["uri"]
        while uri and uri not in uris:
            uris.add(uri)
            node = ws.node(uri)
            if node["name"].endswith(SQLITE_SIDECARS):
                sidecars.add(uri)
                uris.update(owner["uri"] for owner in sqlite_owners(ws, node))
            # The logical binding pins this manifest row, payload and snapshot. Re-publishing the
            # inventory because another payload arrived must not invalidate an unrelated field.
            if node["source"] and ws.get("ios_binding", uri):
                break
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
        node = ws.node(uri)
        if issue := ws.get("mobile_problem", uri):
            raise Fault(f"{node['relative']} 无可用的当前解析运行，{issue['reason']}")
        row = ws.db.execute(f"""SELECT r.run_id,({CURRENT}),json_extract(r.body,'$.inputs'),
            coalesce(json_extract(r.summary,'$.snapshot_error'),
                CASE WHEN json_extract(r.summary,'$.wal_status') NOT IN ('verified','empty_wal')
                    OR json_extract(r.summary,'$.unverified_frames') > 0 THEN 'WAL 未完整确认' END)
            FROM mobile_runs r JOIN nodes n ON n.uri=r.source_uri
            WHERE r.active=1 AND r.source_uri=?""", (uri,)).fetchone()
        if not row:
            if sqlite_companions(ws, node):
                raise Fault("SQLite 伴随文件尚未完成一致快照复核")
            continue
        run_id, current, inputs, error = row
        if error:
            raise Fault(f"SQLite 无一致快照，{error}")
        inputs = json.loads(inputs)
        check_sqlite_inputs(ws, node, inputs)
        if not current:
            raise Fault("移动来源已变化，请重新解析并复核后提交")
        # Until a changed WAL is reimported its indexed digest is still valid.
        for entry in inputs:
            ws.resolve(entry["uri"])
        runs[uri] = run_id
        if checked_runs is not None:
            checked_runs[uri] = run_id
    return runs


def mobile_snapshot(ws, question, answer, *, references=None, checked_runs=None):
    """Called under the case lock. Unrelated runs may advance state_version."""
    version = ws.get("mobile_meta", "state_version", 0)
    runs, decisions = {}, 0
    references = references or _references(ws, answer)
    if version or ws.on_registered:
        runs = _active_runs(ws, references, checked_runs)
    if version:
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


def bind_snapshot(ws,answer,snapshot):
    if len(encode(snapshot["runs"]))>800:
        runs = snapshot.pop("runs")
        ws.put("answer_runs",answer["id"],runs)
        snapshot.update(runs_ref=answer["id"],run_count=len(runs),runs_sha256=hashlib.sha256(encode(runs)).hexdigest())
    answer["mobile_snapshot"] = snapshot


def full_snapshot(ws,answer):
    saved = answer.get("mobile_snapshot")
    if not saved or "runs_ref" not in saved:
        return saved
    runs = ws.require("answer_runs",answer["id"])
    if (saved["runs_ref"]!=answer["id"] or len(runs)!=saved["run_count"]
            or hashlib.sha256(encode(runs)).hexdigest()!=saved["runs_sha256"]):
        raise Fault("移动运行清单与原提交不符")
    return dict(saved,runs=runs)


def stale_reason(ws, question, answer, *, checked_runs=None):
    if question.get("stale_reason") or question["state"] == "STALE":
        return question.get("stale_reason") or "已过期"
    try:
        saved = full_snapshot(ws,answer)
    except Fault as exc:
        return str(exc)
    if saved is None:
        if answer and (question["track"] == "mobile" or ws.get("mobile_problem", answer["uri"])):
            return "旧提交缺少可复核的移动运行快照"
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


def invalidate_stale_questions(ws, *, changed_uris=None, changed_targets=None, reason=None):
    """Invalidate current bindings inside the publishing transaction, never edit an answer."""
    sources = {changed_uris} if isinstance(changed_uris, str) else set(changed_uris or ())
    targets = {changed_targets} if isinstance(changed_targets, str) else set(changed_targets or ())
    explicit_reason = reason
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
                    media = answer.get("verification",{}).get("media")
                    if media:
                        references.add("media:"+media["id"])
                    if "signature" in answer and any(str(t).startswith("media:") for t in targets):
                        references.update("media:"+row[0] for row in ws.db.execute(
                            """SELECT json_extract(body,'$.evidence.id') FROM investigation_rows
                               WHERE job=? AND section='candidates' AND json_extract(body,'$.evidence.kind')='media'""",
                            (answer["signature"]["job"],)))
                    affected = targets & (references | {qid, answer.get("entity")})
                if not affected:
                    continue
                reason = explicit_reason or ("关联移动裁决已变化" if targets else "移动来源或模板版本已变化")
            question["stale_reason"] = reason
            if question["state"] == "SUBMITTED":
                question["state"] = "STALE"
            ws.put("question", qid, question)
            ws.emit("QUESTIONS_CHANGED", {"qid": qid, "state": question["state"], "stale_reason": reason})
            stale.append(qid)
    return stale
