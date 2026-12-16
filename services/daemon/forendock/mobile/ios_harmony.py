"""Backup metadata and secondary evidence. No inference of user actions from cache presence."""
from __future__ import annotations

import plistlib
import re
import json
import sqlite3
from collections import Counter
from contextlib import closing
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import PurePosixPath

from ..native.archives import safe_path
from ..protocol import Fault, encode
from .activity import artifact, point
from .formats import inspect_plist
from .observations import blob, pick, portable


def plist(batch, data, clue=None):
    parsed = inspect_plist(data)
    batch.summary.update(plist_counts=parsed["counts"], plist_format=parsed["format"])
    issues = {}
    if archive := parsed.get("archive"):
        summary = {k: v for k, v in archive.items() if k != "unknowns"}
        batch.summary["archive"] = dict(summary, unknown_count=len(archive["unknowns"]))
        paths = {tuple(node["key_path"]) for node in parsed["nodes"]}
        for issue in archive["unknowns"]:
            # A missing $version/$top/$objects has no physical node. Anchor it at the root.
            key = tuple(issue["key_path"])
            issues.setdefault(key if key in paths else (), []).append(issue)
    for node in parsed["nodes"]:
        value,path = node["value"],node["key_path"]
        loc = {"key_path":path}
        fields = {k: node[k] for k in ("type", "target_path", "classname", "class_path") if k in node}
        if clue in ("notification_only", "clipboard_residual"):
            fields.update(evidence_layer="notification_summary" if clue=="notification_only" else clue,
                          read_confirmed=False, sent_confirmed=False)
        if archive and not path:
            fields["archive"] = batch.summary["archive"]
        errors = issues.get(tuple(path), ())
        status = "partial" if errors else "present"
        if batch.context["platform"]=="ios":
            item = artifact(batch,"ios","preference",loc,{"value":value},fields=fields,source=clue or "plist",
                            activity_preview=str(path[-1]) if path else None,record_status=status,family="plist",
                            evidence_state=clue.upper() if clue else "TYPED_VALUE",
                            layout="Apple "+parsed["format"]+" plist / 1")
        else:
            item = batch.add("plist",loc,{"value":value},fields=fields,record_status=status,
                             event_type="preference",source_kind=clue or "plist")
        for issue in errors:
            batch.unknown(item, queue="system_record", **issue)
        if target := fields.get("target_path"):
            batch.relation(item,"plist_uid",value=target[1],target_path=target,scope="same_document")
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
        doc = objects[idx].copy()
        for name in ("Digest", "Size", "Domain", "RelativePath"):
            ref = doc.get(name)
            if isinstance(ref, plistlib.UID):
                if ref.data >= len(objects):
                    raise Fault("备份属性引用越界")
                value = objects[ref.data]
                if name == "Digest" and isinstance(value, dict):
                    value = value.get("NS.data", value)
                doc[name] = value
    return portable(doc)


def manifest(batch, tables):
    from .ios_backup import read
    read(batch, tables, _file_metadata)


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
    found = []
    for candidate in (path, "Media/" + path):
        ref = batch.files.get(candidate)
        if ref and ref["size"] and not any("thumb" in part.lower() for part in PurePosixPath(candidate).parts[:-1]):
            found.append(candidate)
    if len(found)>1:
        return "ambiguous_media",None
    if found:
        return "full_media_file",found[0]
    candidates = [pick(row, "ZTHUMBNAILPATH"), "Thumbnails/" + path, "Thumbnails/" + name,
                  "thumbnails/" + name, "PhotoData/Thumbnails/" + path, "PhotoData/Thumbnails/" + name]
    for candidate in candidates:
        if isinstance(candidate, str) and safe_path(candidate) and batch.files.get(candidate, {}).get("size"):
            return "thumbnail_only", candidate
    return "metadata_only", None


def _asset_fields(row):
    fields = _photo_times(row)
    fields.update({key: pick(row, key) for key in ("ZUUID", "ZFILENAME", "ZDIRECTORY", "ZORIGINALFILENAME")})
    fields["asset_info"] = {key:pick(row,key) for key in (
        "ZKIND","ZKINDSUBTYPE","ZWIDTH","ZHEIGHT","ZDURATION","ZHIDDEN","ZLATITUDE","ZLONGITUDE",
        "ZCLOUDASSETGUID","ZTRASHEDSTATE","ZTRASHEDDATE")}
    fields["trash_status"] = {"0":"not_trashed","1":"marked_trashed"}.get(str(pick(row,"ZTRASHEDSTATE")),"unknown")
    dates = {}
    for key in ("ZDATECREATED","ZCREATIONDATE","ZADDEDDATE","ZDATEADDED","ZTRASHEDDATE","ZMODIFICATIONDATE"):
        if (raw:=pick(row,key)) is not None:
            dates[key] = point(raw,"cocoa_s",key)
    fields["asset_clocks"] = dates
    if dates:
        fields["time"] = next(iter(dates.values()))
    return fields


def asset_history(item,context):
    """The old row belongs to its own commit and has no implied present-day image bytes."""
    fields = _asset_fields(item["raw_fields"])
    fields.update(media_status="historical_metadata_only",mapped_uri=None,layout="Photos ZASSET / WAL 1")
    item.update(artifact=True,platform="ios",device=context["device"],user_space=context["user_space"],
                app_package=context["app_package"],activity_event="photo_history",fields=fields)
    if "sec" in (when:=fields.get("time",{})):
        item.update(sent_ts=when["sec"],sent_ns=when["nano"])


