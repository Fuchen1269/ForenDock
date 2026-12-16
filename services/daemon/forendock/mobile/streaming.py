"""Durable parser segments. Rows without a mobile_runs activation record are never queryable."""
from __future__ import annotations

import hashlib
from collections import Counter

from ..protocol import Fault, encode
from ..workspace import now
from . import validity
from .observations import Batch
from .paging import indexed_page
from .store import DETAILS, MobileStore

CHUNK_SIZE = 512
CHUNK_BYTES = 4*1024**2
PARTS = ("observations", *DETAILS)


class StreamBatch(Batch):
    """Bound the pending working set. Complex parsers can replay and verify earlier complete segments."""
    def __init__(self, ctx):
        super().__init__(ctx.node, ctx.files, ctx.check)
        self.ws = ctx.ws
        self.generation = ctx.generation
        self.slot = hashlib.sha256(encode(["mobile-blocks-1", ctx.parse_key])).hexdigest()[:24]
        self.store = None
        self.blocks = self.resumed = self.reserved = 0
        self.counts, self.families, self.events, self.queues = (Counter() for _ in range(4))
        self.semantic_partial = False
        self.saved = self.ws.get("parse_cursor", self.slot)
        self.resume_table = None
        self.state = None
        self.cursor = {}
        self.first_rows = []

    @property
    def ordinal(self):
        return self.counts["observations"]+len(self.observations)

    def _adopt(self, saved):
        self.blocks = self.resumed = saved["segments"]
        self.counts.update(saved["counts"])
        self.families.update(saved["families"])
        self.events.update(saved["events"])
        self.queues.update(saved["queues"])
        self.semantic_partial = saved["semantic_partial"]
        self.cursor = saved["cursor"]

    def resume(self, table, state):
        """Seek for parsers with explicitly resumable state. Never skip identity or join building."""
        self.resume_table, self.state = table, state
        saved = self.saved
        if (saved and saved.get("cursor",{}).get("table")==table and saved.get("parser") is not None
                and self.reserved == saved["reserved"]):
            self._adopt(saved)
            state.restore(saved["parser"])

    def position(self, name):
        return self.cursor if name == self.resume_table else {}

    def step(self, cursor):
        self.cursor = cursor
        if len(self.observations) >= CHUNK_SIZE or self._remaining < 64*1024**2-CHUNK_BYTES:
            self.flush()

    def add(self, *args, **kwargs):
        if len(self.observations) >= CHUNK_SIZE*2 or self._remaining < 32*1024**2 or self._entries < 100_000:
            # A single physical row may expand to many children. A mid-row checkpoint
            # requires replay of the parent and must never be used as a seek position.
            self.flush(replay=True)
        return super().add(*args, **kwargs)

    def flush(self, replay=False):
        if not any(getattr(self, name) for name in PARTS):
            return
        self.check()
        if self.store is None:
            self.store = MobileStore(self.ws)
        offset = self.counts["observations"]
        if self.context["app_family"] == "ios_backup" and len(self.first_rows) < 3:
            self.first_rows.extend(self.observations[:3-len(self.first_rows)])
        self.families.update(r["app_family"] for r in self.observations)
        self.events.update(r["event_type"] for r in self.observations)
        self.queues.update(r["queue"] for r in self.unknowns)
        self.semantic_partial |= bool(self.unknowns) or any(
            r.get("record_status") in {"partial","unparsed","conflict"} for r in self.observations)
        digest = hashlib.sha256()
        for name in PARTS:
            rows = getattr(self,name)
            self.counts[name] += len(rows)
            digest.update(encode(rows))
        self.blocks += 1
        meta = dict(cursor=self.cursor, number=self.blocks, sha256=digest.hexdigest(), start=offset,
                    through=self.counts["observations"], bytes=64*1024**2-self._remaining)
        saved = dict(slot=self.slot, source_uri=self.node["uri"], segments=self.blocks, counts=dict(self.counts),
                     cursor=self.cursor, families=dict(self.families), queues=dict(self.queues), events=dict(self.events),
                     reserved=self.reserved, semantic_partial=self.semantic_partial, updated=now(), resumed=self.resumed,
                     parser=self.state.summary() if self.state is not None and not replay else None)
        with self.ws.transaction():
            self.check()
            validity.check_generation(self.ws,self.node["uri"],self.generation)
            self.ws.resolve(self.node["uri"])
            db = self.ws.db
            old = db.execute("SELECT digest FROM parse_segments WHERE slot=? AND number=?",
                             (self.slot,self.blocks)).fetchone()
            if old:
                if old[0] != meta["sha256"]:
                    raise Fault("已保存分段的内容与当前重放不同，拒绝混合结果")
            else:
                if self.ws.get("parse_cursor",self.slot,{}).get("segments",0) != self.blocks-1:
                    raise Fault("解析断点顺序不连续")
                details = [getattr(self,n) for n in DETAILS]
                self.store._stage(self.slot,self.observations,details,self.check,start=self.reserved+offset)
                db.execute("INSERT INTO parse_segments VALUES(?,?,?,?)",
                           (self.slot,self.blocks,meta["sha256"],encode(meta).decode()))
                self.ws.put("parse_cursor",self.slot,saved)
                self.ws.put("parse_head",self.node["uri"],dict(slot=self.slot, generation=self.generation))
                if self.blocks == 1 or self.blocks % 8 == 0:
                    self.ws.emit("PIPELINE_PROGRESS",dict(stage="parse",uri=self.node["uri"],segments=self.blocks,
                                                          observations=self.counts["observations"],resumed=self.resumed))
            self.check()
        for name in PARTS:
            getattr(self,name).clear()
        self._remaining = 64*1024**2
        self._entries = 200_000

    def stage_history(self, result, rows):
        """Archive events after the app projection, retaining the app-only coverage counters."""
        count = 0
        for item in rows:
            self.check()
            size = len(encode(item))
            if self.observations and (len(self.observations)>=CHUNK_SIZE or
                    64*1024**2-self._remaining+size > CHUNK_BYTES):
                self.flush(replay=True)
            count += 1
            self.cursor = dict(phase="history",event=count,commit_index=item.get("commit_index"))
            self._put(self.observations,item)
        self.flush(replay=True)
        if self.blocks:
            result.update(prepared=dict(slot=self.slot,counts=dict(self.counts),segments=self.blocks,
                                        reserved=self.reserved))
            result["summary"].update(segments=self.blocks,history_observations=count)
        return result

    def result(self):
        if not self.blocks:
            return super().result()
        self.flush()
        if len(self.families) == 1:
            self.context["app_family"] = next(iter(self.families))
        summary = dict(self.summary, families=dict(self.families), observation_count=self.ordinal,
                       events=dict(self.events),queues=dict(self.queues),segments=self.blocks,resumed_segments=self.resumed)
        if self.semantic_partial:
            summary["semantic_partial"] = True
        return dict(prepared=dict(slot=self.slot,counts=dict(self.counts),segments=self.blocks,
                                  reserved=self.reserved),summary=summary,context=self.context)


