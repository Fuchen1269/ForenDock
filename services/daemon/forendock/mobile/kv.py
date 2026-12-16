"""Physical storage records. A checksum authenticates neither semantics nor current state."""
from __future__ import annotations

import codecs
import io
from collections import Counter
from pathlib import PurePosixPath

from ..dependencies import MMKV_KINDS, MMKV_WEAK_MAGIC
from ..native import kvstore, mmkv, objects
from ..native.members import verified_stream
from ..native.nested import json_value, signature
from ..protocol import encode
from . import mobile_stores
from .activity import artifact
from .observations import pick, relative_files


def _plain_text(head, complete):
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        codecs_to_try = ("utf-16",)
    elif b"\0" in head:
        # Require a consistent alternating NUL pattern for BOM-less UTF-16.
        if len(head)<6 or not any(not any(head[i::2]) for i in (0,1)):
            return False
        codecs_to_try = ("utf-16-le",) if not any(head[1::2]) else ("utf-16-be",)
    else:
        codecs_to_try = ("utf-8-sig","gb18030")
    for codec in codecs_to_try:
        try:
            text = codecs.getincrementaldecoder(codec)().decode(head,final=complete)
        except UnicodeError:
            continue
        return bool(text) and all(c.isprintable() or c in "\r\n\t" for c in text)
    return False


def _mmkv_input(ctx, path, sides):
    if ctx.node["kind"] not in MMKV_KINDS or path.name.lower().endswith(".crc"):
        return False
    # An individually registered original may have a basename-only relative path.
    origin = path if ctx.node["source"] else PurePosixPath(ctx.node["path"])
    if not (sides or path.suffix.lower()==".mmkv" or "mmkv" in (p.lower() for p in origin.parent.parts)):
        return False
    head = ctx.head
    if head.startswith((b"ABX", b"SQLite format 3", b"bplist", b"\xac\xed\x00\x05")):
        return False
    if not head:
        return bool(sides) or path.suffix.lower()==".mmkv"
    return not _plain_text(head,len(head)==ctx.node["size"])


def matches_weak_magic(ctx):
    """A uint32 length can start with BM, MZ or gzip magic. Require a complete stream."""
    path = PurePosixPath(ctx.node["relative"])
    sides = any(name==path.name+".crc" for name,_ in relative_files(ctx.node,ctx.files))
    end = 4 + int.from_bytes(ctx.head[:4],"little")
    if end>len(ctx.head) or not _mmkv_input(ctx,path,sides):
        return False
    rows = mmkv.records(io.BytesIO(ctx.head),end,ctx.check)
    next(rows)  # Header only.
    return all("key" in item for item in rows)


def _mmkv_records(ctx, stream, sides):
    sidecar = None
    if len(sides)==1:
        with verified_stream(ctx.ws,sides[0],ctx.check) as meta:
            sidecar = meta.read(32)
    for item in mmkv.records(stream,ctx.node["size"],ctx.check,sidecar=sidecar):
        fields = item.get("fields",{})
        if len(sides)>1:
            fields["crc_status"] = "ambiguous_sidecar"
            if fields.get("operation")=="header":
                item["warnings"] = ["同位置存在多份 .crc，未选定校验来源"]
        if fields.get("operation")=="header" and sidecar is not None:
            fields.update(sidecar_uri=sides[0]["uri"],sidecar_sha256=sides[0]["sha256"])
        if "key" in item:
            for key in ("key","value"):
                # The desktop byte locator also accepts fragmented LevelDB records.
                item["loc"][key+"_ranges"] = [item["loc"][key+"_range"]]
        yield item


def decode(ctx,batch):
    # Leave Chromium stores to structures.inspect_file in the same publication batch.
    if mobile_stores.is_indexeddb(ctx):
        return False
    path = PurePosixPath(ctx.node["relative"])
    kind = kvstore.detect(ctx.head,ctx.tail,str(path))
    if kind=="sst":
        source = "block_table"
    elif kind=="log":
        source = "version_edit" if path.name.lower().startswith("manifest-") else "write_batch"
    else:
        sides = [ref for name,ref in batch.file_refs if name==path.name+".crc"]
        if not _mmkv_input(ctx,path,sides):
            return False
        if ctx.node["kind"] in MMKV_WEAK_MAGIC and not matches_weak_magic(ctx):
            return False
        source = "mmkv"
    platform = batch.context["platform"]
    counts = Counter()
    summary = dict(format=source,current_state_known=False)
    with verified_stream(ctx.ws,ctx.node,ctx.check) as stream:
        if source=="mmkv":
            rows = _mmkv_records(ctx,stream,sides)
        elif kind=="sst":
            rows = kvstore.table_records(stream,ctx.node["size"],ctx.check)
        else:
            rows = kvstore.log_records(stream,ctx.check,version_edits=source=="version_edit")
        for item in rows:
            batch.check()
            if item.get("fields",{}).get("operation")=="header":
                summary.update(item["fields"])
            _project(batch,platform,source,counts,item)
            if source=="mmkv" and hasattr(batch,"step"):
                batch.step(dict(offset=item["loc"]["byte_range"][1]))
        if not counts:
            _project(batch,platform,source,counts,dict(issue="没有找到可复核的键值记录",
                                                     loc=dict(offset=0,byte_range=[0,ctx.node["size"]])))
    batch.summary["kv_storage"] = dict(summary,physical=dict(counts))
    ctx.add("mobile","kv_storage",batch.summary["kv_storage"])
    return True


