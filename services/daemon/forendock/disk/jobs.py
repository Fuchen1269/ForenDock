"""Verified logical image sessions and background materialization in a single case."""
from __future__ import annotations

import hashlib
import json
import re
import time
from contextlib import closing

from ..mobile.paging import indexed_page
from ..protocol import Fault,encode
from ..resumable import Resumable
from ..workspace import key,now
from . import catalog,source,volumes

REVISION = "logical-volume-v5"


class Stopped(Exception):
    pass


def digest_value(value):
    if value is None:
        return
    if not isinstance(value,str) or not re.fullmatch("[0-9a-fA-F]{64}",value):
        raise Fault("请提供完整的 SHA-256")
    return value.lower()


def _page(title,items,cursor,**metadata):
    def rows(begin):
        for i in range(begin,min(len(items),begin+51)):
            yield i,encode(items[i]).decode()
    return indexed_page(title,rows,cursor,**metadata)


def _publish_journals(engine,scan,spec,digest,check):
    """Publish a bounded JSONL index per journal only after the final source recheck.

    Entity offsets point into that index. Record data carries the distinct stream,
    logical image and encoded segment offsets. Never derive the expanded sparse $J.
    """
    ws = engine.ws
    first,*secondary = spec["parts"]
    # Catalog.checkpoint resolves disputed records and their descendants. Check that
    # final state, not the provisional allocation state from the first pass.
    summaries = ws.db.execute("""SELECT h.entry,h.body,h.unit FROM disk_rows h JOIN disk_rows e
                               ON e.scan=h.scan AND e.section='entries' AND e.seq=h.entry
                               WHERE h.scan=? AND h.section='history' AND h.state='USN_SUMMARY'
                               AND e.state IN ('FILE','USN_STREAM')
                               AND coalesce(json_extract(e.body,'$.duplicate_path'),0)=0
                               UNION ALL SELECT entry,body,unit FROM disk_rows
                               WHERE scan=? AND section='history'
                               AND state IN ('VSS_SUMMARY','VOLUME_TOPOLOGY_SUMMARY')""",(scan,scan))
    for entry,body,unit in summaries:
        summary = json.loads(body)
        if not summary["records"]:
            continue
        prefix,record,kind = {
            "USN_SUMMARY": ("usn","USN_RECORD","usn_record"),
            "VSS_SUMMARY": ("vss","VSS_SNAPSHOT","vss_snapshot"),
            "VOLUME_TOPOLOGY_SUMMARY": ("topology","VOLUME_TOPOLOGY","volume_topology"),
        }[summary["state"]]
        topology = prefix=="topology"
        track = "server" if summary.get("manager") in ("LVM2","mdadm") else "computer"
        facts = []
        def write(out):
            # One partition can contain several independently scanned NTFS subvolumes.
            rows = ws.db.execute("""SELECT body FROM disk_rows WHERE scan=? AND section='history'
                                    AND unit=? AND entry IS ? AND state=?
                                    AND (? IS NULL OR json_extract(body,'$.volume_offset')=?) ORDER BY seq""",
                                 (scan,unit,entry,record,summary.get("volume_offset"),summary.get("volume_offset")))
            for line,(raw,) in enumerate(rows,1):
                check()
                facts.append(dict(track=track,type=kind,data=json.loads(raw),
                                  offset=out.tell(),line=line))
                out.write(raw.encode()+b"\n")
            if len(facts)!=summary["records"]:
                raise Fault("卷历史索引与已核对的条目数不符")

        proof = dict(operation="volume-topology-index" if topology else f"ntfs-{prefix}-index",
                     segments=spec["parts"],revision=spec["revision"],
                     logical_sha256=digest,summary=summary)
        namespace = hashlib.sha256(encode(proof)).hexdigest()[:32]
        filename = "volume-topology.jsonl" if topology else f"{prefix}-records.jsonl"
        child = ws.derive(first["uri"],filename,write,"jsonl",namespace=namespace,metadata=proof)
        ws.bind_inputs(child["uri"],[(f"disk_segment_{part['index']}",part) for part in secondary])
        engine.index.publish(child,dict(facts=facts,flags=[]))
        check()
        ws.resolve(child["uri"])
        path = summary.get("path",f"p{summary['partition']}/$Boot")
        output = dict(entry=entry,path=path,uri=child["uri"],sha256=child["sha256"],
                      bytes=child["size"],status=prefix.upper()+"_INDEX",records=len(facts),scan=scan,job=scan)
        ws.db.execute("INSERT OR REPLACE INTO disk_outputs VALUES(?,?,?,?,?,?)",
                      (scan,scan,entry,child["uri"],spec.get("group"),encode(output).decode()))
        ws.emit("INDEX_UPDATED",dict(uri=child["uri"],records=len(facts)))


