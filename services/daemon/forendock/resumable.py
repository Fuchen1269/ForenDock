"""Shared queue contract for pausable, case-scoped analysis jobs."""
from __future__ import annotations

import threading
import time

from .protocol import Fault, result


class Resumable:
    topic: str

    def __init__(self, engine):
        self.engine, self.ws = engine, engine.ws
        self.pausing = set()

    def _progress(self, doc):
        """Only mark stages that actually ran in this attempt, including final validation."""
        tick = time.monotonic_ns()
        stage = None
        doc["stages"] = {}

        def update(**changes):
            nonlocal tick, stage
            current = changes.get("stage", stage)
            if current != stage or changes.get("state") == "SUCCEEDED":
                end = time.monotonic_ns()
                if stage is not None:
                    doc["stages"][stage] = (end - tick) // 1000 / 1000
                stage, tick = current, end
            self.engine._update(doc, **changes)
        return update

    def _submit(self, doc):
        engine = self.engine
        if engine.shutdown.is_set() or len(engine.cancel_flags) >= 128:
            raise Fault("处理队列暂不可用")
        flag = engine.cancel_flags[doc["id"]] = threading.Event()
        doc.pop("ended", None)
        doc.pop("error", None)
        try:
            engine._update(doc, state="QUEUED")
            return engine.scheduler.submit(self._worker, doc, flag)
        except BaseException:
            engine.cancel_flags.pop(doc["id"], None)
            raise

    def _reply(self, id, wait, future):
        if wait and future is not None:
            try:
                future.result(timeout=20)
            except TimeoutError:
                pass  # The same job id continues in the case queue.
        return self.engine.get(id)

    def pause(self, id):
        with self.engine.lock:
            self.ws.require(self.topic, id)
            if id not in self.engine.cancel_flags:
                raise Fault("任务未运行")
            self.pausing.add(id)
        return result("已请求暂停，保留上次完整断点", {"id": id})

    def resume(self, id, wait=False):
        with self.engine.lock:
            spec = self.ws.require(self.topic, id)
            doc = self.ws.require("job", id)
            if id in self.engine.cancel_flags or doc["state"] not in ("FAILED", "PAUSED", "CANCELLED"):
                raise Fault("只可继续已中断的任务")
            self._valid(spec)
            doc["attempts"] += 1
            future = self._submit(doc)
        return self._reply(id, wait, future)
