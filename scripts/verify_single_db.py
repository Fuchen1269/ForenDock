"""Reproduce the S2 boundary with a single renamed SQLite file, independent of the parser."""
import argparse
import hashlib
import json
import resource
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"services/daemon"), str(ROOT)]

from forendock.service import Service
from forendock.workspace import digest, fingerprint


def run(n, width=0, require_complete=True):
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        path = root/"classroom"
        conn = sqlite3.connect(path)
        try:
            with conn:
                conn.execute("CREATE TABLE messages_v2(mid INTEGER PRIMARY KEY,uid INTEGER,date INTEGER,body TEXT)")
                conn.executemany("INSERT INTO messages_v2 VALUES(?,?,?,?)",
                                 ((i, 123, 1751000000+i, "例"*width+"作业"+str(i)) for i in range(1, n+1)))
        finally:
            conn.close()
        before = digest(path), fingerprint(path.stat())
        svc = Service(root/"case")
        try:
            start = time.perf_counter_ns()
            job = svc.engine.submit(path)["data"]
            first = peak_disk = None
            while job["state"] in ("QUEUED", "RUNNING"):
                if first is None:
                    with svc.ws.lock:
                        if svc.ws.db.execute("SELECT 1 FROM parse_segments LIMIT 1").fetchone():
                            first = time.perf_counter_ns()
                disk = sum(p.stat().st_size for p in svc.ws.root.rglob("*") if p.is_file())
                peak_disk = max(peak_disk or 0, disk)
                with svc.ws.lock:
                    svc.ws.changed.wait_for(lambda: svc.ws.get("job", job["id"])["state"] not in ("QUEUED","RUNNING"),
                                            timeout=0.08)
                job = svc.engine.get(job["id"])["data"]
            parsed = time.perf_counter_ns()
            assert job["state"] == "SUCCEEDED", job
            coverage = svc.call("analysis.coverage", {"level": "table", "table": "messages_v2"})["data"]
            assert len(coverage["items"]) == 1, (job, coverage)
            row, = coverage["items"]
            assert row["total"] == n and row["read"]+row["skipped"] == n, row
            identities = hashlib.sha256()
            count = 0
            for count, (body,) in enumerate(svc.ws.db.execute(
                    "SELECT body FROM mobile_observations WHERE run_id=? ORDER BY ordinal", (row["run_id"],)), 1):
                item = json.loads(body)
                expected = "例"*width+"作业"+str(count)
                assert item["msg_id"] == count and item["body_text"] == expected
                assert item["locator"]["line"] == count and item["raw_fields"]["body"] == expected
                identities.update(body.encode())
            assert count == row["projected"]
            assert count == n or (row["state"] == "PARTIAL" and row.get("issue")), row
            cached = svc.engine.submit(path, wait=True)["data"]
            assert cached["cached"] == 1
            assert svc.ws.db.execute("SELECT count(*) FROM mobile_observations").fetchone()[0] == count
            assert before == (digest(path), fingerprint(path.stat()))
            rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            disk = sum(p.stat().st_size for p in svc.ws.root.rglob("*") if p.is_file())
            print(json.dumps(dict(expected=n, projected=count, read=row["read"], skipped=row["skipped"],
                                  state=row["state"], issue=row.get("issue"), source_bytes=path.stat().st_size,
                                  width=width, elapsed_ms=(parsed-start)//10**6, cache_hits=cached["cached"],
                                  peak_process_bytes=rss if sys.platform == "darwin" else rss*1024,
                                  case_peak_sampled_bytes=max(disk,peak_disk or 0),
                                  first_saved_ms=(first-start)//10**6 if first is not None else None,
                                  segments=svc.ws.db.execute("SELECT count(*) FROM parse_segments").fetchone()[0],
                                  case_final_bytes=disk, result_sha256=identities.hexdigest(),
                                  source_sha256=before[0], original_unchanged=True), ensure_ascii=False), flush=True)
            if require_complete:
                assert count == n and row["state"] == "PARSED", row
        finally:
            svc.close()


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("--rows", nargs="+", type=int, default=[19999, 20000, 20001])
    args.add_argument("--width", type=int, default=0)
    args.add_argument("--measure-partial", action="store_true")
    opts = args.parse_args()
    for size in opts.rows:
        run(size, opts.width, not opts.measure_partial)
