"""Backup metadata and secondary evidence. No inference of user actions from cache presence."""
from __future__ import annotations

import hashlib
import math
import plistlib
import re
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import PurePosixPath

from ..native.archives import safe_path
from ..protocol import Fault, encode
from .exports import embedded
from .formats import inspect_plist, parse_json_stream, safe_xml
from .observations import blob, pick, pointer, portable


def plist(batch, data, clue=None):
    parsed = inspect_plist(data)
    batch.summary.update(plist_counts=parsed["counts"], plist_format=parsed["format"])
    for node in parsed["nodes"]:
        value = node["value"]
        kind = node["type"]
        batch.add("plist", {"key_path": node["key_path"]}, {"value": value}, fields={"type": kind},
                  event_type="preference", source_kind=clue or "plist")
    return parsed["document"]


def _file_metadata(raw):
    doc = inspect_plist(raw)["document"]
    if not isinstance(doc, dict):
        raise Fault("备份文件属性格式无效")
    objects = doc.get("$objects")
    if isinstance(objects, list):
        top = doc.get("$top")
        ref = top.get("root") if isinstance(top, dict) else None
        idx = ref.data if isinstance(ref, plistlib.UID) else 1
        if idx >= len(objects) or not isinstance(objects[idx], dict):
            raise Fault("备份文件属性引用无效")
        doc = objects[idx]
    return portable(doc)


def manifest(batch, tables):
    by_name = defaultdict(list)
    for path, ref in batch.files.items():
        by_name[PurePosixPath(path).name.lower()].append(ref)
    for loc, row in tables.rows("files"):
        fid, domain, path = (pick(row, k) for k in ("fileID", "domain", "relativePath"))
        valid = isinstance(fid, str) and re.fullmatch("[a-fA-F0-9]{40}", fid)
        verified = bool(valid and isinstance(domain, str) and isinstance(path, str) and
                        hashlib.sha1(f"{domain}-{path}".encode(), usedforsecurity=False).hexdigest() == fid.lower())
        refs = by_name[fid.lower()] if valid else []
        fields = dict(file_id=fid, domain=domain, path=path, flags=pick(row, "flags"), name_verified=verified,
                      mapped_uri=refs[0]["uri"] if len(refs) == 1 else None)
        error = False
        if (data := blob(pick(row, "file"))) is not None:
            try:
                fields["metadata"] = _file_metadata(data)
            except Fault:
                error = True
        item = batch.add("ios_backup", loc, row, fields=fields, source_kind="backup_manifest",
                         event_type="backup_file", locations={"metadata": {"column": "file"}})
        if error:
            batch.unknown(item, queue="layout_queue", error="invalid_file_plist")
        if fields["mapped_uri"]:
            batch.relation(item, "mapped_file", target_uri=fields["mapped_uri"], name_verified=verified)


def _decimal(value):
    if value is None or len(str(value)) > 48:
        return None
    try:
        result = Decimal(str(value))
        if result.is_finite() and -18 <= result.as_tuple().exponent <= 18 and result.adjusted() < 20:
            return result
    except InvalidOperation:
        pass
    return None


def _photo_times(row):
    created = _decimal(pick(row, "ZDATECREATED", "ZCREATIONDATE"))
    added = _decimal(pick(row, "ZADDEDDATE", "ZDATEADDED"))
    result = {}
    with localcontext() as ctx:
        ctx.prec = 64
        for key, value in (("created_unix", created), ("added_unix", added)):
            if value is not None:
                result[key] = format(value + Decimal(978307200), "f")
        if created is not None and added is not None:
            delta = added - created
            result.update(added_minus_created_sec=format(delta, "f"),
                          within_20s_strict=Decimal(0) <= delta < Decimal(20))
    return result