class DiskJobs(Resumable):
    topic = "disk_spec"

    def __init__(self,engine):
        super().__init__(engine)
        with self.ws.transaction():
            for sql in catalog.SCHEMA:
                self.ws.db.execute(sql)

    def _valid(self,spec):
        if spec["revision"]!=REVISION:
            raise Fault("镜像读取规则已更新，请重新扫描")
        source.valid(self.ws,spec)

    def plan(self,uri,segments=None,cursor=0):
        spec = source.describe(self.ws,uri,segments)
        parts = spec.pop("parts")
        return _page("当前已登记的镜像分段，尚未验证逻辑内容",parts,cursor,segments=len(parts),
                     physical_bytes=sum(p["size"] for p in parts),verified=False,**spec)

    def scan(self,uri,segments=None,expected_bytes=None,expected_sha256=None,wait=False,*,retry_of=None):
        spec = source.describe(self.ws,uri,segments)
        if expected_bytes is not None and expected_bytes<=0:
            raise Fault("整体逻辑字节数必须为正")
        spec.update(revision=REVISION,expected_bytes=expected_bytes,expected_sha256=digest_value(expected_sha256))
        return self._queue(spec,wait,retry_of)

    def _queue(self,spec,wait,retry_of):
        with self.engine.lock,self.ws.transaction():
            self._valid(spec)
            signature = hashlib.sha256(encode(spec)).hexdigest()
            existing = self.ws.get("disk_key",signature)
            if existing:
                old = self.ws.require("job",existing)
                if existing in self.engine.cancel_flags or (
                        not retry_of and old["state"]=="SUCCEEDED" and not spec.get("selection")):
                    return self.engine.get(existing)
            ident = key()
            operation = "materialize" if spec.get("selection") else "scan"
            doc = dict(id=ident,origin="logical_disk",operation=operation,created=now(),state="QUEUED",
                       name="逻辑镜像扫描" if operation=="scan" else "提取镜像内容",
                       uri=spec["parts"][0]["uri"],cached=0,files=len(spec["parts"]),done=0,warnings=0,
                       progress=0,stage="verify",stages={},attempts=1,verified=False)
            if operation=="materialize":
                doc["scan_id"]=spec["selection"]["scan"]
            if retry_of:
                doc["retry_of"]=retry_of
            self.ws.put(self.topic,ident,spec)
            self.ws.put("disk_key",signature,ident)
            future = self._submit(doc)
        return self._reply(ident,wait,future)

    def _scan(self,doc,spec,check,update):
        ws,ident = self.ws,doc["id"]
        def report(n,total):
            value = 5+int(53*n//total)
            if value>=doc["progress"]+2:
                update(progress=value,processed_bytes=n,bytes=total,stage="logical_hash")

        checkpoint = ws.get("disk_checkpoint",ident)
        unit = checkpoint["unit"] if checkpoint else -1
        with source.open_image(ws,spec,check) as image:
            update(stage="logical_hash",progress=5)
            actual = image.verify(report)
            if spec.get("expected_sha256") and spec["expected_sha256"]!=actual:
                raise Fault("逻辑镜像摘要与提供的 SHA-256 不符")
            if spec.get("expected_bytes") or spec.get("expected_sha256"):
                image.meta.update(last_part_proven=True)
            if checkpoint and (actual!=checkpoint["sha256"] or image.size!=checkpoint["capacity"]):
                raise Fault("续读时逻辑内容与断点不符")
            layout,parts = volumes.layout(image)
            update(progress=60,stage="directory",bytes=image.size,processed_bytes=image.size,
                                units=len(parts),cached=max(0,unit),files=len(parts),done=max(0,unit))
            with closing(catalog.Catalog(ws,ident,image,check)) as index:
                if unit<0:
                    volumes.discover(index,layout,parts)
                for n,part in enumerate(parts,1):
                    if n<=unit:
                        continue
                    index.start(n,part)
                    try:
                        volumes.scan(image,part,index)
                    except Fault as exc:
                        index.issue(str(exc),offset=part[1],scope="volume")
                    index.checkpoint()
                    update(done=n,progress=60+32*n//len(parts))
            update(stage="recheck",progress=94)
        summary = catalog.statistics(ws,ident)
        return dict(value=actual,format=image.meta["format"],warnings=summary["issues"],partial=summary["partial"],
                    counts=summary["states"],distinct_values=summary["distinct_file_hashes"])

    def _worker(self,doc,flag):
        from .extract import publish
        engine,ws,ident = self.engine,self.ws,doc["id"]
        start = time.monotonic()

        def check():
            if flag.is_set() or engine.shutdown.is_set() or ident in self.pausing:
                raise Stopped

        try:
            spec = ws.require(self.topic,ident)
            self._valid(spec)
            update = self._progress(doc)
            update(state="RUNNING",started=now(),stage="verify",verified=False,progress=1)
            check()
            outcome = publish(self,doc,spec,check,update) if spec.get("selection") else self._scan(doc,spec,check,update)
            update(stage="complete",progress=99)
            check()
            with ws.transaction():
                self._valid(spec)
                check()
                if doc["operation"]=="scan":
                    _publish_journals(engine,ident,spec,outcome["value"],check)
                update(**outcome,state="SUCCEEDED",progress=100,verified=True,stage="complete",
                               elapsed_ms=round((time.monotonic()-start)*1000,2))
        except Stopped:
            engine._update(doc,state="PAUSED" if ident in self.pausing and not flag.is_set() else "CANCELLED")
        except Exception as exc:
            engine._log(ident)
            engine._update(doc,state="FAILED",verified=False,
                           error=str(exc)[:240] if isinstance(exc,Fault) else "镜像扫描或派生中断，请检查诊断")
        finally:
            with engine.lock:
                self.pausing.discard(ident)
                engine.cancel_flags.pop(ident,None)
            ws.emit("PIPELINE_DONE",dict(id=ident,state=doc["state"]))

    def repeat(self,id):
        return self._queue(self.ws.require(self.topic,id),False,id)

    def receipt(self,id):
        doc = self.ws.require("job",id)
        spec = self.ws.require(self.topic,id)
        if doc["operation"]!="scan" or doc["state"]!="SUCCEEDED" or not doc.get("verified"):
            raise Fault("请选择已完成完整性核对的逻辑镜像扫描")
        self._valid(spec)
        return doc,spec

    def contents(self,id,section="entries",entry=None,state=None,path=None,parent=None,cursor=0):
        with self.ws.lock:
            doc,spec = self.receipt(id)
            db = self.ws.db
            if parent is not None and section!="entries":
                raise Fault("目录仅适用于文件条目")
            if section=="sources":
                return _page("已校验的镜像分段",spec["parts"],cursor,id=id)
            if section not in ("entries","partitions","volumes","issues","extents","summary","history","outputs"):
                raise Fault("未知镜像记录范围")
            if section=="extents" and not entry:
                raise Fault("请指定要查看映射的文件序号")
            args = [id]
            if section=="outputs":
                query = """SELECT d.body FROM disk_outputs d JOIN nodes n ON n.uri=d.uri
                           WHERE d.scan=? AND n.is_current=1"""
                if entry is not None:
                    query+=" AND d.entry=?"
                    args.append(entry)
                query += " ORDER BY d.job,d.uri"
            else:
                query = "SELECT seq,body FROM disk_rows WHERE scan=? AND section=?"
                args.append(section)
                if entry is not None:
                    query += " AND entry=?"
                    args.append(entry)
                if state:
                    query += " AND state=?"
                    args.append(state)
                if path:
                    query += " AND instr(path,?)"
                    args.append(path)
                if parent is not None:
                    query += " AND seq IN (SELECT seq FROM disk_paths WHERE scan=? AND parent=? AND seq>?)"
                    args.extend((id,parent,cursor//(1<<20)))
                query += " AND seq>? ORDER BY seq LIMIT 51"

            def rows(begin):
                if section=="outputs":
                    for i,(raw,) in enumerate(db.execute(query+" LIMIT 51 OFFSET ?",(*args,begin)),begin):
                        self.ws.resolve(json.loads(raw)["uri"])
                        yield i,raw
                else:
                    for seq,raw in db.execute(query,(*args,begin)):
                        yield seq-1,raw
            info = catalog.statistics(self.ws,id) if section=="summary" else None
            return indexed_page("逻辑镜像 · "+section,rows,cursor,id=id,section=section,statistics=info,
                                verified=True,partial=doc["partial"],logical_sha256=doc["value"])

    def materialize(self,id,entry=None,offset=None,length=None,expected_sha256=None,accept_candidate=False,wait=False):
        from .extract import selection
        with self.ws.lock:
            doc,spec = self.receipt(id)
            pick = selection(self.ws,doc,entry,offset,length,digest_value(expected_sha256),accept_candidate)
        return self._queue(dict(spec,selection=pick),wait,None)