def progress(ws, uri, cursor=0):
    with ws.lock:
        ws.resolve(uri)
        head = ws.get("parse_head",uri)
        current = validity.generation(ws,uri)
        replay = ws.get("wal_head",uri)
        details = {}
        if replay:
            anchor = ws.require("wal_cursor",replay["slot"])
            details = dict(wal_through=anchor["through"],wal_first=anchor["first"],wal_total=anchor["total"],
                           wal_events=anchor["events"],wal_windows=anchor["windows"],wal_resumed=anchor["resumed"])
            if not head or head["slot"]!=replay["slot"]:
                status = "STALE" if replay["generation"]!=current else "STAGED"
                return indexed_page("WAL 比较尚未发布",lambda _:iter(()),cursor,status=status,segments=0,
                                    observations=0,updated=anchor["updated"],**details)
        if not head:
            return indexed_page("本来源暂无分段记录", lambda _: iter(()), cursor, status="NO_SEGMENTS",segments=0)
        slot = head["slot"]
        doc = ws.require("parse_cursor",slot)
        active = ws.db.execute("SELECT active FROM mobile_runs WHERE run_id=? AND source_uri=?", (slot,uri)).fetchone()
        status = ("PUBLISHED" if active and active[0] else "STALE" if active or
                  current != head["generation"] else "STAGED")

        def rows(seq):
            yield from ws.db.execute("SELECT number,body FROM parse_segments WHERE slot=? AND number>=? "
                                     "ORDER BY number LIMIT 51",(slot,seq))

        return indexed_page("解析断点与分段校验值",rows,cursor,status=status,segments=doc["segments"],
                            observations=doc["counts"]["observations"],resumed=doc["resumed"],updated=doc["updated"],**details)
