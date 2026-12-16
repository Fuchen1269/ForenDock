"""Bounded asynchronous ingest DAG with cancellation, durable progress and per-case caches."""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import traceback
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from graphlib import TopologicalSorter
from pathlib import Path

from . import analyzers
from .dependencies import AnalysisGraph, check_rollback_journal, check_sqlite_inputs, wal_companion
from .entities import AnalysisContext, EntityIndex
from .microtools import HASHES, checksum
from .text_evidence import staged_blocks
from .mobile import validity
from .mobile.scans import RecoveryJobs
from .case_search import SearchJobs
from .disk.jobs import DiskJobs
from .mobile.invalidation import invalidate_stale_questions
from .native.headers import examine
from .native import expansion
from .native.archives import zip_members
from .native.fat import scan as scan_fat
from .native.members import publish, verified_stream
from .native.database import check_sidecars
from .protocol import Fault, encode, result
from .workspace import atomic_write, digest, fingerprint, key, now, reader

ACTIVE = {"RUNNING", "QUEUED"}
TERMINAL = {"SUCCEEDED", "CANCELLED", "FAILED"}
DAG = {"discover": [], "fingerprint": ["discover"], "analyze": ["fingerprint"], "publish": ["analyze"]}
ASYNC_COPY_SIZE = 64*1024**2
ASYNC_HASH_SIZE = 64*1024**2
BLOCK_PROGRESS = 4*1024**2


class Cancelled(Exception):
    pass


