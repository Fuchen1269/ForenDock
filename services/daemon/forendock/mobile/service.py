"""Bounded mobile control-plane operations on the active case."""
from __future__ import annotations

import os
import json
from functools import partialmethod
from itertools import chain, islice
from pathlib import Path

from ..dependencies import sqlite_companions, wal_companion
from ..protocol import BUDGET, Fault, encode, page, result
from . import custom_rules, links, lookup, matches
from .benchmark import evaluate_five_way, ex14_dataset
from .ledger import reconcile_ledger
from .message_pages import MessagePages
from .reconcile import HASH, STATES, _active, compare_sources, decision_sources, fused_view, fused_windows, timestamp, trace_evidence
from .store import MobileStore


def _pieces(rows, budget, first=0):
    """An oversized logical row can be reassembled by concatenating its UTF-8 JSON pieces."""
    for index, row in enumerate(rows,first):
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


LAYERS = {"system_record":"system", "primary_table": "primary", "fts_index": "index", "index_candidate": "index_candidate",
          "draft": "draft", "group_member": "member", "identity_table": "identity", "backup_manifest": "backup",
          "page_residual": "residual", "wal_history": "history", "desktop_export": "export",
          "vendor_report": "report", "cache_only": "cache", "notification_only": "notification",
          "media_index": "media_index", "embedded_forward": "embedded",
          "social_feed": "social_feed", "social_comment": "social_comment", "favorite_item": "favorite_item"}


def _message(item):
    # Full candidates and raw objects are accessible through trace(obs_id).
    names = ("target_id", "obs_id", "run_id", "source_uri", "source_role", "locator", "device", "user_space", "app_family",
             "attribution", "namespace", "chat_id", "msg_id", "version_tag", "record_status", "event_type", "sender_id",
             "sender_name", "sent_ts", "sent_ns", "edit_ts", "body_text", "reply_to_msg_id", "url", "card_title",
             "attachment", "body_source", "wal_snapshot", "weak_reason", "conflicts", "adjudications",
             "source_group_count", "confirmed_independent_count", "unknown_source_count",
             "independent_source_count", "layer", "source_kind", "local_msg_id", "server_msg_id",
             "sender_candidates", "sender_conflict", "direction", "media_type", "source_fields", "input_form", "chat_name",
             "row_conflicts", "tl_status", "account_id", "app_package", "hits", "evidence_state")
    return {k: item[k] for k in names if item.get(k) is not None}


