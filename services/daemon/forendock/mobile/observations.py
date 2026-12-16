"""One bounded, case-local batch per source. The engine publishes it with the entity index."""
from __future__ import annotations

import datetime
import hashlib
import math
import plistlib
from collections import Counter
from decimal import Decimal
from pathlib import PurePosixPath

from ..native.archives import safe_path
from ..protocol import Fault, encode
from .context import classify_source


def portable(value):
    """Lossless representations for values outside the JSON data model."""
    if isinstance(value, dict):
        return {k: portable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [portable(v) for v in value]
    if isinstance(value, bytes):
        return {"blob_bytes": len(value), "hex": value.hex()}
    if isinstance(value, datetime.datetime):
        return {"datetime": value.isoformat()}
    if isinstance(value, plistlib.UID):
        return {"uid": value.data}
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, float) and not math.isfinite(value):
        return {"real": repr(value)}
    return value


def observation(obs_id, app_family, locator, raw_fields, **values):
    item = dict(obs_id=obs_id, app_family=app_family, namespace=app_family, chat_id=None, chat_name=None,
                msg_id=None, parent_msg_id=None, version_tag="current", event_type="user_message",
                record_status="present", source_kind="primary_table", sender_id=None, sender_name=None,
                sent_ts=None, edit_ts=None, body_text=None, locator=locator, fields={}, raw_fields=raw_fields)
    item.update(values)
    if "evidence_state" not in item:
        if item["source_kind"] == "primary_table":
            item["evidence_state"] = "EXPLICITLY_DELETED" if item["record_status"] == "deleted_row" else "CURRENT"
        elif item["source_kind"] == "wal_history":
            item["evidence_state"] = "HISTORICAL"
    return portable(item)


def projections(item):
    """Yield the physical row and its columns, including each resolved template join."""
    loc = item.get("locator") or {}
    raw = item.get("raw_fields", {})
    if item.get("source_kind") == "custom_template":
        for position in (loc, *loc.get("joins", ())):
            table = position.get("table")
            if table in raw and type(position.get("line")) is int:
                yield position, raw[table]
    else:
        yield loc, raw


def pick(row, *columns, default=None):
    lookup = {k.casefold(): v for k, v in row.items()}
    return next((lookup[k.casefold()] for k in columns if lookup.get(k.casefold()) is not None), default)


def blob(value):
    if isinstance(value, dict) and "blob_bytes" in value and "hex" in value:
        return bytes.fromhex(value["hex"])
    return value if isinstance(value, bytes) else None


def pointer(key):
    return str(key).replace("~", "~0").replace("/", "~1")


def relative_files(node, files):
    # These paths are lookup keys only. Never open or resolve a reported file name.
    attr = "relative" if node.get("source") or not node.get("path") else "path"
    root = PurePosixPath(node.get(attr) or node["name"]).parent
    if node.get("kind") == "sqlite" and root.name.lower() == "photodata":
        root = root.parent
    for ref in files:
        if ref.get("source") != node.get("source"):
            continue
        path = PurePosixPath(ref[attr])
        if path.is_relative_to(root):
            yield path.relative_to(root).as_posix(), ref


