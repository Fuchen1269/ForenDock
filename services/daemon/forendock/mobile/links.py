"""Reviewable evidence edges, scoped to registered inputs of current runs."""
from __future__ import annotations

import hashlib
import itertools
from collections import defaultdict
from pathlib import PurePosixPath

from ..dependencies import SQLITE_SIDECARS, mobile_attachment
from ..native.archives import safe_path
from ..protocol import Fault, encode
from .observations import relative_files
from .reconcile import _active

KINDS = {"identity", "attachment", "orphan"}
STATES = {"MATCHED", "SUPPORTED", "CANDIDATE", "MISSING", "AMBIGUOUS", "OUT_OF_SCOPE",
          "CONFLICT", "ORPHAN", "ACCEPTED", "REJECTED"}
THUMBS = {"thumbnails", "thumbnail", "thumb", "thumbs", "thumbcache"}


def _ref(row):
    names = ("source_uri", "obs_id", "run_id", "app_family", "app_package", "device", "user_space", "account_id",
             "locator", "event_type")
    return {k: row.get(k) for k in names}


def _edge(kind, left, right, status, basis, counter):
    target = "link:"+hashlib.sha256(encode([kind, left, right])).hexdigest()
    return dict(target_id=target, kind=kind, left=left, right=right, status=status,
                basis=basis, counterevidence=counter, original_status=status)


def _file(path, node):
    thumbnail = any(p.casefold() in THUMBS for p in PurePosixPath(path).parts[:-1])
    return dict(source_uri=node["uri"], path=path, sha256=node["sha256"], size=node["size"],
                rendition="thumbnail" if thumbnail else "file")


def _files(store, runs):
    for run in runs:
        main = store.ws.node(run["source_uri"])
        if main["name"].casefold() == "manifest.db":
            continue
        if uri := run["context"].get("manifest_uri"):
            manifest = store.ws.node(uri)
            refs = [store.ws.node(i["uri"]) for i in run["inputs"] if i["uri"] not in (main["uri"],uri)
                    and i["role"] not in {"wal", "shm", "journal"}]
            roots = dict(relative_files(manifest, refs))
            for path, ref in relative_files(main, refs):
                if path not in roots:
                    roots[path] = ref
                elif ref["uri"] != roots[path]["uri"]:
                    yield run["run_id"], _file(path, ref)
            for path, ref in roots.items():
                yield run["run_id"], _file(path, ref)
            continue
        inputs = (store.ws.node(i["uri"]) for i in run["inputs"] if i["uri"] != main["uri"])
        for path, ref in relative_files(main, inputs):
            if ref["name"].endswith(SQLITE_SIDECARS) or not mobile_attachment(PurePosixPath(path),ref.get("kind")):
                continue
            yield run["run_id"], _file(path, ref)


def _attachments(store, runs, observations, attachments):
    exact, filenames, all_files = defaultdict(list), defaultdict(list), {}
    for run, ref in _files(store, runs):
        exact[run, ref["path"]].append(ref)
        filenames[run, PurePosixPath(ref["path"]).name].append(ref)
        all_files[ref["source_uri"]] = ref
    used = set()
    for a in attachments:
        run, path = a["run_id"], a.get("path")
        obs = observations.get((run, a.get("obs_id")), a)
        left = dict(_ref(obs), path=path, role=a.get("role"), declared_sha256=a.get("declared_sha256"),
                    declared_size=a.get("declared_size"))
        if not isinstance(path, str) or not safe_path(path):
            yield _edge("attachment", left, None, "OUT_OF_SCOPE", ["reported_path"], ["unsafe_path"])
            continue
        reported = PurePosixPath(path)
        direct = exact.get((run, reported.as_posix()), ())
        alternatives = direct or filenames.get((run, reported.name), ())
        if not alternatives:
            yield _edge("attachment", left, None, "MISSING", ["relative_path"], ["no_registered_file"])
        for ref in alternatives:
            used.add(ref["source_uri"])
            basis, negative = ["registered_input", "relative_path" if direct else "basename"], []
            if not direct:
                negative.append("path")
            if len(alternatives) > 1:
                negative.append("non_unique")
            if ref["rendition"] == "thumbnail":
                basis.append("thumbnail_path")
            for key in ("sha256", "size"):
                if (claimed := left["declared_"+key]) is not None:
                    (basis if str(claimed).casefold() == str(ref[key]).casefold() else negative).append(key)
            state = ("CONFLICT" if {"sha256", "size"}.intersection(negative) else
                     "AMBIGUOUS" if len(alternatives) > 1 else "MATCHED" if direct else "CANDIDATE")
            yield _edge("attachment", left, ref, state, basis, negative)
    for uri, ref in all_files.items():
        if uri not in used:
            yield _edge("orphan", None, ref, "ORPHAN", ["registered_input"], ["no_reference"])


