"""Versioned report publication, reversal, and per-field source attribution."""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from types import SimpleNamespace

from ..dependencies import check_sqlite_inputs
from ..native.members import verified_stream
from ..protocol import Fault, encode, result
from ..sqlite_view import view
from ..workspace import now
from . import exports, lookup, validity
from .app_tables import ASCII_LOWER, Tables
from .invalidation import invalidate_stale_questions
from .reconcile import _Evidence, _fuse
from .report_manifest import Plan
from .service import _page
from .streaming import StreamBatch

VERSION = "handoff-5"


class ReportBatch(StreamBatch):
    def __init__(self, ws, plan, spec, node, sides, align):
        self.spec = spec
        self.required = set(plan.required)
        self.missing = Counter()
        self.rejected = self.unlinked = self.width_errors = 0
        files = [plan.node, *sides, *plan.media.values()]
        inputs = [(n["uri"], n["sha256"]) for n in [node, *files]]
        self.digest = hashlib.sha256(encode([VERSION, inputs, align, spec])).hexdigest()
        super().__init__(SimpleNamespace(ws=ws, node=node, check=lambda: None, parse_key=self.digest,
                                         generation=validity.generation(ws, node["uri"]), files=files))
        self.inputs = files
        self.context.update(plan.context(spec, align))
        self.origin = dict(manifest_uri=plan.node["uri"], file=spec["path"], format=spec["format"])
        media = {m["uri"] for m in plan.media.values()}
        self.files = {k: v for k, v in self.files.items() if v["uri"] in media}
        for path, ref in plan.media.items():
            if path in self.files and self.files[path]["uri"] != ref["uri"]:
                del self.files[path]
            else:
                self.files[path] = ref

    def quality(self, raw, columns, locator, extra):
        missing = sorted(self.required - columns.keys())
        self.missing.update(missing)
        width = "headers" in self.summary and len(extra["values"]) != len(self.summary["headers"])
        self.width_errors += int(width)
        self.rejected += int(bool(missing or width or not columns))
        self.gap = dict(missing=missing, width_mismatch=width, unmapped=not columns)

    def add(self, *args, **kwargs):
        item = super().add(*args, **kwargs)
        if item.get("source_kind") == "vendor_report" and any(self.gap.values()):
            self.unknown(item, queue="coverage_queue", error="incomplete_report_record", **self.gap)
        return item

    def attach(self, item, path, *args, **kwargs):
        super().attach(item, path, *args, **kwargs)
        if isinstance(path, str) and path and not self.attachments[-1]["mapped_uri"]:
            self.unlinked += 1

    def prepare(self):
        if self.spec["format"] == "sqlite":
            with view(self.ws, self.node) as (group, snapshot), group.connection() as db:
                tables = Tables(db, self)
                name = self.spec["table"]
                key = name.translate(ASCII_LOWER)
                if tables.names.get(key) != name or key in tables.fts:
                    raise Fault("清单指定的普通表不存在或名称不符")
                self.summary.update(snapshot=snapshot, columns=tables.columns(key))
                for loc, raw in tables.rows(key):
                    exports.report(self, raw, loc)
                self.summary.update(tables.coverage())
        else:
            try:
                with verified_stream(self.ws, self.node, self.check) as stream:
                    exports.export_file(self, stream, "report." + self.spec["format"])
            except UnicodeError as exc:
                raise Fault("报告编码与正文内容不一致") from exc
        self.flush()
        declared = self.spec.get("declared_row_count")
        rejected = self.rejected + self.events["unparsed_region"]
        self.summary.update(rows_seen=self.ordinal, rows_mapped=self.ordinal-rejected, rows_rejected=rejected,
                            missing_fields=dict(self.missing), width_errors=self.width_errors, unmapped_media=self.unlinked,
                            declared_row_count=declared, count_mismatch=declared is not None and self.ordinal != declared)
        if (self.summary["count_mismatch"] or self.unlinked or rejected or self.summary.get("coverage_issues")
                or not self.ordinal and declared != 0):
            self.summary["partial"] = True
        return self.result()


def _header(receipt):
    return {k: v for k, v in receipt.items() if k not in ("reports", "manifest", "issues", "reason", "members")}


