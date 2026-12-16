"""Unpublished comparison windows. The original main DB and WAL are always verified again."""
from __future__ import annotations

import hashlib
import json

from ..protocol import Fault, encode
from ..workspace import key, now
from . import validity


class ReplayCursor:
    def __init__(self, batch):
        self.batch, self.ws, self.slot = batch,batch.ws,batch.slot
        self.uri = batch.node["uri"]
        self.saved = self.ws.get("wal_cursor",self.slot,{})
        self.resumed = None

    def _guard(self):
        self.batch.check()
        validity.check_generation(self.ws,self.uri,self.batch.generation)
        self.ws.resolve(self.uri)
        if self.ws.get("wal_cursor",self.slot,{}) != self.saved:
            raise Fault("WAL 比较窗口已被其他任务更新")

    def _persist(self, rows, receipt=None):
        with self.ws.transaction():
            self._guard()
            self.ws.db.executemany("INSERT OR REPLACE INTO wal_replay_stage VALUES(?,?,?,?)",rows)
            if receipt is not None:
                self.ws.put("wal_cursor",self.slot,receipt)
                self.ws.put("wal_head",self.uri,dict(slot=self.slot,generation=self.batch.generation))
                if receipt["windows"]==1 or receipt["windows"]%32==0:
                    self.ws.emit("PIPELINE_PROGRESS",dict(stage="wal",uri=self.uri,through=receipt["through"],
                                                          total=receipt["total"],events=receipt["events"]))
            self.batch.check()

    def save(self, history, first, total):
        # A partial table may be interrupted in the middle of a cursor. Restore
        # only from a complete anchor. Earlier partial snapshots stay in the journal.
        if history.last["partial"]:
            return
        receipt = dict(first=first,total=total,through=history.last["commit_index"],partial=history.partial,
                       resumed=self.resumed,source_uri=self.uri,updated=now())
        rows = []
        size = 0

        def append(section,seq,body):
            nonlocal size
            rows.append((self.slot,section,seq,body))
            size += len(body)
            if len(rows) >= 512 or size >= 4*1024**2:
                self._persist(rows)
                rows.clear()
                size = 0

        for series in history.journals():
            section = series.section
            for seq,body in series.blocks(self.saved.get(section,0)):
                self.batch.check()
                append(section,seq,body)
            receipt[section] = len(series)
            receipt[section+"_sha256"] = series.digest.hexdigest()
        # Store only runs of consecutive lines with the same first visible
        # commit. A separate bank leaves the previous anchor intact on cancellation.
        bank = "visible_b" if self.saved.get("bank")=="visible_a" else "visible_a"
        digest = hashlib.sha256()
        count = 0
        for state in history.visibility():
            body = encode(state)
            digest.update(body)
            append(bank,count,body)
            count += 1
        receipt.update(bank=bank,visible=count,visible_sha256=digest.hexdigest())
        self._persist(rows,receipt)
        self.saved = receipt

    def _read(self, section, count, expected):
        position,digest = 0,hashlib.sha256()
        while position < count:
            with self.ws.lock:
                self._guard()
                # Do not materialize a page of arbitrarily large change records.
                cursor = self.ws.db.execute("SELECT seq,body FROM wal_replay_stage WHERE slot=? AND section=? "
                              "AND seq>=? AND seq<? ORDER BY seq LIMIT 512",(self.slot,section,position,count))
                size,rows = 0,[]
                for seq,body in cursor:
                    rows.append((seq,body))
                    size += len(body)
                    if size>=4*1024**2:
                        break
                cursor.close()
            if not rows:
                raise Fault("WAL 断点缺少已确认分段")
            for seq,body in rows:
                self.batch.check()
                if seq != position:
                    raise Fault("WAL 断点序号不连续")
                digest.update(body)
                position += 1
                yield json.loads(body)
        if digest.hexdigest()!=expected:
            raise Fault("WAL 断点摘要不匹配，拒绝合并")

    def restore(self, history, group, first, total):
        try:
            return self._restore(history,group,first,total)
        except (Fault,KeyError,UnicodeError,ValueError,IndexError,TypeError,AttributeError) as error:
            if not self.saved:
                raise
            with self.ws.transaction():
                self._guard()
                rejected = "invalid-"+key()
                self.ws.db.execute("UPDATE wal_replay_stage SET slot=? WHERE slot=?",(rejected,self.slot))
                reason = str(error) if isinstance(error,Fault) else "WAL 断点结构无法验证"
                self.ws.put("wal_rejected",rejected,dict(previous=self.saved,source_uri=self.uri,
                                                        slot=self.slot,reason=reason,updated=now()))
                self.ws.delete("wal_cursor",self.slot)
                if self.ws.get("wal_head",self.uri,{}).get("slot")==self.slot:
                    self.ws.delete("wal_head",self.uri)
            raise Fault(reason+"，断点已隔离，重试将重新比较") from error

    def _restore(self, history, group, first, total):
        saved = self.saved
        if not saved:
            return first
        if (saved["source_uri"]!=self.uri or saved["first"]!=first or saved["total"]!=total
                or not first<=saved["through"]<=total):
            raise Fault("WAL 断点与当前来源边界不一致")
        for series in history.journals():
            key = series.section
            for row in self._read(key,saved[key],saved[key+"_sha256"]):
                series.append(row,missing=row.get("event")=="deleted_in_later_commit")
        last = saved["through"]
        if history.windows[-1]["end"]!=last or history._snapshots[-1]["commit_index"]!=last:
            raise Fault("WAL 断点结束位置不一致")
        group.advance(last)
        with group.connection() as db:
            history.restore(db,self._read(saved["bank"],saved["visible"],saved["visible_sha256"]))
        history.partial = saved["partial"]
        self.resumed = last
        return last+1

    def released(self):
        """Called only in the transaction that activated every retained event."""
        if self.saved:
            self.ws.db.execute("DELETE FROM wal_replay_stage WHERE slot=?",(self.slot,))
            self.ws.delete("wal_cursor",self.slot)
        if self.ws.get("wal_head",self.uri,{}).get("slot")==self.slot:
            self.ws.delete("wal_head",self.uri)
