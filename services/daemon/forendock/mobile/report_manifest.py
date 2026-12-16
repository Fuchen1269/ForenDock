"""Offline handoff v1. A manifest names exact registered siblings, never host paths."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import PurePosixPath

from ..dependencies import sqlite_companions
from ..native.archives import safe_path
from ..native.members import verified_stream
from ..protocol import Fault, encode
from .context import PACKAGES
from .exports import ALIASES
from .formats import _invalid_number, _json_integer, _json_preflight, _object

SCHEMA = "ForenDock proposed tool handoff v1"
FORMATS = {"csv", "tsv", "json", "jsonl", "xlsx", "html", "sqlite", "bcp"}
IDENTITY = ("device_alias", "user_space", "app_id", "account_alias")
DIGEST = re.compile(r"[0-9a-fA-F]{64}")
BYTES = 4 * 1024**2


def _text(value):
    return isinstance(value, str) and value.strip() and "\0" not in value


def _sha(value):
    return isinstance(value, str) and DIGEST.fullmatch(value)


def _manifest(ws, node):
    with verified_stream(ws, node, lambda: None) as stream:
        if node["size"] > BYTES:
            raise Fault("交接清单超过元数据预算，请按导出批次拆分清单")
        try:
            text = stream.read(BYTES+1).decode("utf-8-sig")
            _json_preflight(text)
            obj = json.loads(text, object_pairs_hook=_object, parse_int=_json_integer, parse_float=str,
                             parse_constant=_invalid_number)
            encode(obj)
        except Fault:
            raise
        except (ValueError, RecursionError, UnicodeError) as exc:
            raise Fault("需要完整、无重复键的 UTF-8 交接清单") from exc
    if not isinstance(obj, dict) or obj.get("schema") != SCHEMA:
        raise Fault("无法识别交接清单版本")
    for key in ("product", "upstream", "scope", "export", "mapping"):
        if not isinstance(obj.get(key), dict):
            raise Fault(f"交接清单缺少对象 {key}")
    return obj


def _member(ws, node, path):
    if not _text(path) or not safe_path(path) or str(PurePosixPath(path)) != path:
        raise Fault("清单成员须为规范的包内相对路径")
    column = "relative" if node["source"] else "path"
    name = str(PurePosixPath(node[column]).parent / path)
    if name == node[column]:
        raise Fault("交接清单不可引用自身")
    with ws.lock:
        hits = ws.db.execute(f"SELECT * FROM nodes WHERE is_current=1 AND area=? AND source IS ? AND {column}=? LIMIT 2",
                             (node["area"], node["source"], name)).fetchall()
    if len(hits) > 1:
        raise Fault("清单成员存在重名，需明确上游")
    if hits:
        ws.resolve(hits[0]["uri"])
        return dict(hits[0])


def _count(doc):
    value = doc.get("declared_row_count")
    if value is not None and (type(value) is not int or value < 0):
        raise Fault("声明行数须为非负整数或空值")
    return value


def _dictionary(doc):
    if doc is None:
        return {}
    if not isinstance(doc, dict) or any(key not in ALIASES or not _text(val) for key, val in doc.items()):
        raise Fault("字段字典须将规范字段名映射到原始字段名")
    if len(set(doc.values())) != len(doc):
        raise Fault("一个原始字段不能同时断言多个规范字段")
    return doc


class Plan:
    def __init__(self, ws, uri):
        self.node = ws.node(uri)
        doc = self.doc = _manifest(ws, self.node)
        exporter, mapping = doc["export"], doc["mapping"]
        self.reports, self.media, self.items = [], {}, []
        self.issues = []
        for group, key in ((doc, "handoff_id"), (doc["product"], "name"), (doc["product"], "build"),
                           (mapping, "adapter_id"), (mapping, "version")):
            if not _text(group.get(key)):
                raise Fault(f"交接清单缺少 {key}")
        self.declared = _count(exporter)
        entries = exporter.get("relative_manifest")
        if not isinstance(entries, list) or not entries:
            raise Fault("请提供导出文件的 relative_manifest 数组")
        root, scope = doc["upstream"], doc["scope"]
        if root.get("independence", "unknown") not in ("unknown", "shared", "independent"):
            raise Fault("来源独立性须为 unknown、shared 或 independent")
        for key in (*IDENTITY, "app_family"):
            if scope.get(key) is not None and not _text(scope[key]):
                raise Fault(f"范围 {key} 无效")
        for key in ("root_id", "review_record"):
            if root.get(key) is not None and not _text(root[key]):
                raise Fault(f"上游 {key} 无效")
        root_sha = root.get("source_group_sha256")
        if root_sha is not None and not _sha(root_sha):
            raise Fault("上游 SHA-256 无效")
        self.reviewed = bool(root.get("review_record") and (root_sha or root.get("root_id")))
        self.can_align = self.reviewed and all(scope.get(k) and scope[k] != "unknown" for k in IDENTITY)
        self.required = mapping.get("required_fields", ["chat_id", "msg_id", "body_text"])
        if not isinstance(self.required, list) or not all(isinstance(k, str) and k in ALIASES for k in self.required):
            raise Fault("required_fields 须为规范字段数组")
        seen = set()
        for item in entries:
            if not isinstance(item, dict):
                raise Fault("清单每项均须为对象")
            path = item.get("path")
            ref = _member(ws, self.node, path)
            if path in seen:
                raise Fault("同一文件不可在清单重复登记")
            seen.add(path)
            media = item.get("role") == "media"
            if item.get("role", "report") not in ("media", "report"):
                raise Fault("清单成员角色无效")
            fmt = item.get("format")
            reason = None
            if not ref:
                reason = "NOT_REGISTERED"
            elif not _sha(item.get("sha256")) or item["sha256"].lower() != ref["sha256"]:
                reason = "HASH_MISMATCH"
            elif item.get("size") is not None and (type(item["size"]) is not int or item["size"] != ref["size"]):
                reason = "SIZE_MISMATCH"
            elif not media and (not isinstance(fmt, str) or fmt not in FORMATS):
                reason = "UNSUPPORTED_FORMAT"
            elif not media and fmt == "sqlite" and (ref["kind"] != "sqlite" or not _text(item.get("table"))):
                reason = "SQLITE_TABLE_REQUIRED"
            elif not media and fmt == "bcp" and not isinstance(item.get("columns"), list):
                reason = "BCP_COLUMNS_REQUIRED"
            if item.get("header") is not None and type(item["header"]) is not bool:
                raise Fault("是否有表头须使用布尔值")
            result = dict(entry=item, status=reason or "READY", uri=ref and ref["uri"],
                          registered_sha256=ref and ref["sha256"])
            self.items.append(result)
            if reason:
                self.issues.append(dict(path=path, reason=reason, blocking=not media or reason != "NOT_REGISTERED"))
            elif media:
                self.media[path] = ref
            else:
                spec = dict(item, encoding=item.get("encoding") or exporter.get("encoding"))
                _count(spec)
                spec["dictionary"] = {**_dictionary(mapping.get("field_dictionary")),
                                      **_dictionary(item.get("field_dictionary"))}
                _dictionary(spec["dictionary"])
                with ws.lock:
                    sides = sqlite_companions(ws, ref)
                result["companions"] = [dict(uri=s["uri"], sha256=s["sha256"]) for s in sides]
                self.reports.append((spec, ref, sides))
        self.ready = bool(self.reports) and not any(i["blocking"] for i in self.issues)

    def context(self, spec, align):
        doc = self.doc
        scope, root, mapping = doc["scope"], doc["upstream"], doc["mapping"]
        package = scope.get("app_id") or ""
        family = scope.get("app_family") or PACKAGES.get(package.lower(), "report")
        export_scope = dict(scope)
        for section in ("filters", "time_window"):
            if isinstance(scope.get(section), dict):
                for k in ("since", "until", "chats", "categories"):
                    if k in scope[section]:
                        export_scope[k] = scope[section][k]
        ctx = dict(platform="report", source_role="vendor_report", app_family=family,
                   app_package=package, channel=package, user_space=scope.get("user_space") or "unknown",
                   device=scope.get("device_alias") or "unknown", account_id=scope.get("account_alias") or "",
                   handoff_id=doc["handoff_id"], manifest_uri=self.node["uri"], export_scope=export_scope,
                   tool_name=doc["product"]["name"], tool_version=doc["product"]["build"],
                   upstream=root, upstream_reviewed=self.reviewed, aligned=align,
                   field_dictionary=spec["dictionary"], adapter=mapping["adapter_id"], adapter_version=mapping["version"])
        if align:
            edge = (root.get("source_group_sha256") or "").lower() or ("root:" + root["root_id"])
            ctx["source_group"] = hashlib.sha256(encode(["handoff", edge, *[scope[k] for k in IDENTITY]])).hexdigest()
        return ctx

    def sections(self):
        for key, value in self.doc.items():
            if key == "export":
                value = {k: v for k, v in value.items() if k != "relative_manifest"}
            yield dict(section=key, value=value)
        for item in self.items:
            yield dict(section="member", value=item)