def demo_catalog(source):
    """Use only the generated set. Never sweep other files placed beside the samples."""
    manifest = source.parent / "expected.json"
    try:
        if (source.resolve() != source or not source.is_dir() or manifest.is_symlink()
                or not manifest.is_file() or manifest.stat().st_size > 512*1024):
            raise Fault("未找到有效的演示清单，请先运行 scripts/gen_fixtures.py")
        with reader(manifest) as stream:
            catalog = json.load(stream)["sha256"]
        if not isinstance(catalog, dict) or not 1 <= len(catalog) <= 1024:
            raise Fault("演示清单无效")
        total = 0
        for name, sha in catalog.items():
            path = source / name
            if (not name or "\\" in name or "\0" in name or path.as_posix() != source.as_posix()+"/"+name
                    or ".." in path.parts or path.resolve() != path or not path.is_file()
                    or not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{64}", sha)):
                raise Fault("演示检材清单路径或摘要无效")
            st = path.lstat()
            total += st.st_size
            if st.st_nlink != 1 or total > 64*1024**2 or digest(path) != sha:
                raise Fault("演示检材与清单不符，请核对样本，原文件已保留")
        return catalog
    except (OSError, KeyError, TypeError, json.JSONDecodeError, UnicodeError) as exc:
        raise Fault("演示检材缺失或清单损坏，请核对 tests/fixtures") from exc


def walk(source: Path, *, incoming=False):
    if source.is_file():
        yield source
        return
    for folder, dirs, names in os.walk(source, followlinks=False):
        base = Path(folder)
        dirs[:] = sorted(d for d in dirs if not (base/d).is_symlink()
                         and not (incoming and d.startswith(".")))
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
    def __init__(self, ws, board, settings, watch=False, *, tools=None):
        self.ws, self.board, self.settings = ws, board, settings
        self.index = EntityIndex(ws, settings)
        self.tools = tools
        self.scheduler = ThreadPoolExecutor(max_workers=1, thread_name_prefix="case-dag")
        self.cancel_flags = {}
        self.hash_jobs = {}
        self.archive_pending = False
        self.lock = threading.RLock()
        self.shutdown = threading.Event()
        self.monitor = None
        self.observed = {}
        self.recovery = RecoveryJobs(self)
        self.search = SearchJobs(self)
        self.images = DiskJobs(self)
        self.resumable = {"recovery":self.recovery, "search":self.search, "logical_disk":self.images}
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
            doc.setdefault("ended", now())
        with self.ws.transaction():
            self.ws.put("job", doc["id"], doc)
            self.ws.emit("JOB_PROGRESS", {k: v for k, v in doc.items() if k != "name"})

    def get(self, id):
        doc = self.ws.require("job", id)
        if doc.get("origin") == "digest":
            return result("文件摘要任务", doc)
        if doc.get("origin") == "tool":
            artifact = self.ws.get("tool_artifact", id)
            return result(doc.get("message", "工具任务"), doc, artifact)
        return result("任务状态", doc, self.index.path if self.index.path.exists() else None)

    def list(self, cursor=0, state=None):
        data = self.ws.listing("job", cursor, state=state, newest=True)
        return result("处理队列", data)

    def submit(self, path, wait=False, *, retry_of=None, origin="import", catalog=None):
        source = self.ws.import_root(path)
        if origin == "demo" and catalog is None:
            catalog = demo_catalog(source)
        with self.lock:
            if self.shutdown.is_set() or len(self.cancel_flags) >= 128:
                raise Fault("处理队列暂不可用")
            doc = {"id": key(), "name": source.name[:128], "state": "QUEUED", "origin": origin,
                   "stage": "discover", "progress": 0, "created": now(), "files": 0, "done": 0,
                   "cached": 0, "warnings": 0, "retry_of": retry_of, "stages": {}}
            flag = self.cancel_flags[doc["id"]] = threading.Event()
            self.ws.put("job_source", doc["id"], str(source))
            self._update(doc)
            future = self.scheduler.submit(self._run, doc, flag, source, catalog)
        if wait:
            try:
                future.result(timeout=20)
            except TimeoutError:
                pass  # The job continues, caller polls its id.
        return self.get(doc["id"])

    def unlock(self, uri, password, wait=False):
        """One explicit input and one case URI. Passwords never enter durable job state."""
        node = self.ws.node(uri)
        self.ws.resolve(uri)
        if node["kind"] != "zip" or node["size"] > 64*1024**2:
            raise Fault("请选择本案已登记且不超过 64 MiB 的 ZIP")
        if not password or len(password.encode()) > 512:
            raise Fault("请输入已知的归档口令，最多 512 字节")
        return self._container(node, "archive", wait, password=password)

    def unlock_pending(self, password, uri=None):
        """Attempt read-only unlocking of pending encrypted ZIPs when a password clue is pinned."""
        if not isinstance(password, str) or not password or len(password.encode()) > 512:
            return []
        candidates = []
        if uri:
            try:
                node = self.ws.node(uri)
                self.ws.resolve(uri)
                if node["kind"] == "zip" and node["size"] <= 64*1024**2:
                    candidates.append(node)
            except Fault:
                pass
        if not candidates:
            for item in self.ws.docs("review"):
                if item.get("status") != "pending":
                    continue
                try:
                    node = self.ws.node(item["uri"])
                    self.ws.resolve(node["uri"])
                except Fault:
                    continue
                if node["kind"] == "zip" and node["size"] <= 64*1024**2 and not self.ws.outputs(node["uri"]):
                    candidates.append(node)
        jobs = []
        for node in candidates:
            try:
                with verified_stream(self.ws, node, lambda: None) as stream:
                    zip_members(stream, password, lambda: None)
                job = self.unlock(node["uri"], password, wait=True)
                jobs.append(job["data"]["id"])
            except Exception:
                continue
        return jobs

    def extract(self, uri, offset, wait=False, *, retry_of=None):
        node = self.ws.node(uri)
        self.ws.resolve(uri)
        if node["kind"] != "raw" or node["area"] != "raw_evidence" or offset >= node["size"]:
            raise Fault("请选择已登记的 RAW 镜像和有效目录项偏移")
        with self.ws.lock:
            found = self.ws.db.execute(
                """SELECT 1 FROM entities WHERE uri=? AND kind='disk_entry' AND
                   json_extract(body,'$.offset')=? AND json_extract(body,'$.data.directory')=0""",
                (node["uri"], offset)).fetchone()
        if not found:
            raise Fault("请选择已索引的文件目录项偏移")
        return self._container(node, "disk", wait, offset=offset, retry_of=retry_of)

    def expand(self, uri, entry, wait=False, *, retry_of=None):
        node = self.ws.node(uri)
        expansion.selection(self.ws, node, entry)
        return self._container(node, "expand", wait, entry=entry, retry_of=retry_of)

    def _container(self, node, origin, wait, *, password=None, offset=None, entry=None, retry_of=None):
        with self.lock:
            if self.shutdown.is_set() or (origin == "archive" and self.archive_pending) or len(self.cancel_flags) >= 128:
                raise Fault("成员提取队列暂不可用")
            doc = {"id": key(), "name": node["name"][:128], "uri": node["uri"], "origin": origin,
                   "state": "QUEUED", "interactive": origin == "archive", "stage": "verify", "progress": 0,
                   "offset": offset, "retry_of": retry_of,
                   "created": now(), "files": 0, "done": 0, "warnings": 0, "cached": 0, "stages": {}}
            if entry is not None:
                doc["entry"] = entry
            flag = self.cancel_flags[doc["id"]] = threading.Event()
            self._update(doc)
            if origin == "archive":
                self.archive_pending = True
            future = self.scheduler.submit(self._open_container, doc, flag, node, password)
        if wait:
            try:
                future.result(timeout=20)
            except TimeoutError:
                pass
        return self.get(doc["id"])

    def _open_container(self, doc, flag, node, password):
        def check():
            if flag.is_set() or self.shutdown.is_set():
                raise Cancelled

        start = time.monotonic()
        children = []
        try:
            check()
            self._update(doc, state="RUNNING", started=now())
            selected = budget = None
            if doc["origin"] == "expand":
                selected, children, budget = expansion.continuation(self.ws, node, doc["entry"], check)
                members = ()
            elif doc["origin"] == "disk":
                members = scan_fat(self.ws, node, check, target=doc["offset"]).members
                operation = "fat-member"
            else:
                with verified_stream(self.ws, node, check) as stream:
                    members = zip_members(stream, password, check)
                operation = "zip-member"
            del password
            doc["stages"]["verify"] = round((time.monotonic()-start)*1000, 2)
            self._update(doc, stage="derive", progress=30, files=len(members) or len(children))
            tick = time.monotonic()
            if not selected:
                children = publish(self.ws, node, operation, members, check)
            del members
            doc["stages"]["derive"] = round((time.monotonic()-tick)*1000, 2)
            tick = time.monotonic()
            self._update(doc, stage="analyze", progress=45, output_uri=selected or children[0]["uri"])
            for i, (cached, warning) in enumerate(self._parse_members(children, check, budget=budget), 1):
                doc["cached"] += int(cached)
                doc["warnings"] += int(warning)
                if i % 8 == 0 or i == len(children):
                    self._update(doc, done=i, progress=45+int(50*i/len(children)))
            doc["stages"]["analyze"] = round((time.monotonic()-tick)*1000, 2)
            check()
            tick = time.monotonic()
            self._update(doc, stage="publish", progress=98)
            self.ws.resolve(node["uri"])
            if doc["origin"] == "disk":
                self.index.link_member(node, doc["offset"], children[0])
            self.index.refresh()
            if doc["origin"] == "archive":
                self.board.extracted(node["uri"], len(children))
            doc["stages"]["publish"] = round((time.monotonic()-tick)*1000, 2)
            self._update(doc, state="SUCCEEDED", stage="publish", progress=100,
                         message=("镜像" if doc["origin"] == "disk" else "归档")+"成员已登记并完成索引",
                         elapsed_ms=int((time.monotonic()-start)*1000))
        except Exception as exc:
            if children:
                try:
                    self.index.refresh()
                except Exception:
                    self._log(doc["id"]+"-manifest")
            state = "CANCELLED" if isinstance(exc, Cancelled) else "FAILED"
            error = str(exc)[:200] if isinstance(exc, Fault) else "成员处理已停止，请核对检材"
            self._update(doc, state=state, error=error, elapsed_ms=int((time.monotonic()-start)*1000))
        finally:
            with self.lock:
                if doc["origin"] == "archive":
                    self.archive_pending = False
                self.cancel_flags.pop(doc["id"], None)
            self.ws.emit("PIPELINE_DONE", {"id": doc["id"], "state": doc["state"]})

    def _parse_members(self, children, check, *, budget=None, depth=0):
        from .mobile.report_probe import annotate
        graph = AnalysisGraph.members([annotate(self.ws,child,check) for child in children])
        for layer in graph.layers():
            for child in layer:
                check()
                yield self._parse(child, graph.inputs[child["uri"]], check, archive_budget=budget,
                                  archive_depth=depth+1)

    def _queue(self, id):
        handler = self.resumable.get(self.ws.require("job", id)["origin"])
        if not handler:
            raise Fault("该类任务不支持暂停或续跑")
        return handler

    def pause(self, id):
        return self._queue(id).pause(id)

    def resume(self, id, wait=False):
        return self._queue(id).resume(id, wait)

    def cancel(self, id):
        with self.lock:
            flag = self.cancel_flags.get(id)
            if not flag:
                job = self.ws.get("job", id)
                if job and job["origin"] in self.resumable and job["state"] == "PAUSED":
                    self._update(job, state="CANCELLED")
                    return result("已取消，保留扫描断点", {"id": id})
                raise Fault("任务已结束或不存在")
            flag.set()
        return result("已请求取消", {"id": id})

    def retry(self, id):
        previous = self.ws.require("job", id)
        if previous.get("origin") == "archive":
            raise Fault("请重新选择归档并通过交互窗口提供已知口令")
        if previous["state"] not in TERMINAL:
            raise Fault("仅可重试已结束的任务")
        if previous.get("origin") in self.resumable:
            if previous["state"]=="SUCCEEDED":
                return self._queue(id).repeat(id)
            return self.resume(id)
        if previous.get("origin") == "expand":
            return self.expand(previous["uri"], previous["entry"], retry_of=id)
        if previous.get("origin") == "disk":
            return self.extract(previous["uri"], previous["offset"], retry_of=id)
        if previous.get("origin") == "digest":
            task = self.file_hash(previous["operation"], previous["uri"], background=True, retry_of=id)
            return self.get(task["job"])
        if external := self.ws.get("tool_source", id):
            if external.get("execute"):
                raise Fault("请在工具面板确认后重新打开外部查看器")
            external.pop("expected",None)
            reply = self.external(**external, background=True, retry_of=id)
            if not reply["data"].get("job"):
                raise Fault("工具不可用，未重试。请先检查适配路径")
            return self.get(reply["data"]["job"])
        if not self.ws.get("job_source", id):
            raise Fault("未记录可重试的导入任务")
        return self.submit(self.ws.require("job_source", id), retry_of=id, origin=previous["origin"])

    def file_hash(self, op, uri, *, background=False, retry_of=None):
        """Share verified digests across the tool panel and gate. A forced check rereads the file."""
        if op not in HASHES:
            raise Fault("未知哈希算法")
        self.ws.resolve(uri)
        node = self.ws.node(uri)
        uri = node["uri"]
        slot = op + ":" + uri
        ref = {"op": op, "uri": uri}
        if not background:
            if op == "sha256":
                return dict(ref, value=node["sha256"], cached=True)
            saved = self.ws.get("digest", slot)
            if saved and saved["stamp"] == node["stamp"] and saved["sha256"] == node["sha256"]:
                return dict(ref, value=saved["value"], cached=True)
        with self.lock:
            active = self.hash_jobs.get(slot)
            if active and self.ws.require("job", active)["state"] in ACTIVE:
                return dict(ref, queued=True, job=active)
            if background or node["size"] >= ASYNC_HASH_SIZE:
                if self.shutdown.is_set() or len(self.cancel_flags) >= 128:
                    raise Fault("处理队列暂不可用")
                doc = {"id": key(), "name": op.upper()+" · "+node["name"][:96], "state": "QUEUED",
                       "origin": "digest", "uri": uri, "operation": op, "created": now(), "stage": "digest",
                       "bytes": node["size"], "processed_bytes": 0, "progress": 0, "files": 1, "done": 0,
                       "cached": 0, "warnings": 0, "retry_of": retry_of, "stages": {}}
                flag = self.cancel_flags[doc["id"]] = threading.Event()
                self.hash_jobs[slot] = doc["id"]
                self._update(doc)
                self.scheduler.submit(self._run_hash, doc, node, slot, flag)
                return dict(ref, queued=True, job=doc["id"])
        return dict(ref, value=self._hash_value(op, node, slot), cached=False)

    def _hash_value(self, op, node, slot, progress=None):
        uri = node["uri"]
        with reader(self.ws.resolve(uri)) as stream:
            value = checksum(op, stream, progress)
        if progress:
            progress(node["size"])
        if op == "sha256" and value != node["sha256"]:
            raise Fault("复算 SHA-256 与登记值不一致")
        with self.ws.transaction():
            self.ws.resolve(uri)
            if self.ws.node(uri)["stamp"] != node["stamp"]:
                raise Fault("登记信息已改变，请重新核对检材")
            self.ws.put("digest", slot, {"stamp": node["stamp"], "sha256": node["sha256"], "value": value})
        return value

    def _run_hash(self, doc, node, slot, flag):
        started = last = time.monotonic()

        def progress(n):
            nonlocal last
            if flag.is_set() or self.shutdown.is_set():
                raise Cancelled
            t = time.monotonic()
            percent = min(99, int(n*99/max(1, node["size"])))
            if t-last >= 0.3 or percent-doc["progress"] >= 5:
                self._update(doc, processed_bytes=n, progress=percent, elapsed_ms=int((t-started)*1000))
                last = t

        try:
            progress(0)
            self._update(doc, state="RUNNING", started=now())
            value = self._hash_value(doc["operation"], node, slot, progress)
            ms = round((time.monotonic()-started)*1000, 2)
            self._update(doc, state="SUCCEEDED", value=value, processed_bytes=node["size"], done=1,
                         progress=100, stages={"digest": ms}, elapsed_ms=ms)
        except Cancelled:
            self._update(doc, state="CANCELLED", elapsed_ms=int((time.monotonic()-started)*1000))
        except Exception as exc:
            self._log(doc["id"])
            self._update(doc, state="FAILED", elapsed_ms=int((time.monotonic()-started)*1000),
                         error=str(exc)[:200] if isinstance(exc, Fault) else "无法读取文件，请核对原件和登记状态")
        finally:
            with self.lock:
                if self.hash_jobs.get(slot) == doc["id"]:
                    self.hash_jobs.pop(slot, None)
                self.cancel_flags.pop(doc["id"], None)
            self.ws.emit("PIPELINE_DONE", {"id": doc["id"], "state": doc["state"]})

    def external(self, operation, id, uri, background=False, *, retry_of=None, **options):
        """Non-blocking large handoffs share queue, cancellation and recovery with ingest."""
        if operation not in ("run", "launch") or not self.tools:
            raise Fault("外部任务不可用")
        node = self.ws.node(uri)
        preview = operation == "launch" and not (options.get("execute") or options.get("prepare"))
        invoke = getattr(self.tools, operation)
        if preview or (not background and node["size"] < ASYNC_COPY_SIZE):
            return invoke(id, uri, **options)
        self.ws.resolve(uri)
        info = self.tools.describe(id)
        if ((operation == "launch") != (info["mode"] == "gui") or
                (info.get("kinds") and node["kind"] not in info["kinds"])):
            raise Fault("工具模式或检材格式不匹配")
        if operation == "run" and (not info["path"] or info["mode"] != "metadata"):
            return invoke(id, uri)
        if info.get("policy") in ("vm", "review"):
            return invoke(id, uri, **options)
        if options.get("execute") and options.get("prepare"):
            raise Fault("请分别选择投递准备或打开副本")
        args = {"id": id, "uri": node["uri"], **options}
        if operation == "launch" and options.get("execute"):
            args["expected"] = self.tools.viewer_identity(id)
        if operation == "run":
            args["expected"] = [info["path"],self.tools.product(id,info["path"])]
        with self.lock:
            if self.shutdown.is_set() or len(self.cancel_flags) >= 128:
                raise Fault("处理队列暂不可用")
            doc = {"id": key(), "name": id+" · "+node["name"][:100], "state": "QUEUED", "origin": "tool",
                   "stage": "copy", "progress": 0, "created": now(), "files": 1, "done": 0,
                   "bytes": node["size"], "processed_bytes": 0, "tool": id, "cached": 0, "warnings": 0,
                   "retry_of": retry_of, "stages": {}, "operation": operation,
                   "interactive": bool(options.get("execute")) and info.get("policy") == "viewer"}
            flag = self.cancel_flags[doc["id"]] = threading.Event()
            self.ws.put("tool_source", doc["id"], dict(args, operation=operation))
            self._update(doc)
            self.scheduler.submit(self._run_external, doc, flag, invoke, args)
        return result("已加入后台工具队列", {"job": doc["id"], "queued": True})

    def _run_external(self, doc, flag, invoke, args):
        began = stage_start = last = time.monotonic()
        stage = None
        spans = {"copy": (0, 40), "verify": (40, 30), "handoff": (72, 0),
                 "invoke": (75 if doc["operation"] == "launch" else 70, 0), "recheck": (76, 22)}

        def finish(t):
            if stage:
                doc["stages"][stage] = round((t-stage_start)*1000, 2)

        def progress(name, n):
            nonlocal stage, stage_start, last
            if flag.is_set() or self.shutdown.is_set():
                raise Cancelled
            t = time.monotonic()
            changed = name != stage
            if changed:
                finish(t)
                stage_start, stage = t, name
            start, width = spans[name]
            percent = start + int(width*n/max(1, doc["bytes"]))
            percent = max(percent, doc["progress"])
            if changed or t-last >= 0.3 or percent >= doc["progress"]+5:
                self._update(doc, stage=name, progress=percent, processed_bytes=n, elapsed_ms=int((t-began)*1000))
                last = t

        try:
            if flag.is_set() or self.shutdown.is_set():
                raise Cancelled
            self._update(doc, state="RUNNING", started=now())
            reply = invoke(**args, progress=progress,job=doc["id"])
            data = reply["data"]
            if data.get("order"):
                doc["order"] = data["order"]
            finish(time.monotonic())
            if reply["artifact_path"]:
                self.ws.put("tool_artifact", doc["id"], reply["artifact_path"])
            if not (data.get("available") or data.get("prepared") or data.get("executed")):
                raise Fault(reply["summary"])
            self._update(doc, state="SUCCEEDED", progress=100, done=1, message=reply["summary"],
                         output_uri=data.get("uri"), elapsed_ms=int((time.monotonic()-began)*1000))
        except Cancelled:
            self._update(doc, state="CANCELLED", elapsed_ms=int((time.monotonic()-began)*1000))
        except Exception as exc:
            self._log(doc["id"])
            self._update(doc, state="FAILED", elapsed_ms=int((time.monotonic()-began)*1000),
                         error=str(exc)[:200] if isinstance(exc, Fault) else "工具任务失败，请查看案件日志")
        finally:
            with self.lock:
                self.cancel_flags.pop(doc["id"], None)
            self.ws.emit("PIPELINE_DONE", {"id": doc["id"], "state": doc["state"]})

    def _fingerprint(self, path, base, check, expected=None, on_bytes=None):
        if self.ws.import_root(path) != path:
            raise Fault("导入期间目录发生变化")
        stamp = fingerprint(path.lstat())
        sha = hashlib.sha256()
        with reader(path) as stream:
            while block := stream.read(1024**2):
                check()
                sha.update(block)
                if on_bytes:
                    on_bytes(len(block))
        if expected is not None and sha.hexdigest() != expected:
            raise Fault("演示文件自校验后发生变化")
        from .mobile.report_probe import annotate
        match,head,_ = examine(path)
        check()
        node = self.ws.register(path, kind=match.kind, relative=path.relative_to(base).as_posix(),
                                sha=sha.hexdigest(), expected_stamp=stamp)
        return annotate(self.ws,node,check,head)

    def _parse(self, node, files, check, refresh=False, *, archive_budget=None, archive_depth=0):
        check()
        uri = node["uri"]
        path = self.ws.resolve(uri)
        ctx = AnalysisContext(self.ws, node, files, check)
        ctx.archive_budget, ctx.archive_depth = archive_budget, archive_depth
        # URI-dependent outputs must retain their own provenance even for identical input bytes.
        key_parts = [analyzers.VERSION, node["sha256"], node["kind"], node["relative"], uri]
        # A reader change invalidates both the file cache and the mobile publication.
        # The latter is unique per (source, inputs, parser_version), including for small runs.
        revision = None
        report_hint = node.get("report_hint")
        extension = ("."+report_hint["format"]) if report_hint else node["relative"].lower()
        if report_hint:
            key_parts.append(report_hint)
        if node["kind"]=="sqlite":
            from .sqlite_values import STORAGE_VERSION
            revision = STORAGE_VERSION
        elif extension.endswith((".json", ".jsonl")):
            from .mobile.stream_json import PROJECTION_VERSION
            revision = PROJECTION_VERSION
        elif extension.endswith((".html",".htm")):
            from .mobile.report_html import PROJECTION_VERSION
            revision = PROJECTION_VERSION
        elif extension.endswith(".xlsx"):
            from .mobile.sheets import PROJECTION_VERSION
            revision = PROJECTION_VERSION
        elif extension.endswith((".csv", ".tsv", ".bcp")):
            from .mobile.delimited import PROJECTION_VERSION
            revision = PROJECTION_VERSION
        if report_hint:
            revision = report_hint["version"]+"-"+(revision or report_hint["format"])
        if revision:
            key_parts.append(revision)
            ctx.parser_version = f"{analyzers.VERSION}+{revision}"
        from .mobile.ios_backup import is_payload
        ctx.manifest_payload = is_payload(self.ws, node)
        if ctx.manifest_payload:
            key_parts.append("backup-payload")
        key_parts.extend([x["uri"], x["sha256"]] for x in files)
        cache_key = hashlib.sha256(encode(key_parts)).hexdigest()
        ctx.parse_key = cache_key
        cache = self.ws.get("cache", cache_key) if not refresh else None
        if cache and cache["stamp"] == node["stamp"]:
            try:
                for ref in files:
                    if ref["relative"].endswith(".crc"):
                        self.ws.resolve(ref["uri"])
                if node["kind"] == "sqlite":
                    if wal_companion(node, files):
                        check_rollback_journal(path)
                        for ref in files:
                            self.ws.resolve(ref["uri"])
                    else:
                        check_sidecars(path)
                for output in cache["outputs"]:
                    self.ws.resolve(output)
                with self.ws.lock:
                    validity.check_generation(self.ws, uri, ctx.generation)
                    check_sqlite_inputs(self.ws, node, files)
                    if (not self.ws.get("mobile_problem", uri)
                            and self.ws.get("analysis", uri, {}).get("revision") == cache_key):
                        return True, False
            except (OSError, Fault):
                pass
        warning = nested_warning = False
        try:
            analyzers.analyze(ctx)
            if getattr(ctx, "unlisted", None):
                from .dependencies import sqlite_companions
                for raw in ctx.unlisted:
                    with self.ws.lock:
                        companions = sqlite_companions(self.ws, raw) if raw["kind"]=="sqlite" else []
                    _, child_warning = self._parse(raw, companions, check)
                    nested_warning |= child_warning
            if ctx.members:
                for _, child_warning in self._parse_members(ctx.members, check, budget=ctx.archive_budget,
                                                            depth=archive_depth):
                    nested_warning |= child_warning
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
        with staged_blocks(ctx) as text_index:
            self._publish_analysis(ctx, text_index, cache_key, warning)
        return False, warning or nested_warning

    def _publish_analysis(self, ctx, text_index, cache_key, warning):
        node, files, check = ctx.node, ctx.files, ctx.check
        uri = node["uri"]
        with self.ws.transaction():
            check()
            validity.check_generation(self.ws, uri, ctx.generation)
            check_sqlite_inputs(self.ws, node, files, require_snapshot=not warning)
            self.ws.put("coverage", uri, getattr(ctx, "coverage", {}))
            self.ws.put("coverage_meta", "version", self.ws.get("coverage_meta", "version", 0)+1)
            for reason in ctx.flags:
                self.board.flag(uri, reason)
            self.index.publish(node, {"facts": ctx.facts, "flags": ctx.flags,
                                      "revision": None if warning else cache_key}, text_index=text_index)
            self.ws.resolve(uri)
            if not warning:
                for publish_batch in ctx.on_publish:
                    publish_batch()
                outputs = self.ws.outputs(uri)
                self.ws.put("cache", cache_key, {"stamp": node["stamp"], "outputs": outputs})
                if not ctx.on_publish and not ctx.members:
                    validity.clear_problem(self.ws, uri)
            elif node["kind"] == "sqlite" or self.ws.get("mobile_generation", uri) is not None:
                message = next((f["data"]["message"] for f in ctx.facts if f["type"] == "warning"),
                               "解析未完成，需重新核验")
                if self.ws.db.execute("SELECT 1 FROM mobile_runs WHERE active=1 AND source_uri=?", (uri,)).fetchone():
                    validity.withdraw(self.ws, uri, message, "FAILED")
                else:
                    validity.problem(self.ws, uri, message)


    def _log(self, id):
        atomic_write(self.ws.logs / f"{id}.log", traceback.format_exc(limit=10).encode()[:8192])

    def _run(self, doc, flag, source, catalog=None):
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
            if source.is_relative_to(self.ws.imports):
                base = self.ws.imports
            paths = []
            discovered = walk(source) if catalog is None else (source/name for name in sorted(catalog))
            for path in discovered:
                check()
                paths.append(path)
                if len(paths) % 500 == 0:
                    progress("discover", len(paths), 1)
            if not paths:
                raise Fault("未发现可登记的本地文件")
            doc["files"] = len(paths)
            sizes = {}
            for path in paths:
                check()
                sizes[path] = path.lstat().st_size
            total_bytes = sum(sizes.values())
            doc.update(bytes=total_bytes, processed_bytes=0)
            finish("discover")
            count = self.settings.current()["workers"]
            nodes = []
            with ThreadPoolExecutor(max_workers=count, thread_name_prefix="case-worker") as pool:
                progress("fingerprint", 0, 2, True)
                dirty = True
                progress_lock = threading.Lock()

                def on_bytes(amount, done=None):
                    with progress_lock:
                        doc["processed_bytes"] += amount
                        if done is not None:
                            doc["done"] = done
                        ratio = (doc["processed_bytes"]/total_bytes if total_bytes else doc["done"]/len(paths))
                        progress("fingerprint", doc["done"], 2+min(46, int(46*ratio)))

                def register(p):
                    if catalog is not None or sizes[p] >= BLOCK_PROGRESS:
                        expected = catalog[p.relative_to(source).as_posix()] if catalog is not None else None
                        return self._fingerprint(p, base, check, expected, on_bytes if sizes[p] >= BLOCK_PROGRESS else None)
                    return self._fingerprint(p, base, check)
                for node in bounded_map(pool, count, register, paths, check):
                    nodes.append(node)
                    on_bytes(node["size"] if sizes[Path(node["path"])] < BLOCK_PROGRESS else 0, len(nodes))
                if doc["processed_bytes"] != total_bytes:
                    raise Fault("导入期间检材大小发生变化，请核对后重试")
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
            # Retirement can invalidate the old run even when an unsupported
            # replacement produced no mobile publication callback.
            if self.ws.get("mobile_meta", "state_version"):
                invalidate_stale_questions(self.ws)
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
            for path in walk(self.ws.imports, incoming=True):
                if path.suffix.lower() in (".part", ".tmp", ".crdownload", ".swp", ".swx"):
                    continue
                if (path.name.startswith(".") and path.name not in (".bash_history", ".zsh_history", ".ash_history")
                        and not re.fullmatch(r"\.env(?:\.[\w-]+)*", path.name, re.IGNORECASE)):
                    continue
                try:
                    status = path.lstat()
                except FileNotFoundError:
                    continue  # An external tool may atomically rename a temporary file at any time.
                if status.st_nlink != 1:
                    continue
                stamp = fingerprint(status)
                name = path.relative_to(self.ws.imports).as_posix()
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
