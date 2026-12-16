"""Bounded, replayable structures in registered files and IM cells, without inferring business fields."""
from __future__ import annotations

import hashlib
from pathlib import PurePosixPath

from ..native.members import verified_stream
from ..native.objects import MAX_BYTES, decode
from ..protocol import encode
from . import mobile_stores
from .observations import blob

SIGNATURES = {b"\x03\x00\x08\x00":"axml", b"\xac\xed\x00\x05":"java"}
SUFFIXES = {".pb":"protobuf",".protobuf":"protobuf",".msgpack":"msgpack",".mpack":"msgpack",
            ".cbor":"cbor",".bson":"bson",".ser":"java",".axml":"axml"}
AUTO_BYTES = 1024**2
INLINE_BYTES = 256*1024


def inspect_blob(data):
    """Use exactly the auto view of analysis.structure, with a smaller automatic inspection limit."""
    size = len(data)
    if size > AUTO_BYTES:
        doc = dict(codec="auto", state="UNINSPECTED", range=[0,size], nodes=[], node_count=0, unknown=1,
                   replay="analysis.structure",
                   issue=dict(offset=0, unread_range=[0,size], reason="超过 1 MiB 自动检视预算"))
    else:
        doc = decode(data)
    doc.update(blob_sha256=hashlib.sha256(data).hexdigest(), source_bytes=size)
    return doc


def project_blobs(row, values):
    """Keep raw columns untouched. Detail pages can replay omitted trees by run, observation and column."""
    remaining = INLINE_BYTES
    issues = []
    for name, value in row.items():
        data = blob(value)
        if data is None:
            continue
        views = values.setdefault("fields", {}).setdefault("blob_structures", {})
        # Layout parsers may already have read this tree for a typed field.
        if name not in views:
            views[name] = inspect_blob(data)
        doc = views[name]
        nodes = doc["nodes"]
        flagged = [n["id"] for n in nodes if "issue" in n or "rejected_wire" in n]
        if doc["issue"] or doc["unknown"] or flagged:
            issues.append(dict(queue="layout_queue", error="blob_structure", column=name, codec=doc["codec"],
                               blob_sha256=doc["blob_sha256"], issue=doc["issue"], unknown=doc["unknown"],
                               node_ids=flagged[:64], flagged_count=len(flagged)))
        # Count serialized bytes, not characters. Do not serialize a very large tree twice.
        if len(nodes) <= remaining // 64 and (cost := len(encode(nodes))) <= remaining:
            remaining -= cost
        else:
            doc.pop("nodes")
            doc["replay"] = "analysis.structure"
    return issues


def inspect_file(ctx,batch):
    from .activity import artifact
    if mobile_stores.inspect_file(ctx, batch):
        return True
    fmt = SIGNATURES.get(ctx.head[:4])
    basis = "signature" if fmt else "suffix_candidate"
    if not fmt:
        if ctx.node["kind"] not in ("unknown","text","binary","axml"):
            return False
        fmt = SUFFIXES.get(PurePosixPath(ctx.node["relative"].lower()).suffix)
        if not fmt:
            return False
    with verified_stream(ctx.ws,ctx.node,ctx.check) as stream:
        data = stream.read(MAX_BYTES)
    ctx.check()
    info = decode(data,fmt)
    nodes = info.pop("nodes")
    errors = []
    if issue:=info.get("issue"):
        errors.append(issue["reason"])
    if info["unknown"]:
        errors.append("存在未解释的结构节点，按编号和原始区间复核")
        info["first_unknown"] = next(({k:row[k] for k in ("id","offset","end","issue")}
                                      for row in nodes if row.get("issue")),None)
    size = ctx.node["size"]
    if len(data)<size:
        info["outside_selection"] = [len(data),size]
        errors.append("仅检查了第一个结构区间，其余字节可手动选择")
    if errors:
        batch.summary["partial"] = True
    fields = dict(info,basis=basis,source_bytes=size,semantic_mapping=False)
    batch.summary["binary_structure"] = fields
    ctx.add("mobile","binary_structure",fields)
    loc = dict(offset=0,byte_range=[0,len(data)])
    raw = dict(uri=ctx.node["uri"],sha256=ctx.node["sha256"],source_bytes=size)
    artifact(batch,batch.context["platform"],"binary_structure",loc,raw,fields=fields,
             activity_preview=f"{fmt} · {info['node_count']} 个结构节点",family="binary_structure",
             source="structure",evidence_state="STRUCTURE_ONLY",issues=errors,
             record_status="unparsed" if info["state"]=="UNPARSED" else "partial" if errors else "present")
    return True
