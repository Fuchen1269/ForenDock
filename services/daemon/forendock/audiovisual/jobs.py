"""Recognition and subtitle imports are case-scoped, restartable jobs. Only complete batches are searchable."""
from __future__ import annotations

import json
import tempfile
import time
from contextlib import contextmanager

from .. import tool_order
from ..protocol import Fault,encode
from ..resumable import Resumable
from ..workspace import key,now
from . import captions,profile,provider
from .records import MediaRecords,assert_live,rows_page


class Stopped(Exception):
    pass


class MediaJobs(Resumable):
    topic="media_spec"

    def __init__(self,engine):
        super().__init__(engine)
        self.store=MediaRecords(self.ws)
        self.tools=engine.tools.media() if engine.tools else None

    def status(self,cursor=0):
        if not self.tools:
            raise Fault("未接入本地工具中心")
        return rows_page("本机离线识别能力",list(self.tools.status()),cursor)

    def places(self,**params):
        from .chronology import places
        return places(self.engine.index.timeline,**params)

    def process(self,uri,engine,language=None,wait=False):
        if engine not in provider.NAMES or not self.tools:
            raise Fault("无法使用该本地媒体引擎")
        target=tool_order.reference(self.store.node(uri),"media")
        program=self.tools.identity(engine)
        return self._queue(dict(target=target,engine=engine,language=language,program=program),wait)

    def attach(self,uri,source,format="auto",wait=False):
        if format not in ("auto","vtt","srt","tsv"):
            raise Fault("仅支持 SRT、WebVTT 或 Tesseract TSV")
        target=tool_order.reference(self.store.node(uri),"media")
        other=tool_order.reference(self.store.node(source),"caption")
        if target["uri"]==other["uri"]:
            raise Fault("字幕或识别表必须是另一份已登记文件")
        return self._queue(dict(target=target,caption=other,engine=format),wait)

    def _valid(self,spec):
        assert_live(self.ws,spec["target"])
        if "caption" in spec:
            assert_live(self.ws,spec["caption"])
        elif self.tools.identity(spec["engine"])!=spec["program"]:
            raise Fault("本机媒体引擎或版本已改变，请新建任务")

    def _queue(self,spec,wait,retry_of=None):
        with self.engine.lock,self.ws.transaction():
            self._valid(spec)
            ident=key()
            mode="attach" if "caption" in spec else "process"
            doc=dict(id=ident,uri=spec["target"]["uri"],origin="media",operation=mode,created=now(),
                     engine=spec["engine"],name="关联外部文字" if mode=="attach" else provider.NAMES[spec["engine"]],
                     state="QUEUED",stage="profile",progress=0,files=1,done=0,cached=0,warnings=0,stages={},attempts=1)
            if retry_of:
                doc["retry_of"]=retry_of
            self.ws.put(self.topic,ident,spec)
            future=self._submit(doc)
        return self._reply(ident,wait,future)

    def repeat(self,id):
        return self._queue(self.ws.require(self.topic,id),False,id)

    @contextmanager
    def _input(self,spec,info,job,check,update):
        if other:=spec.get("caption"):
            yield other,None
        else:
            with self.tools.invoke(spec,info,job,check,update) as response:
                yield response

    def _read(self,stream,kind,info,language,check):
        if kind in ("vtt","srt"):
            yield from captions.timed(stream,kind,info,check)
        elif kind=="tsv" or kind=="tesseract":
            yield from captions.tesseract(stream,info,check)
        elif kind=="ffprobe":
            # Preserve arbitrarily large output as a complete, independently accessible file.
            data=stream.read(8*1024**2+1)
            if len(data)>8*1024**2:
                yield dict(type="issue",offset=0,bytes=stream.seek(0,2),issue="影音元数据超过单次解释预算，请查阅原始输出")
                return
            try:
                body=json.loads(data,parse_float=str)
            except (ValueError,RecursionError) as exc:
                raise Fault("影音元数据响应不是有效 JSON") from exc
            if not isinstance(body,dict) or not isinstance(body.get("format"),dict):
                raise Fault("影音元数据响应缺少容器信息")
            for field,value in body.items():
                if isinstance(value,list):
                    for i,item in enumerate(value):
                        yield dict(type="metadata",field=field,index=i,value=item,offset=0,bytes=len(data))
                else:
                    yield dict(type="metadata",field=field,value=value,offset=0,bytes=len(data))
        else:
            yield from captions.apple(stream,kind,language,info,check)

    def _worker(self,doc,flag):
        ws,job=self.ws,doc["id"]
        t0=time.monotonic_ns()
        update=self._progress(doc)
        def check():
            if flag.is_set() or self.engine.shutdown.is_set() or job in self.pausing:
                raise Stopped
        try:
            spec=ws.require(self.topic,job)
            self._valid(spec)
            check()
            update(state="RUNNING",stage="profile",progress=1,started=now())
            target=spec["target"]
            info=self.store.header(target,check)
            if info.get("error") and spec["engine"]!="ffprobe":
                raise Fault(info["error"])
            profile.verified(ws,target,check)
            with self._input(spec,info,job,check,update) as (source,order), tempfile.TemporaryFile(dir=ws.root) as spool:
                update(stage="locate",progress=80,order=order["id"] if order else None)
                with profile.checked(ws,source,check) as stream:
                    kind=spec["engine"] if spec["engine"]!="auto" else captions.detect(stream)
                    batch=dict(id=key(),uri=target["uri"],stamp=target["stamp"],sha256=target["sha256"],
                               origin="MACHINE" if order else "IMPORTED",engine=kind,language=spec.get("language"),
                               order=order["id"] if order else None,created=now(),job=job,
                               captions=0,issues=0,units=0,range="[start,end)",profile=info)
                    for row in self._read(stream,kind,info,spec.get("language"),check):
                        check()
                        batch["captions"]+=int(row["type"]=="caption")
                        batch["issues"]+=int(bool(row.get("issue")))
                        batch["units"]+=1
                        spool.write(encode(row)+b"\n")
                        if batch["units"]%512==0:
                            update(progress=80+10*stream.tell()//max(1,source["size"]),units=batch["units"])
                if not batch["captions"] and kind!="ffprobe":
                    batch["issues"]+=1
                    batch["units"]+=1
                    spool.write(encode(dict(type="issue",issue="没有可定位的文字，请检查输入内容、时长和语言",
                                            offset=0,bytes=source["size"]))+b"\n")
                def write(out):
                    spool.seek(0)
                    while line:=spool.read(1024*1024):
                        check()
                        out.write(line)
                def rows():
                    spool.seek(0)
                    for line in spool:
                        yield json.loads(line)
                update(stage="publish",progress=94)
                profile.verified(ws,target,check)
                with ws.transaction():
                    check()
                    self._valid(spec)
                    output=ws.derive(target["uri"],"media-"+batch["id"]+".jsonl",write,"jsonl",
                                     metadata=dict(operation="media-locations",engine=kind,batch=batch["id"],input=source,
                                                   language=spec.get("language"),job=job,origin=batch["origin"]))
                    ws.bind_inputs(output["uri"],[("media_source",source)])
                    self.store.publish(batch,source,output,rows(),check)
                    if order:
                        issues=["部分媒体记录或区间未能解释"] if batch["issues"] else []
                        if not order["product"].get("build"):
                            issues.append("工具版本未确认，已固定程序摘要")
                        tool_order.transition(ws,order,"MANAGED",partial=bool(batch["issues"]),issues=issues,
                                              outputs=order["outputs"]+[tool_order.reference(output,"locations")])
                    check()
                    update(state="SUCCEEDED",progress=100,elapsed_ms=(time.monotonic_ns()-t0)//10**6,
                           captions=batch["captions"],files=1,done=1,units=batch["units"],warnings=batch["issues"],
                           partial=bool(batch["issues"]),batch=batch["id"],output_uri=output["uri"],engine=kind)
        except Stopped:
            self.engine._update(doc,state="PAUSED" if job in self.pausing and not flag.is_set() else "CANCELLED")
        except Exception as exc:
            self.engine._log(job)
            self.engine._update(doc,state="FAILED",error=str(exc)[:256] if isinstance(exc,Fault)
                                else "媒体处理未完成，请检查任务诊断")
        finally:
            with self.engine.lock:
                self.pausing.discard(job)
                self.engine.cancel_flags.pop(job,None)
            ws.emit("PIPELINE_DONE",dict(id=job,state=doc["state"]))
