"""Large controlled joins, full independent field verification and repeat publication metrics."""
from __future__ import annotations

import argparse
import hashlib
import json
import resource
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"services/daemon"),str(ROOT)]

from forendock.protocol import encode
from forendock.service import Service
from scripts.blind_collect import pages
from scripts.verify_mobile_perf import elapsed, metrics, require, rpc
from scripts.verify_scale import footprint
from tests.s15_cases import identity
from tests.test_template_stream import RULE, build


def measure(svc,path,n,width):
    before=identity(path)
    uri=svc.ws.register(path,kind="sqlite")["uri"]
    def start(action,**args):
        return rpc(svc,"mobile.template",uri=uri,name=RULE["name"],background=True,action=action,
                   expected_version=svc.mobile.store.version(),**args)
    def complete(job,tick):
        first=None
        peak=0
        while job["state"] in {"RUNNING","QUEUED"}:
            peak=max(peak,footprint(svc.ws.root))
            with svc.ws.lock:
                if first is None and svc.ws.db.execute("SELECT 1 FROM parse_segments LIMIT 1").fetchone():
                    first=elapsed(tick)
                svc.ws.changed.wait_for(lambda:svc.ws.require("job",job["id"])["state"] not in
                                        ("QUEUED","RUNNING"),0.04)
            job=rpc(svc,"job.get",id=job["id"])
        require(job["state"]=="SUCCEEDED",job)
        return job,first,elapsed(tick),max(peak,footprint(svc.ws.root))
    tick=time.perf_counter_ns()
    preview,_,preview_ms,peak=complete(start("preview",rule=RULE),tick)
    require(preview["can_apply"] and preview["counts"]["base_count"]==n,preview)
    require(preview["counts"]["orphan_count"]==2,preview)
    require(len(list(pages(svc,"mobile.template",dict(action="result",job_id=preview["id"]))))==20,"preview")
    rpc(svc,"mobile.template",action="save",uri=uri,expected_version=svc.mobile.store.version(),rule=RULE)
    tick=time.perf_counter_ns()
    done,first,total,high=complete(start("apply"),tick)
    require(done["counts"]["observations"]==n and done["counts"]["relations"]==n-2,done)
    digest=hashlib.sha256()
    for i,raw in svc.ws.db.execute("SELECT ordinal,body FROM mobile_observations WHERE run_id=? ORDER BY ordinal",
                                   (done["run_id"],)):
        item=json.loads(raw)
        note="课堂"+"乙"*width+str(i)
        name="带前导零" if i==0 else None if i in (1,2) else "名称"+str(i)
        parent=n+1 if i==0 else None if i in (1,2) else i+1
        require(item["locator"]["line"]==i+1 and item["msg_id"]==i,("identity",i))
        require(item["body_text"]==item["raw_fields"]["entry"]["note"]==note,("body",i))
        require(item["sender_name"]==name and item["locator"]["joins"][0].get("line")==parent,("join",i))
        digest.update(encode([i,note,name,parent]))
    require(i+1==n,"row count")
    queries=[]
    for i in [j*(n-1)//100 for j in range(101)]:
        tick=time.perf_counter_ns()
        hits=list(pages(svc,"mobile.messages",dict(msg_id=str(i),view="raw_only")))
        queries.append(elapsed(tick))
        require(len(hits)==1 and hits[0]["body_text"]=="课堂"+"乙"*width+str(i),("search",i))
    tick=time.perf_counter_ns()
    repeat,_,second,high2=complete(start("apply"),tick)
    require(repeat["run_id"]==done["run_id"] and len(svc.mobile.store.runs(history=True))==1,repeat)
    progress=rpc(svc,"analysis.progress",uri=uri)
    require(progress["status"]=="PUBLISHED" and repeat["cached"]==progress["segments"],repeat)
    require(before==identity(path),"raw evidence changed")
    rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return dict(rows=n,expected_unmatched=2,verified_links=n-2,verified_rows=n,source_bytes=path.stat().st_size,
                preview_ms=preview_ms,first_observed_segment_ms=first,apply_ms=total,repeat_ms=second,
                segments=progress["segments"],reused_segments=repeat["cached"],search=metrics(queries),
                peak_process_bytes=rss if sys.platform=="darwin" else rss*1024,
                case_peak_sampled_bytes=max(peak,high,high2),original_changes=0,
                source_sha256=before[0],results_sha256=digest.hexdigest())


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("--rows",type=int,default=50_009)
    cli.add_argument("--width",type=int,default=128)
    args=cli.parse_args()
    if args.rows<101 or args.width<0:
        cli.error("at least 101 rows and non-negative width are required")
    with tempfile.TemporaryDirectory() as directory:
        root=Path(directory).resolve()
        source=root/"renamed"
        build(source,args.rows,args.width)
        with closing(Service(root/"case")) as service:
            print(json.dumps(measure(service,source,args.rows,args.width),ensure_ascii=False))
