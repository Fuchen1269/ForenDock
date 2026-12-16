"""Read selected logical bytes, check identity, then publish one coherent group of derived members."""
from __future__ import annotations

import hashlib
import json
import tempfile
from contextlib import ExitStack
from pathlib import PurePosixPath

from ..dependencies import SQLITE_SIDECARS
from ..protocol import Fault,encode
from . import source
from .catalog import READABLE,location,ranges


def selection(ws,doc,entry,offset,length,expected,accept):
    if entry is None:
        if offset is None or not length:
            raise Fault("提取逻辑区间需要起始偏移和正长度")
        item = dict(entry=0,bytes=doc["bytes"],available_bytes=doc["bytes"],state="RANGE",
                    path=f"logical/{offset}-{offset+length}.bin")
    else:
        row = ws.db.execute("""SELECT body FROM disk_rows WHERE scan=? AND section='entries' AND seq=?""",
                            (doc["id"],entry)).fetchone()
        if not row:
            raise Fault("镜像中没有这个文件编号")
        item = json.loads(row[0])
        if item["state"] not in READABLE:
            raise Fault("此行仅有目录信息或未能通过分配关系检查")
        if item["state"]!="FILE" and not accept:
            raise Fault("恢复件只是候选，需明确确认提取并保留证据等级")
    start = 0 if offset is None else offset
    available = item["available_bytes"]
    size = available-start if length is None else length
    if start<0 or start>available or size<0 or start+size>available or not size and available:
        raise Fault("提取区间超出已验证的可读范围")
    return dict(scan=doc["id"],logical_sha256=doc["value"],item=item,offset=start,length=size,expected=expected)


def _runs(ws,pick):
    if not pick["item"]["entry"]:
        yield dict(file_offset=pick["offset"],logical=pick["offset"],length=pick["length"])
        return
    after = 0
    while True:
        with ws.lock:
            rows = ws.db.execute("""SELECT seq,body FROM disk_rows WHERE scan=? AND section='extents'
                AND entry=? AND seq>? ORDER BY seq LIMIT 256""",
                (pick["scan"],pick["item"]["entry"],after)).fetchall()
        if not rows:
            return
        for after,body in rows:
            yield json.loads(body)


def _copy(ws,image,pick,stack,check):
    item = pick["item"]
    start,end = pick["offset"],pick["offset"]+pick["length"]
    whole = start==0 and end==item["available_bytes"] and item["state"]!="RANGE"
    out = stack.enter_context(tempfile.TemporaryFile("w+b",dir=ws.derived))
    h,proof = hashlib.sha256(),hashlib.sha256()
    first = []
    count = written = 0
    for extent in _runs(ws,pick):
        check()
        left = max(start,extent["file_offset"])
        right = min(end,extent["file_offset"]+extent["length"])
        if left>=right:
            continue
        if left!=start+written:
            raise Fault("已登记的文件区间有重叠或缺口")
        at = extent["logical"]
        if at is not None:
            at+=left-extent["file_offset"]
        for block in ranges(image,at,right-left):
            out.write(block)
            h.update(block)
            written += len(block)
        while left<right:
            check()
            physical = location(image,at,right-left)
            mapping = dict(file_offset=left,logical=at,**physical)
            if not 0<physical["length"]<=right-left:
                raise Fault("物理来源范围不匹配")
            if count<32:
                first.append(mapping)
            count+=1
            proof.update(encode(mapping)+b"\n")
            left+=physical["length"]
            if at is not None:
                at+=physical["length"]
    if written!=pick["length"] or whole and h.hexdigest()!=item["sha256"]:
        raise Fault("文件长度或摘要与扫描结果不一致")
    if pick.get("expected") and h.hexdigest()!=pick["expected"]:
        raise Fault("产物 SHA-256 与提供的值不同，未发布")
    out.seek(0)
    signature = out.read(16)
    return dict(file=out,pick=pick,sha256=h.hexdigest(),whole=whole,signature=signature,
                extents=dict(head=first,count=count,complete=count<=len(first),sha256=proof.hexdigest()))


def _peers(ws,pick):
    path = pick["item"]["path"]
    if pick["item"].get("derived_alias_required") or pick["item"].get("duplicate_path"):
        raise Fault("数据库路径不唯一或无法保真映射，无法自动关联伴随件")
    with ws.lock:
        sources = [path]+[path+s for s in SQLITE_SIDECARS]
        rows = ws.db.execute("""SELECT path,body FROM disk_rows WHERE scan=? AND section='entries'
            AND path IN (?,?,?,?) AND state NOT IN ('DELETED_ENTRY','CANDIDATE','FRAGMENT')
            ORDER BY path""",(pick["scan"],*sources)).fetchall()
    if len({r[0] for r in rows})!=len(rows):
        raise Fault("镜像内数据库或伴随件路径不唯一")
    for name,data in rows:
        if name==path:
            continue
        item = json.loads(data)
        if item["state"]!="FILE" or item.get("derived_alias_required") or item.get("duplicate_path"):
            raise Fault("伴随件物理范围不完整，拒绝仅发布主库")
        yield dict(pick,item=item,length=item["bytes"],offset=0,expected=None)