class MobileService:
    def __init__(self, ws, engine=None):
        self.ws, self.engine = ws, engine
        self.store = MobileStore(ws)
        self.history_anchors = {}
        self.message_pages = MessagePages()

    def progress(self, uri, cursor=0):
        from .streaming import progress
        return progress(self.ws, uri, cursor)

    def coverage(self, level="file", state=None, uri=None, table=None, line=None, app_family=None,
                 expected_version=None, cursor=0):
        from .coverage import Coverage
        with self.store.read():
            version = self.ws.get("coverage_meta", "version", 0) + self.store.version()
            if expected_version is not None and expected_version != version:
                raise Fault("解析覆盖已变化，请从第一页重新核对")
            model = Coverage(self.ws, self.store, uri, table, line, app_family)
            records, meta = model.report(level, state)
            return _page("本案解析覆盖与未处理项", records, cursor, level=level, state_version=version, **meta)

    def inventory(self, cursor=0, platform=None, app_family=None, user_space=None, scope="current"):
        if scope not in {"current", "runs", "issues"}:
            raise Fault("来源范围应为 current、runs 或 issues")
        with self.store.read():
            version = self.store.version()
            runs = self.store.runs(history=scope == "runs")
            bindings = {key: entry for key, entry in _active(self.store.decisions()).items()
                        if entry["action"] == "confirm_mapping"}
            issues = {i["source_uri"]: i for i in self.ws.docs("mobile_problem")
                      if self.ws.node(i["source_uri"])["is_current"]}
            for r in runs:
                if r["active"] and (error := r["summary"].get("snapshot_error")):
                    issues[r["source_uri"]] = dict(source_uri=r["source_uri"], state="PARTIAL", reason=error)
            if scope == "issues":
                from .context import classify_source
                records = []
                for uri, issue in issues.items():
                    node = self.ws.node(uri)
                    context = classify_source(node)
                    if any(v is not None and v != context[k] for k, v in
                           (("platform", platform), ("app_family", app_family), ("user_space", user_space))):
                        continue
                    refs = [dict(uri=n["uri"], sha256=n["sha256"], relative=n["relative"])
                            for n in [node, *sqlite_companions(self.ws, node)]]
                    records.append(dict(issue, relative=node["relative"], inputs=refs))
                return _page("未能确认当前快照的来源", records, cursor, state_version=version)

        def rows():
            for run in runs:
                ctx, summary = run["context"], run["summary"]
                if platform is not None and ctx["platform"] != platform:
                    continue
                if app_family is not None and ctx["app_family"] != app_family and app_family not in summary.get("families", {}):
                    continue
                if user_space is not None and ctx["user_space"] != user_space:
                    continue
                if scope == "runs":
                    yield dict(run, status="CURRENT" if run["active"] else "STALE",
                               issue=issues.get(run["source_uri"]))
                    continue
                if ctx["source_uri"] in bindings:
                    ctx = dict(ctx, identity_mapping=bindings[ctx["source_uri"]])
                yield dict(ctx, run_id=run["run_id"], parser_version=run["parser_version"], counts=run["counts"],
                           queues=summary.get("queues", {}), partial=summary.get("partial", False),
                           semantic_partial=summary.get("semantic_partial", False),
                           telegram=summary.get("telegram"), recovery=summary.get("recovery"),
                           segments=summary.get("segments",0), resumed_segments=summary.get("resumed_segments",0),
                           verified_commits=summary.get("commits"), replayed_commits=summary.get("replayed_commits"),
                           unreplayed=summary.get("unreplayed"),
                           families=summary.get("families", {}), wal_status=summary.get("wal_status"))
        return _page("移动来源与解析覆盖", rows(), cursor, state_version=version, issue_count=len(issues))

    def threads(self, **params):
        from .threads import page
        return page(self.store, **params)

    def messages(self, app_family=None, user_space=None, chat_id=None, sender=None, text="", source_role=None,
                 view="fused", include_history=False, attachment_sha256=None, since=None, until=None, cursor=0,
                 msg_id=None, layer=None, expected_version=None):
        if layer is not None and layer not in {*LAYERS.values(), "other"}:
            raise Fault("未知移动证据层")
        start = timestamp(since, strict=True) if since is not None else None
        end = timestamp(until, strict=True) if until is not None else None
        if start is not None and end is not None and start > end:
            raise Fault("起始时间晚于截止时间")
        if attachment_sha256 is not None and (not isinstance(attachment_sha256, str)
                                             or not HASH.fullmatch(attachment_sha256)):
            raise Fault("请使用完整的附件 SHA-256")
        busy = bool(self.engine and self.engine.busy)
        if view not in ("raw_only","report_only","fused"):
            raise Fault("未知移动视图")
        filters = dict(view=view, app_family=app_family, user_space=user_space, chat_id=chat_id,
                       include_history=include_history, source_role=source_role)

        def rows(focus, items):
            refs = None
            if attachment_sha256:
                refs = {(a["run_id"], a.get("obs_id")) for a in self.store.attachments(focus=focus)
                        if (a.get("sha256") or "").lower() == attachment_sha256.lower()}
            if text:
                hits = {(o["run_id"], o["obs_id"]): matches.find(o, text, self.store.db)
                        for o in self.store.observations(query=text, focus=focus)}
            for item in items:
                item["layer"] = LAYERS.get(item.get("source_kind"), "other")
                if layer is not None and layer != item["layer"]:
                    continue
                if msg_id is not None and (type(item.get("msg_id")) not in (int, str) or str(item["msg_id"]) != msg_id):
                    continue
                originals = {(s["run_id"], s["obs_id"]) for s in item["sources"]}
                if refs is not None and refs.isdisjoint(originals):
                    continue
                if sender is not None:
                    names = ("sender_id", "sender_name")
                    senders = [v for k in names for v in item["candidates"].get(k, ())]
                    senders.extend(c for d in item.get("row_conflicts", ()) if d["field"] in names for c in d["candidates"])
                    if not any(str(c["value"]) == str(sender) for c in senders):
                        continue
                if text:
                    item["hits"] = matches.grouped(item, hits, text)
                    if not item["hits"]:
                        continue
                if start is not None or end is not None:
                    when = timestamp(item["sent_ts"], item.get("sent_ns", 0))
                    if when is None or start is not None and when < start or end is not None and when > end:
                        continue
                yield _message(item)

        with self.store.read():
            version = self.store.version()
            if expected_version is not None and (type(expected_version) is not int or version!=expected_version):
                raise Fault("消息来源或裁决已变化，请从首页重新查阅")
            meta = dict(state_version=version,view=view,incomplete_index=busy)
            query = [filters,msg_id,start,end,sender,layer,text,attachment_sha256]
            key, plan = self.message_pages.query(query,meta)

            def select():
                return lookup.candidates(self.ws.db, msg_id=msg_id, start=start, end=end, text=text,
                                         fts=self.store.fts, attachment_sha256=attachment_sha256)

            replay = include_history and lookup.needs_replay(self.ws.db)
            windows = None if replay else lookup.prefix(
                self.store, view, source_role, lambda: plan.focus(select,lookup.SPARSE))
            if windows is None:
                items = rows(None, fused_view(self.store, **filters))
                return _page("移动消息与证据引用", items, cursor, **meta)

            def chunks(mark):
                for subset, items, after in fused_windows(self.store, windows, resume=mark, **filters):
                    yield rows(subset,items) if items else (), after

            return self.message_pages.read(key,cursor,chunks,_pieces,**meta)

    def history(self, uri=None, table=None, tier=None, cursor=0, run_id=None, state=None, section="events"):
        if section != "events":
            from .history_catalog import page as catalog_page
            if table is not None or tier is not None or state is not None:
                raise Fault("表、层级和恢复状态只适用于历史事件")
            with self.store.read():
                return catalog_page(self.store,self.history_anchors,section,uri,run_id,cursor)
        from .recovery import STATES as recovery_states
        if state is not None and state not in recovery_states:
            raise Fault("不认识的恢复状态")

        from .paging import offset_page
        with self.store.read():
            version = self.store.version()
            status = "CURRENT"
            if run_id is not None:
                runs = self.store.runs(source_uri=uri, run_id=run_id, history=True)
                if not runs:
                    raise Fault("找不到所选来源的历史运行")
                status = "CURRENT" if runs[0]["active"] else "STALE"

            def rows(seq):
                for number,item in self.store.seek_history(seq, uri, run_id, table, tier, state):
                    if run_id is not None:
                        item["run_status"] = status
                    yield number, encode(item).decode()
            query = (version, uri, run_id, table, tier, state)
            return offset_page("所选运行的观察记录，过期运行仅供复核" if run_id else "已提交历史与分级残留",
                               rows, cursor, self.history_anchors, query, state_version=version,
                               run_id=run_id, run_status=status)

    def diff(self, left_uri=None, right_uri=None, app_family=None, user_space=None, chat_id=None,
             status=None, include_history=False, cursor=0):
        if status is not None and status not in (*STATES, "weak_candidate"):
            raise Fault("未知移动差异状态")
        if type(cursor) is not int or not 0 <= cursor < 2**53:
            raise Fault("无效的移动分页游标")
        with self.store.read():
            version = self.store.version()
            query = encode([version,left_uri,right_uri,app_family,user_space,chat_id,status,include_history])
            db = self.ws.db
            db.execute("CREATE TEMP TABLE IF NOT EXISTS mobile_diff_scope(query BLOB,summary TEXT)")
            db.execute("CREATE TEMP TABLE IF NOT EXISTS mobile_diff_pages(pos INTEGER PRIMARY KEY,body BLOB)")
            prior = db.execute("SELECT summary FROM temp.mobile_diff_scope WHERE query=?",(query,)).fetchone()
            if prior:
                meta = json.loads(prior[0])
            else:
                comparison = compare_sources(self.store, left_uris=left_uri, right_uris=right_uri, app_family=app_family,
                                             user_space=user_space, chat_id=chat_id, include_history=include_history)
                meta = dict(summary=comparison["summary"],state_version=version)
                # A complete comparison can have many more field details than messages.
                # Keep one physical result in the active case connection, released on case close.
                pieces = _pieces(self._differences(comparison,status),BUDGET-len(encode(meta))-96)
                with self.ws.transaction():
                    db.execute("DELETE FROM temp.mobile_diff_scope")
                    db.execute("DELETE FROM temp.mobile_diff_pages")
                    db.executemany("INSERT INTO temp.mobile_diff_pages VALUES(?,?)",
                                   ((i,encode(row)) for i,row in enumerate(pieces)))
                    db.execute("INSERT INTO temp.mobile_diff_scope VALUES(?,?)",(query,encode(meta).decode()))
            records = db.execute("SELECT body FROM temp.mobile_diff_pages WHERE pos>=? ORDER BY pos LIMIT 51",(cursor,))
            data = page((json.loads(row[0]) for row in records),cursor,budget=BUDGET-len(encode(meta))-96)
            return result("逐键逐字段对账",dict(meta,**data))

    @staticmethod
    def _differences(comparison,status):
        for item in comparison["items"]:
            if status is not None and item["status"]!=status:
                continue
            if len(encode(item))>3200:
                # Retain the key and all source pointers. Field values page separately.
                yield {**item,"fields":{k:v["status"] for k,v in item["fields"].items()},"paged_fields":True}
                for name,field in item["fields"].items():
                    yield dict(target_id=item["target_id"],field=name,detail=field)
            else:
                yield item
        if status is None or status=="weak_candidate":
            for item in comparison["weak_candidates"]:
                yield dict(item,status="weak_candidate")

    def links(self, uri=None, obs_id=None, kind=None, status=None, expected_version=None, cursor=0):
        with self.store.read():
            version = self.store.version()
            if expected_version is not None and version != expected_version:
                raise Fault("移动来源已变化，请重新查看关系")
            rows = links.find(self.store, uri=uri, obs_id=obs_id, kind=kind, status=status)
            return _page("登记附件与身份关系", rows, cursor, state_version=version)

    def trace(self, obs_id=None, field=None, attachment_sha256=None, chat_id=None, msg_id=None, cursor=0):
        with self.store.read():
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
                or not reason.strip() or action not in ("accept", "accept_value", "reject_merge", "confirm_mapping",
                                                        "revert", "accept_link", "reject_link")):
            raise Fault("请指定裁决目标、动作与依据")
        if action == "confirm_mapping":
            alias = value.get("canonical_namespace", value.get("namespace")) if isinstance(value, dict) else value
            if not isinstance(alias, str) or not alias.strip():
                raise Fault("请提供已确认的命名空间")
            if isinstance(value, dict):
                if "identity_field" in value and value["identity_field"] not in ("server_msg_id", "local_msg_id"):
                    raise Fault("身份字段须选择已解析的本地或服务器消息编号")
                for key in ("chat_id", "msg_id"):
                    if key in value and (type(value[key]) not in (str, int) or not str(value[key]).strip()):
                        raise Fault("映射中的会话和消息编号须为整数或非空文本")
        with self.ws.transaction():
            if type(expected_version) is not int or expected_version != self.store.version():
                raise Fault("移动研判版本已更新，请重新核对")
            if target_id.startswith("link:") or action in ("accept_link", "reject_link"):
                if source_uri is not None or value is not None or note:
                    raise Fault("关系两端由登记记录确定")
                with self.store.read():
                    decision = links.decide(self.store, target_id, action, reason, expected_version)
                    return result("已记录关系裁决", dict(version=decision["version"], state_version=decision["version"],
                                                     action=action, target_id=target_id))
            if source_uri is not None:
                source_uri = self.ws.node(source_uri)["uri"]
            refs = decision_sources(self.store, target_id, source_uri, revert=action == "revert",
                                    accepted=action in ("accept", "accept_value"), value=value)
            # Only direct Python callers can attach a free-form label to an explicit source.
            if not refs and (registered_only or not source_uri or target_id.startswith(("mobile:", "vfs://"))):
                raise Fault("移动裁决目标已变化，请重新核对")
            if source_uri is not None and refs and source_uri not in refs:
                raise Fault("采纳来源与移动裁决目标不符")
            if action in ("accept", "accept_value") and len(set(refs)) > 1 and source_uri is None and value is None:
                raise Fault("多来源裁决须指定采纳值或来源")
            decision = self.store.decide(target_id, action, reason, expected_version, source_uri=source_uri,
                                         source_uris=refs, value=value, note=note,
                                         explicit_source=source_uri is not None)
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
            if any(s["size"] and s["relative"].endswith("-journal") for s in sqlite_companions(self.ws, node)):
                raise Fault("已登记非空回滚日志，无法确认一致快照")
            if node["source"]:
                refs = self.ws.db.execute("SELECT * FROM nodes WHERE source=? AND is_current=1", (node["source"],))
            else:
                prefix = str(Path(node["path"]).parent / "_")[:-1]
                upper = prefix[:-1] + chr(ord(os.sep) + 1)
                refs = self.ws.db.execute("""SELECT * FROM nodes WHERE area='raw_evidence' AND is_current=1
                                          AND path>=? AND path<?""", (prefix, upper))
            files = [dict(r) for r in refs if r["uri"] != node["uri"]]
        return node, files

    def template(self, action, uri=None, name=None, rule=None, expected_version=None, cursor=0, rollback_version=None,
                 background=False,job_id=None,wait=False):
        if background or action=="result":
            handler=self.engine.resumable.get("mapping") if self.engine else None
            if not handler:
                raise Fault("此案件未启用映射队列")
            if action=="result" and job_id and not background:
                return handler.preview_rows(job_id,cursor)
            if cursor or job_id or not background:
                raise Fault("请按任务编号读取预览，或开始新的映射任务")
            return handler.start(action,uri,name,rule,expected_version,rollback_version,wait)
        if job_id or wait:
            raise Fault("任务编号与等待只用于后台模板任务")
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
        if action=="save":
            with self.ws.transaction():
                if uri is not None:
                    self.ws.resolve(uri)
                revision=custom_rules.save_template(self.store,rule,expected_version)
                return result("已保存映射模板",dict(name=revision["name"],version=revision["version"]))
        from .template_jobs import activate, revision_for
        if rollback_version is None and action=="rollback" and rule is not None:
            rollback_version=rule.get("version") if isinstance(rule,dict) else rule
        with self.ws.lock:
            revision=revision_for(self.store,action,name,expected_version,rollback_version)
            all_sources=action=="rollback" and uri is None
            affected=([r["source_uri"] for r in self.store.runs() if r["summary"].get("template_name")==name]
                      if all_sources else [uri])
        staged=[]
        for source in affected:
            node,files=self._group(source)
            staged.append(custom_rules.prepare(self.store,node,revision,files,lambda:None))
        with self.ws.transaction():
            runs=activate(self.store,revision,expected_version,staged)
            if all_sources:
                return result("已回滚模板并重算关联来源",dict(version=self.store.version(),affected=len(runs)))
            run,=runs
            return result("已定向重算映射模板",dict(version=self.store.version(),run_id=run["run_id"],
                                                  source_uri=run["source_uri"],counts=run["counts"]))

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
        return _page("五路字段评测" if supplied else "EX-14 合成演示，不参与实测排名",
                     report.pop("details"), cursor, **report, ranking_eligible=False,
                     dataset_class="CALLER_SUPPLIED" if supplied else "DEMONSTRATION")
