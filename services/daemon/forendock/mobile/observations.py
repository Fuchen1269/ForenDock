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
    return portable(item)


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
    if node.get("name", "").lower() == "photos.sqlite" and root.name.lower() == "photodata":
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
        ambiguous = set()
        for path, ref in relative_files(node, files):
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

    def _put(self, rows, item):
        self._remaining -= len(encode(item))
        self._entries -= 1
        if self._remaining < 0 or self._entries < 0:
            raise Fault("移动观察或字段明细超出单文件预算")
        rows.append(item)

    def add(self, family, locator, raw, *, locations=None, **values):
        self.check()
        if len(self.observations) >= 20_000:
            raise Fault("移动观察行数超出单文件预算")
        scope = self.context
        ns = [family, scope["device"], scope["user_space"], scope["app_package"],
              scope["account_id"], scope["source_group"]]
        locator = {**self.origin, **locator}
        ident = hashlib.sha256(encode([ns, locator, len(self.observations)])).hexdigest()[:24]
        item = observation(ident, family, locator, raw, namespace=encode(ns).decode(),
                           user_space=scope["user_space"], **values)
        self._put(self.observations, item)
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
                                                  value=value, locator={**locator, **pos}))
        return item

    def unknown(self, item, **detail):
        self._put(self.unknowns, dict(obs_id=item["obs_id"], locator=item["locator"], **detail))

    def relation(self, item, relation, **target):
        self._put(self.relations, dict(obs_id=item["obs_id"], relation=relation, **target))

    def attach(self, item, path, role="file", **metadata):
        if not isinstance(path, str) or not path:
            return
        ref = self.files.get(str(PurePosixPath(path))) if safe_path(path) else None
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
        if len(encode(summary)) > self._remaining:
            raise Fault("移动摘要超出文件预算")
        return dict(observations=self.observations, field_values=self.field_values, attachments=self.attachments,
                    unknowns=self.unknowns, relations=self.relations, summary=summary, context=self.context)
