"""Measure the indexed WAL reader on an actual SQLite transaction larger than 128 MiB."""
from __future__ import annotations

import argparse
import json
import math
import resource
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"services/daemon"), str(ROOT)]

from forendock.mobile.sqlite_wal import sqlite_group
from forendock.sqlite_cells import locate
from tests.s15_cases import identity
from tests.test_long_wal import frame_source


def measure(rows, width):
    with tempfile.TemporaryDirectory() as tmp:
        path, wal, pages = frame_source(Path(tmp).resolve(), width, rows)
        before = identity(path), identity(wal)
        started = time.perf_counter_ns()
        with sqlite_group(path, wal, expected=tuple(i[0] for i in before)) as group:
            indexed = time.perf_counter_ns()
            info = group.info
            frames = (wal.stat().st_size-32)//(width+24)
            assert not info["partial"] and (len(info["frames"]),len(info["commits"])) == (frames,2)
            assert group._baseline() == 0
            for i,expected in [(1,bytes(width-80)), (2,"最后提交")]:
                group.advance(i)
                with group.connection() as db:
                    assert db.execute("SELECT count(*) FROM records").fetchone() == (rows,)
                    assert db.execute("SELECT value FROM records WHERE id=?",(rows,)).fetchone() == (expected,)
                    root = db.execute("SELECT rootpage FROM sqlite_schema WHERE name='records'").fetchone()[0]
                if i==1:
                    first = time.perf_counter_ns()
            complete = time.perf_counter_ns()
            queries = []
            for n in range(101):
                ref = dict(commit_index=n%2+1, wal_uri="log", inputs=[dict(uri="main")])
                start = time.perf_counter_ns()
                chunks,state = locate(group,ref,root,rows,rows,False)
                queries.append((time.perf_counter_ns()-start)/10**6)
                assert state=="located" and chunks[0]["written_at"] == n%2+1
                assert chunks[0]["uri"]=="log"
            snapshot_bytes = group.path.stat().st_size
            index_bytes = info["frames"].storage_size()
        finished = time.perf_counter_ns()
        assert before == (identity(path),identity(wal))
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return dict(rows=rows, width=width, frames=frames, db_pages=pages, commits=2, raw_changes=0,
                    wal_bytes=wal.stat().st_size, indexed_ms=(indexed-started)/10**6, first_ms=(first-started)/10**6,
                    complete_ms=(complete-started)/10**6, verified_ms=(finished-started)/10**6,
                    locate_count=len(queries),p50_ms=statistics.median(queries),p95_ms=sorted(queries)[math.ceil(.95*len(queries))-1],
                    peak_rss_bytes=rss if sys.platform=="darwin" else rss*1024,
                    snapshot_bytes=snapshot_bytes,index_bytes=index_bytes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows",type=int,default=32775)
    parser.add_argument("--width",type=int,choices=[512,1024,2048,4096,8192,16384,32768,65536],default=4096)
    args = parser.parse_args()
    if args.rows <= 0:
        parser.error("rows must be positive")
    print(json.dumps(measure(args.rows,args.width),indent=2))