class Handoff:
    def __init__(self, ws, store):
        self.ws, self.store = ws, store

    def _check(self, version, reason):
        if not reason.strip():
            raise Fault("请填写交接或撤回依据")
        if version != self.store.version():
            raise Fault("移动研判版本已更新，请重新核对")

    def inspect(self, uri, cursor=0):
        plan = Plan(self.ws, uri)
        with self.store.read():
            return _page("交接清单与已登记成员", plan.sections(), cursor, ready=plan.ready,
                         can_align=plan.can_align, reports=len(plan.reports), media=len(plan.media),
                         issues=len(plan.issues), state_version=self.store.version(), sha256=plan.node["sha256"])

    def _active(self, uri):
        row = self.ws.db.execute("SELECT run_id FROM mobile_runs WHERE source_uri=? AND active=1", (uri,)).fetchone()
        return row[0] if row else None

    def apply(self, uri, expected_version, reason, align=False, order=None):
        from .. import tool_order
        with self.store.read():
            self._check(expected_version, reason)
        plan = Plan(self.ws, uri)
        if not plan.ready:
            raise Fault("交接清单存在未核对的报告、格式或摘要，请先检查成员")
        if align and not plan.can_align:
            raise Fault("共同上游对齐需要设备、空间、应用、账号及上游复核记录")
        work = tool_order.bind_handoff(self.ws,order,plan) if order else None
        for ref in plan.media.values():
            with verified_stream(self.ws, ref, lambda: None):
                pass
        prepared = []
        for spec, node, sides in plan.reports:
            batch = ReportBatch(self.ws, plan, spec, node, sides, align)
            prepared.append((batch, batch.prepare()))
        ident = hashlib.sha256(encode([uri, expected_version, align, reason])).hexdigest()[:24]
        receipt = dict(id=ident, uri=uri, sha256=plan.node["sha256"], handoff_id=plan.doc["handoff_id"],
                       created=now(), reason=reason, aligned=align, issues=plan.issues, manifest=plan.doc,
                       members=plan.items, reports=[], report_count=len(prepared), media_count=len(plan.media),
                       declared_row_count=plan.declared, partial=bool(plan.issues))
        counts = Counter()
        with self.store.read(), self.store._write():
            self._check(expected_version, reason)
            for batch, payload in prepared:
                source = batch.node["uri"]
                before = self._active(source)
                run = self.store.publish_run(batch.node, **payload, files=batch.inputs, inputs_sha256=batch.digest,
                                             parser_version=VERSION, generation=batch.generation)
                if before == run["run_id"]:
                    raise Fault("相同交接已生效，无需重复登记")
                summary = run["summary"]
                receipt["partial"] |= bool(summary.get("partial") or summary.get("semantic_partial"))
                receipt["reports"].append(dict(source_uri=source, prior=before, run_id=run["run_id"],
                                                path=batch.spec["path"], summary=summary))
                counts.update({key: summary[key] for key in ("rows_seen", "rows_mapped", "rows_rejected", "unmapped_media")})
            receipt.update(counts, version=self.store.version())
            receipt["partial"] |= plan.declared is not None and plan.declared != counts["rows_seen"]
            if work:
                receipt["order"] = order
                tool_order.accepted(self.ws,work,receipt)
            self.ws.put("handoff", ident, receipt)
            self.ws.emit("INDEX_UPDATED", dict(handoff=ident, version=receipt["version"]))
        reply = dict(_header(receipt), state_version=receipt["version"], status="ACTIVE")
        if len(encode(reply)) > 4000:
            del reply["handoff_id"]
        return result("已登记报告，存在待核实项目" if receipt["partial"] else "报告已登记", reply)

    def _status(self, receipt):
        if self.ws.get("handoff_revert", receipt["id"]):
            return "REVERTED"
        if any(self._active(row["source_uri"]) != row["run_id"] for row in receipt["reports"]):
            return "STALE"
        return "ACTIVE"

    def list(self, id=None, cursor=0):
        def rows():
            if id is None:
                for raw, in self.ws.db.execute("SELECT body FROM docs WHERE topic='handoff' ORDER BY seq DESC"):
                    receipt = json.loads(raw)
                    yield dict(_header(receipt), status=self._status(receipt))
            else:
                receipt = self.ws.require("handoff", id)
                yield dict(section="registration", value=dict(_header(receipt), reason=receipt["reason"],
                                                              status=self._status(receipt)))
                if event := self.ws.get("handoff_revert", id):
                    yield dict(section="revert", value=event)
                for key in ("manifest", "issues", "members", "reports"):
                    items = [receipt[key]] if key == "manifest" else receipt[key]
                    for entry in items:
                        yield dict(section=key, value=entry)

        with self.store.read():
            return _page("本案交接记录", rows(), cursor, state_version=self.store.version())

    def revert(self, id, expected_version, reason):
        with self.store.read(), self.store._write():
            self._check(expected_version, reason)
            receipt = self.ws.require("handoff", id)
            if self._status(receipt) != "ACTIVE":
                raise Fault("交接已撤回或数据已更新，拒绝覆盖后续分析")
            for item in receipt["reports"]:
                uri, prior = item["source_uri"], item["prior"]
                if prior:
                    saved = self.store.runs(source_uri=uri, run_id=prior, history=True)[0]
                    check_sqlite_inputs(self.ws, self.ws.node(uri), saved["inputs"])
                    for entry in saved["inputs"]:
                        self.store._current_node(entry)
                    if self.ws.node(uri)["relative"] != saved["context"]["relative"]:
                        raise Fault("登记路径已变化，不能恢复旧解析")
                    self.ws.db.execute("UPDATE mobile_sources SET body=? WHERE source_uri=?",
                                       (encode(saved["context"]).decode(), uri))
                self.ws.db.execute("UPDATE mobile_runs SET active=0 WHERE run_id=?", (item["run_id"],))
                if prior:
                    self.ws.db.execute("UPDATE mobile_runs SET active=1 WHERE run_id=?", (prior,))
                validity.advance_generation(self.ws, uri)
                invalidate_stale_questions(self.ws, changed_uris=[uri], reason="报告交接已撤回")
            version = self.store._advance(expected_version)
            self.ws.put("handoff_revert", id, dict(id=id, reason=reason, created=now(), version=version))
            self.ws.emit("INDEX_UPDATED", dict(reverted=id, version=version))
            return result("已撤回交接，保留历史记录", dict(id=id, state_version=version))

    def contribution(self, msg_id, chat_id=None, app_family=None, cursor=0):
        with self.store.read():
            focus = lookup.candidates(self.ws.db, msg_id=msg_id, text="", start=None, end=None)
            evidence = _Evidence(self.store, app_family=app_family, chat_id=chat_id, focus=focus)
            return _page("逐字段支持来源与冲突", contributions(evidence, msg_id), cursor,
                         state_version=self.store.version())


