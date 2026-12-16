"""Verify large static HTML and XLSX tables against independently generated cell values and locations."""
from __future__ import annotations

import argparse
import hashlib
import json
import resource
import sys
import tempfile
import time
import zipfile
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"services/daemon"),str(ROOT)]
from forendock.protocol import encode
from forendock.service import Service
from scripts.blind_collect import pages
from scripts.verify_mobile_perf import elapsed, metrics, require, rpc, snapshot, wait_job
from scripts.verify_scale import usage
from tests.test_sheet_stream import row, text

LABELS = ("chat_id","msg_id","body","time","金额","备注","公式","序号")
START = ('<worksheet><sheetData>'+row(1,"".join(text(c+"1",v) for c,v in zip("ABCDEFGH",LABELS)))).encode()
CELL = "xl/worksheets/orders.xml"
SHARED = "xl/texts.xml"


def cells(n):
    msg = f"{n:09d}"
    return ["005",msg,"账册🧭"+msg,str(1700000000+n),f"{n}.01",hashlib.shake_256(msg.encode()).hexdigest(343),
            str(n+n),str(n)]


def record(n,values):
    a,b,_,d,e,f,g,h = values
    i = n+1
    part = text(f"A{i}",a)+text(f"B{i}",b)
    ref = f'<c r="C{i}" t="s"><v>{n-1}</v></c>'
    tail = text(f"D{i}",d)+text(f"E{i}",e)+text(f"F{i}",f)
    tail += f'<c r="G{i}"><f>H{i}+H{i}</f><v>{g}</v></c><c r="H{i}"><v>{h}</v></c>'
    return row(i,part+ref+tail).encode(),ref.encode()


def string(n):
    return f'<si><r><t>账册🧭</t></r><r><t>{n:09d}</t></r></si>'.encode()


def generate(path,n):
    def part(name):
        info = zipfile.ZipInfo(name,(2025,1,1,0,0,0))
        info.compress_type = zipfile.ZIP_DEFLATED
        return info

    with zipfile.ZipFile(path,"w") as book:
        book.writestr(part("xl/workbook.xml"),
            '<workbook xmlns:r="urn:r"><sheets><sheet name="流水" r:id="S"/></sheets></workbook>')
        book.writestr(part("xl/_rels/workbook.xml.rels"),'<Relationships>'
            '<Relationship Id="S" Type="urn:r/worksheet" Target="worksheets/orders.xml"/>'
            '<Relationship Id="T" Type="urn:r/sharedStrings" Target="texts.xml"/></Relationships>')
        with book.open(part(CELL),"w") as stream:
            stream.write(START)
            for i in range(1,n+1):
                stream.write(record(i,cells(i))[0])
            stream.write(b"</sheetData></worksheet>")
        with book.open(part(SHARED),"w") as stream:
            stream.write(b"<sst>")
            for i in range(1,n+1):
                stream.write(string(i))
            stream.write(b"</sst>")
        return {p:book.getinfo(p).file_size for p in (CELL,SHARED)}


def compare(svc,run,n):
    cursor = svc.ws.db.execute("SELECT body FROM mobile_observations WHERE run_id=? ORDER BY ordinal",(run,))
    row_at, shared_at = len(START),len(b"<sst>")
    result = hashlib.sha256()
    for i,(body,) in zip(range(1,n+1),cursor,strict=True):
        item = json.loads(body)
        expected = cells(i)
        raw,ref = record(i,expected)
        value = string(i)
        point = row_at+raw.index(ref)
        strings = item["fields"]["cells"]
        loc = strings[2]["position"]
        require(item["raw_fields"]==dict(zip(LABELS,expected,strict=True)),("values",i))
        require([c["display"] for c in strings]==expected,("order",i))
        require(item["locator"]["member_range"]==[row_at,row_at+len(raw)],("row",i))
        require(loc["coordinate"]==f"流水!C{i+1}" and loc["member_range"]==[point,point+len(ref)],("cell",i))
        require(loc["shared"]["member_range"]==[shared_at,shared_at+len(value)] and
                loc["shared"]["index"]==i-1,("shared",i))
        require(strings[6]["formula"]==f"H{i+1}+H{i+1}" and strings[6]["cached"]==expected[6],("formula",i))
        result.update(encode([expected,point,shared_at]))
        row_at += len(raw)
        shared_at += len(value)
    return result.hexdigest()


HTML_START = ("<html><head><meta charset=\"UTF-8\"></head><body><table><tr>"+
              "".join(f"<th>{label}</th>" for label in LABELS)+"</tr>\n").encode()


def html_record(values):
    tags = [f"<td>{v}</td>" for v in values]
    tags[2] = tags[2].replace("🧭","<b>&#x1f9ed;</b>")
    return ("<tr>"+"".join(tags)+"</tr>\n").encode(),tags[2].encode()