def _media(batch, row):
    directory, name = pick(row, "ZDIRECTORY", default=""), pick(row, "ZFILENAME")
    if not isinstance(name, str) or not isinstance(directory, str) or not safe_path(name) or "/" in name:
        return "metadata_only", None
    directory = directory.removeprefix("/private/var/mobile/Media/").removeprefix("/var/mobile/Media/")
    path = str(PurePosixPath(directory) / name)
    if not safe_path(path):
        return "metadata_only", None
    for candidate in (path, "Media/" + path):
        ref = batch.files.get(candidate)
        if ref and ref["size"] and not any("thumb" in part.lower() for part in PurePosixPath(candidate).parts[:-1]):
            return "full_media_file", candidate
    candidates = [pick(row, "ZTHUMBNAILPATH"), "Thumbnails/" + path, "Thumbnails/" + name,
                  "thumbnails/" + name, "PhotoData/Thumbnails/" + path, "PhotoData/Thumbnails/" + name]
    for candidate in candidates:
        if isinstance(candidate, str) and safe_path(candidate) and batch.files.get(candidate, {}).get("size"):
            return "thumbnail_only", candidate
    return "metadata_only", None


def photos(batch, tables):
    by_asset, by_pk = defaultdict(list), defaultdict(list)
    attributes = list(tables.rows("zadditionalassetattributes"))
    used = set()
    for i, (_, row) in enumerate(attributes):
        pk, asset = pick(row, "Z_PK"), pick(row, "ZASSET")
        if asset is not None:
            by_asset[encode(asset)].append(i)
        if pk is not None:
            by_pk[encode(pk)].append(i)
    for loc, row in tables.rows("zgenericalbum"):
        batch.add("ios_photos", loc, row, fields={"title": pick(row, "ZTITLE")}, event_type="album")
    counts = Counter()
    for loc, row in tables.rows("zasset"):
        pk = pick(row, "Z_PK")
        fk = pick(row, "ZADDITIONALATTRIBUTES", "ZADDITIONALASSETATTRIBUTES")
        # Two conflicting keys suffice to reject a join, even on corrupt tables
        # with many thousands of rows claiming the same foreign key.
        related = set(by_asset.get(encode(pk), [])[:2]) | set(by_pk.get(encode(fk), [])[:2])
        conflict = len(related) > 1
        fields = _photo_times(row)
        fields.update({key: pick(row, key) for key in ("ZUUID", "ZFILENAME", "ZDIRECTORY", "ZORIGINALFILENAME")})
        positions = {}
        if len(related) == 1:
            attr_index = next(iter(related))
            origin, attrs = attributes[attr_index]
            backref = pick(attrs, "ZASSET")
            conflict = backref is not None and encode(backref) != encode(pk)
        if related and not conflict:
            used.add(attr_index)
            fields["additional_attributes"] = attrs
            positions["fields", "additional_attributes"] = origin
            for key in ("ZORIGINALFILENAME", "ZORIGINALFILESIZE"):
                if (value := pick(attrs, key)) is not None:
                    fields[key] = value
                    positions["fields", key] = {**origin, "column": key}
        state, media = _media(batch, row)
        fields.update(media_status=state, mapped_uri=batch.files[media]["uri"] if media else None)
        counts[state] += 1
        counts["within_20s_strict"] += int(fields.get("within_20s_strict", False))
        item = batch.add("ios_photos", loc, row, event_type="photo_asset", fields=fields,
                         record_status=state, locations=positions)
        if media:
            batch.attach(item, media, state)
        if conflict:
            batch.unknown(item, queue="layout_queue", error="ambiguous_asset_attributes")
    for i, (loc, row) in enumerate(attributes):
        if i not in used:
            batch.add("ios_photos", loc, row, event_type="unmatched_attributes", record_status="unmatched")
    batch.summary["photos"] = dict(counts)


def clue_kind(path):
    parts = set(re.split(r"[/_. -]+", path.lower()))
    if parts & {"notification", "notifications", "push", "bulletins"}:
        return "notification_only"
    if parts & {"cache", "caches", "cached", "thumbnails"}:
        return "cache_only"
    return None