def _asset_index(db,tables):
    # Keep the two typed reverse indexes on temporary disk, even for a large PhotoData collection.
    db.executescript("""CREATE TABLE attrs(id INTEGER PRIMARY KEY,asset BLOB,pk BLOB,loc BLOB,body BLOB,used INTEGER DEFAULT 0);
        CREATE INDEX by_asset ON attrs(asset);
        CREATE INDEX by_pk ON attrs(pk);""")
    for loc,row in tables.rows("zadditionalassetattributes"):
        pk,asset = pick(row,"Z_PK"),pick(row,"ZASSET")
        db.execute("INSERT INTO attrs(asset,pk,loc,body) VALUES(?,?,?,?)",
                   (None if asset is None else encode(asset),None if pk is None else encode(pk),encode(loc),encode(row)))


def photos(batch,tables):
    if batch.context["platform"]=="unknown":
        batch.context["platform"]="ios"
    with closing(sqlite3.connect("")) as db:
        _asset_index(db,tables)
        _assets(db,batch,tables)


def _assets(db,batch,tables):
    for loc,row in tables.rows("zgenericalbum"):
        artifact(batch,"ios","album",loc,row,family="ios_photos",fields={"title":pick(row,"ZTITLE")},
                 activity_preview=pick(row,"ZTITLE"),layout="Photos ZGENERICALBUM / 1",source="primary_table")
    counts = Counter()
    for loc,row in tables.rows("zasset"):
        pk = pick(row,"Z_PK")
        fk = pick(row,"ZADDITIONALATTRIBUTES","ZADDITIONALASSETATTRIBUTES")
        related = set()
        for column,key in (("asset",pk),("pk",fk)):
            if key is not None:
                related.update(r[0] for r in db.execute(f"SELECT id FROM attrs WHERE {column}=? LIMIT 2",(encode(key),)))
        fields = _asset_fields(row)
        positions = {}
        conflict = len(related)>1
        if len(related)==1:
            attr_index, = related
            origin,attrs = map(json.loads,db.execute("SELECT loc,body FROM attrs WHERE id=?",(attr_index,)).fetchone())
            backref,extra_pk = pick(attrs,"ZASSET"),pick(attrs,"Z_PK")
            conflict = ((backref is not None and encode(backref)!=encode(pk)) or
                        (fk is not None and encode(extra_pk)!=encode(fk)))
        if related and not conflict:
            db.execute("UPDATE attrs SET used=1 WHERE id=?",(attr_index,))
            fields["additional_attributes"] = attrs
            positions["fields","additional_attributes"] = origin
            for key in ("ZORIGINALFILENAME","ZORIGINALFILESIZE"):
                if (value:=pick(attrs,key)) is not None:
                    fields[key] = value
                    positions["fields",key] = {**origin,"column":next(k for k in attrs if k.upper()==key)}
        state,media = _media(batch,row)
        ref = batch.files[media] if media else None
        fields.update(media_status=state,mapped_uri=ref["uri"] if ref else None)
        issues = []
        if conflict:
            issues.append("资产附加属性键冲突，未合并")
        if state=="ambiguous_media":
            issues.append("多个候选文件符合路径，未选定原图")
        if not fields["ZFILENAME"]:
            issues.append("资产缺少文件名")
        if ref:
            length = fields.get("ZORIGINALFILESIZE")
            check = None if length is None or state!="full_media_file" else str(ref["size"])==str(length)
            fields["file_evidence"] = dict(path=media,sha256=ref["sha256"],bytes=ref["size"],kind=ref.get("kind"),
                                           size_matches=check,basis="registered_path",pixels_verified=False)
            if check is False:
                issues.append("路径存在但登记字节数与声明原始大小不符")
        counts[state] += 1
        counts["within_20s_strict"] += int(fields.get("within_20s_strict",False))
        item = artifact(batch,"ios","photo_asset",loc,row,family="ios_photos",source="primary_table",
                        fields=fields,record_status=state,locations=positions,layout="Photos ZASSET / 1",
                        evidence_state="ASSET_METADATA",activity_preview=fields["ZFILENAME"],when=fields.get("time"),issues=issues)
        if media:
            batch.attach(item,media,state)
        if conflict:
            batch.unknown(item,queue="layout_queue",error="ambiguous_asset_attributes")
    for raw_loc,raw_body,used in db.execute("SELECT loc,body,used FROM attrs ORDER BY id"):
        loc,row = json.loads(raw_loc),json.loads(raw_body)
        artifact(batch,"ios","asset_attributes" if used else "unmatched_attributes",loc,row,
                 family="ios_photos",source="primary_table",record_status="matched" if used else "unmatched",
                 fields=dict(asset_pk=pick(row,"ZASSET")),activity_preview=pick(row,"ZORIGINALFILENAME"),
                 layout="Photos ZADDITIONALASSETATTRIBUTES / 1")
    batch.summary["photos"] = dict(counts)


def clue_kind(path):
    parts = set(re.split(r"[/_. -]+", path.lower()))
    if parts & {"clipboard", "pasteboard", "pasteboards"}:
        return "clipboard_residual"
    if parts & {"notification", "notifications", "push", "bulletins"}:
        return "notification_only"
    if parts & {"cache", "caches", "cached", "thumbnails"}:
        return "cache_only"
    return None


def clue(batch, kind, loc, row):
    body = pick(row, "body", "text", "content", "message", "value")
    if kind in ("notification_only", "clipboard_residual"):
        layer = "notification_summary" if kind == "notification_only" else kind
        artifact(batch, batch.context["platform"], "clue", loc, row, source=kind, body=body,
                 family=batch.context["app_family"], record_status="partial", activity_event=layer,
                 fields=dict(evidence_layer=layer, read_confirmed=False, sent_confirmed=False),
                 evidence_state=kind.upper())
    else:
        batch.add(batch.context["app_family"], loc, row, source_kind=kind, event_type="clue",
                  record_status="partial", body_text=body)
