"""Verify every ordered chat occurrence, deep context seeks and exact source-field hits."""
from __future__ import annotations

import argparse
import hashlib
import json
import resource
import sqlite3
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


def measure(root,n):
    path=root/"device01/android/data/user/0/org.telegram.messenger/account41/renamed"
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as db,db:
        db.execute("CREATE TABLE messages_v2(mid INTEGER PRIMARY KEY,uid,date,sender_id,body,other)")
        db.executemany("INSERT INTO messages_v2 VALUES(?,?,?,?,?,?)",
            ((i+1,71,1700000000+i,i%10,"收据"+str(i),f"附件核对{i:09}") for i in reversed(range(n))))
        db.execute("INSERT INTO messages_v2 VALUES(?,72,1700000000,1,'干扰','附件核对000000000')",(n+1,))
    before=identity(path)
    digest=hashlib.sha256()
    with closing(Service(root/"case")) as svc:
        tick=time.perf_counter_ns()
        job=rpc(svc,"case.import",path=str(root/"device01"))
        peak=0
        first=None
        while job["state"] in {"RUNNING","QUEUED"}:
            peak=max(peak,footprint(svc.ws.root))
            with svc.ws.lock:
                if first is None and svc.ws.db.execute("SELECT 1 FROM parse_segments LIMIT 1").fetchone():
                    first=elapsed(tick)
                svc.ws.changed.wait_for(lambda:svc.ws.require("job",job["id"])["state"] not in
                                        ("QUEUED","RUNNING"),0.04)
            job=rpc(svc,"job.get",id=job["id"])
        require(job["state"]=="SUCCEEDED",job)
        done=elapsed(tick)
        tick=time.perf_counter_ns()
        a,b=pages(svc,"mobile.threads",{})
        require(a["chat_id"]=="user:71" and a["records"]==n and b["records"]==1,(a,b))
        params=dict(section="messages",thread_id=a["thread_id"])
        first_page=rpc(svc,"mobile.threads",**params)
        head=elapsed(tick)
        require(first_page["items"][0]["msg_id"]==1,"first message")
        order=[]
        cursor=0
        count=0
        sample={i*(n-1)//100:None for i in range(101)}
        while cursor is not None:
            tick=time.perf_counter_ns()
            page=rpc(svc,"mobile.threads",cursor=cursor,**params)
            order.append(elapsed(tick))
            for item in page["items"]:
                require((item["msg_id"],item["body_text"],item["sec"])==(count+1,"收据"+str(count),1700000000+count),
                        ("wrong source order",count,item))
                if count in sample:
                    sample[count]=item["obs_id"]
                count+=1
                digest.update(encode([item["msg_id"],item["body_text"],item["sec"]]))
            cursor=page["next"]
        require(count==n,("physical rows",count))
        backward=[]
        searches=[]
        for i,obs in sample.items():
            tick=time.perf_counter_ns()
            match,=pages(svc,"mobile.threads",dict(params,text=f"附件核对{i:09}"))
            searches.append(elapsed(tick))
            require(match["obs_id"]==obs and match["hits"][0]["path"]==["raw_fields","other"],i)
            tick=time.perf_counter_ns()
            data=rpc(svc,"mobile.threads",**params,anchor=obs,descending=True)
            backward.append(elapsed(tick))
            require(data["anchor_index"]==n-i-1 and data["items"][0]["msg_id"]==min(i+11,n),("seek",i))
        again=rpc(svc,"case.import",path=str(root/"device01"),wait=True)
        require(again["state"]=="SUCCEEDED" and again["cached"]==1,again)
        require(before==identity(path),"source changed")
        rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return dict(rows=n,threads=2,source_sha256=before[0],source_bytes=path.stat().st_size,
                    first_segment_ms=first,import_ms=done,first_page_ms=head,ordered_pages=metrics(order),
                    context=metrics(backward),search=metrics(searches),original_changes=0,cached=again["cached"],
                    result_sha256=digest.hexdigest(),peak_process_bytes=rss if sys.platform=="darwin" else rss*1024,
                    case_peak_sampled_bytes=max(peak,footprint(svc.ws.root)))


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("--rows",type=int,default=20_003)
    args=cli.parse_args()
    if args.rows<101:
        cli.error("at least 101 rows required")
    with tempfile.TemporaryDirectory() as folder:
        print(json.dumps(measure(Path(folder).resolve(),args.rows),ensure_ascii=False))