class Batch:
    def __init__(self, node, files=(), check=lambda: None, context=None):
        self.node = node
        self.check = check or (lambda: None)
        self.context = {**classify_source(node, files), **(context or {})}
        self.files = {}
        self.file_refs = list(relative_files(node, files))
        ambiguous = set()
        for path, ref in self.file_refs:
            if path in self.files:
                ambiguous.add(path)
            self.files[path] = ref
        for path in ambiguous:
            del self.files[path]
        self.observations, self.field_values, self.attachments = [], [], []
        self.unknowns, self.relations, self.summary = [], [], {}
        self._remaining = 64 * 1024**2
        self._entries = 200_000
        self.origin = {}

    @property
    def ordinal(self):
        return len(self.observations)

    def _put(self, rows, item):
        self._remaining -= len(encode(item))
        self._entries -= 1
        if self._remaining < 0 or self._entries < 0:
            raise Fault("移动观察或字段明细超出单文件预算")
        rows.append(item)

    def add(self, family, locator, raw, *, locations=None, **values):
        self.check()
        scope = self.context
        ns = [family, scope["device"], scope["user_space"], scope["app_package"],
              scope["account_id"], scope["source_group"]]
        if values.get("im_scope"):
            ns.append(values["im_scope"])
        locator = {**self.origin, **locator}
        ident = hashlib.sha256(encode([ns, locator, self.ordinal])).hexdigest()[:24]
        attribution = getattr(self, "routes", {}).get(locator.get("table")) or scope.get("attribution")
        if attribution:
            values["attribution"] = attribution
        if scope.get("mixed_roles"):
            values.update(source_role=scope["source_role"], platform=scope["platform"])
        issues = ()
        if (family in {"qq", "whatsapp", "wechat", "mattermost"} and "table" in locator
                and "child_index" not in locator and attribution and attribution.get("parser") == family):
            from .structures import project_blobs
            issues = project_blobs(raw, values)
        item = observation(ident, family, locator, raw, namespace=encode(ns).decode(),
                           user_space=scope["user_space"], **values)
        # Store the list once per row. A field has its own deferral and its own position.
        field_locator = {k:v for k,v in locator.items() if k!="deferred_fields"}
        if locator.get("deferred_fields") and ("json_pointer" in locator or "logical_row" in locator
                                                or locator.get("coordinates") in ("xlsx_row","html_row","html_block")):
            error = ("deferred_json_field" if "json_pointer" in locator else
                     "deferred_xlsx_field" if "sheet" in locator else
                     "deferred_delimited_field" if "logical_row" in locator else "deferred_html_field")
            item["record_status"] = "partial"
            self.summary["partial"] = True
            for key in locator["deferred_fields"]:
                coord = (locations or {}).get(("raw_fields", key), {})
                self.unknown(item, queue="coverage_queue", error=error, field=key,
                             locator={**field_locator, **coord}, reason=coord.get("deferred", "原字段需复读"))
        self._put(self.observations, item)
        if "table" in locator:
            for source, columns in projections(item):
                for column, value in columns.items():
                    if not isinstance(value, dict):
                        continue
                    if "sqlite_error" in value:
                        self.unknown(item, queue="coverage_queue", locator=source,
                                     error=value["sqlite_error"]["reason"], column=column)
                    elif "sqlite_ref" in value:
                        self.unknown(item, queue="coverage_queue", locator=source,
                                     error="deferred_sqlite_field", column=column, reference=value["sqlite_ref"])
                    else:
                        continue
                    if item["source_kind"] == "custom_template":
                        item["record_status"] = "partial"
        for issue in issues:
            self.unknown(item, **issue)
        for kind in ("raw_fields", "fields"):
            for key, value in item[kind].items():
                pos = (locations or {}).get((kind, key), (locations or {}).get(key))
                if pos is None:
                    pos = {}
                    if kind == "raw_fields":
                        if "table" in locator:
                            pos = {"column": key}
                        elif "json_pointer" in locator:
                            pos = {"json_pointer": locator["json_pointer"] + "/" + pointer(key)}
                self._put(self.field_values, dict(obs_id=ident, field=key, path=[kind, key],
                                                  value=value, locator={**field_locator, **pos}))
        return item

    def unknown(self, item, **detail):
        detail.setdefault("locator", item["locator"])
        self._put(self.unknowns, dict(obs_id=item["obs_id"], **detail))

    def relation(self, item, relation, **target):
        self._put(self.relations, dict(obs_id=item["obs_id"], relation=relation, **target))

    def attach(self, item, path, role="file", **metadata):
        if not isinstance(path, str) or not path:
            return
        ref = self.files.get(str(PurePosixPath(path))) if safe_path(path) else None
        if ref and (metadata.get("declared_sha256") is not None and
                    str(metadata["declared_sha256"]).lower() != ref["sha256"].lower()
                    or metadata.get("declared_size") is not None and str(metadata["declared_size"]) != str(ref["size"])):
            ref = None
        self._put(self.attachments, dict(obs_id=item["obs_id"], role=role, path=path,
                                         mapped_uri=ref["uri"] if ref else None,
                                         sha256=ref["sha256"] if ref else None, **metadata))

    def result(self):
        families = Counter(o["app_family"] for o in self.observations)
        if len(families) == 1:
            self.context["app_family"] = next(iter(families))
        summary = dict(self.summary, families=dict(families), observation_count=len(self.observations),
                       events=dict(Counter(o["event_type"] for o in self.observations)),
                       queues=dict(Counter(u["queue"] for u in self.unknowns)))
        if self.unknowns or any(r.get("record_status") in {"partial", "unparsed", "conflict"} for r in self.observations):
            summary["semantic_partial"] = True
        if len(encode(summary)) > self._remaining:
            raise Fault("移动摘要超出文件预算")
        return dict(observations=self.observations, field_values=self.field_values, attachments=self.attachments,
                    unknowns=self.unknowns, relations=self.relations, summary=summary, context=self.context)
