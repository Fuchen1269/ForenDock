"""Bounded mobile control-plane operations on the active case."""
from __future__ import annotations

import os
from functools import partialmethod
from itertools import chain, islice
from pathlib import Path

from ..dependencies import wal_companion
from ..protocol import BUDGET, Fault, encode, page, result
from . import custom_rules, lookup
from .benchmark import evaluate_five_way, ex14_dataset
from .ledger import reconcile_ledger
from .reconcile import HASH, STATES, compare_sources, decision_sources, fused_view, timestamp, trace_evidence
from .store import MobileStore


def _pieces(rows, budget):
    """An oversized logical row can be reassembled by concatenating its UTF-8 JSON pieces."""
    for index, row in enumerate(rows):
        raw = encode(row)
        if len(raw) < budget:
            yield row
            continue
        text = raw.decode()
        start = part = 0
        while start < len(text):
            end = min(len(text), start + budget - 128)
            while len(encode(text[start:end])) > budget - 128:
                end = (start + end) // 2
            yield dict(row_index=index, part=part, json=text[start:end], last=end == len(text))
            start = end
            part += 1


def _page(title, rows, cursor, **meta):
    if type(cursor) is not int or not 0 <= cursor < 2**53:
        raise Fault("无效的移动分页游标")
    if len(encode(meta)) > BUDGET - 768:
        rows = chain([dict(section="metadata", value=meta)], rows)
        meta = {"paged_metadata": True}
    budget = BUDGET - len(encode(meta)) - 96
    data = page(islice(_pieces(rows, budget), cursor, None), cursor, budget=budget)
    return result(title, {**meta, **data})


def _sections(doc, keys):
    for key in keys:
        for row in doc[key]:
            yield dict(section=key, value=row)


def _message(item):
    # Full candidates and raw objects are accessible through trace(obs_id).
    names = ("target_id", "obs_id", "source_uri", "source_role", "locator", "device", "user_space", "app_family",
             "namespace", "chat_id", "msg_id", "version_tag", "record_status", "event_type", "sender_id",
             "sender_name", "sent_ts", "sent_ns", "edit_ts", "body_text", "reply_to_msg_id", "url", "card_title",
             "attachment", "body_source", "wal_snapshot", "weak_reason", "conflicts", "adjudications",
             "independent_source_count")
    return {k: item[k] for k in names if item.get(k) is not None}


