"""Offline mobile benchmark. All inputs and cases are temporary synthetic snapshots."""
import argparse
import json
import os
import platform
import shutil
import sqlite3
import statistics
import sys
import tempfile
import threading
import time
import tracemalloc
from contextlib import closing, contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.dont_write_bytecode = True
if str(ROOT / "services/daemon") not in sys.path:
    sys.path.insert(0, str(ROOT / "services/daemon"))

from forendock.protocol import encode
from forendock.service import Service
from forendock.workspace import digest, fingerprint

SCALES = {"quick": 2_000, "standard": 20_000, "full": 100_000}
EPOCH = 1_700_000_000
GROUPS = 100
MIB = 1024**2


def require(valid, reason):
    if not valid:
        raise AssertionError(reason)


def elapsed(start):
    return round((time.perf_counter_ns() - start) / 1_000_000, 3)


def terms(count):
    # One exact match per short term, spread over every shard and never on an unknown record.
    words = [a + b for a in "红黄蓝绿紫黑白金银灰" for b in "花叶灯衣车船帽球旗笔"]
    return {1 + i * (count // GROUPS): word for i, word in enumerate(words)}


def message(i, term):
    prefix = f"{term} 合成消息 {i:06d} "
    body = (prefix + f"第{i % 37}组的样本已核对，请查收附件。 "
            f"Batch {i // 250} / document {i % 250}. "
            "Review the original file and record any missing pages. "
            "Keep the page numbers and timestamps as printed. Reference ")
    body += (f"{i:08d}-" * 10)[:256 - len(body.encode())]
    row = dict(id=i, date_unixtime=str(EPOCH + i), type="message")
    if i % 20 == 0:
        row.update(type="unknown", payload=body)
    elif i % 10 == 2:
        row["text"] = [dict(type="bold", text=prefix), body[len(prefix):]]
    else:
        row["text"] = body
    if i % 100 == 3:
        row["file"] = f"media/{i}.jpg"
    return row


def write_export(path, messages):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode(dict(id="user:12", type="personal_chat", messages=messages)))
    path.chmod(0o400)


def exports(source, count):
    # Keep each batch inside the parser's observation, field and byte budgets.
    keys = terms(count)
    first = 1
    while first <= count:
        end = min(count + 1, first + (100 if first == 1 else 5_000))
        path = source / f"device1/primary/desktop/telegram/account12/part-{first:06d}/result.json"
        rows = [message(i, keys.get(i, "") + ("命中" if i == 1 else "")) for i in range(first, end)]
        write_export(path, rows)
        first = end


def snapshot(root):
    return {p: (fingerprint(p.lstat()), digest(p)) for p in root.rglob("*") if p.is_file()}


def rpc(svc, method, **params):
    return svc.call(method, params)["data"]


def wait_job(svc, job, expected="SUCCEEDED"):
    deadline = time.monotonic() + 900
    while job["state"] in ("QUEUED", "RUNNING"):
        require(time.monotonic() < deadline, "job timed out")
        time.sleep(0.003)
        job = rpc(svc, "job.get", id=job["id"])
    require(job["state"] == expected and not job["warnings"], job)
    return job


def ingest(svc, source, count):
    start = time.perf_counter_ns()
    job = rpc(svc, "case.import", path=str(source))
    while True:
        page = rpc(svc, "mobile.messages", view="report_only", text="命中")
        if page["items"]:
            hit = elapsed(start)
            require(str(page["items"][0]["msg_id"]) == "1", "incorrect first hit")
            break
        require(job["state"] in ("QUEUED", "RUNNING") and elapsed(start) < 900_000, job)
        time.sleep(0.005)
        job = rpc(svc, "job.get", id=job["id"])
    job = wait_job(svc, job)
    ms = elapsed(start)
    return dict(elapsed_ms=ms, first_hit_ms=hit, first_hit_while_busy=page["incomplete_index"],
                records_per_second=round(1000 * count / ms, 2), files=job["files"])


def rows(svc, method, **params):
    cursor = 0
    while cursor is not None:
        page = rpc(svc, method, cursor=cursor, **params)
        yield from page["items"]
        cursor = page["next"]


def inventory(svc, count):
    sources = list(rows(svc, "mobile.inventory", platform="desktop_export"))
    require(not any(item["partial"] for item in sources), "incomplete export")
    require(sum(item["counts"]["observations"] for item in sources) == count, "missing observations")
    require(sum(item["counts"]["attachments"] for item in sources) == count // 100, "missing attachments")
    require(sum(item["queues"].get("version_queue", 0) for item in sources) == count // 20, "unknown queue")
    return {item["source_uri"]: item["run_id"] for item in sources}


def metrics(samples):
    return dict(samples=len(samples), p50_ms=round(statistics.median(samples), 3),
                p95_ms=sorted(samples)[(95 * len(samples) - 1) // 100], max_ms=max(samples))


def queries(svc, count):
    samples = {k: [] for k in ("cjk", "exact_id", "time_range", "trace")}
    for i, term in terms(count).items():
        when = EPOCH + i
        for key, params in (("cjk", dict(text=term)), ("exact_id", dict(msg_id=str(i))),
                            ("time_range", dict(since=str(when), until=f"{when}.5"))):
            start = time.perf_counter_ns()
            page = rpc(svc, "mobile.messages", view="report_only", **params)
            samples[key].append(elapsed(start))
            require(page["next"] is None and len(page["items"]) == 1, (key, i))
            item = page["items"][0]
            require(str(item["msg_id"]) == str(i) and term in item["body_text"], (key, i))
        start = time.perf_counter_ns()
        trace = rows(svc, "mobile.trace", obs_id=item["obs_id"], field="body_text")
        origin = next(row["value"] for row in trace if row["section"] == "occurrences")
        samples["trace"].append(elapsed(start))
        require(origin["source_uri"] == item["source_uri"] and origin["value"] == item["body_text"]
                and origin["locator"]["json_pointer"] == item["locator"]["json_pointer"] + "/text", i)
    return {k: metrics(values) for k, values in samples.items()}


def wal_snapshots(source, temp):
    # SQLite writes only to the fixture builder. Registered copies are always read-only.
    writer = temp / "writer.db"
    main = source / "device2/android/data/user/0/com.tencent.mm/EnMicroMsg.db"
    main.parent.mkdir(parents=True)
    wal, replacement = main.with_suffix(".db-wal"), temp / "second.wal"
    with closing(sqlite3.connect(writer)) as db:
        db.execute("CREATE TABLE message(msgId INTEGER PRIMARY KEY, talker, createTime, content TEXT)")
        db.execute("PRAGMA journal_mode=WAL")
        with db:
            db.execute("INSERT INTO message VALUES (1000001,'wx_23',1700000000000,'原稿')")
        shutil.copyfile(writer, main)
        shutil.copyfile(writer.with_suffix(".db-wal"), wal)
        with db:
            db.execute("UPDATE message SET content='修订稿'")
        shutil.copyfile(writer.with_suffix(".db-wal"), replacement)
    for path in (main, wal, replacement):
        path.chmod(0o400)
    return wal, replacement


def check_wal(svc, text):
    item, = rows(svc, "mobile.messages", view="raw_only", app_family="wechat", chat_id="wx_23", msg_id="1000001")
    require(item["body_text"] == text and item["wal_snapshot"]["wal_uri"].endswith("EnMicroMsg.db-wal"), text)


def incremental(svc, source, temp, count, previous):
    wal, replacement = wal_snapshots(source, temp)
    before = snapshot(source)
    unrelated = len(before) - 2
    first = wait_job(svc, rpc(svc, "case.import", path=str(source)))
    require(first["cached"] == unrelated, first)
    check_wal(svc, "原稿")
    require(snapshot(source) == before, "input changed during initial WAL import")

    # Retain the original snapshot outside the input tree, then install an independent WAL.
    original = temp / "archive" / "first.wal"
    original.parent.mkdir()
    replacement_sha = digest(replacement)
    wal.rename(original)
    replacement.rename(wal)
    expected = (fingerprint(wal.lstat()), replacement_sha)
    require(expected[1] != before[wal][1], "WAL did not change")
    start = time.perf_counter_ns()
    job = wait_job(svc, rpc(svc, "case.import", path=str(source)))
    ms = elapsed(start)
    require(job["files"] == unrelated + 2 and job["cached"] == unrelated, job)
    require(inventory(svc, count) == previous, "unrelated run changed")
    check_wal(svc, "修订稿")
    require(snapshot(source) == {**before, wal: expected} and digest(original) == before[wal][1], "raw mutation")
    with svc.ws.lock:
        total, distinct = svc.ws.db.execute("""
            SELECT count(*),count(DISTINCT json_extract(o.body,'$.msg_id'))
            FROM mobile_observations o JOIN mobile_runs r USING(run_id)
            WHERE r.active=1 AND json_extract(o.body,'$.version_tag')='current'
        """).fetchone()
    require(total == distinct == count + 1, "missing or duplicate current messages")
    report = dict(elapsed_ms=ms, changed_app="wechat", cached=job["cached"], unrelated=unrelated,
                  unrelated_reparses=unrelated - job["cached"], duplicate_rows=total - distinct)
    return report, {**before, wal: expected, original: (fingerprint(original.lstat()), before[wal][1])}


def published(svc):
    with svc.ws.lock:
        counts = tuple(svc.ws.db.execute(f"SELECT count(*) FROM mobile_{table}").fetchone()[0]
                       for table in ("observations", "runs", "field_values", "unknowns", "attachments",
                                     "relations", "lookup", "pairs"))
        return counts, svc.mobile.store.version(), sorted(run["run_id"] for run in svc.mobile.store.runs())


def cancel(svc, path):
    write_export(path, [message(i, "中止") for i in range(2_000_001, 2_000_501)])
    inputs = snapshot(path.parent)
    before = published(svc)
    staged, release = threading.Event(), threading.Event()
    inserts = 0

    def observe(sql):
        # Trace fires *before* each statement. At the 65th INSERT, 64 real rows await commit.
        nonlocal inserts
        if sql.startswith("INSERT INTO mobile_observations"):
            inserts += 1
            if inserts == 65:
                staged.set()
                release.wait(timeout=10)

    svc.ws.db.set_trace_callback(observe)
    try:
        job = rpc(svc, "case.import", path=str(path))
        require(staged.wait(15), "never reached mobile staging")
        start = time.perf_counter_ns()
        try:
            rpc(svc, "job.cancel", id=job["id"])
        finally:
            release.set()
        job = wait_job(svc, job, expected="CANCELLED")
        ms = elapsed(start)
    finally:
        release.set()
        svc.ws.db.set_trace_callback(None)
    after = published(svc)
    require(after == before, "cancelled transaction published data")
    require(snapshot(path.parent) == inputs, "input changed during cancellation")
    report = dict(state=job["state"], elapsed_ms=ms, staged_rows=64, published_rows=after[0][0] - before[0][0])
    return report, inputs


def environment(root, svc):
    chip = ram = None
    if sys.platform == "darwin":
        import ctypes
        buf = ctypes.create_string_buffer(256)
        length = ctypes.c_size_t(len(buf))
        if ctypes.CDLL(None).sysctlbyname(b"machdep.cpu.brand_string", buf, ctypes.byref(length), None, 0) == 0:
            chip = buf.value.decode(errors="replace")
    if hasattr(os, "sysconf") and "SC_PHYS_PAGES" in os.sysconf_names:
        ram = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // MIB
    system = ("macOS " + platform.mac_ver()[0] if sys.platform == "darwin"
              else platform.system() + " " + platform.release())
    return dict(os=system, arch=platform.machine(), chip=chip, logical_cpus=os.cpu_count(), ram_mib=ram,
                temp_free_mib=shutil.disk_usage(root).free // MIB, disk_connection=None, power_mode=None,
                python=platform.python_version(), sqlite=sqlite3.sqlite_version, fts5=svc.mobile.store.fts,
                workers=svc.settings.current()["workers"], os_cache="uncontrolled")


def rss_mib():
    try:
        import resource
    except ImportError:
        return None
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(peak / (MIB if sys.platform == "darwin" else 1024), 2)


def measure_memory(source, count):
    # Use a separate case so the allocation tracer does not skew the latency distributions.
    tracing = tracemalloc.is_tracing()
    with tempfile.TemporaryDirectory(dir=source.parent) as tmp, closing(Service(Path(tmp))) as svc:
        if not tracing:
            tracemalloc.start()
        try:
            start = time.perf_counter_ns()
            wait_job(svc, rpc(svc, "case.import", path=str(source), wait=True))
            ms = elapsed(start)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            if not tracing:
                tracemalloc.stop()
        inventory(svc, count)
        return dict(tracemalloc_peak_mib=round(peak / MIB, 2), traced_import_ms=ms,
                    trace_scope="existing tracer" if tracing else "separate fresh import",
                    rss_scope="process lifetime including driver and in-process service")


@contextmanager
def temporary_root():
    # The SQLite snapshot reader also uses tempfile's default directory.
    saved = tempfile.tempdir
    try:
        configured = saved or next((os.getenv(k) for k in ("TMPDIR", "TEMP", "TMP") if os.getenv(k)), None)
        if configured and Path(configured).resolve().is_relative_to(ROOT):
            tempfile.tempdir = str(Path("/tmp").resolve())
        base = Path(tempfile.gettempdir()).resolve()
        require(base.is_dir() and not base.is_relative_to(ROOT), "need a temporary directory outside the repository")
        with tempfile.TemporaryDirectory(prefix="fdock-mobile-", dir=base) as tmp:
            yield Path(tmp)
    finally:
        tempfile.tempdir = saved


def run_benchmark(scale="quick"):
    if scale not in SCALES:
        raise ValueError(f"Unknown scale: {scale}")
    count = SCALES[scale]
    fresh, cached = [], []
    rounds = 1 if scale == "quick" else 3
    with temporary_root() as root:
        source = root / "exports"
        exports(source, count)
        inputs = snapshot(source)
        memory = measure_memory(source, count)
        require(snapshot(source) == inputs, "input changed during traced import")
        for iteration in range(rounds):
            with tempfile.TemporaryDirectory(dir=root) as case:
                with closing(Service(Path(case))) as svc:
                    env = environment(root, svc)
                    fresh.append(ingest(svc, source, count))
                    previous = inventory(svc, count)
                    for _ in range(5):
                        start = time.perf_counter_ns()
                        job = wait_job(svc, rpc(svc, "case.import", path=str(source), wait=True))
                        cached.append(elapsed(start))
                        require(job["files"] == job["cached"] == len(inputs), job)
                    require(inventory(svc, count) == previous, "cached run changed")
                    require(snapshot(source) == inputs, "export mutation")
                    if iteration + 1 < rounds:
                        continue
                    timings = queries(svc, count)
                    wal, expected = incremental(svc, source, root, count, previous)
                    before = published(svc)
                    cancelled, candidate = cancel(svc, root / "cancel" / "result.json")
                with closing(Service(Path(case))) as restarted:
                    require(published(restarted) == before, "cancelled data persisted after restart")
                    check_wal(restarted, "修订稿")
                    cancelled["restart_verified"] = True
        # Compare even the files queried before the WAL experiment with their
        # original pre-ingest hashes, not just the start of that experiment.
        expected.update(inputs)
        expected.update(candidate)
        actual = {**snapshot(source), **snapshot(root / "cancel"), **snapshot(root / "archive")}
        mutations = sum(expected.get(p) != actual.get(p) for p in expected.keys() | actual.keys())
        require(mutations == 0, "raw evidence changed across restart")
        memory["rss_peak_mib"] = rss_mib()

    durations = metrics([record["elapsed_ms"] for record in fresh])
    first = metrics([record["first_hit_ms"] for record in fresh])
    ingest_summary = dict(elapsed_ms=durations["p50_ms"], first_hit_ms=first["p50_ms"],
                          records_per_second=round(count * 1000 / durations["p50_ms"], 2),
                          fresh=fresh, max_ms=durations["max_ms"], max_first_hit_ms=first["max_ms"],
                          cached=metrics(cached))
    dataset = dict(rich_text=count // 10, unknown=count // 20, media_references=count // 100, body_bytes=256)
    return dict(scale=scale, records=count, dataset=dataset, environment=env, ingest=ingest_summary,
                queries=timings, incremental=wal, cancellation=cancelled, memory=memory,
                raw_inputs_checked=len(expected), raw_mutations=mutations)


def print_report(report):
    env, run, memory = report["environment"], report["ingest"], report["memory"]
    cached, wal, stop = run["cached"], report["incremental"], report["cancellation"]
    print(f"ForenDock 移动基准 · {report['scale']} · {report['records']:,} 条合成记录")
    print(f"{env['os']} · {env['chip'] or env['arch']} · Python {env['python']} · SQLite {env['sqlite']} "
          f"· FTS5 {'启用' if env['fts5'] else '未启用'}")
    print(f"新案件 {len(run['fresh'])} 次，系统缓存未控制。中位耗时 {run['elapsed_ms']} ms，"
          f"首条命中 {run['first_hit_ms']} ms，吞吐 {run['records_per_second']} 条/秒")
    print(f"重复导入 {cached['samples']} 次，缓存命中耗时中位数 {cached['p50_ms']} ms")
    print("查询                     次数   P50 (ms)   P95 (ms)   最慢 (ms)")
    for key, values in report["queries"].items():
        print(f"{key:<22} {values['samples']:>5} {values['p50_ms']:>10.3f} {values['p95_ms']:>10.3f}"
              f" {values['max_ms']:>10.3f}")
    print(f"WAL 增量耗时 {wal['elapsed_ms']} ms，无关文件缓存 {wal['cached']}/{wal['unrelated']}，"
          f"重复记录 {wal['duplicate_rows']}，原件变更 {report['raw_mutations']}/{report['raw_inputs_checked']}")
    print(f"暂存 {stop['staged_rows']} 条后取消，耗时 {stop['elapsed_ms']} ms，重启复核新增 {stop['published_rows']} 条")
    rss = f"{memory['rss_peak_mib']} MiB" if memory["rss_peak_mib"] is not None else "未测"
    print(f"独立导入的 Python 分配峰值 {memory['tracemalloc_peak_mib']} MiB，进程 RSS 峰值 {rss}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scale", choices=SCALES, default="quick")
    parser.add_argument("--json", action="store_true", help="emit one compact JSON record")
    args = parser.parse_args()
    report = run_benchmark(args.scale)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
    else:
        print_report(report)