def clue(batch, kind, loc, row):
    batch.add(batch.context["app_family"], loc, row, source_kind=kind, event_type="clue",
              record_status="partial", body_text=pick(row, "body", "text", "content", "message", "value"))


def preferences(batch, data):
    root = safe_xml(data, max_nodes=8192)
    keys = []

    def walk(el, path, indices):
        tag = el.tag.rsplit("}", 1)[-1].lower()
        key = el.get("name", el.get("key"))
        if key is not None:
            keys.append(key)
            path = [*path, key]
        elif indices:
            path = [*path, indices[-1]]
        if len(el):
            for i, child in enumerate(el):
                walk(child, path, [*indices, i])
            return
        text = el.get("value", el.text or "")
        value = text
        try:
            if tag in {"boolean", "bool"}:
                value = {"true": True, "false": False}[text.lower()]
            elif tag in {"int", "long", "integer", "short"}:
                value = int(text)
            elif tag in {"float", "double"}:
                value = float(text)
                if not math.isfinite(value):
                    raise ValueError
        except (ValueError, KeyError):
            value = text
        loc = {"key_path": path, "indices": indices}
        batch.add("harmony", loc, {"tag": el.tag, "attributes": el.attrib, "text": el.text},
                  fields={"value": value, "type": type(value).__name__},
                  source_kind="preferences", event_type="preference")
    walk(root, [], [])
    return keys


def _kv_event(key, payload):
    action = pick(payload, "event", "event_type", "action", "type", "status")
    action = str(action or "").casefold()
    if action in {"preload", "preloaded", "prefetch", "preload_cache"}:
        return "preload_cache"
    if action in {"cache", "cached", "cache_only"}:
        return "cache_only"
    if action in {"download", "downloaded", "download_event"}:
        return "download_event"
    if action in {"read", "open", "opened", "read_event", "verified_read_event"}:
        return "verified_read_event"
    if re.search(r"(^|[_./:-])(preload|prefetch)([_./:-]|$)", str(key), re.I):
        return "preload_cache"
    if re.search(r"(^|[_./:-])cache([_./:-]|$)", str(key), re.I):
        return "cache_only"
    return "kv_record"


def harmony_row(batch, loc, row, *, source="rdb"):
    key = pick(row, "key", "k", "name")
    value = pick(row, "value", "v", "data")
    if source == "rdb" and key is not None and value is not None:
        source = "kv_sqlite"
    if source == "kv_sqlite" and (binary := blob(value)) is not None:
        try:
            value = binary.decode("utf8")
        except UnicodeError:
            pass
    value = embedded(value)
    payload = {**row, **value} if isinstance(value, dict) else row
    event = _kv_event(key, payload)
    if source == "backup_info":
        event = "backup_info"
    elif loc.get("table", "").casefold() in {"notes", "note"}:
        event = "note"
    locations = {}
    if source == "kv_json" and "map_key" in loc:
        locations = {("raw_fields", name): dict(loc) for name in row}
    batch.add("harmony", loc, row, source_kind=source, event_type=event, locations=locations,
              body_text=pick(payload, "title", "content", "text", "body"),
              fields={"key": key, "value": value, "type": type(value).__name__})


def harmony_json(batch, stream, backup=False):
    doc = parse_json_stream(stream)
    for rec in doc["records"]:
        loc = {k: rec[k] for k in ("json_pointer", "line") if rec.get(k) is not None}
        value = rec["value"]
        if backup or not isinstance(value, dict) or any(k in value for k in ("key", "event", "action", "k")):
            harmony_row(batch, loc, value if isinstance(value, dict) else {"value": value},
                        source="backup_info" if backup else "kv_json")
        else:
            for key, entry in value.items():
                origin = dict(loc, json_pointer=loc["json_pointer"] + "/" + pointer(key), map_key=key)
                harmony_row(batch, origin, {"key": key, "value": entry}, source="kv_json")