def _value(buf, fields, errors, *, mmkv_value=False):
    if not buf:
        return
    if len(buf)>1024**2:
        fields["uninspected_range"] = [0,len(buf)]
        errors.append("值超过 1 MiB 自动检视预算，可按原始值选区复核")
        return
    base = 0
    codec = signature(buf)
    if mmkv_value and not codec:
        # MMKV may wrap NSData or a string with its own length, inside the
        # outer value length. Only accept a complete, independently typed view.
        try:
            length, pos = kvstore.varint(buf,0,len(buf))
        except kvstore.Problem:
            pass
        else:
            if length and pos+length==len(buf) and (inner:=signature(buf[pos:])):
                base,codec,buf = pos,inner,buf[pos:]
                fields["value_payload_range"] = [pos,pos+length]
    try:
        text = buf.decode("utf-8")
    except UnicodeError:
        text = None
    if text is not None and all(c.isprintable() or c in "\r\n\t" for c in text):
        fields["value_text"] = text
    # No scalar wire tag is stored by MMKV. A failed hypothesis never becomes a typed value.
    doc = objects.decode(buf,codec or "protobuf",base=base)
    if issue:=doc["issue"]:
        if codec or doc["node_count"] and "value_text" not in fields:
            fields["value_issue"] = dict(issue,codec=doc["codec"])
            errors.append(f"值的 {doc['codec']} 候选未通过完整校验，{issue['reason']}")
        elif "value_text" not in fields:
            fields["value_issue"] = dict(issue,codec="protobuf")
        return
    if codec=="json":
        value = fields["value_json"] = json_value(buf)
        if isinstance(value,dict):
            fields["declared_action"] = pick(value,"event","action")
    doc.update(candidate=True,coordinates="raw_fields.value")
    if doc["unknown"]:
        errors.append(next(r["issue"] for r in doc["nodes"] if r.get("issue")))
    if len(encode(doc))>256*1024:
        # Keep the replay key and counts. The full tree is paged by analysis.structure.
        doc.pop("nodes")
        doc["replay"] = "analysis.structure"
    fields["value_structure"] = doc


def _project(batch,platform,source,counts,item):
    fields = dict(item.get("fields",{}),current_state_known=False)
    fields.update({k:v for k,v in batch.context.get("harmony",{}).items() if k!="archive"})
    errors = list(item.get("warnings",[]))
    if "issue" in item:
        errors.append(item["issue"])
    label = fields.get("operation","unparsed")
    raw = {k:item[k] for k in ("key","value") if k in item}
    key = raw.get("key")
    if isinstance(key,bytes) and len(key)<=1024**2:
        try:
            fields["key_text"] = key.decode("utf-8")
        except UnicodeError:
            pass
    if isinstance(raw.get("value"),bytes):
        _value(raw["value"],fields,errors,mmkv_value=source=="mmkv")
    if fields.get("batch_complete") is False:
        errors.append("批次未完整验证，保留已读物理条目")
    if errors:
        batch.summary["partial"]=True
    counts[label] += 1
    packaged = fields.get("origin")=="package"
    preview = fields.get("key_text")
    if preview is None and "file_number" in fields:
        preview = str(fields["file_number"])
    artifact(batch,platform,"storage_"+label,item["loc"],raw,fields=fields,activity_preview=preview,
             family="kv_storage",source=source,layout="MMKV" if source=="mmkv" else "LevelDB compatible / "+source,
             evidence_state="PACKAGED_DEFAULT" if packaged else "PHYSICAL_ONLY",
             record_status="unparsed" if "issue" in item else "partial" if errors else "present",issues=errors)
