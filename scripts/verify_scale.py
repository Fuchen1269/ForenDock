"""Large multi-shard offline verification. One independent process and temporary case per scale."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import resource
import sys
import time
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"services/daemon"), str(ROOT)]

from forendock.protocol import encode
from forendock.service import Service
from scripts.verify_mobile_perf import (EPOCH, elapsed, exports, inventory, metrics, require,
                                        rpc, snapshot, temporary_root, terms)


def usage(root):
    """Sample logical directory size and the visible SQLite sidecars, excluding input evidence."""
    total = journals = allocated = 0
    for folder, _, files in os.walk(root):
        for name in files:
            try:
                info = (Path(folder)/name).stat()
            except FileNotFoundError:
                continue
            total += info.st_size
            allocated += getattr(info,"st_blocks",0)*512
            if name.endswith(("-wal","-shm","-journal")):
                journals += info.st_size
    return dict(logical=total, sqlite_sidecars=journals, allocated=allocated)


def footprint(root):
    return usage(root)["logical"]


def tables(db):
    if not db.execute("SELECT sqlite_compileoption_used('ENABLE_DBSTAT_VTAB')").fetchone()[0]:
        return {}
    return {name:size for name,size in db.execute(
        "SELECT name,pgsize FROM dbstat WHERE aggregate=1 ORDER BY pgsize DESC")}


def verify_all(svc, count):
    digest = hashlib.sha256()
    seen = 0
    source_runs = inventory(svc, count)
    for uri, run in sorted(source_runs.items(), key=lambda pair:svc.ws.node(pair[0])["relative"]):
        path = svc.ws.resolve(uri)
        original = path.read_bytes()
        items = json.loads(original)["messages"]
        rows = svc.ws.db.execute("SELECT body FROM mobile_observations WHERE run_id=? ORDER BY ordinal", (run,))
        for index, (expected, (text,)) in enumerate(zip(items, rows, strict=True)):
            data = json.loads(text)
            require(data["raw_fields"]==expected and data["msg_id"]==expected["id"], (run,index))
            require(data["locator"]["json_pointer"]==f"/messages/{index}", (run,index,"locator"))
            start, end = data["locator"]["byte_range"]
            require(original[start:end]==encode(expected), (run,index,"record byte range"))
            sent = expected.get("text")
            for field, column in (("msg_id","id"), ("body_text","text"), ("sent_ts","date_unixtime")):
                if column in expected:
                    slot = data["source_fields"][field]
                    left, right = slot["byte_range"]
                    require(start < left < right < end and original[left:right]==encode(expected[column]),
                            (run,index,field,"field byte range"))
                    require(slot["json_pointer"]==f"/messages/{index}/{column}", (run,index,field,"pointer"))
            if isinstance(sent, list):
                sent = "".join(t if isinstance(t,str) else t["text"] for t in sent)
            require(data["body_text"]==sent and data["sent_ts"]==expected["date_unixtime"], (run,index,"projection"))
            digest.update(encode([data["msg_id"],data["raw_fields"],index]))
            seen += 1
    require(seen==count, "export count")
    return digest.hexdigest(),next(iter(source_runs))


def workload(svc, count, uri):
    trials = {}
    for state in ("initial","confirm_mapping","revert"):
        if state != "initial":
            kwargs = dict(mapping={"canonical_namespace":"sample"}) if state=="confirm_mapping" else {}
            rpc(svc, "mobile.decide",action=state, target_id=uri, reason="test scope",
                expected_version=svc.mobile.store.version(), **kwargs)
        samples = {}
        probes = list(terms(count).items())
        chosen = [probes[i*len(probes)//30] for i in range(30)]
        for mid,term in [probes[-1],*chosen]:
            queries = {"id":dict(msg_id=str(mid)), "cjk":dict(text=term), "long":dict(text=f"{mid:08d}-"),
                       "time":dict(since=str(EPOCH+mid),until=str(EPOCH+mid)), "first":{},
                       "common":dict(text="核对"), "han":dict(text="查"), "empty":dict(text="样本外检索词_436")}
            for name, params in queries.items():
                start = time.perf_counter_ns()
                data = rpc(svc,"mobile.messages",**params)
                samples.setdefault(name, []).append(elapsed(start))
                if name in ("first","common","han"):
                    require(data["items"] and data["next"] and data["items"][0]["msg_id"]==1,(name,"first page"))
                elif name=="empty":
                    require(not data["items"] and data["next"] is None,"unexpected match")
                else:
                    require(len(data["items"])==1 and data["next"] is None
                            and data["items"][0]["msg_id"]==mid, (name,mid))
        trials[state] = {key:dict(metrics(values[1:]),warmup_ms=values[0]) for key,values in samples.items()}
    return trials


def run(count):
    with temporary_root() as base, closing(Service(base/"case")) as svc:
        exports(base/"source",count)
        before = snapshot(base/"source")
        total = footprint(base/"source")
        peaks = usage(base/"case")

        def sample():
            for key, value in usage(base/"case").items():
                peaks[key] = max(peaks[key],value)
            return peaks["logical"]

        start = time.perf_counter_ns()
        job = svc.engine.submit(base/"source")["data"]
        first = None
        peak = 0
        checkpoint = 0
        while job["state"] in ("QUEUED","RUNNING"):
            if first is None and rpc(svc,"mobile.messages",msg_id="1")["items"]:
                first = elapsed(start)
            peak = sample()
            if job["done"] > checkpoint:
                checkpoint = job["done"] + 19
                print(json.dumps(dict(stage=job.get('stage'), reported_done=job['done'], files=job["files"], elapsed_ms=elapsed(start),
                                      sampled_workspace_bytes=peak)),flush=True)
            with svc.ws.lock:
                svc.ws.changed.wait_for(lambda:svc.ws.get("job",job["id"])["state"] not in ("QUEUED","RUNNING"),
                                        timeout=.1)
            job = svc.engine.get(job["id"])["data"]
        require(job["state"]=="SUCCEEDED" and not job["warnings"], job)
        if first is None:
            require(rpc(svc,"mobile.messages",msg_id="1")["items"],"missing first")
            first = elapsed(start)
        ms = elapsed(start)
        sha,uri = verify_all(svc,count)
        print(json.dumps(dict(verified_rows=count, original_inputs=job["files"], first_hit_ms=first,
                              elapsed_ms=ms, logical_sha256=sha)),flush=True)
        queries = workload(svc,count,uri)
        start = time.perf_counter_ns()
        cached = svc.engine.submit(base/"source",wait=True)["data"]
        cache_ms = elapsed(start)
        require(cached["cached"]==job["files"] and cached["state"]=="SUCCEEDED", cached)
        require(snapshot(base/"source")==before, "raw change")
        require(svc.ws.db.execute("SELECT count(*) FROM mobile_observations").fetchone()[0]==count,"duplicate on reuse")
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        sample()
        sizes = tables(svc.ws.db)
        print(json.dumps(dict(rows=count, first_hit_ms=first, completed_ms=ms, source_bytes=total,
                              sampled_workspace_bytes=peaks["logical"],sampled_case_peaks=peaks,
                              final_case_bytes=footprint(base/"case"),table_bytes=sizes,
                              peak_process_bytes=rss if sys.platform=="darwin" else rss*1024, raw_changes=0,
                              input_files=len(before),cache_hits=cached["cached"],cache_ms=cache_ms,
                              queries=queries, logical_sha256=sha)),flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--rows",type=int,choices=[2000,20000,100000,200000,1000000],required=True)
    run(parser.parse_args().rows)
