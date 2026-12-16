"""Exercise real timed-text import and paged record reads on deterministic local samples."""
from __future__ import annotations

import argparse
import hashlib
import json
import resource
import statistics
import sys
import time
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"services/daemon"),str(ROOT)]

from forendock.protocol import BUDGET, encode
from scripts.blind_collect import pages
from scripts.verify_scale import footprint
from tests.test_media_records import MediaCase, recording


def elapsed(start):
    return (time.perf_counter_ns()-start)/1e6


class TimedReads:
    def __init__(self,service):
        self.service=service
        self.timings=[]

    def call(self,method,params):
        start=time.perf_counter_ns()
        res=self.service.call(method,params)
        self.timings.append(elapsed(start))
        if len(encode(res["data"]))>BUDGET:
            raise AssertionError("分页超出控制面预算")
        return res


def label(i):
    return "所选字幕 "+str(i).zfill(16)


def run(count):
    t=MediaCase()
    t.setUp()
    try:
        media=t.file("part.a",recording())
        src=t.file("transcript",b"")
        h=hashlib.sha256()
        with src.open("wb") as out:
            for i in range(count):
                if i:
                    out.write(b"\n")
                    h.update(b"\n")
                cue=f"{i}\n00:00:00,123 --> 00:00:01,695\n{label(i)}\n".encode()
                out.write(cue)
                h.update(cue)
        from tests.s15_cases import identity
        t.inputs[src]=identity(src)
        t.submit(warnings=None)
        begin=time.perf_counter_ns()
        job=t.attach(media,src)
        attach_ms=elapsed(begin)
        if job["captions"]!=count or job["partial"]:
            raise AssertionError(job)
        uri=t.uri(media)
        timed=TimedReads(t.s)
        rows=pages(timed,"media.search",dict(uri=uri,origin="IMPORTED"))
        first=None
        start=time.perf_counter_ns()
        with src.open("rb") as original:
            for i,unit in zip(range(count),rows,strict=True):
                if first is None:
                    first=elapsed(start)
                original.seek(unit["offset"])
                cue=original.read(unit["bytes"])
                loc=unit["location"]
                if (unit["ordinal"]!=i or unit["text"]!=label(i) or loc["first_frame"]!=1968
                        or loc["end_frame"]!=27120 or unit["text"].encode() not in cue):
                    raise AssertionError((i,unit))
        total=elapsed(start)
        t.unchanged()
        times=timed.timings
        scale=1 if sys.platform=="darwin" else 1024
        return dict(units=count,attach_ms=round(attach_ms,3),first_ms=round(first,3),page_calls=len(times),
                    read_ms=round(total,3),p50_ms=round(statistics.median(times),3),
                    p95_ms=round(sorted(times)[(95*len(times)+99)//100-1],3),
                    peak_rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*scale,
                    case_bytes=footprint(t.ws.root),raw_changes=0,sha256=h.hexdigest())
    finally:
        t.doCleanups()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows",type=int,default=1400)
    opts=parser.parse_args()
    if opts.rows<1:
        parser.error("字幕条数应为正整数")
    print(json.dumps(run(opts.rows),ensure_ascii=False))
