"""Exercise S5 against all slow-path rows, then compare control pages and original inputs."""
from __future__ import annotations

import argparse
import hashlib
import json
import resource
import sys
import time
from contextlib import closing
from itertools import islice
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"services/daemon"),str(ROOT)]

from forendock.mobile import lookup, service
from forendock.protocol import BUDGET, encode, page
from forendock.service import Service
from scripts.verify_mobile_perf import EPOCH, elapsed, exports, ingest, metrics, require, rpc, snapshot, temporary_root
from scripts.verify_scale import footprint

FILE = b"S5 local attachment\n"
QUERIES = {
    "id":{"msg_id":"1"}, "pair":{"text":"红花"}, "trigram":{"text":"红花命"}, "first":{},
    "common":{"text":"核对"}, "han":{"text":"查"}, "long":{"text":"reference 00000001-"},
    "number":{"text":"00000001-"}, "file":{"text":"media/3.jpg"},
    "time":{"since":str(EPOCH+1),"until":str(EPOCH+1)},
    "digest":{"attachment_sha256":hashlib.sha256(FILE).hexdigest()},
    "missing":{"text":"不在样本里的文本_793"}, "deep":{}, "back":{}
}


def reference(svc, filters):
    """Collect once for a small corpus, bypassing both the index and ordered window optimization."""
    def collect(title, rows, cursor, **meta):
        budget = BUDGET-len(encode(meta))-96
        pieces = list(service._pieces(rows,budget))

        def expected(offset):
            return dict(meta, **page(islice(pieces,offset,None),offset,budget=budget))

        return expected

    with (patch.object(lookup,"candidates",return_value=None),patch.object(lookup,"prefix",return_value=None),
          patch.object(service,"_page",collect)):
        return svc.mobile.messages(**filters)


def exercise(svc, count, compare=True, samples=30, all_pages=True):
    uri = svc.mobile.store.sources()[0]["source_uri"]
    metrics_by_state = {}
    for name in ("initial","confirm_mapping","revert"):
        if name != "initial":
            alias = {"mapping":{"canonical_namespace":"same-account"}} if name=="confirm_mapping" else {}
            rpc(svc,"mobile.decide",action=name,target_id=uri,expected_version=svc.mobile.store.version(),
                reason="verify current scope",**alias)
        values = {}
        for label, filters in QUERIES.items():
            cursor = count-11 if label=="deep" else count//3 if label=="back" else 0
            truth = reference(svc,filters) if compare else None
            expected = truth(cursor) if compare else None
            timings = []
            for _ in range(samples+1):
                start = time.perf_counter_ns()
                result = rpc(svc,"mobile.messages",**filters,cursor=cursor)
                timings.append(elapsed(start))
                require(not compare or result==expected,(name,label,"page or cursor differs"))
                if label=="missing":
                    require(not result["items"] and result["next"] is None,label)
                elif label not in ("first","common","han","deep","back"):
                    mid = "3" if label in ("file","digest") else "1"
                    require(len(result["items"])==1 and str(result["items"][0]["msg_id"])==mid,(label,result))
                else:
                    require(result["items"],(name,label))
            stats = dict(metrics(timings[1:]),warmup_ms=timings[0],cursor=cursor,first_page=len(result["items"]))
            if compare and all_pages and cursor==0:
                offset = pages = 0
                while offset is not None:
                    actual = rpc(svc,"mobile.messages",**filters,cursor=offset)
                    require(actual==truth(offset),(name,label,"full page differs",offset))
                    require(len(encode(actual))<=BUDGET and (actual["next"] is None or actual["next"]>offset),
                            (name,label,offset,"bad cursor or oversize"))
                    offset = actual["next"]
                    pages += 1
                stats["compared_pages"] = pages
            values[label] = stats
        metrics_by_state[name] = values
        print(json.dumps(dict(state=name,count=count,compared=compare,queries=values),ensure_ascii=False),flush=True)
    return metrics_by_state


def measure(count=2000, compare=True, all_pages=True):
    with temporary_root() as root, closing(Service(root/"case")) as svc:
        exports(root/"data",count)
        media = next((root/"data").rglob("part-000001/result.json")).parent/"media"/"3.jpg"
        media.parent.mkdir()
        media.write_bytes(FILE)
        before = snapshot(root/"data")
        timing = ingest(svc,root/"data",count)
        results = exercise(svc,count,compare,all_pages=all_pages)
        require(snapshot(root/"data")==before,"input changed")
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        print(json.dumps(dict(**timing,count=count,raw_changes=0,final_case_bytes=footprint(root/"case"),
                              peak_process_bytes=rss if sys.platform=="darwin" else rss*1024)),flush=True)
        return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--rows",type=int,default=2000)
    parser.add_argument("--skip-reference",action="store_true")
    parser.add_argument("--selected-pages",action="store_true")
    opts = parser.parse_args()
    measure(opts.rows,not opts.skip_reference,not opts.selected_pages)