def _publish(ws,job,spec,record,check):
    pick = record["pick"]
    item = pick["item"]
    root,*parts = spec["parts"]
    active = item["state"]=="FILE" and record["whole"]
    full = record["whole"]
    relative = item["path"]
    if item["state"]=="RANGE":
        status = "LOGICAL_RANGE"
    elif not full:
        status = "FILE_RANGE"
        relative = f"ranges/{item['entry']}-{pick['offset']}-{pick['length']}.bin"
    elif active:
        status = "CURRENT_FILE"
    else:
        status = "VERIFIED_BYTES" if pick.get("expected") else "UNVERIFIED_CONTENT"
        relative = f"recovery/{item['entry']}.bin"
    if item.get("derived_alias_required") or item.get("duplicate_path"):
        relative = f"by-entry/{item['entry']}.bin"
    # Keep all members of one logical scan in the same directory scope, separate from the
    # importer's preview and from any other ordering of the same raw segments.
    prefix = "image-"+pick["scan"]+"/"
    if len(prefix+relative)>1024:
        relative = f"by-entry/{item['entry']}.bin"
    relative = prefix+relative
    # Re-accepting a current file with a caller-provided digest must reuse the same immutable
    # artifact and sibling identity. The validation request stays in the individual job receipt.
    identity = dict(pick,expected=None) if active else pick
    namespace = hashlib.sha256(encode(["logical-image",identity])).hexdigest()[:32]
    name = PurePosixPath(relative).name
    if len(name.encode())>180:
        name = "member-"+namespace
    details = dict(operation="disk-member" if full else "disk-range",status=status,selection=identity,
                   segments=spec["parts"],order=spec["order"],revision=spec["revision"],
                   physical_mapping=record["extents"])
    def write(out):
        record["file"].seek(0)
        while chunk:=record["file"].read(source.WINDOW):
            check()
            out.write(chunk)
    child = ws.derive(root["uri"],name,write,None if active else "binary",namespace=namespace,
                      relative=relative,metadata=details)
    if child["sha256"]!=record["sha256"]:
        raise Fault("落盘产物与已校验的镜像字节不一致")
    ws.bind_inputs(child["uri"],[(f"disk_segment_{part['index']}",part) for part in parts])
    public = dict(entry=item["entry"],path=item["path"],uri=child["uri"],sha256=child["sha256"],
                  bytes=child["size"],status=status,source_state=item["state"],offset=pick["offset"],
                  job=job,scan=pick["scan"],auto_analyze=active,expected_sha256=pick.get("expected"))
    ws.db.execute("INSERT OR REPLACE INTO disk_outputs VALUES(?,?,?,?,?,?)",
                  (pick["scan"],job,item["entry"],child["uri"],spec.get("group"),encode(public).decode()))
    return child,public


def publish(service,doc,spec,check,update):
    ws,engine,pick = service.ws,service.engine,spec["selection"]
    service.receipt(pick["scan"])
    with ExitStack() as stack:
        with source.open_image(ws,spec,check) as image:
            update(progress=20,stage="read")
            base = _copy(ws,image,pick,stack,check)
            staged = [base]
            if base["whole"] and pick["item"]["state"]=="FILE" and base["signature"]==b"SQLite format 3\0":
                staged.extend(_copy(ws,image,peer,stack,check) for peer in _peers(ws,pick))
        update(progress=45,stage="derive",files=len(staged))
        with ws.transaction():
            service.receipt(pick["scan"])
            published = [_publish(ws,doc["id"],spec,record,check) for record in staged]
            for child,_ in published:
                check()
                ws.resolve(child["uri"])
            service._valid(spec)
    child,info = published[0]
    warnings = cached = 0
    if info["auto_analyze"]:
        update(progress=66,stage="analyze")
        for done,(hit,warning) in enumerate(engine._parse_members([r[0] for r in published],check),1):
            warnings+=int(warning)
            cached+=int(hit)
            update(progress=66+30*done//len(published),done=done)
    check()
    ws.resolve(child["uri"])
    return dict(output_uri=child["uri"],value=child["sha256"],bytes=child["size"],done=len(published),
                evidence_state=info["status"],partial=bool(warnings),warnings=warnings,cached=cached)