def _identities(rows, roots):
    ids, names = defaultdict(list), defaultdict(list)
    seen = set()
    for row in rows:
        if row.get("source_kind") in {"draft", "fts_index", "index_candidate", "page_residual",
                                       "wal_history", "cache_only", "notification_only"}:
            continue
        if row.get("im_role") in {"identity","forward","quote","unknown"}:
            continue
        contact = row.get("source_kind") == "identity_table"
        family = row.get("im_scope",row.get("app_family"))
        if not family or family == "unknown":
            continue
        for field, label in (("chat_id", "chat_name"), ("sender_id", "sender_name")):
            value = row.get(field)
            if type(value) not in (str, int) or not str(value).strip() or value in (0, "0"):
                continue
            # In these tables user and channel identifiers are separate key spaces.
            role = field if row.get("im_role") else None
            key = family, role, encode(value)
            unique = row["run_id"], key, field, (row["obs_id"] if contact else None)
            if unique in seen:
                continue
            seen.add(unique)
            ref = dict(_ref(row), field=field, value=value, label=row.get(label), contact=contact)
            ids[key].append(ref)
            if contact and isinstance(ref["label"], str) and ref["label"]:
                names[family,role,ref["label"]].append(ref)
    for group in ids.values():
        for left, right in itertools.combinations(group, 2):
            if left["run_id"] == right["run_id"] and left["contact"] == right["contact"]:
                continue
            negative = [k for k in ("device", "app_package", "user_space", "account_id")
                        if left.get(k) != right.get(k)]
            if left["run_id"]!=right["run_id"]:
                negative.extend(k for k in ("device","app_package","user_space","account_id")
                                if (not left.get(k) or left.get(k)=="unknown") and k not in negative)
            if left["label"] and right["label"] and left["label"] != right["label"]:
                negative.append("label")
            if roots[left["run_id"]] != roots[right["run_id"]]:
                negative.append("source_root")
            support = not negative and (left["contact"] or right["contact"])
            yield _edge("identity", left, right, "SUPPORTED" if support else "CANDIDATE",
                        ["app_family", "typed_id"], negative)
    for group in names.values():
        for left, right in itertools.combinations(group, 2):
            if encode(left["value"]) != encode(right["value"]):
                yield _edge("identity", left, right, "CONFLICT", ["nickname"], ["typed_id"])


def _base(store, kind):
    runs = store.runs()
    if kind != "identity":
        attachments = store._rows("attachments")
        refs = {(a["run_id"], a.get("obs_id")) for a in attachments}
        rows = {(row["run_id"], row["obs_id"]): row for row in store.observations()
                if (row["run_id"], row["obs_id"]) in refs} if refs else {}
        yield from _attachments(store, runs, rows, attachments)
    if kind in (None, "identity"):
        roots = {}
        for run in runs:
            node = store.ws.node(run["source_uri"])
            path = node["relative"] if node["source"] else node["path"]
            roots[run["run_id"]] = (node["source"], PurePosixPath(path).parent)
        yield from _identities(store.observations(), roots)


def find(store, *, uri=None, obs_id=None, kind=None, status=None):
    if kind is not None and kind not in KINDS or status is not None and status not in STATES:
        raise Fault("未知关系种类或状态")
    if uri is not None:
        store.ws.resolve(uri)
    decisions = defaultdict(list)
    for decision in store.decisions():
        if decision["target_id"].startswith("link:"):
            decisions[decision["target_id"]].append(decision)
    for edge in _base(store, kind):
        if kind and kind != edge["kind"]:
            continue
        sides = [ref for ref in (edge["left"], edge["right"]) if ref]
        if uri and not any(ref["source_uri"] == uri for ref in sides):
            continue
        if obs_id and not any(ref.get("obs_id") == obs_id for ref in sides):
            continue
        key = edge["target_id"]
        trace = decisions.get(key, [])
        if trace:
            edge["history"] = [{k: d[k] for k in ("version", "action", "reason", "created")} for d in trace]
            if current := _active(trace).get(key):
                edge.update(status="ACCEPTED" if current["action"] == "accept_link" else "REJECTED",
                            decision_version=current["version"], reason=current["reason"])
        if status is None or status == edge["status"]:
            yield edge


def decide(store, target, action, reason, version):
    if action not in ("accept_link", "reject_link", "revert"):
        raise Fault("无效的关系操作")
    edge = next((e for e in find(store) if e["target_id"] == target), None)
    if not edge or not edge["left"] or not edge["right"]:
        raise Fault("关系端点不存在或已变化")
    if action == "revert" and "decision_version" not in edge:
        raise Fault("此关系没有可撤回的裁决")
    if action == "accept_link" and edge["original_status"] == "CONFLICT":
        raise Fault("不能将身份键、内容摘要或大小矛盾的关系确认为匹配")
    if action == "accept_link" and edge["kind"] == "attachment":
        for candidate in find(store, kind="attachment", status="ACCEPTED", obs_id=edge["left"]["obs_id"]):
            if candidate["left"] == edge["left"] and candidate["target_id"] != target:
                raise Fault("同一引用已有其他已确认附件，请先撤回")
    uris = [edge[side]["source_uri"] for side in ("left", "right")]
    evidence = {k: edge[k] for k in ("kind", "left", "right", "basis", "counterevidence")}
    return store.decide(target, action, reason, version, source_uris=uris, link=evidence)


def apply(store, attachments):
    """A review affects the projection only. Stored attachment rows never change."""
    if not attachments or not store.db.execute(
            "SELECT 1 FROM mobile_decisions WHERE target_id LIKE 'link:%' LIMIT 1").fetchone():
        return attachments
    by_ref = defaultdict(list)
    for decision in _active(store.decisions()).values():
        link = decision.get("link")
        if link and link["kind"] == "attachment":
            left = link["left"]
            by_ref[left["run_id"], left["obs_id"], left["role"], left["path"]].append(decision)
    for a in attachments:
        for decision in by_ref[a["run_id"], a.get("obs_id"), a.get("role"), a.get("path")]:
            right = decision["link"]["right"]
            if decision["action"] == "accept_link":
                a.update(mapped_uri=right["source_uri"], sha256=right["sha256"], review=decision["version"])
            elif a.get("mapped_uri") == right["source_uri"]:
                a.update(mapped_uri=None, sha256=None, review=decision["version"])
    return attachments