def contributions(evidence, msg_id):
    groups = list(evidence.groups.values()) + [[r] for r in evidence.records if r.weak]
    for group in groups:
        if group[0].base[2] != msg_id:
            continue
        item = _fuse(evidence, group)
        for name in ("chat_id", "msg_id"):
            for rec in group:
                key = rec.row.get("mapped_identity_field", name) if name == "msg_id" else name
                if rec.row.get(key) is None:
                    continue
                detail = rec.details.get(key, {})
                entry = dict(rec.ref(), value=rec.row[key], version_tag=rec.version, identity_field=key)
                entry.update({k: detail[k] for k in ("path", "locator", "raw_value") if k in detail})
                if rec.problem(name):
                    entry["excluded_reason"] = rec.problem(name)
                elif str(item[name]) != str(rec.row[key]):
                    entry["excluded_reason"] = "remapped_identity"
                item["candidates"].setdefault(name, []).append(entry)
                item["fields"][name] = item[name]
        target = item["target_id"]
        yield dict(section="group", target_id=target, **{k: item[k] for k in (
            "chat_id", "msg_id", "version_tag", "conflicts", "sources", "independent_source_count",
            "source_group_count", "confirmed_independent_count", "unknown_source_count")})
        for name, entries in item["candidates"].items():
            decision = item["adjudications"].get(name)
            for entry in entries:
                origin = evidence.sources[entry["source_uri"]]
                supported = ("excluded_reason" not in entry and name in item["fields"] and
                             (not decision or encode(entry["value"]) == encode(decision["value"]) and
                              (not decision.get("explicit_source") or decision.get("source_uri") == entry["source_uri"])))
                yield dict(section="field", target_id=target, field=name, candidate=entry,
                           supports_display=supported, conflict=name in item["conflicts"], decision=decision,
                           upstream=origin.get("upstream"), tool=origin.get("tool_name"),
                           build=origin.get("tool_version"), handoff_id=origin.get("handoff_id"))
