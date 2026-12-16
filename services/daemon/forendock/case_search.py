"""Cross-layer, case-local search. A result is an occurrence, not a fused assertion."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import ExitStack

from .mobile import matches, validity
from .mobile.json_ranges import NestedPositions
from .native.members import verified_stream
from .mobile.history import _catalog, records
from .mobile.page_scan import HISTORY
from .mobile.paging import indexed_page
from .mobile.reconcile import timestamp
from .protocol import Fault, encode
from .resumable import Resumable
from .search_match import Matcher
from .sqlite_match import match_value
from .sqlite_view import view
from .text_search import TextHits
from .workspace import key, now

VERSION = "case-find-8"


class _Stopped(Exception):
    pass


def _sources(ws, uri):
    if uri:
        ws.resolve(uri)
    sql = "SELECT uri,stamp,sha256,relative FROM nodes WHERE is_current=1"
    with ws.lock:
        return [dict(r) for r in ws.db.execute(sql+" AND (? IS NULL OR uri=?) ORDER BY rowid",(uri,uri))]


def _revision(ws):
    jobs = [r[0] for r in ws.db.execute("""SELECT id FROM docs WHERE topic='job'
            AND json_extract(body,'$.origin')='recovery' AND json_extract(body,'$.verified')=1 ORDER BY seq""")]
    return [VERSION, ws.identity, ws.get("coverage_meta","version",0), ws.get("search_meta","entities",0),
            ws.get("mobile_meta","state_version",0), ws.get("media_meta","revision",0), jobs]


def _chunks(ws, sql, args, check):
    """Do not keep a connection cursor or the case lock across a pause."""
    after = -1
    while True:
        check()
        with ws.lock:
            batch, size = [], 0
            for row in ws.db.execute(sql, (*args,after)):
                batch.append(row)
                size += len(row[-1])
                if size >= 1024**2 or len(batch)>=256:
                    break
        if not batch:
            return
        for row in batch:
            check()
            yield row
        after = batch[-1][0]


class FileSearch:
    def __init__(self, engine, node, matcher, check):
        self.engine, self.ws, self.m, self.check = engine, engine.ws, matcher, check
        self.node, self.uri = node, node["uri"]
        self.ref = dict(uri=self.uri, relative=node["relative"], sha256=node["sha256"])
        self.read = Counter()
        self.warnings = []

    def rows(self):
        m = self.m
        if m.accepts("files"):
            self.read["files"] += 1
            yield from m.fields({k:self.node[k] for k in ("name","relative","sha256","kind","size")},self.ref,"files")
        analysis = self.ws.get("analysis",self.uri,{})
        if analysis.get("stale_reason"):
            self.warnings.append(dict(reason=analysis["stale_reason"]))
        elif m.accepts("entities") or m.accepts("text"):
            yield from self.entities()
        if any(m.accepts(k) for k in ("messages","history","residual","attachments")):
            yield from self.mobile()
        if m.accepts("media") and "media" in self.engine.resumable:
            yield from self.media()
        if self.node["kind"]=="sqlite":
            if m.accepts("database"):
                yield from self.database()
            if m.accepts("history") or m.accepts("residual"):
                yield from self.recovery()

    def entities(self):
        m = self.m
        text = TextHits(m)
        query = "SELECT rowid,id,body FROM entities WHERE uri=? AND rowid>? ORDER BY rowid"
        for _,ident,body in _chunks(self.ws,query,(self.uri,),self.check):
            fact = json.loads(body)
            data = fact["data"]
            ref = dict(self.ref, entity=ident, kind=fact["type"], offset=fact["offset"], line=fact.get("line"))
            if fact["type"]=="source_text":
                if not m.accepts("text"):
                    continue
                self.read["text"] += 1
                if data.get("partial"):
                    self.warnings.append(dict(entity=ident, reason="文本块编码不完整"))
                yield from text.block(ref, data)
            elif m.accepts("entities"):
                self.read["entities"] += 1
                times = []
                if m.period:
                    with self.ws.lock:
                        times = [sec*10**9+nano for sec,nano in self.ws.db.execute(
                            "SELECT sec,nano FROM clock_events WHERE entity=?",(ident,))]
                yield from m.fields(data,ref,"entities",*times)

    def media(self):
        from .audiovisual.records import BY_TARGET, REVIEW
        sql = """SELECT u.rowid,u.id,u.state,u.version,r.body,u.body""" + BY_TARGET + REVIEW + """
                 WHERE u.target=? AND u.rowid>? AND u.kind='caption' ORDER BY u.rowid"""
        seen=set()
        pending=0
        for _,uid,state,version,review,body in _chunks(self.ws,sql,(self.uri,),self.check):
            unit=json.loads(body)
            if unit["batch"] not in seen:
                self.ws.resolve(unit["source"])
                self.ws.resolve(unit["output_uri"])
                seen.add(unit["batch"])
            self.read["media"]+=1
            location=unit["location"]
            ref=dict(self.ref,kind="caption",media_id=uid,version=version,state=state,origin=unit["origin"],
                     engine=unit["engine"],source=unit["source"],output_uri=unit["output_uri"],
                     offset=location.get("offset",0),location=location)
            judgement=json.loads(review) if review else {}
            original=dict(text=unit["text"],review=judgement)
            if "tokens" in unit:
                original["tokens"]=unit["tokens"]
            if state=="UNREVIEWED":
                pending+=1
            if self.m.field=="reviewed_text":
                if state not in ("CONFIRMED","CORRECTED"):
                    continue
                value=judgement["correction"] if state=="CORRECTED" else unit["text"]
                original={"reviewed_text":value}
            # Clip start and end are relative positions. Never treat them as epoch timestamps.
            yield from self.m.fields(original,ref,"media")
        if pending:
            self.warnings.append(dict(reason="媒体识读有待复核项",unreviewed=pending))
        if self.m.scope=="media" and not self.read["media"] and self.node["kind"] in ("png","jpeg","bmp","gif","wav","tiff"):
            self.warnings.append(dict(reason="未找到可定位的媒体识读，核对当前文件或选择本机引擎"))

    def mobile(self):
        m = self.m
        problem = self.ws.get("mobile_problem",self.uri)
        if problem:
            self.warnings.append(dict(reason=problem["reason"]))
        with self.ws.lock:
            run = self.ws.db.execute("""SELECT run_id,json_extract(body,'$.context'),
                    json_extract(summary,'$.partial'),json_extract(summary,'$.semantic_partial')
                    FROM mobile_runs WHERE source_uri=? AND active=1""",(self.uri,)).fetchone()
        if not run:
            return
        run_id, context = run[0],json.loads(run[1])
        if run[2] or run[3]:
            self.warnings.append(dict(reason="来源仍有未解码区段或字段", run_id=run_id))
        if any(m.accepts(k) for k in ("messages","history","residual")):
            with ExitStack() as stack:
                yield from self._records(stack, run_id, context)
        if m.accepts("attachments"):
            sql = """SELECT a.rowid,a.obs_id,o.body,a.body FROM mobile_attachments a
                     LEFT JOIN mobile_observations o ON o.run_id=a.run_id AND o.obs_id=a.obs_id
                     WHERE a.run_id=? AND a.rowid>? ORDER BY a.rowid"""
            for _,obs_id,origin,body in _chunks(self.ws,sql,(run_id,),self.check):
                self.read["attachments"] += 1
                item = json.loads(body)
                source = json.loads(origin) if origin else {}
                loc = source.get("locator",{})
                ref = dict(self.ref,run_id=run_id,obs_id=obs_id,mapped_uri=item.get("mapped_uri"),locator=loc,
                           table=loc.get("table"))
                yield from m.fields(item,ref,"attachments",timestamp(source.get("sent_ts"),source.get("sent_ns",0)))


    def _records(self, stack, run_id, context):
        m = self.m
        source = None
        sql = "SELECT rowid,obs_id,body FROM mobile_observations WHERE run_id=? AND rowid>? ORDER BY rowid"
        for _,obs_id,body in _chunks(self.ws,sql,(run_id,),self.check):
            item = json.loads(body)
            kind = item.get("source_kind")
            layer = ("residual" if kind=="page_residual" else "history" if kind=="wal_history" or
                     item.get("version_tag","current")!="current" else "messages")
            if not m.accepts(layer):
                continue
            self.read[layer] += 1
            loc = item.get("locator",{})
            ref = dict(self.ref,run_id=run_id,obs_id=obs_id,locator=loc,kind=kind,
                       state=item.get("evidence_state"),table=loc.get("table") or item.get("table"),
                       version_tag=item.get("version_tag"))
            if m.mode=="user_id" and context.get("account_id"):
                item["account_id"] = context["account_id"]
            when = timestamp(item.get("sent_ts"), item.get("sent_ns",0)) if m.period else None
            positions = None
            for hit in m.fields(item,ref,layer,when):
                path = hit["path"]
                if path:
                    if positions is None and ({"json_pointer","logical_row","sheet","table_index","block_index","attribute"} & loc.keys()):
                        with self.ws.lock:
                            positions = matches.field_positions(self.ws.db, run_id, obs_id)
                    point = matches.where(item, path, positions or {}, hit["match"])
                    if (point.get("coordinates")=="json_container" and "container_pointer" in point
                            and not point.get("deferred") and path[0]=="raw_fields"):
                        if source is None:
                            stream = stack.enter_context(verified_stream(self.ws, self.node, self.check))
                            source = NestedPositions(stream, self.check)
                        point = source.locate(point, path[2:], hit["match"], hit["value"])
                    hit["locator"] = point
                    if point.get("table"):
                        hit["table"] = point["table"]
                        hit["line"] = point.get("line")
                        snapshot = context.get("wal_snapshot") or {}
                        if layer=="messages":
                            hit["commit"] = point.get("row_commit", snapshot.get("commit_index",0))
                yield hit

    def database(self):
        m = self.m
        try:
            with view(self.ws,self.node,check=self.check) as (group, snapshot), group.connection() as db:
                catalog,complete = _catalog(db)
                if not complete:
                    self.warnings.append(dict(reason="SQLite 表目录未完整枚举"))
                ordinals={name:i for i,name in enumerate(sorted(catalog))} if complete else {}
                if m.table and m.table not in catalog:
                    self.warnings.append(dict(table=m.table,reason="指定表在此快照不可见"))
                for name,info in catalog.items():
                    self.check()
                    if m.table and m.table!=name:
                        continue
                    self.read["tables"] += 1
                    base = dict(self.ref,table=name,commit=snapshot["commit_index"],wal_uri=snapshot.get("wal_uri"))
                    if not m.field and not m.period and m.mode in {"literal","exact"} and m.match("table",name,False):
                        yield dict(base, layer="database", path=[], match="table",value=name)
                    source = records(db,name,info)
                    try:
                        while True:
                            self.check()
                            try:
                                row = next(source)
                            except StopIteration as done:
                                if done.value:
                                    self.warnings.append(dict(table=name,reason=done.value))
                                break
                            self.read["database"] += 1
                            when = timestamp(row.values.get(m.clock)) if m.clock else None
                            ref = dict(base,line=row.line,rowid=row.rowid,key=row.key)
                            deferred={k:v["sqlite_ref"] for k,v in row.values.items()
                                      if isinstance(v,dict) and "sqlite_ref" in v}
                            values={k:v for k,v in row.values.items() if k not in deferred and not
                                    (isinstance(v,dict) and "sqlite_error" in v)}
                            for hit in m.fields(values,ref,"database",when):
                                if hit["match"]=="key" and len(hit["path"])==1:
                                    continue
                                hit["column"] = hit["path"][0] if hit["path"] else None
                                yield hit
                            if not deferred or not m.in_time(when) or not (m.query or m.field):
                                continue
                            for column,entry in deferred.items():
                                if m.field and m.field!=column:
                                    continue
                                self.read["deferred_fields"]+=1
                                try:
                                    item=match_value(db,entry,row.rowid,row.line,m,self.check)
                                except (sqlite3.Error,UnicodeError,Fault) as exc:
                                    self.warnings.append(dict(table=name,line=row.line,column=column,reason=str(exc)))
                                    continue
                                if item:
                                    path=[column]
                                    if extra:=item.pop("path_suffix",None):
                                        path.append(extra)
                                    hit=dict(ref,layer="database",column=column,path=path,sqlite_ref=entry,
                                             value_is_context=True,match="value")
                                    if name in ordinals:
                                        hit["table_index"]=ordinals[name]
                                        hit["column_index"]=info["columns"].index(column)
                                    if m.period:
                                        hit["instants"]=[str(when)]
                                    yield dict(hit,**item)
                    except (sqlite3.Error,UnicodeError,Fault) as exc:
                        self.warnings.append(dict(table=name,reason=getattr(exc,"sqlite_errorname",str(exc))))
                    finally:
                        source.close()
                    if m.mode in {"literal","exact"} and not m.period:
                        for column in info.get("columns",[]):
                            if (not m.field or m.field==column) and m.match(column,column,True):
                                yield dict(base,layer="database",path=[column],column=column,match="column",value=column)
        except (Fault,sqlite3.Error,OSError) as exc:
            self.warnings.append(dict(reason=str(exc) if isinstance(exc,Fault) else "SQLite 快照不可读"))

    def recovery(self):
        with self.ws.lock:
            jobs = self.ws.db.execute("""SELECT id FROM docs WHERE topic='job' AND json_extract(body,'$.origin')='recovery'
                AND json_extract(body,'$.uri')=? AND json_extract(body,'$.verified')=1 ORDER BY seq""",(self.uri,)).fetchall()
        for ident, in jobs:
            try:
                self.engine.recovery._valid(self.ws.require("scan_spec",ident))
            except Fault as exc:
                self.warnings.append(dict(job_id=ident,reason=str(exc)))
                continue
            if self.ws.require("job",ident)["partial"]:
                self.warnings.append(dict(job_id=ident,reason="恢复扫描存在未读范围"))
            sql = "SELECT seq,tier,state,body FROM recovery_results WHERE job=? AND section='candidates' AND seq>? ORDER BY seq"
            for seq,tier,state,body in _chunks(self.ws,sql,(ident,),self.check):
                layer = "history" if tier==HISTORY else "residual"
                if not self.m.accepts(layer):
                    continue
                self.read["scan_"+layer] += 1
                item = json.loads(body)
                ref = dict(self.ref,scan=ident,seq=seq,state=state,table=item.get("table") or item.get("table_candidate"),
                           locator=item.get("locator",{}),tier=tier,offset=item.get("offset"))
                yield from self.m.fields(item,ref,layer)


class SearchJobs(Resumable):
    topic = "search_spec"

    def __init__(self, engine):
        super().__init__(engine)
        with self.ws.transaction():
            self.ws.db.execute("""CREATE TABLE IF NOT EXISTS search_results(
                job TEXT, unit INTEGER, seq INTEGER, section TEXT, body TEXT,
                PRIMARY KEY(job,section,seq)) WITHOUT ROWID""")

    def _valid(self, spec, *, physical=True):
        with self.ws.lock:
            if spec["revision"] != _revision(self.ws):
                raise Fault("来源、索引或研判版本已改变，请重新检索")
            if physical:
                for ref in spec["inputs"]:
                    self.ws.resolve(ref["uri"])

    def repeat(self, id):
        spec = self.ws.require(self.topic,id)
        return self.start(**spec["options"],force=True,retry_of=id)

    def start(self, query, mode="literal", scope="all", wait=False, force=False, retry_of=None, **kwargs):
        options = dict(query=query, mode=mode, scope=scope, **kwargs)
        Matcher(options)
        with self.engine.lock, self.ws.transaction():
            validity.reconcile_inputs(self.ws)
            inputs = _sources(self.ws,options.get("uri"))
            if not inputs:
                raise Fault("本案没有可检索的已登记检材")
            spec = dict(options=options, revision=_revision(self.ws), inputs=inputs)
            signature = hashlib.sha256(encode(spec)).hexdigest()
            existing = self.ws.get("search_key",signature)
            if existing and (not force or existing in self.engine.cancel_flags):
                self._valid(spec)
                return self.engine.get(existing)
            ident = key()
            doc = dict(id=ident, name="全案检索 · "+scope, created=now(), state="QUEUED", origin="search",
                       stage="search", progress=0, cached=0, files=len(inputs), done=0, warnings=0, stages={},
                       hits=0, inspected=0, partial=False, verified=False, attempts=1)
            if retry_of:
                doc["retry_of"] = retry_of
            self.ws.put(self.topic,ident,spec)
            self.ws.put("search_key",signature,ident)
            future = self._submit(doc)
        return self._reply(ident,wait,future)

    def _worker(self, doc, flag):
        engine,ws,ident = self.engine,self.ws,doc["id"]

        def check():
            if flag.is_set() or engine.shutdown.is_set() or ident in self.pausing:
                raise _Stopped

        outcome = dict(state="SUCCEEDED",verified=True,progress=100)
        try:
            spec = ws.require(self.topic,ident)
            self._valid(spec)
            match = Matcher(spec["options"])
            with ws.transaction():
                # A cancelled unit was never part of the verified prefix.
                ws.db.execute("DELETE FROM search_results WHERE job=? AND unit>=?",(ident,doc["done"]))
                engine._update(doc,state="RUNNING",started=now())
            for unit in range(doc["done"],len(spec["inputs"])):
                check()
                ref = spec["inputs"][unit]
                ws.resolve(ref["uri"])
                search = FileSearch(engine,ws.node(ref["uri"]),match,check)
                count = size = 0
                pending = []

                def flush():
                    with ws.transaction():
                        check()
                        ws.db.executemany("INSERT INTO search_results VALUES(?,?,?,?,?)",pending)
                        pending.clear()

                for row in search.rows():
                    check()
                    raw = encode(row)
                    pending.append((ident,unit,doc["hits"]+count,"hits",raw.decode()))
                    count += 1
                    size += len(raw)
                    if len(pending)>=256 or size>=1024**2:
                        flush()
                        size = 0
                check()
                with ws.transaction():
                    self._valid(spec,physical=False)
                    ws.resolve(ref["uri"])
                    coverage = dict(ref, scanned=dict(search.read), issues=search.warnings, hits=count)
                    pending.append((ident,unit,unit,"coverage",encode(coverage).decode()))
                    flush()
                    warnings = doc["warnings"]+len(search.warnings)
                    engine._update(doc,done=unit+1,hits=doc["hits"]+count,progress=min(99,(unit+1)*100//doc["files"]),
                                   inspected=doc["inspected"]+sum(search.read.values()), warnings=warnings,
                                   partial=bool(warnings))
            self._valid(spec)
        except _Stopped:
            outcome = {}
        except Exception as exc:
            engine._log(ident)
            outcome = dict(state="FAILED",error=str(exc)[:240] if isinstance(exc,Fault) else "检索中断，保留已完成文件")
        finally:
            with engine.lock:
                if outcome.get("state")!="FAILED":
                    if flag.is_set() or engine.shutdown.is_set():
                        outcome = dict(state="CANCELLED")
                    elif ident in self.pausing:
                        outcome = dict(state="PAUSED")
                self.pausing.discard(ident)
                engine.cancel_flags.pop(ident,None)
                engine._update(doc,**outcome)
            ws.emit("PIPELINE_DONE",{"id":ident,"state":doc["state"]})

    def results(self, id, section="hits", cursor=0, report_stale=False):
        if section not in {"hits","coverage","query"}:
            raise Fault("检索分区应为 hits、coverage 或 query")
        with self.ws.lock:
            spec = self.ws.require(self.topic,id)
            validity.reconcile_inputs(self.ws)
            doc = self.ws.require("job",id)
            try:
                self._valid(spec)
            except Fault:
                if not report_stale:
                    raise
                return indexed_page("检索范围已变化，请重新检索", lambda _: (), cursor, job_state=doc["state"],
                                    stale=True, verified=False, partial=True, done=doc["done"], files=doc["files"],
                                    hits=0, warnings=doc["warnings"])

            def rows(seq):
                if section=="query":
                    if not seq:
                        yield 0,encode(dict(options=spec["options"],revision=spec["revision"])).decode()
                else:
                    yield from self.ws.db.execute("""SELECT seq,body FROM search_results
                        WHERE job=? AND section=? AND seq>=? AND unit<? ORDER BY seq LIMIT 51""",
                        (id,section,seq,doc["done"]))

            return indexed_page("全案检索结果",rows,cursor,job_state=doc["state"],verified=doc["verified"],
                                hits=doc["hits"],files=doc["files"],done=doc["done"],warnings=doc["warnings"],
                                partial=doc["partial"] or not doc["verified"])
