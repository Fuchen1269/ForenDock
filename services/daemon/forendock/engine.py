"""Bounded asynchronous ingest DAG with cancellation, durable progress and per-case caches."""
from __future__ import annotations

import hashlib
import os
import threading
import time
import traceback
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from graphlib import TopologicalSorter
from pathlib import Path

from . import analyzers
from .dependencies import AnalysisGraph
from .entities import AnalysisContext, EntityIndex
from .native.headers import examine
from .native.database import check_sidecars
from .protocol import Fault, encode, result
from .workspace import atomic_write, fingerprint, key, now, reader

ACTIVE = {"RUNNING", "QUEUED"}
TERMINAL = {"SUCCEEDED", "CANCELLED", "FAILED"}
DAG = {"discover": [], "fingerprint": ["discover"], "analyze": ["fingerprint"], "publish": ["analyze"]}


class Cancelled(Exception):
    pass


def walk(source: Path):
    if source.is_file():
        yield source
        return
    for folder, dirs, names in os.walk(source, followlinks=False):
        base = Path(folder)
        dirs[:] = sorted(d for d in dirs if not (base/d).is_symlink())
        for name in sorted(names):
            path = base / name
            if not path.is_symlink() and path.is_file() and name != ".DS_Store":
                yield path


def bounded_map(pool, count, fn, items, check):
    """Keep no more than 2N futures live, even for a large directory."""
    it = iter(items)
    pending = set()
    while True:
        check()
        while len(pending) < count * 2:
            if (item := next(it, None)) is None:
                break
            pending.add(pool.submit(fn, item))
        if not pending:
            break
        done, pending = wait(pending, timeout=0.25, return_when=FIRST_COMPLETED)
        for future in done:
            yield future.result()