class MobileService:
    def __init__(self, ws, engine=None):
        self.ws, self.engine = ws, engine
        self.store = MobileStore(ws)

    def inventory(self, cursor=0, platform=None, app_family=None, user_space=None):
        with self.ws.lock:
            version = self.store.version()
            runs = self.store.runs()

        def rows():
            for run in runs:
                ctx, summary = run["context"], run["summary"]
                if platform is not None and ctx["platform"] != platform:
                    continue
                if app_family is not None and ctx["app_family"] != app_family and app_family not in summary.get("families", {}):
                    continue
                if user_space is not None and ctx["user_space"] != user_space:
                    continue
                yield dict(ctx, run_id=run["run_id"], parser_version=run["parser_version"], counts=run["counts"],
                           queues=summary.get("queues", {}), partial=summary.get("partial", False),
                           families=summary.get("families", {}), wal_status=summary.get("wal_status"))
        return _page("移动来源与解析覆盖", rows(), cursor, state_version=version)

    def messages(self, app_family=None, user_space=None, chat_id=None, sender=None, text="", source_role=None,
                 view="fused", include_history=False, attachment_sha256=None, since=None, until=None, cursor=0,
                 msg_id=None):
        start = timestamp(since, strict=True) if since is not None else None
        end = timestamp(until, strict=True) if until is not None else None
        if start is not None and end is not None and start > end:
            raise Fault("起始时间晚于截止时间")
        if attachment_sha256 is not None and (not isinstance(attachment_sha256, str)
                                             or not HASH.fullmatch(attachment_sha256)):
            raise Fault("请使用完整的附件 SHA-256")
        busy = bool(self.engine and self.engine.busy)
        with self.ws.lock:
            version = self.store.version()
            focus = None if include_history else lookup.candidates(
                self.ws.db, msg_id=msg_id, start=start, end=end, text=text)
            items = fused_view(self.store, view=view, app_family=app_family, user_space=user_space,
                               chat_id=chat_id, include_history=include_history, source_role=source_role, focus=focus)
            refs = None
            if attachment_sha256:
                refs = {(a["run_id"], a.get("obs_id")) for a in self.store.attachments(focus=focus)
                        if (a.get("sha256") or "").lower() == attachment_sha256.lower()}
            if text:
                hits = {(o["run_id"], o["obs_id"]) for o in self.store.observations(query=text, focus=focus)}

        def rows():
            for item in items:
                if msg_id is not None and (type(item.get("msg_id")) not in (int, str) or str(item["msg_id"]) != msg_id):
                    continue
                originals = {(s["run_id"], s["obs_id"]) for s in item["sources"]}
                if refs is not None and refs.isdisjoint(originals):
                    continue
                if sender is not None and not any(str(c["value"]) == str(sender)
                                                  for k in ("sender_id", "sender_name")
                                                  for c in item["candidates"].get(k, ())):
                    continue
                if text and hits.isdisjoint(originals) and text.casefold() not in encode(item["fields"]).decode().casefold():
                    continue
                if start is not None or end is not None:
                    when = timestamp(item["sent_ts"], item.get("sent_ns", 0))
                    if when is None or start is not None and when < start or end is not None and when > end:
                        continue
                yield _message(item)
        return _page("移动消息与证据引用", rows(), cursor, state_version=version, view=view, incomplete_index=busy)

    def history(self, uri=None, table=None, tier=None, cursor=0):
        with self.ws.lock:
            version = self.store.version()
            rows = self.store.observations(source_uri=uri)
        return _page("已提交历史与分级残留", (r for r in rows if (
            r.get("tier") or r.get("version_tag", "current") != "current" or r.get("source_kind") == "wal_history")
            and (table is None or r.get("table", r.get("locator", {}).get("table")) == table)
            and (tier is None or r.get("tier") == tier)), cursor, state_version=version)

    def diff(self, left_uri=None, right_uri=None, app_family=None, user_space=None, chat_id=None,
             status=None, include_history=False, cursor=0):
        if status is not None and status not in (*STATES, "weak_candidate"):
            raise Fault("未知移动差异状态")
        with self.ws.lock:
            version = self.store.version()
            comparison = compare_sources(self.store, left_uris=left_uri, right_uris=right_uri, app_family=app_family,
                                         user_space=user_space, chat_id=chat_id, include_history=include_history)

        def rows():
            for item in comparison["items"]:
                if status is not None and item["status"] != status:
                    continue
                if len(encode(item)) > 3200:
                    # Retain the key and all source pointers. Field values page separately.
                    yield {**item, "fields": {k: v["status"] for k, v in item["fields"].items()}, "paged_fields": True}
                    for name, field in item["fields"].items():
                        yield dict(target_id=item["target_id"], field=name, detail=field)
                else:
                    yield item
            if status is None or status == "weak_candidate":
                for item in comparison["weak_candidates"]:
                    yield dict(item, status="weak_candidate")
        return _page("逐键逐字段对账", rows(), cursor, summary=comparison["summary"], state_version=version)

    def trace(self, obs_id=None, field=None, attachment_sha256=None, chat_id=None, msg_id=None, cursor=0):
        with self.ws.lock:
            version = self.store.version()
            trace = trace_evidence(self.store, obs_id=obs_id, field=field, attachment_sha256=attachment_sha256,
                                   chat_id=chat_id, msg_id=msg_id, focus=lookup.standalone_trace(self.ws.db, obs_id))
        names = ("missing", "occurrences", "history", "relations", "related", "attachments", "unknowns", "excluded")
        return _page("移动证据与缺失原因", _sections(trace, names), cursor, state_version=version,
                     **{k: v for k, v in trace.items() if k not in names})

    def decide(self, target_id, action, reason, expected_version, source_uri=None, value=None, note="", mapping=None,
               *, registered_only=False):
        if value is None:
            value = mapping
        if (not isinstance(target_id, str) or not target_id.strip() or not isinstance(reason, str)
                or not reason.strip() or action not in ("accept", "accept_value", "reject_merge", "confirm_mapping", "revert")):
            raise Fault("请指定裁决目标、动作与依据")
        if action == "confirm_mapping":
            alias = value.get("canonical_namespace", value.get("namespace")) if isinstance(value, dict) else value
            if not isinstance(alias, str) or not alias.strip():
                raise Fault("请提供已确认的命名空间")
            if isinstance(value, dict):
                for key in ("chat_id", "msg_id"):
                    if key in value and (type(value[key]) not in (str, int) or not str(value[key]).strip()):
                        raise Fault("映射中的会话和消息编号须为整数或非空文本")
        with self.ws.transaction():
            if type(expected_version) is not int or expected_version != self.store.version():
                raise Fault("移动研判版本已更新，请重新核对")
            if source_uri is not None:
                source_uri = self.ws.node(source_uri)["uri"]
            refs = decision_sources(self.store, target_id, source_uri, revert=action == "revert")
            # Only direct Python callers can attach a free-form label to an explicit source.
            if not refs and (registered_only or not source_uri or target_id.startswith(("mobile:", "vfs://"))):
                raise Fault("移动裁决目标已变化，请重新核对")
            if source_uri is not None and refs and source_uri not in refs:
                raise Fault("采纳来源与移动裁决目标不符")
            if action in ("accept", "accept_value") and len(set(refs)) > 1 and source_uri is None and value is None:
                raise Fault("多来源裁决须指定采纳值或来源")
            decision = self.store.decide(target_id, action, reason, expected_version, source_uri=source_uri,
                                         source_uris=refs, value=value, note=note)
            data = dict(version=decision["version"], state_version=decision["version"], action=action)
            if len(encode(decision)) < BUDGET - 64:
                data.update(decision)
            else:
                data["detail_stored"] = True
            return result("已登记移动裁决", data)

    decide_rpc = partialmethod(decide, registered_only=True)

    def _group(self, uri):
        if not uri:
            raise Fault("请提供本案 SQLite 文件指针")
        node = self.ws.node(uri)
        self.ws.resolve(uri)
        if node["kind"] != "sqlite":
            raise Fault("请指定本案已登记的 SQLite 文件")
        # Resolve only registered members from this container or raw evidence folder.
        with self.ws.lock:
            if node["source"]:
                refs = self.ws.db.execute("SELECT * FROM nodes WHERE source=? AND is_current=1", (node["source"],))
            else:
                prefix = str(Path(node["path"]).parent / "_")[:-1]
                upper = prefix[:-1] + chr(ord(os.sep) + 1)
                refs = self.ws.db.execute("""SELECT * FROM nodes WHERE area='raw_evidence' AND is_current=1
                                          AND path>=? AND path<?""", (prefix, upper))
            files = [dict(r) for r in refs if r["uri"] != node["uri"]]
        return node, files

    def template(self, action, uri=None, name=None, rule=None, expected_version=None, cursor=0, rollback_version=None):
        if action in ("discover", "preview"):
            node, files = self._group(uri)
            wal = wal_companion(node, files)
            path = self.ws.resolve(node["uri"])
            wal_path = self.ws.resolve(wal["uri"]) if wal else None
            expected = node["sha256"], wal["sha256"] if wal else None
            with custom_rules._snapshot(path, wal_path, expected=expected) as db:
                if action == "discover":
                    return _page("候选映射表", custom_rules.discover_candidate_tables(db), cursor)
                if rule is None and name:
                    revisions = self.store.templates(name)
                    if revisions:
                        rule = revisions[0]["rule"]
                preview = custom_rules.preview_template(db, rule)
                rows = preview.pop("rows")
                return _page("映射预览与反例", rows, cursor, **preview)
        if action not in ("save", "apply", "rollback") or cursor:
            raise Fault("未知模板操作或写入游标无效")
        with self.ws.transaction():
            if type(expected_version) is not int or self.store.version() != expected_version:
                raise Fault("移动研判版本已更新，请重新核对")
            if action == "save":
                if uri is not None:
                    self.ws.resolve(uri)
                revision = custom_rules.save_template(self.store, rule, expected_version)
                return result("已保存映射模板", dict(name=revision["name"], version=revision["version"]))
            if not name:
                raise Fault("请指定已保存的模板名称")
            if action == "rollback":
                revisions = self.store.templates(name, history=True)
                version = rollback_version
                if version is None:
                    version = rule.get("version") if isinstance(rule, dict) else rule
                if version is None and len(revisions) > 1:
                    version = revisions[-2]["version"]
                custom_rules.rollback_template(self.store, name, version, expected_version)
                if uri is None:
                    affected = [r["source_uri"] for r in self.store.runs() if r["summary"].get("template_name") == name]
                    for source in affected:
                        node, files = self._group(source)
                        custom_rules.rerun_template(self.store, node, name, files=files)
                    return result("已回滚模板并重算关联来源", dict(version=self.store.version(), affected=len(affected)))
            node, files = self._group(uri)
            run = custom_rules.rerun_template(self.store, node, name, files=files)
            return result("已定向重算映射模板", dict(version=self.store.version(), run_id=run["run_id"],
                                                   source_uri=run["source_uri"], counts=run["counts"]))

    def ledger(self, entries, unit="yuan", project=None, cursor=0):
        proof = reconcile_ledger(entries, display_unit=unit, project=project)
        key = proof["digest"]
        sections = ("included", "excluded", "pending_review")
        if len(encode(proof["totals"])) > 1500:
            sections = ("totals", *sections)
        response = _page("移动资金核算与逐笔凭证", _sections(proof, sections), cursor, proof=key,
                         counts={k: len(proof[k]) for k in sections},
                         **{k: v for k, v in proof.items() if k not in sections})
        with self.ws.lock:
            for entry in entries:
                # Keep free-text sources verbatim. Explicit evidence references
                # must resolve in this case before a proof can cite them.
                for field in ("uri", "source_uri"):
                    uri = entry.get(field)
                    if uri is not None:
                        if not isinstance(uri, str):
                            raise Fault("账目来源须为本案检材指针")
                        self.ws.resolve(uri)
            if not cursor:
                with self.ws.transaction():
                    self.ws.put("mobile_ledger", key, proof)
        return response

    def benchmark(self, dataset=None, truth=None, tool_a=None, tool_b=None, native_n=None, fused_f=None,
                  provenance=None, disputed_keys=None, recovery=None, gap_counts=None, cursor=0):
        supplied = any(item is not None for item in (truth, tool_a, tool_b, native_n, fused_f))
        if dataset in ("EX-14", "ex14", "ex-14") or (dataset is None and not supplied):
            if supplied:
                raise Fault("内置评测集不能与另给的五路字段合用")
            params = ex14_dataset()
        elif dataset is None:
            params = dict(truth=truth, tool_a=tool_a, tool_b=tool_b, native_n=native_n, fused_f=fused_f)
        else:
            raise Fault("未知评测数据集")
        for k, value in (("provenance", provenance), ("disputed_keys", disputed_keys),
                         ("recovery", recovery), ("gap_counts", gap_counts)):
            if value is not None:
                params[k] = value
        report = evaluate_five_way(**params)
        return _page("五路字段评测", report.pop("details"), cursor, **report)
