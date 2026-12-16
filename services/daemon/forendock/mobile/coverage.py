"""Current case coverage, including discovered inputs which never produced a mobile run."""
from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from itertools import groupby

from ..protocol import Fault, encode
from .context import classify_source
from .observations import projections

LEVELS = ("evidence", "file", "archive_member", "logical_path", "app_instance", "database",
          "table", "record", "field", "result")
STATES = ("DISCOVERED", "IDENTIFIED", "PARSED", "PARTIAL", "UNPARSED", "FAILED", "PENDING", "REVIEW")
IMPERFECT = {"partial", "unparsed", "unknown", "unmatched", "candidate", "incomplete"}


def status(rows):
    states = Counter(item["state"] for item in rows)
    if not states:
        return "DISCOVERED"
    if len(states) == 1:
        return next(iter(states))
    return "PARTIAL"


def item(ref, state, reason, **detail):
    return dict(ref, state=state, reason=reason, **detail)


class Coverage:
    """Read under MobileStore.read. Missing input dimensions never become zero denominators."""

    def __init__(self, ws, store, uri, table, line, app_family):
        self.ws, self.db = ws, ws.db
        self.uri = ws.node(uri)["uri"] if uri else None
        if self.uri and not ws.node(self.uri)["is_current"]:
            raise Fault("来源版本已经改变，不能用历史项目统计当前覆盖")
        if line == 0:
            raise Fault("行号从 1 开始")
        self.table, self.line, self.family = table, line, app_family
        self.runs = {r["source_uri"]: r for r in store.runs()}
        self.nodes = {r["uri"]: dict(r) for r in self.db.execute(
            "SELECT * FROM nodes WHERE is_current=1 ORDER BY rowid")}
        self.data = {}
        self.tables = {}
        self.files = {}
        self.unknown = Counter()
        for source, node in self.nodes.items():
            root = source
            seen = set()
            while root in self.nodes and self.nodes[root]["source"]:
                if root in seen:
                    raise Fault("来源链出现循环")
                seen.add(root)
                root = self.nodes[root]["source"]
            if self.uri and self.uri not in (source, root) and self.uri not in seen:
                continue
            run = self.runs.get(source, {})
            context = run.get("context") or classify_source(node)
            if app_family and context["app_family"] != app_family and app_family not in run.get("summary", {}).get("families", {}):
                continue
            ref = dict(source_uri=source, relative=node["relative"], evidence_uri=root,
                       parent_uri=node["source"], kind=node["kind"], sha256=node["sha256"], size=node["size"])
            if run:
                ref.update(run_id=run["run_id"], parser_version=run["parser_version"])
            doc = ws.get("analysis", source, {})
            problem = ws.get("mobile_problem", source)
            try:
                ws.resolve(source)
            except Fault as exc:
                problem = {"state": "FAILED", "reason": str(exc)}
            current = not (problem or doc.get("stale_reason"))
            self.data[source] = ws.get("coverage", source, {}) if current else {}
            if current and (template := run.get("summary", {}).get("template_catalog")):
                self.data[source] = template
            if node["kind"] == "sqlite":
                self.tables[source] = self._tables(ref, run)
            self.files[source] = self._file(ref, doc, run, context, problem)
        # Children register after their parent. Fold the current parser state up each nested path.
        for source in reversed(self.files):
            catalog = self.data[source]
            members = catalog.get("members", ())
            for entry in members:
                child = self.files.get(entry.get("child_uri"))
                if child and not entry.get("duplicate_path") and entry["state"] != "FAILED":
                    entry.update(state=child["state"], reason=child["reason"])
            row = self.files[source]
            if members and "discovered" in row and catalog.get("catalog_complete"):
                row["state"] = status([m for m in members if not m["directory"]] or members)

    def _tables(self, ref, run):
        uri = ref["source_uri"]
        catalog = self.data[uri]
        if not catalog.get("catalog_complete"):
            self.unknown.update(("table", "record", "field"))
        counts = {}
        if run:
            counts = {name: (projected, cells, partial) for name, projected, cells, partial in self.db.execute("""
                SELECT table_name,count(*),sum(cells),sum(uncertain) FROM (
                   SELECT table_name,line,max(raw_count) cells,
                          max(quality IN ('partial','unparsed','unknown','unmatched','candidate','incomplete')
                              OR EXISTS (SELECT 1 FROM mobile_unknowns u
                                         WHERE u.run_id=p.run_id AND u.obs_id=p.obs_id)) uncertain
                   FROM mobile_positions p WHERE run_id=? GROUP BY table_name,line
                ) GROUP BY table_name""", (run["run_id"],))}
        rows = []
        for t in catalog.get("tables", []):
            table, total, columns = t["table"], t["rows"], t["columns"]
            projected, cells, partial = counts.get(table, (0, 0, 0))
            issue = t.get("issue") or t.get("count_error")
            expected = total * len(columns) if total is not None and columns is not None else None
            if total is None:
                self.unknown["record"] += 1
            if expected is None:
                self.unknown["field"] += 1
            if issue:
                state = "PARTIAL" if t["read"] or projected or issue in {"row_limit", "byte_limit"} else "FAILED"
                reason = issue
            elif total == 0:
                state, reason = "IDENTIFIED", "已核实空表"
            elif not projected:
                state, reason = "UNPARSED", "已读但未生成应用观察" if t["visited"] else "未匹配应用规则"
            elif partial or total != projected or cells != expected:
                state, reason = "PARTIAL", "仅部分行或字段已投影，或有未解码内容"
            else:
                state, reason = "PARSED", "当前行的原始字段已投影，业务语义另行核对"
            rows.append(item(ref, state, reason, **t, total=total, projected=projected,
                             skipped=max(0, total-t["read"]) if total is not None else None,
                             projected_cells=cells, total_cells=expected, uncertain_records=partial,
                             locator={"table": table}, snapshot=catalog.get("snapshot")))
        return rows

    def _facts(self, uri):
        for row in self.db.execute("SELECT id,kind,body FROM entities WHERE uri=? ORDER BY rowid", (uri,)):
            yield row["id"], row["kind"], json.loads(row["body"])

    def _file(self, ref, doc, run, context, problem):
        uri = ref["source_uri"]
        info = self.data[uri]
        summary = run.get("summary", {})
        ref.update(app_family=context["app_family"], platform=context["platform"], user_space=context["user_space"],
                   source_role=context["source_role"], app_package=context["app_package"],
                   account_id=context["account_id"], device=context["device"], facts=doc.get("facts", 0),
                   observations=run.get("counts", {}).get("observations", 0), queues=summary.get("queues", {}))
        if head := self.ws.get("parse_head",uri):
            progress = self.ws.get("parse_cursor",head["slot"])
            if progress:
                ref["segments"] = progress["segments"]
                ref["staged_observations"] = progress["counts"]["observations"]
        if problem:
            return item(ref, problem["state"], problem["reason"])
        if info.get("dispatch") == "awaiting_manifest":
            related = [r[0] for r in self.db.execute("""SELECT d.artifact FROM derived_inputs d
                JOIN nodes n ON d.artifact=n.uri WHERE d.uri=? AND d.role='payload' AND n.is_current=1""", (uri,))]
            if not related:
                return item(ref, "REVIEW", "备份载荷未能唯一映射，请核对清单和原始数据库")
            return item(ref, "IDENTIFIED", "字段覆盖见清单核验后的逻辑件", logical_uris=related)
        if doc.get("stale_reason"):
            return item(ref, "PENDING", doc["stale_reason"])
        if not doc and not summary.get("template_catalog"):
            return item(ref, "PENDING", "已登记，尚无分析回执")
        if not info.get("catalog_complete", True) and "members" in info:
            self.unknown["archive_member"] += 1
        if summary.get("snapshot_error"):
            return item(ref, "PARTIAL", summary["snapshot_error"])
        warnings, partial, semantic = [], [], 0
        for _, kind, fact in self._facts(uri):
            data = fact["data"]
            if kind == "warning":
                warnings.append(data["message"])
            if kind == "sqlite_pages":
                ref["recovery"] = {k: data.get(k) for k in ("candidates", "skipped", "partial", "pages",
                                    "sample_count", "inspected", "evidence_counts", "comparison_counts",
                                    "physical_occurrences", "distinct_cells", "total_known") if k in data}
            if data.get("partial") or data.get("unindexed") or data.get("truncated"):
                partial.append(data.get("reason") or kind)
            if kind not in {"signature", "warning", "review", "source_text", "database", "archive", "sqlite_pages"}:
                semantic += 1
        if warnings:
            return item(ref, "PARTIAL" if semantic else "FAILED", " · ".join(warnings))
        if doc.get("flags"):
            return item(ref, "REVIEW", " · ".join(doc["flags"]))
        if summary.get("partial") or summary.get("semantic_partial") or summary.get("queues") or partial:
            return item(ref, "PARTIAL", " · ".join(dict.fromkeys(partial)) or "存在未识别或未读内容")
        if uri in self.tables:
            tables = self.tables[uri]
            if not info.get("catalog_complete"):
                return item(ref, "PARTIAL", "表目录不完整，分母未知")
            if not tables:
                return item(ref, "IDENTIFIED", "当前快照中没有普通表")
            return item(ref, status(tables), "按应用行和原始字段统计", tables=len(tables),
                        read=sum(t["read"] for t in tables), projected=sum(t["projected"] for t in tables),
                        total=None if any(t["total"] is None for t in tables) else sum(t["total"] for t in tables))
        if "members" in info:
            return item(ref, status(info["members"]) if info["catalog_complete"] else "PARTIAL",
                        "目录成员与应用内容分别统计", discovered=len(info["members"]),
                        total=len(info["members"]) if info["catalog_complete"] else None)
        if semantic or summary.get("observation_count"):
            return item(ref, "PARSED", "已生成解析结果，原始业务记录总量待核对", total=None)
        if doc.get("text_index"):
            return item(ref, "UNPARSED", "有原文索引，未匹配业务解析器", indexed_bytes=doc["text_index"]["bytes"])
        return item(ref, "UNPARSED" if ref["kind"] == "unknown" else "IDENTIFIED", "尚无字段级内容")

    def _groups(self, level):
        groups = defaultdict(list)
        for row in self.files.values():
            if level == "evidence":
                groups[row["evidence_uri"]].append(row)
            else:
                run = self.runs.get(row["source_uri"], {})
                families = run.get("summary", {}).get("families", {}) or [row["app_family"]]
                for family in families:
                    if family == "unknown" and not row["app_package"]:
                        continue
                    identity = [row[k] for k in ("platform", "device", "user_space", "app_package", "account_id")]
                    if not row["account_id"] or row["device"] == "unknown":
                        identity.append(row["source_uri"])
                    identity.append(family)
                    key = hashlib.sha256(encode(identity)).hexdigest()[:24]
                    groups[key].append(dict(row, app_family=family))
        for key, rows in groups.items():
            first = self.files.get(key, rows[0])
            ref = {k: first[k] for k in ("source_uri", "relative", "evidence_uri", "sha256", "app_family",
                                        "app_package", "account_id", "user_space", "device", "platform")}
            yield item(ref, status(rows), "当前登记文件的投影状态", group_id=key, total=len(rows),
                       states=dict(Counter(r["state"] for r in rows)), parsed=sum(r["state"] == "PARSED" for r in rows),
                       sources=[row["source_uri"] for row in rows])

    def _positions(self, source, run, t, fields):
        table, columns = t["table"], t["columns"] or []
        if self.table and self.table != table:
            return
        total = t["total"] if t["total"] is not None else t["read"]
        if self.line and self.line > total:
            return
        first, end = (self.line, self.line) if self.line else (1, total)
        locs = self.db.execute("""SELECT p.line,o.body,EXISTS(SELECT 1 FROM mobile_unknowns u
             WHERE u.run_id=p.run_id AND u.obs_id=p.obs_id) issue FROM mobile_positions p
             JOIN mobile_observations o ON p.run_id=o.run_id AND p.obs_id=o.obs_id
             WHERE p.run_id=? AND p.table_name=? AND p.line BETWEEN ? AND ? ORDER BY p.line""",
                               (run.get("run_id", ""), table, first, end))
        groups = groupby(locs, key=lambda r: r["line"])
        pair = next(groups, None)
        ref = {k: t[k] for k in ("source_uri", "relative", "evidence_uri", "table", "snapshot")}
        for line in range(first, end+1):
            ids, flagged, have, deferred, loc = [], False, set(), set(), None
            if pair and pair[0] == line:
                for rec in pair[1]:
                    row = json.loads(rec["body"])
                    for position, raw in projections(row):
                        if position.get("table") != table or position.get("line") != line:
                            continue
                        loc = loc or position
                        ids.append(row["obs_id"])
                        have.update(raw)
                        deferred.update(k for k,v in raw.items() if isinstance(v,dict)
                                        and ("sqlite_ref" in v or "sqlite_error" in v))
                        flagged |= bool(rec["issue"] or row.get("record_status") in IMPERFECT)
                pair = next(groups, None)
            pos = dict(ref, line=line, run_id=run.get("run_id"), obs_ids=ids,
                       read=line <= t["read"], locator=loc or {"table": table, "line": line})
            reason = "已读取，未产生对应投影" if pos["read"] else (t.get("issue") or "未分派")
            if fields:
                for col in columns:
                    present = col in have
                    state = "PARTIAL" if col in deferred else "PARSED" if present else "UNPARSED"
                    why = "需复读原始字段" if col in deferred else "已保留原列" if present else reason
                    yield item(pos, state, why, column=col, projected=present)
            else:
                state = ("PARTIAL" if flagged or deferred or set(columns)-have else "PARSED") if ids else "UNPARSED"
                yield item(pos, state, "原始投影及解析状态" if ids else reason,
                           projected=len(have.intersection(columns)), total=len(columns))

    def _details(self, level, row):
        uri = row["source_uri"]
        run = self.runs.get(uri, {})
        ref = {k: row[k] for k in ("source_uri", "relative", "evidence_uri")}
        if level in {"record", "field"}:
            for table in self.tables.get(uri, ()):
                yield from self._positions(uri, run, table, level == "field")
            if self.table or uri in self.tables:
                return
        if level == "result" and self.data[uri] is not None and not self.ws.get("analysis", uri, {}).get("stale_reason"):
            for ident, kind, fact in self._facts(uri):
                if self.table or self.line and fact.get("line") != self.line:
                    continue
                data = fact["data"]
                state = ("FAILED" if kind == "warning" else "REVIEW" if kind == "review" else
                         "IDENTIFIED" if kind in {"signature", "database", "archive"} else
                         "PARTIAL" if data.get("partial") else "PARSED")
                yield item(ref, state, data.get("message") or data.get("reason") or kind, entity=ident,
                           kind=kind, locator={k: fact[k] for k in ("offset", "line") if k in fact})
        if not run:
            return
        for (body,) in self.db.execute("SELECT body FROM mobile_observations WHERE run_id=? ORDER BY ordinal",
                                       (run["run_id"],)):
            obs = json.loads(body)
            loc = obs["locator"]
            if self.line and self.line != loc.get("line") or self.table and self.table != loc.get("table"):
                continue
            if level == "logical_path" and obs["source_kind"] != "backup_manifest":
                continue
            pos = dict(ref, run_id=run["run_id"], obs_id=obs["obs_id"], locator=loc)
            if level == "logical_path":
                fields = obs["fields"]
                logical = self.files.get(fields.get("logical_uri"))
                status = fields.get("mapping_status", "未重新核对")
                state = logical["state"] if logical else "REVIEW"
                yield item(pos, state, logical["reason"] if logical else status, mapping_status=status,
                           file_id=fields.get("file_id"), logical_uri=fields.get("logical_uri"),
                           path=fields.get("path"), domain=fields.get("domain"), mapped_uri=fields.get("mapped_uri"))
            elif level == "field":
                positions = {}
                if "json_pointer" in loc:
                    from .matches import field_positions
                    positions = field_positions(self.db, run["run_id"], obs["obs_id"])
                for k in obs["raw_fields"]:
                    point = positions.get(("raw_fields", k), loc)
                    reason = point.get("deferred")
                    yield item(dict(pos, locator=point), "PARTIAL" if reason else "PARSED",
                               reason or "已保留原值", column=k)
            else:
                state = ("REVIEW" if obs.get("record_status") == "candidate" else
                         "PARTIAL" if obs.get("record_status") in IMPERFECT else "PARSED")
                yield item(pos, state, obs.get("event_type"), record_status=obs.get("record_status"))

    def _rows(self, level):
        if level in ("app_instance", "evidence"):
            yield from self._groups(level)
            return
        for uri, row in self.files.items():
            if level == "file" or level == "database" and uri in self.tables:
                yield row
            elif level == "logical_path":
                yield dict(row, path=row["relative"])
                if self.runs.get(uri, {}).get("context", {}).get("app_family") == "ios_backup":
                    yield from self._details(level, row)
            elif level == "archive_member":
                for member in self.data[uri].get("members", ()):
                    yield dict(member, source_uri=uri, relative=row["relative"], evidence_uri=row["evidence_uri"])
            elif level == "table":
                for t in self.tables.get(uri, ()):
                    if not self.table or self.table == t["table"]:
                        yield t
            elif level in ("record", "field", "result"):
                yield from self._details(level, row)

    def report(self, level, state):
        if level not in LEVELS or state is not None and state not in STATES:
            raise Fault("无效的覆盖层级或状态")
        data = self._rows(level)
        meta = {"unknown_sources": self.unknown[level], "total": None, "unit": level}
        if level not in ("record", "field", "result"):
            rows = list(data)
            meta.update(discovered=len(rows), total=None if self.unknown[level] else len(rows),
                        states=dict(Counter(r["state"] for r in rows)))
            data = iter(rows)
        else:
            tables = [t for group in self.tables.values() for t in group if not self.table or t["table"] == self.table]
            if level != "result":
                metric = "total" if level == "record" else "total_cells"
                uncounted = 0 if self.table else sum(uri not in self.tables for uri in self.files)
                meta.update(known_sqlite=sum(t[metric] or 0 for t in tables), unknown_sources=self.unknown[level]+uncounted)
                if not meta["unknown_sources"]:
                    meta.update(total=meta["known_sqlite"])
        return (row for row in data if state is None or row["state"] == state), meta
