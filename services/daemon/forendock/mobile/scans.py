"""Active SQLite recovery with durable, transactionally checkpointed page and commit units."""
from __future__ import annotations

import hashlib
from collections import Counter

from ..dependencies import check_rollback_journal, check_sqlite_inputs, sqlite_companions, wal_companion
from ..native.database import check_sidecars
from ..protocol import Fault, encode
from ..resumable import Resumable
from ..workspace import key, now
from .page_scan import HISTORY, TIERS, units
from .paging import indexed_page
from .recovery import STATES
from .sqlite_wal import sqlite_group

REVISION = "active-recovery-v2"


class _Stop(Exception):
    pass


def _inputs(ws, uri):
    node = ws.node(uri)
    if node["kind"] != "sqlite":
        raise Fault("请选择案件内已登记的 SQLite 原库")
    sides = sqlite_companions(ws, node)
    check_sqlite_inputs(ws, node, sides)
    wal = wal_companion(node, sides)
    path = ws.resolve(uri)
    (check_rollback_journal if wal else check_sidecars)(path)
    for side in sides:
        ws.resolve(side["uri"])
    refs = [{k: n[k] for k in ("uri", "sha256", "stamp")} for n in [node, *sorted(sides, key=lambda s: s["uri"])]]
    return dict(inputs=refs, wal_uri=wal["uri"] if wal else None, wal_sha=wal["sha256"] if wal else None)


def _scope(table, first_page, last_page, tiers, from_commit, to_commit):
    historical = from_commit is not None or to_commit is not None
    if tiers is None:
        tiers = [HISTORY] if historical else sorted(TIERS)
    if not tiers or set(tiers)-TIERS or historical and HISTORY not in tiers:
        raise Fault("请选择有效的扫描类型，提交区间只适用于 WAL 历史")
    if first_page < 1 or first_page > 0xfffffffe or last_page is not None and not first_page <= last_page <= 0xfffffffe:
        raise Fault("页码范围无效")
    if from_commit == 0 or to_commit is not None and to_commit < (from_commit or 1):
        raise Fault("提交范围从第 1 次变更起，两端均包含")
    if table == "":
        raise Fault("表名不能为空")
    return dict(table=table, first_page=first_page, last_page=last_page,
                tiers=sorted(set(tiers)), from_commit=from_commit or 1, to_commit=to_commit)