def html_file(path,n):
    with path.open("wb") as stream:
        stream.write(HTML_START)
        for i in range(1,n+1):
            stream.write(html_record(cells(i))[0])
        stream.write(b"</table></body></html>")
    return {}


def compare_html(svc,run,n):
    positions = svc.ws.db.execute("SELECT body FROM mobile_observations WHERE run_id=? ORDER BY ordinal",(run,))
    offset = len(HTML_START)
    result = hashlib.sha256()
    for i,(body,) in zip(range(1,n+1),positions,strict=True):
        row = json.loads(body)
        expected = cells(i)
        raw,ref = html_record(expected)
        start = offset+raw.index(ref)
        point = row["source_fields"]["body_text"]
        require(row["raw_fields"]==dict(zip(LABELS,expected,strict=True)),("values",i))
        require(row["fields"]["values"]==expected,("order",i))
        require(row["locator"]["byte_range"]==[offset,offset+len(raw)-1],("row",i))
        require(point["cell_index"]==3 and point["byte_range"]==[start,start+len(ref)],("cell",i))
        require(HTML_START[slice(*point["key_range"])]==b"<th>body</th>",("header",i))
        result.update(encode([expected,start]))
        offset += len(raw)
    return result.hexdigest()


def measure(root,n,fmt="xlsx"):
    source = root/"reports"
    source.mkdir()
    path = source/("disbursements."+fmt)
    sizes = generate(path,n) if fmt=="xlsx" else html_file(path,n)
    before = snapshot(source)
    peak = {}

    def observe():
        for k,v in usage(svc.ws.root).items():
            peak[k] = max(peak.get(k,0),v)

    with closing(Service(root/"case")) as svc:
        start = time.perf_counter_ns()
        first = None
        job = rpc(svc,"case.import",path=str(source))
        while job["state"] in ("RUNNING","QUEUED"):
            observe()
            with svc.ws.lock:
                if first is None and svc.ws.db.execute("SELECT 1 FROM parse_segments LIMIT 1").fetchone():
                    first = elapsed(start)
                svc.ws.changed.wait_for(lambda:svc.ws.require("job",job["id"])["state"] not in
                                        ("QUEUED","RUNNING"),0.05)
            job = rpc(svc,"job.get",id=job["id"])
        wait_job(svc,job)
        done = elapsed(start)
        observe()
        run, = svc.mobile.store.runs()
        summary = run["summary"]
        require(not summary.get("partial") and summary["observation_count"]==n,summary.keys())
        if fmt=="xlsx":
            require(summary["sheets"][0]["cell_count"]==(n+1)*len(LABELS),"workbook cell count")
        else:
            require(summary["row_count"]==n+1 and summary["table_count"]==1,"HTML table size")
        queries = []
        page_stats = {}
        for j in range(31):
            i = n-(n-1)*j//30
            tick = time.perf_counter_ns()
            params = dict(view="report_only",msg_id=f"{i:09d}")
            items = list(pages(svc,"mobile.messages",params,stats=page_stats))
            t = elapsed(tick)
            require(len(items)==1 and items[0]["body_text"]==cells(i)[2] and items[0]["msg_id"]==params["msg_id"],
                    ("lookup",i))
            locator = items[0]["body_source"]["locator"]
            if fmt=="xlsx":
                require(locator["coordinate"]==f"流水!C{i+1}" and locator["shared"]["index"]==i-1,
                        ("shared string pointer",i))
            else:
                require((locator["table_index"],locator["row_index"],locator["cell_index"])==(1,i+1,3),
                        ("cell pointer",i))
            if j:
                queries.append(t)
            else:
                cold = t
                visible = elapsed(start)
        digest = (compare if fmt=="xlsx" else compare_html)(svc,run["run_id"],n)
        again = wait_job(svc,rpc(svc,"case.import",path=str(source)))
        observe()
        require(again["cached"]==1 and snapshot(source)==before,"cache or source changed")
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return dict(format=fmt,rows=n,cells=n*len(LABELS),member_bytes=sizes,source_bytes=path.stat().st_size,
                    first_staged_ms=first,import_ms=done,first_public_result_ms=visible,first_lookup_ms=cold,
                    pages=page_stats,lookups=metrics(queries),case_peak_sampled=peak,peak_process_bytes=rss if sys.platform=="darwin" else rss*1024,
                    segments=summary.get("segments",0),cached=again["cached"],original_changes=0,verified_sha256=digest)


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--rows",type=int,default=33001)
    parser.add_argument("--format",choices=("html","xlsx"),default="xlsx")
    args = parser.parse_args()
    if args.rows<31 or args.format=="xlsx" and args.rows>=1048576:
        parser.error("requires 31+ rows and a header within the worksheet bounds")
    with tempfile.TemporaryDirectory() as folder:
        print(json.dumps(measure(Path(folder).resolve(),args.rows,args.format),ensure_ascii=False))