class ProcessingCore:
    def __init__(self, ws, board, settings, watch=False):
        self.ws, self.board, self.settings = ws, board, settings
        self.index = EntityIndex(ws)
        self.scheduler = ThreadPoolExecutor(max_workers=1, thread_name_prefix="case-dag")
        self.cancel_flags = {}
        self.lock = threading.RLock()
        self.shutdown = threading.Event()
        self.monitor = None
        self.observed = {}
        for state in ACTIVE:
            for doc in self.ws.docs("job", state=state):
                self._update(doc, state="FAILED", error="上次运行中断，可重试")
        if watch:
            self.monitor = threading.Thread(target=self._watch, name="case-imports", daemon=True)
            self.monitor.start()

    @property
    def busy(self):
        with self.lock:
            return bool(self.cancel_flags)

    def close(self):
        self.shutdown.set()
        if self.monitor:
            self.monitor.join(3)
        with self.lock:
            for event in self.cancel_flags.values():
                event.set()
        self.scheduler.shutdown(wait=True)

    def _update(self, doc, **changes):
        doc.update(changes, updated=now())
        if doc["state"] in TERMINAL:
            doc["ended"] = now()
        with self.ws.transaction():
            self.ws.put("job", doc["id"], doc)
            self.ws.emit("JOB_PROGRESS", {k: v for k, v in doc.items() if k != "name"})

    def get(self, id):
        doc = self.ws.require("job", id)
        return result("任务状态", doc, self.index.path if self.index.path.exists() else None)

    def list(self, cursor=0, state=None):
        data = self.ws.listing("job", cursor, state=state, newest=True)
        return result("处理队列", data)

    def submit(self, path, wait=False, *, retry_of=None, origin="import"):
        source = self.ws.import_root(path)
        with self.lock:
            if self.shutdown.is_set() or len(self.cancel_flags) >= 128:
                raise Fault("处理队列暂不可用")
            doc = {"id": key(), "name": source.name[:128], "state": "QUEUED", "origin": origin,
                   "stage": "discover", "progress": 0, "created": now(), "files": 0, "done": 0,
                   "cached": 0, "warnings": 0, "retry_of": retry_of, "stages": {}}
            flag = self.cancel_flags[doc["id"]] = threading.Event()
            self.ws.put("job_source", doc["id"], str(source))
            self._update(doc)
            future = self.scheduler.submit(self._run, doc, flag, source)
        if wait:
            try:
                future.result(timeout=20)
            except TimeoutError:
                pass  # The job continues, caller polls its id.
        return self.get(doc["id"])

    def cancel(self, id):
        with self.lock:
            flag = self.cancel_flags.get(id)
            if not flag:
                raise Fault("任务已结束或不存在")
            flag.set()
        return result("已请求取消", {"id": id})

    def retry(self, id):
        if self.ws.require("job", id)["state"] not in TERMINAL or not self.ws.get("job_source", id):
            raise Fault("仅可重试已结束的导入任务")
        return self.submit(self.ws.require("job_source", id), retry_of=id)

    def _fingerprint(self, path, base, check):
        path = self.ws.import_root(path)
        stamp = fingerprint(path.lstat())
        sha = hashlib.sha256()
        with reader(path) as stream:
            while block := stream.read(1024**2):
                check()
                sha.update(block)
        match = examine(path)[0]
        check()
        return self.ws.register(path, kind=match.kind, relative=path.relative_to(base).as_posix(),
                                sha=sha.hexdigest(), expected_stamp=stamp)

    def _parse(self, node, files, check, refresh=False):
        check()
        uri = node["uri"]
        path = self.ws.resolve(uri)
        # URI-dependent outputs must retain their own provenance even for identical input bytes.
        key_parts = [analyzers.VERSION, node["sha256"], node["kind"], node["relative"], uri]
        key_parts.extend([x["uri"], x["sha256"]] for x in files)
        cache_key = hashlib.sha256(encode(key_parts)).hexdigest()
        cache = self.ws.get("cache", cache_key) if not refresh else None
        if cache and cache["stamp"] == node["stamp"]:
            try:
                if node["kind"] == "sqlite":
                    check_sidecars(path)
                for output in cache["outputs"]:
                    self.ws.resolve(output)
                if self.ws.get("analysis", uri, {}).get("revision") == cache_key:
                    return True, False
            except (OSError, Fault):
                pass
        ctx = AnalysisContext(self.ws, node, files, check)
        warning = False
        try:
            analyzers.analyze(ctx)
        except Cancelled:
            raise
        except Exception as exc:
            warning = True
            message = str(exc) if isinstance(exc, Fault) else f"格式未完整解析 ({type(exc).__name__})"
            ctx.add("computer", "warning", {"message": message[:240]})
            if not isinstance(exc, (Fault, OSError, ValueError, EOFError)):
                self._log("analysis-" + node["sha256"][:16])
        self.ws.resolve(uri)
        for ref in files:
            self.ws.resolve(ref["uri"])
        check()
        with self.ws.transaction():
            for reason in ctx.flags:
                self.board.flag(uri, reason)
            self.index.publish(node, {"facts": ctx.facts, "flags": ctx.flags,
                                      "revision": None if warning else cache_key})
            if not warning:
                outputs = [r[0] for r in self.ws.db.execute(
                    "SELECT uri FROM nodes WHERE source=? AND is_current=1", (uri,))]
                self.ws.put("cache", cache_key, {"stamp": node["stamp"], "outputs": outputs})
        return False, warning

    def _log(self, id):
        atomic_write(self.ws.logs / f"{id}.log", traceback.format_exc(limit=10).encode()[:8192])

    def _run(self, doc, flag, source):
        def check():
            if flag.is_set() or self.shutdown.is_set():
                raise Cancelled

        def progress(stage, n, percent, force=False):
            nonlocal last
            current = time.monotonic()
            if force or current-last > 0.3 or percent >= doc["progress"]+5:
                self._update(doc, stage=stage, progress=percent, done=n,
                             elapsed_ms=int((current-start)*1000))
                last = current

        def finish(stage):
            nonlocal entered
            if stage not in stages.get_ready():
                raise RuntimeError("invalid DAG transition")
            stages.done(stage)
            current = time.monotonic()
            doc["stages"][stage] = round((current-entered)*1000, 2)
            entered = current

        stages = TopologicalSorter(DAG)
        stages.prepare()
        start = last = entered = time.monotonic()
        dirty = False
        try:
            check()
            self._update(doc, state="RUNNING", started=now())
            base = source.parent if source.is_file() else source
            paths = []
            for path in walk(source):
                check()
                paths.append(path)
                if len(paths) % 500 == 0:
                    progress("discover", len(paths), 1)
            if not paths:
                raise Fault("未发现可登记的本地文件")
            doc["files"] = len(paths)
            finish("discover")
            count = self.settings.current()["workers"]
            nodes = []
            with ThreadPoolExecutor(max_workers=count, thread_name_prefix="case-worker") as pool:
                progress("fingerprint", 0, 2, True)
                dirty = True
                for node in bounded_map(pool, count, lambda p: self._fingerprint(p, base, check), paths, check):
                    nodes.append(node)
                    progress("fingerprint", len(nodes), 2+int(len(nodes)*46/len(paths)))
                finish("fingerprint")
                nodes.sort(key=lambda n: n["relative"])
                graph = AnalysisGraph(self.ws, nodes, check)
                total = len(graph.nodes)
                doc.update(files=total, related=total-len(paths), dependencies=graph.edges, layers=0)
                progress("analyze", 0, 49, True)
                def parse(n):
                    return self._parse(n, graph.inputs[n["uri"]], check, bool(doc["retry_of"]))
                done = 0
                for layer in graph.layers():
                    doc["layers"] += 1
                    for cached, warning in bounded_map(pool, count, parse, layer, check):
                        done += 1
                        doc["cached"] += int(cached)
                        doc["warnings"] += int(warning)
                        progress("analyze", done, 49+int(done*48/total))
            finish("analyze")
            check()
            progress("publish", total, 98, True)
            self.index.refresh()
            dirty = False
            finish("publish")
            self._update(doc, state="SUCCEEDED", progress=100, done=total,
                         elapsed_ms=int((time.monotonic()-start)*1000))
        except Exception as exc:
            if dirty:
                try:
                    self.index.refresh()
                except Exception:
                    self._log(doc["id"] + "-manifest")
            elapsed = int((time.monotonic()-start)*1000)
            if isinstance(exc, Cancelled):
                self._update(doc, state="CANCELLED", elapsed_ms=elapsed)
            else:
                self._log(doc["id"])
                self._update(doc, state="FAILED", elapsed_ms=elapsed, error=str(exc)[:200]
                             if isinstance(exc, Fault) else f"{type(exc).__name__}，请查看案件日志")
        finally:
            with self.lock:
                self.cancel_flags.pop(doc["id"], None)
            self.ws.emit("PIPELINE_DONE", {"id": doc["id"], "state": doc["state"]})

    def scan(self, *, stability=False):
        queued = []
        with self.lock:
            for path in walk(self.ws.imports):
                if path.name.startswith(".") or path.suffix.lower() in (".part", ".tmp", ".crdownload"):
                    continue
                if path.stat().st_nlink != 1:
                    continue
                stamp = fingerprint(path.lstat())
                name = str(path.relative_to(self.ws.imports))
                if stability and self.observed.get(name) != stamp:
                    self.observed[name] = stamp
                    continue
                old = self.ws.get("drop", name)
                if old and old["stamp"] == stamp:
                    continue
                if len(queued) >= 16 or len(self.cancel_flags) >= 120:
                    break
                job = self.submit(str(path), origin="imports")["data"]["id"]
                self.ws.put("drop", name, {"stamp": stamp, "id": job})
                self.ws.emit("IMPORT_DETECTED", {"job": job, "name": path.name[:100]})
                queued.append(job)
        return result("回流箱扫描完成", {"queued": queued}, self.ws.imports)

    def _watch(self):
        while not self.shutdown.wait(1.5):
            if self.settings.current()["watch_imports"]:
                try:
                    self.scan(stability=True)
                except (OSError, Fault):
                    continue