class RecoveryJobs(Resumable):
    topic = "scan_spec"

    def __init__(self, engine):
        super().__init__(engine)
        with self.ws.transaction():
            self.ws.db.execute("""CREATE TABLE IF NOT EXISTS recovery_results (
                job TEXT NOT NULL, seq INTEGER NOT NULL, section TEXT NOT NULL, tier TEXT,
                state TEXT, cell TEXT, body TEXT NOT NULL, PRIMARY KEY (job,seq)) WITHOUT ROWID""")
            self.ws.db.execute("CREATE INDEX IF NOT EXISTS recovery_section ON recovery_results(job,section,seq)")
            self.ws.db.execute("CREATE INDEX IF NOT EXISTS recovery_cell ON recovery_results(job,cell) WHERE cell IS NOT NULL")

    def _valid(self, spec, *, read=False):
        versions = {REVISION,"active-recovery-v1"} if read else {REVISION}
        if spec["version"] not in versions or spec["case"] != self.ws.identity:
            raise Fault("案件或扫描器已改变，需重新扫描")
        if _inputs(self.ws, spec["inputs"][0]["uri"])["inputs"] != spec["inputs"]:
            raise Fault("数据库或伴随件已改变，请重扫")

    def repeat(self, id):
        spec = self.ws.require(self.topic,id)
        options = spec["scope"].copy()
        if HISTORY not in options["tiers"]:
            options.pop("from_commit")
        return self.start(spec["inputs"][0]["uri"],**options,force=True,retry_of=id)

    def start(self, uri, table=None, first_page=1, last_page=None, tiers=None,
              from_commit=None, to_commit=None, wait=False, force=False, retry_of=None):
        scope = _scope(table, first_page, last_page, tiers, from_commit, to_commit)
        spec = dict(case=self.ws.identity, version=REVISION, scope=scope, **_inputs(self.ws, uri))
        signature = hashlib.sha256(encode(spec)).hexdigest()
        with self.engine.lock:
            previous = self.ws.get("scan_key", signature)
            if previous and (not force or previous in self.engine.cancel_flags):
                return self.engine.get(previous)
            id = key()
            doc = dict(id=id, uri=uri, name=self.ws.node(uri)["name"][:128], created=now(), state="QUEUED",
                       stage="recovery", origin="recovery", progress=0, cached=0, files=len(spec["inputs"]),
                       done=0, warnings=0, stages={}, counts={}, candidates=0, inspected=0, skipped=0,
                       filtered=0, distinct_cells=0, partial=False, verified=False, sequence=0, attempts=1)
            if retry_of:
                doc["retry_of"] = retry_of
            with self.ws.transaction():
                self.ws.put("scan_spec", id, spec)
                self.ws.put("scan_key", signature, id)
                future = self._submit(doc)
        return self._reply(id, wait, future)

    def _save(self, doc, section, coverage, rows, check):
        db = self.ws.db
        seq, counts, distinct = doc["sequence"], Counter(doc["counts"]), doc["distinct_cells"]
        total = coverage.get("units", doc.get("units"))
        continuation = coverage.pop("continuation",None)
        segment = doc["done"]+1
        done = doc["done"] if continuation else segment
        coverage.update(segment=segment)
        coverage.setdefault("returned",len(rows))
        with self.ws.transaction():
            for row in rows:
                check()
                cell = row.get("cell_digest")
                if cell:
                    row["duplicate_occurrence"] = db.execute(
                        "SELECT 1 FROM recovery_results WHERE job=? AND cell=? LIMIT 1",
                        (doc["id"], cell)).fetchone() is not None
                    distinct += int(not row["duplicate_occurrence"])
                counts[row["evidence_state"]] += 1
                db.execute("INSERT INTO recovery_results VALUES(?,?,?,?,?,?,?)",
                           (doc["id"], seq, "candidates", row["tier"], row["evidence_state"], cell,
                            encode(dict(row, segment=segment)).decode()))
                seq += 1
            if not continuation:
                db.execute("INSERT INTO recovery_results VALUES(?,?,?,NULL,NULL,NULL,?)",
                           (doc["id"],seq,section,encode(coverage).decode()))
                seq += 1
            check()
            update = dict(sequence=seq,units=total,done=done,progress=min(99,done*100//total),
                          continuation=continuation,
                          warnings=doc["warnings"]+int(bool(coverage.get("partial"))),
                          partial=doc["partial"] or bool(coverage.get("partial")),
                          skipped=doc["skipped"]+int(bool(coverage.get("skipped"))),
                          inspected=doc["inspected"]+coverage.get("inspected", 0),
                          filtered=doc["filtered"]+coverage.get("filtered", 0),
                          candidates=doc["candidates"]+len(rows), distinct_cells=distinct, counts=dict(counts))
            previous = doc["progress"]
            if previous != update["progress"] or done == 1 or done % 256 == 0:
                self.engine._update(dict(doc), **update)
            else:
                self.ws.put("job", doc["id"], dict(doc, **update, updated=now()))
        doc.update(update)

    def _worker(self, doc, flag):
        engine, ws, id = self.engine, self.ws, doc["id"]

        def check():
            if flag.is_set() or engine.shutdown.is_set() or id in self.pausing:
                raise _Stop

        outcome = dict(state="SUCCEEDED", progress=100, verified=True)
        try:
            spec = ws.require("scan_spec", id)
            check()
            self._valid(spec)
            engine._update(doc, state="RUNNING", started=now())
            wal = ws.resolve(spec["wal_uri"]) if spec["wal_uri"] else None
            expected = spec["inputs"][0]["sha256"], spec["wal_sha"]
            with sqlite_group(ws.resolve(doc["uri"]), wal, expected=expected, check=check) as group:
                for section, coverage, rows in units(group, spec, doc["done"], doc.get("continuation")):
                    check()
                    self._save(doc, section, coverage, rows, check)
            if doc["done"] != doc.get("units"):
                raise Fault("扫描范围与上次断点不一致")
            self._valid(spec)
        except _Stop:
            outcome = {}
        except Exception as exc:
            engine._log(id)
            outcome = dict(state="FAILED", error=str(exc)[:250] if isinstance(exc, Fault)
                           else "恢复扫描中断，已保留完整分段，请核对案件日志")
        finally:
            with engine.lock:
                if outcome.get("state") != "FAILED":
                    if flag.is_set() or engine.shutdown.is_set():
                        outcome = dict(state="CANCELLED")
                    elif id in self.pausing:
                        outcome = dict(state="PAUSED")
                self.pausing.discard(id)
                engine.cancel_flags.pop(id, None)
                engine._update(doc, **outcome)
            ws.emit("PIPELINE_DONE", {"id": id, "state": doc["state"]})

    def results(self, id, section="candidates", tier=None, state=None, cursor=0):
        if section not in ("coverage", "candidates", "boundaries", "scope"):
            raise Fault("恢复结果分区无效")
        if (tier and tier not in TIERS or state and state not in STATES
                or section != "candidates" and (tier or state)):
            raise Fault("恢复条件无效")
        spec = self.ws.require("scan_spec", id)
        self._valid(spec,read=True)
        with self.ws.lock:
            doc = self.ws.require("job", id)
            filters, params = ["job=?", "section=?"], [id, section]
            for k, value in (("tier", tier), ("state", state)):
                if value is not None:
                    filters.append(k+"=?")
                    params.append(value)
            sql = " FROM recovery_results WHERE " + " AND ".join(filters)

            def rows(seq):
                if section == "scope":
                    if seq == 0:
                        yield 0, encode(spec).decode()
                    return
                yield from self.ws.db.execute("SELECT seq,body"+sql+" AND seq>=? ORDER BY seq LIMIT 51", [*params, seq])

            total = (1 if section == "scope" else doc["candidates"] if section == "candidates" and not tier and not state
                     else self.ws.db.execute("SELECT count(*)"+sql, params).fetchone()[0])
            return indexed_page("主动恢复扫描", rows, cursor, job_state=doc["state"], verified=doc["verified"], revision=spec["version"],
                                total=total, total_known=doc["verified"] and not doc["partial"],
                                partial=not doc["verified"] or doc["partial"])
