"""Reproduce S2 and X2 together with one SQL source and one Telegram Desktop export."""
from __future__ import annotations

import argparse
import json
import resource
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"services/daemon"), str(ROOT)]

from forendock.protocol import encode
from forendock.service import Service
from scripts.blind_collect import pages
from tests.s15_cases import identity
from tests.test_large_sources import single
from tests.test_telegram_fields import BODY


def build(folder, n, width):
    path = folder/"device1/input"
    path.parent.mkdir(parents=True)
    single(path,n)
    export = folder/"device2/telegram/result.json"
    export.parent.mkdir(parents=True)
    with export.open("wb") as stream:
        stream.write(b'{"messages":[')
        for i in range(1,n+1):
            if i>1:
                stream.write(b",")
            stream.write(encode(dict(id=i,type="message",text="云"*width+f"导出记录{i}",date_unixtime="1740000000")))
        stream.write(b'],"type":"personal_chat","id":"report-chat"}')
    return path,export


def run(n,width):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        main, export = build(root/"src",n,width)
        before = [identity(p) for p in (main,export)]
        svc = Service(root/"case")
        original = export.open("rb")
        try:
            started_ns = time.monotonic_ns()
            job = svc.engine.submit(root/"src")["data"]
            first = None
            while job["state"] in ("QUEUED","RUNNING"):
                with svc.ws.changed:
                    if first is None and svc.ws.db.execute("SELECT 1 FROM mobile_runs WHERE active=1").fetchone():
                        first = time.monotonic_ns()
                    svc.ws.changed.wait(timeout=.1)
                job = svc.engine.get(job["id"])["data"]
            finish = time.monotonic_ns()
            assert started_ns <= (first or finish) <= finish
            first_ms, elapsed_ms = ((first or finish)-started_ns)//10**6, (finish-started_ns)//10**6
            assert (job["state"],job["warnings"]) == ("SUCCEEDED",0), job
            runs = svc.mobile.store.runs()
            assert len(runs)==2, runs
            results = {}
            for r in runs:
                kind = r["context"]["source_role"]
                count = 0
                for count,(text,) in enumerate(svc.ws.db.execute(
                        "SELECT body FROM mobile_observations WHERE run_id=? ORDER BY ordinal",(r["run_id"],)),1):
                    row = json.loads(text)
                    if kind == "raw_db":
                        assert row["locator"]["line"]==count
                        assert row["msg_id"]==count-5
                        if count==9:
                            assert row["row_conflicts"] and row["body_text"]==BODY and row["raw_fields"]["body"]=="作业案卷9"
                        elif count==n:
                            assert row["body_text"]=="末段独有作业"
                        else:
                            assert row["body_text"]==f"作业案卷{count}"
                    else:
                        assert kind=="desktop_export" and row["locator"]["json_pointer"]==f"/messages/{count-1}"
                        assert row["raw_fields"]["text"]==row["body_text"]=="云"*width+f"导出记录{count}"
                        assert row["msg_id"]==count and row["chat_id"]=="report-chat"
                        begin, end = row["locator"]["byte_range"]
                        field = row["source_fields"]["body_text"]
                        low, high = field["byte_range"]
                        assert begin < low < high < end
                        original.seek(begin)
                        raw = original.read(end-begin)
                        assert raw == encode(row["raw_fields"])
                        assert raw[low-begin:high-begin] == encode(row["body_text"])
                assert count == n
                results[kind] = dict(observations=count,segments=r["summary"].get("segments",0))
            match, = list(pages(svc,"mobile.messages",dict(msg_id=str(n-5),text="末段独有作业")))
            assert int(match["msg_id"])==n-5
            repeat = svc.engine.submit(root/"src", wait=True)["data"]
            assert repeat["cached"]==2 and len(svc.mobile.store.runs())==2
            assert before == [identity(p) for p in (main,export)]
            rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            print(json.dumps(dict(rows=n, export_bytes=export.stat().st_size, source_unchanged=True,
                                  first_active_ms=first_ms,elapsed_ms=elapsed_ms,
                                  input_bytes=main.stat().st_size+export.stat().st_size,results=results,
                                  cached=repeat["cached"],case_final_bytes=sum(p.stat().st_size for p in
                                      svc.ws.root.rglob("*") if p.is_file()),
                                  peak_process_bytes=rss if sys.platform=="darwin" else rss*1024)),flush=True)
        finally:
            original.close()
            svc.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--rows",type=int,default=20001)
    parser.add_argument("--width",type=int,default=0)
    args=parser.parse_args()
    run(args.rows,args.width)
