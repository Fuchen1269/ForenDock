"""Measure committed row changes, catalog paging and a warm reimport, on a real SQLite WAL."""
from __future__ import annotations

import argparse
import json
import math
import resource
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"services/daemon"), str(ROOT)]

from forendock.service import Service
from forendock.workspace import digest, fingerprint


def source(root,count):
    path = root/"input"/"renamed"
    path.parent.mkdir()
    writer = root/"writer"
    wal = Path(str(path)+"-wal")
    with closing(sqlite3.connect(writer)) as db:
        db.executescript("PRAGMA page_size=512; CREATE TABLE audit(seq INTEGER PRIMARY KEY,rev,memo);"
                         "PRAGMA journal_mode=WAL; PRAGMA synchronous=OFF; PRAGMA wal_autocheckpoint=0;")
        for revision in range(1,count+1):
            with db:
                db.execute("INSERT OR REPLACE INTO audit VALUES(1,?,?)",(revision,f"定稿 {revision}"))
        shutil.copyfile(writer,path)
        shutil.copyfile(Path(str(writer)+"-wal"),wal)
    return path,wal


def identity(path):
    return digest(path),fingerprint(path.lstat())


def elapsed(start):
    return (time.perf_counter_ns()-start)/10**6


def measure(svc, path, wal, count):
    before = identity(path),identity(wal)
    start=time.perf_counter_ns()
    job=svc.engine.submit(path.parent)["data"]
    first = anchor = None
    disk = 0
    while job["state"] in ("RUNNING","QUEUED"):
        with svc.ws.lock:
            if anchor is None and svc.ws.db.execute("SELECT 1 FROM docs WHERE topic='wal_cursor' LIMIT 1").fetchone():
                anchor = elapsed(start)
            if first is None and svc.ws.db.execute("SELECT 1 FROM parse_segments LIMIT 1").fetchone():
                first = elapsed(start)
            disk = max(disk,sum(p.stat().st_size for p in svc.ws.root.rglob("*") if p.is_file()))
            svc.ws.changed.wait_for(lambda:svc.ws.get("job",job["id"])["state"] not in ("RUNNING","QUEUED"),timeout=.04)
        job=svc.engine.get(job["id"])["data"]
    complete=elapsed(start)
    disk = max(disk,sum(p.stat().st_size for p in svc.ws.root.rglob("*") if p.is_file()))
    assert svc.ws.db.execute("SELECT count(*) FROM wal_replay_stage").fetchone()[0]==0
    assert job["state"]=="SUCCEEDED" and job["warnings"]==0, job
    run,=svc.mobile.store.runs()
    summary=run["summary"]
    assert summary["commits"]==summary["events"]==summary["replayed_commits"]==count
    assert not summary["unreplayed"] and not summary["events_truncated"]
    assert summary["history_catalog"]["snapshots"]["total"]==count+1
    uri=run["source_uri"]
    seen = 0
    for item in svc.ws.db.execute("SELECT body FROM mobile_observations WHERE run_id=? ORDER BY ordinal",
                                  (run["run_id"],)):
        row=json.loads(item[0])
        if row["source_kind"]!="wal_history":
            continue
        seen+=1
        assert row["commit_index"] == row["row_commit"] == seen and row["rowid"]==1
        assert row["row"] == dict(seq=1,rev=seen,memo=f"定稿 {seen}")
        if seen>1:
            assert row["diff"]["rev"]==dict(before=seen-1,after=seen)
            assert row["diff"]["memo"]==dict(before=f"定稿 {seen-1}",after=f"定稿 {seen}")
    assert seen==count
    queries=[]
    offset=hits=0
    while offset is not None:
        timer=time.perf_counter_ns()
        data=svc.call("sql.commits",dict(uri=uri,cursor=offset))["data"]
        queries.append(elapsed(timer))
        assert data["catalog_cached"]
        for item in data["items"]:
            assert item["commit_index"]==hits
            assert item["current"]==(hits==count)
            hits+=1
        offset=data["next"]
    assert hits==count+1
    timer=time.perf_counter_ns()
    cached=svc.engine.submit(path.parent,wait=True)["data"]
    assert cached["state"]=="SUCCEEDED" and cached["cached"]==2
    warm=elapsed(timer)
    assert before==(identity(path),identity(wal))
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return dict(commits=seen,wal_bytes=wal.stat().st_size,frames=summary["frames"],segments=summary["segments"],
                raw_changes=0,first_anchor_ms=anchor,first_segment_ms=first,complete_ms=complete,pages=len(queries),
                p50_ms=statistics.median(queries),p95_ms=sorted(queries)[math.ceil(.95*len(queries))-1],
                peak_rss=rss if sys.platform=="darwin" else rss*1024,case_peak_sample=disk,
                warm_ms=warm,cache_hits=cached["cached"])


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commits",type=int,default=32773)
    args=parser.parse_args()
    if args.commits<1:
        parser.error("commits must be positive")
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp).resolve()
        path,wal=source(root,args.commits)
        with closing(Service(root/"case")) as svc:
            print(json.dumps(measure(svc,path,wal,args.commits),indent=2))
