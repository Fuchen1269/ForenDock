"""Executable question research. Evidence suggestions remain unsigned until a human confirms one."""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter

from .board import clean_note
from .case_search import FileSearch, _revision, _sources
from .field_proof import identity
from .gate import HASHES
from .mobile.coverage import Coverage
from .mobile.paging import indexed_page
from .protocol import Fault, encode, page, result
from .resumable import Resumable
from .search_match import Matcher
from .workspace import digest as file_digest, key, now

VERSION = "investigation-1"
SECTIONS = {"plan","steps","sources","gaps","hits","candidates","comparison","reviews","signature"}
CHOICES = {"媒体识读":"media.search","未分类":"analysis.coverage","数据库":"sql.locate","聊天记录":"mobile.trace",
           "已登记文件":"gate.compute","账本":"ledger.inspect","收支":"sql.finance","时间":"analysis.timeline"}


class Interrupted(Exception):
    pass


def _plan(q, opts, ws):
    rule, text = q["rule"],q["text"]
    kind = rule.get("kind","text")
    args = dict(mode="literal",scope="all",query="")
    args.update({k:v for k,v in opts.items() if k not in ("uri","proof")})
    uri, proof = opts.get("uri"), opts.get("proof")
    field = re.search(r'(?:字段|列名|键名)[为是：: ]*[“「"]([^”」"]+)[”」"]',text)
    mid = re.search(r"(?:消息\s*(?:ID|编号|号)|msg_?id|第)\s*[:：#为是 ]*([0-9]+)(?=\s*条消息|\b|的|正文)",text,re.I)
    if field and not args.get("field"):
        args["field"] = field[1]
    if uri:
        uri = ws.node(uri)["uri"]
    if proof:
        if kind not in ("ledger","finance"):
            raise Fault("凭证只适用于已识别的核算问题")
        receipt = ws.require("calculation",proof)
        if receipt["method"]!=kind or (uri and uri!=receipt["uri"]):
            raise Fault("凭证类型或来源与题目不一致")
        uri = receipt["uri"]
    if kind in HASHES:
        family, method = "已登记文件","checksum"
    elif kind in ("ledger","finance"):
        family, method = ("账本" if kind=="ledger" else "收支"),"receipt"
    elif rule.get("packet_time"):
        family, method = "时间","packet"
    elif kind in ("beijing","duration") and rule.get("input"):
        family, method = "时间","clock"
    else:
        if mid and not args["query"] and not field and "第"+mid[1] not in text.replace(" ",""):
            args.update(query=mid[1],mode="msg_id",scope=opts.get("scope","messages"))
        if not args["query"] and not args.get("field") and not args.get("since") and not args.get("until"):
            term = re.search(r'[“「"]([^”」"]+)[”」"]',text)
            if term:
                args.update(query=term[1])
        if ("scope" not in opts and not args["query"] and not args.get("table") and not args.get("field")
                and re.search(r"识读|图中文字|录音转写|OCR|语音转写",text,re.I)):
            args["scope"]="media"
        if args["scope"]=="media" and not any(args.get(k) for k in ("query","field","since","until")):
            args["field"]="reviewed_text"
        family = ("媒体识读" if args["scope"]=="media" else
                  "聊天记录" if args["scope"]=="messages" or args["mode"]=="msg_id" else
                  "数据库" if args.get("table") or args["scope"]=="database" else "未分类")
        method = "search" if any(args.get(k) for k in ("field","query","since","until")) else "inventory"
        if method=="search":
            Matcher(args)
    return dict(method=method, evidence_type=family, selected_uri=uri, proof=proof, options=args,
                tools=["vfs.list","analysis.coverage",CHOICES[family],
                       *(["analysis.find"] if method=="search" else []),"answer.verify"],
                constraints=rule,track=q["track"],question=text)


def _pointer(hit):
    layer,path = hit["layer"],hit.get("path")
    if not path or hit.get("match")!="value" or hit.get("value_is_context"):
        return None
    if layer=="database" and len(path)==1:
        return dict(table=hit["table"],line=hit["line"],
                    evidence=dict(kind="cell",column=hit["column"],commit=hit["commit"]))
    if layer=="media":
        state=hit.get("state")
        actual={"CONFIRMED":["text"],"CORRECTED":["review","correction"]}.get(state)
        if actual and path in (actual,["reviewed_text"]):
            return dict(offset=hit["offset"],evidence=dict(kind="media",id=hit["media_id"],version=hit["version"]))
        return None
    if layer=="messages":
        return dict(evidence=dict(kind="mobile",run_id=hit["run_id"],obs_id=hit["obs_id"],path=path))
    if layer in ("entities","text"):
        return dict(entity=hit["entity"], evidence=dict(kind="entity",path=path))
    return None


def _bound(row):
    return {k:row[k] for k in ("uri","value","rule","entity","line","table","offset","evidence") if k in row}


def _candidate_digest(spec, candidate):
    return identity([spec["seal"],{k:v for k,v in candidate.items() if k!="digest"}])


def _candidate(ws, spec, seq):
    item = ws.db.execute("""SELECT body FROM investigation_rows WHERE job=? AND section='candidates'
                            AND seq=?""",(spec["id"],seq)).fetchone()
    if item is None:
        raise Fault("调查候选不存在")
    candidate = json.loads(item[0])
    if candidate["index"]!=seq or _candidate_digest(spec,candidate)!=candidate["digest"]:
        raise Fault("候选摘要已变化")
    return candidate


def _comparison_proof(ws,spec):
    """Bind the reviewed alternatives, including sources too numerous for the short review card."""
    seal = hashlib.sha256()
    refs = {r["uri"]:r for r in spec["inputs"]}
    sources = set()
    count = 0
    for seq,uri,raw in ws.db.execute("""SELECT seq,source,body FROM investigation_rows
            WHERE job=? AND section='candidates' ORDER BY seq""",(spec["id"],)):
        row = json.loads(raw)
        ref = refs.get(uri)
        if (not ref or seq!=count or row["index"]!=seq or row["uri"]!=uri or row["sha256"]!=ref["sha256"]
                or _candidate_digest(spec,row)!=row["digest"]):
            raise Fault("调查比较的候选或来源已变化")
        if uri not in sources:
            if file_digest(ws.resolve(uri))!=ref["sha256"]:
                raise Fault("调查比较来源摘要已变化")
            sources.add(uri)
        evidence=row.get("evidence",{})
        if evidence.get("kind")=="media":
            from .audiovisual.records import evidence as replay_media
            text,_=replay_media(ws,ws.node(uri),evidence,row.get("offset",0))
            if text!=row["value"]:
                raise Fault("人工复核文字与调查候选不同")
        seal.update(row["digest"].encode("ascii"))
        count += 1
    if count!=ws.require("job",spec["id"])["candidates"]:
        raise Fault("调查候选不完整")
    return dict(sha256=seal.hexdigest(),candidates=count,sources=len(sources))


def verify_signature(ws, answer):
    receipt = ws.require("human_signature",answer["id"])
    link = answer["signature"]
    if (identity(receipt)!=link["sha256"] or receipt["reviewer"]!=link["reviewer"]
            or receipt["job"]!=link["job"] or receipt["verified"]!=answer["verification"]["sha256"]
            or any(receipt[k]!=answer[k] for k in ("value","uri","qid"))):
        raise Fault("人工签署与提交回执不一致")
    spec = ws.require("investigation",receipt["job"])
    if (receipt["plan_sha256"]!=spec["seal"] or spec["seal"]!=identity({k:v for k,v in spec.items() if k!="seal"})
            or receipt.get("comparison")!=_comparison_proof(ws,spec)):
        raise Fault("人工签署的对照范围或调查计划已变化")
    row = _candidate(ws,spec,receipt["candidate"])
    if (row["digest"]!=receipt["candidate_digest"] or spec["case"]!=ws.identity
            or row["value"]!=answer["value"] or row["uri"]!=answer["uri"]):
        raise Fault("人工签署的调查来源或候选已变化")
    if receipt.get("review_id"):
        doc = ws.require("human",receipt["review_id"])
        if identity(doc)!=receipt["review_digest"]:
            raise Fault("签署所引用的人工复核记录已变化")


def _advice(node, status):
    if node["kind"]=="sqlite":
        return "核对 sql.integrity 和 sql.commits，按表做 sql.recover 或核对字段映射"
    if node["kind"] in ("zip","tar","gzip","apk"):
        return "用 analysis.coverage 核对未展开的成员与派生件"
    if node["kind"] in ("png","jpeg","tiff","gif","bmp","wav"):
        return "在媒体核查中定位区域或选段，核对媒体批次、识别结果及人工复核"
    if status in ("PENDING","FAILED"):
        return "查看处理任务和来源变化，待解析完成后重查"
    return "回到文件或原始字段，核对编码、所属设备和其他来源"


class Investigation(Resumable):
    topic = "investigation"

    def __init__(self, service):
        super().__init__(service.engine)
        self.service = service
        with self.ws.transaction():
            self.ws.db.execute("""CREATE TABLE IF NOT EXISTS investigation_rows(
                job TEXT, section TEXT, seq INTEGER, unit INTEGER, body TEXT, value_hash TEXT, source TEXT,
                PRIMARY KEY(job,section,seq)) WITHOUT ROWID""")

    def _valid(self, spec, *, physical=True):
        if (spec["case"]!=self.ws.identity or spec["version"]!=VERSION
                or physical and spec["seal"]!=identity({k:v for k,v in spec.items() if k!="seal"})):
            raise Fault("调查计划或案件版本不符")
        q = self.ws.require("question",spec["qid"])
        if q["text"]!=spec["plan"]["question"] or q["rule"]!=spec["plan"]["constraints"]:
            raise Fault("题干约束已变化")
        self.engine.search._valid(spec,physical=physical)

    def repeat(self,id):
        spec = self.ws.require(self.topic,id)
        return self.start(spec["qid"],**spec["parameters"],retry_of=id)

    def start(self,qid,task_id=None,wait=False,*,retry_of=None,**options):
        ws = self.ws
        with self.engine.lock, ws.transaction(), self.service.mobile.store.read():
            q = ws.require("question",qid)
            if task_id:
                task = ws.require("agent",task_id)
                if (task["state"] not in ("QUEUED","RUNNING") or task.get("qid",qid)!=qid or task.get("investigation")
                        or (task.get("uri") and task.get("uri")!=options.get("uri",task["uri"]))):
                    raise Fault("协作任务已分配、已结束或与题目及来源不符")
                if task.get("uri"):
                    options["uri"] = task["uri"]
            else:
                task_id = key()
                task = dict(id=task_id, host="local", text=q["text"],ts=now())
            plan = _plan(q,options,ws)
            inputs = _sources(ws,plan["selected_uri"])
            if not plan["selected_uri"] and plan["method"] in ("checksum","packet","clock"):
                named = [row for row in inputs if ws.node(row["uri"])["name"] in q["text"]]
                if named:
                    inputs = named
                elif plan["method"]=="packet":
                    inputs = [row for row in inputs if ws.node(row["uri"])["kind"] in ("pcap","pcapng")]
                else:
                    inputs = []
            ident = key()
            spec = dict(id=ident,case=ws.identity,version=VERSION,revision=_revision(ws),qid=qid,
                        previous_answer=q.get("answer_id"),plan=plan,parameters=options,inputs=inputs,task_id=task_id)
            spec["seal"] = identity(spec)
            doc = dict(id=ident,task_id=task_id,qid=qid,name="调查 · "+qid,origin=self.topic,stage="investigation",
                       created=now(),state="QUEUED",progress=0,files=len(inputs),done=0,cached=0,stages={},
                       warnings=0,hits=0,candidates=0,verified=False,partial=True,attempts=1)
            if retry_of:
                doc["retry_of"] = retry_of
            task.update(qid=qid,investigation=ident,state="RUNNING",updated=now())
            ws.put("agent",task_id,task)
            ws.emit("AGENT_TASK",task)
            ws.put(self.topic,ident,spec)
            future = self._submit(doc)
        return self._reply(ident,wait,future)

    def _calculate(self,spec,node,check):
        plan = spec["plan"]
        uri, rule = node["uri"],plan["constraints"]
        args = dict(uri=uri)
        if plan["method"]=="checksum":
            op = rule["kind"]
            self.engine._hash_value(op,node,op+":"+uri,lambda _:check())
        elif plan["method"]=="receipt":
            if not plan["proof"]:
                raise Fault("缺少与题型相符的核算凭证，请从已登记流水复算")
            args["rule"] = {"proof":plan["proof"]}
        elif plan["method"]=="packet":
            with self.ws.lock:
                entity = self.ws.db.execute("SELECT id FROM entities WHERE kind='capture' AND uri=?",(uri,)).fetchone()
            if not entity:
                raise Fault("未找到可核验首末包的解析记录")
            args["entity"] = entity[0]
        checked = self.service.questions.verify(spec["qid"],"",**args)["data"]
        if checked["expected"] is None:
            raise Fault("尚无确定性计算结果")
        return dict(args,value=checked["expected"])

    def _suggest(self, spec, hit):
        args = _pointer(hit)
        if not args:
            return
        value = hit["value"]
        if spec["plan"]["options"]["mode"]=="msg_id" and hit["layer"]=="messages":
            with self.ws.lock:
                row = self.ws.db.execute("SELECT body FROM mobile_observations WHERE run_id=? AND obs_id=?",
                                         (hit["run_id"],hit["obs_id"])).fetchone()
            if not row:
                return
            data = json.loads(row[0])
            if data.get("version_tag","current")!="current" or data.get("msg_id") is None:
                return
            value = data.get("body_text")
            args["evidence"]["path"] = ["body_text"]
        if type(value) not in (int,str,bool):
            return
        value = value if isinstance(value,str) else encode(value).decode()
        if not value.strip() or len(value)>256 or not value.isprintable():
            return
        return dict(args,uri=hit["uri"],value=value)

    def _unit(self,spec,doc,coverage,check):
        unit, job = doc["done"],doc["id"]
        ref, plan = spec["inputs"][unit],spec["plan"]
        uri = ref["uri"]
        self.ws.resolve(uri)
        node = self.ws.node(uri)
        status = coverage.files[uri]
        counts = Counter()
        pending, issues, evidence_groups = [], [], set()
        size = 0
        start = time.perf_counter_ns()

        def flush():
            nonlocal size
            with self.ws.transaction():
                check()
                self.ws.db.executemany("INSERT INTO investigation_rows VALUES(?,?,?,?,?,?,?)",pending)
            pending.clear()
            size = 0

        def append(section,seq,row,signature=None):
            nonlocal size
            raw = encode(row)
            pending.append((job,section,seq,unit,raw.decode(),signature,uri))
            size += len(raw)
            counts[section] += 1
            if size>=1024**2 or len(pending)>=256:
                flush()

        def suggest(args,hit=None):
            if not args:
                return
            evidence = args.get("evidence",{})
            if plan["options"]["mode"]=="msg_id" and evidence.get("kind")=="mobile":
                group = evidence["obs_id"]
                if group in evidence_groups:
                    return
                evidence_groups.clear()
                evidence_groups.add(group)
            try:
                check()
                # Physical reads for each candidate are deferred to the explicit review, never to a model.
                _,_,gate = self.service.questions.check(spec["qid"],args["value"],args.get("rule"),uri)
            except Fault as exc:
                counts["incompatible"] += 1
                if counts["incompatible"]==1:
                    issues.append(dict(reason=str(exc)))
                return
            if not gate["accepted"]:
                counts["incompatible"] += 1
                return
            index = doc["candidates"]+counts["candidates"]
            row = dict(args,index=index,sha256=ref["sha256"],relative=ref["relative"],
                       verification="PENDING_SOURCE_REPLAY" if evidence else "CALCULATED",hit=hit)
            row["digest"] = _candidate_digest(spec,row)
            append("candidates",index,row,identity(args["value"]))

        if status["state"]!="PARSED":
            issues.append(dict(reason=status["reason"],state=status["state"]))
        method = plan["method"]
        if method=="search":
            search = FileSearch(self.engine,node,Matcher(plan["options"]),check)
            for hit in search.rows():
                check()
                index = doc["hits"]+counts["hits"]
                append("hits",index,hit)
                suggest(self._suggest(spec,hit),index)
            issues.extend(search.warnings)
            if plan["options"]["scope"] in ("history","residual") and not search.read[plan["options"]["scope"]]:
                issues.append(dict(reason="该来源未呈现此层的可核对记录，请核对恢复任务范围"))
            read = dict(search.read)
        elif method=="inventory":
            read = {"inventory":1}
            issues.append(dict(reason="题干未提供可唯一识别的字段、检索词或计算规则"))
        else:
            read = {method:1}
            try:
                suggest(self._calculate(spec,node,check))
            except Fault as exc:
                issues.append(dict(reason=str(exc)))
        if issues:
            append("gaps",doc["warnings"],dict(uri=uri,relative=ref["relative"],issues=issues,
                                               suggestion=_advice(node,status["state"])))
        append("sources",unit,status)
        elapsed = (time.perf_counter_ns()-start)//1000000
        append("steps",unit,dict(source=ref,method=method,read=read,hits=counts["hits"],elapsed_ms=elapsed,
                                 candidates=counts["candidates"],incompatible=counts["incompatible"],
                                 issues=len(issues),attempt=doc["attempts"],checkpoint=unit+1))
        with self.ws.transaction():
            check()
            self._valid(spec,physical=False)
            self.ws.resolve(uri)
            flush()
            self.engine._update(doc,done=unit+1,progress=min(99,100*(unit+1)//doc["files"]),
                                hits=doc["hits"]+counts["hits"],candidates=doc["candidates"]+counts["candidates"],
                                warnings=doc["warnings"]+int(bool(issues)))

    def _worker(self,doc,flag):
        job, ws = doc["id"], self.ws

        def check():
            if flag.is_set() or self.engine.shutdown.is_set() or job in self.pausing:
                raise Interrupted

        try:
            check()
            spec = ws.require(self.topic,job)
            self._valid(spec)
            with ws.transaction():
                task = ws.require("agent",doc["task_id"])
                if not task.get("detached"):
                    task.update(state="RUNNING",updated=now())
                    ws.put("agent",task["id"],task)
                ws.db.execute("DELETE FROM investigation_rows WHERE job=? AND unit>=?",(job,doc["done"]))
                self.engine._update(doc,state="RUNNING",started=now())
            with self.service.mobile.store.read():
                coverage = Coverage(ws,self.service.mobile.store,None,None,None,None)
            while doc["done"]<doc["files"]:
                check()
                self._unit(spec,doc,coverage,check)
            self._valid(spec)
            with ws.lock:
                unique = ws.db.execute("""SELECT count(DISTINCT value_hash) FROM investigation_rows
                    WHERE job=? AND section='candidates'""",(job,)).fetchone()[0]
            final = dict(state="SUCCEEDED",verified=True,progress=100,distinct_values=unique,
                         conflict=unique>1,partial=bool(doc["warnings"] or not doc["candidates"]))
        except Interrupted:
            final = dict(state="PAUSED")
        except Exception as exc:
            self.engine._log(job)
            final = dict(state="FAILED",error=str(exc)[:180] if isinstance(exc,Fault) else "调查中断，保留已核对来源")
        with self.engine.lock, ws.transaction():
            self.engine.cancel_flags.pop(job,None)
            if flag.is_set() or self.engine.shutdown.is_set():
                final = dict(state="CANCELLED")
            elif job in self.pausing:
                final = dict(state="PAUSED")
            self.pausing.discard(job)
            doc = ws.require("job",job)
            task = ws.require("agent",doc["task_id"])
            if not task.get("detached"):
                state = "REVIEW" if final["state"]=="SUCCEEDED" else final["state"]
                task.update(state=state,updated=now())
                if final.get("conflict"):
                    try:
                        review = self._review(doc,None)
                        final["review_id"] = review["data"]["id"]
                    except Fault as exc:
                        final["review_issue"] = str(exc)[:140]
                ws.put("agent",task["id"],task)
                ws.emit("AGENT_TASK",task)
            self.engine._update(doc,**final)
            ws.emit("PIPELINE_DONE",{"id":job,"state":final["state"]})

    def _review(self, doc, question):
        ident, qid = doc["id"],doc["qid"]
        uris = []
        for row in self.ws.db.execute("""SELECT DISTINCT source FROM investigation_rows
                WHERE job=? AND section='candidates' LIMIT 9""",(ident,)):
            uris.append(row[0])
        if len(uris)>8 or len(encode(uris))>900:
            uris = []
        text = question or f"请核对 {qid} 的 {doc['candidates']} 项候选、不同来源和未覆盖范围，记录选择依据。调查 {ident}"
        return self.service.collab.review(text,uris,qid,investigation=ident,task_id=doc["task_id"])

    def review(self,id,question=None):
        with self.ws.transaction():
            spec = self.ws.require(self.topic,id)
            self._valid(spec)
            doc = self.ws.require("job",id)
            if not doc["verified"] or doc.get("answer_id") or self.ws.require("agent",doc["task_id"])["state"]!="REVIEW":
                raise Fault("须先完成调查并保留待复核任务")
            reply = self._review(doc,question)
            self.engine._update(doc,review_id=reply["data"]["id"])
            return reply

    def list(self,qid=None,cursor=0):
        if qid:
            self.ws.require("question",qid)
        with self.ws.lock:
            rows = self.ws.db.execute("""SELECT body FROM docs WHERE topic='job'
                AND json_extract(body,'$.origin')='investigation'
                AND (? IS NULL OR json_extract(body,'$.qid')=?) ORDER BY seq DESC LIMIT 51 OFFSET ?""",
                                      (qid,qid,cursor))
            return result("按题核查记录",page((json.loads(r[0]) for r in rows),cursor))

    def verify(self,id,candidate,digest):
        with self.engine.lock, self.ws.lock:
            spec = self.ws.require(self.topic,id)
            doc = self.ws.require("job",id)
            if not doc["verified"] or doc["state"]!="SUCCEEDED" or doc["files"]!=doc["done"]:
                raise Fault("调查尚未完成，不能核验最终候选")
            if stale := self._reason(spec,doc):
                raise Fault(stale)
            row = _candidate(self.ws,spec,candidate)
            if row["digest"]!=digest:
                raise Fault("候选摘要不符，请先收齐候选")
            checked = self.service.questions.verify(spec["qid"],**_bound(row))["data"]
            signable = checked["accepted"] and checked["verification"] in ("CALCULATED","SOURCE_MATCH","REVIEW_MATCH")
            if spec["plan"]["method"]=="clock":
                signable = False
                checked["issues"].append("只按题干时刻复算，仍需人工补充对应时间来源")
            return result("候选原始依据复核",dict(checked,signable=signable,digest=digest,candidate=candidate))

    def _reason(self,spec,doc):
        try:
            self._valid(spec)
            q = self.ws.require("question",spec["qid"])
            if q.get("answer_id")!=doc.get("answer_id",spec["previous_answer"]):
                return "该题已提交新版本"
            if doc.get("answer_id") and q.get("stale_reason"):
                return q["stale_reason"]
        except (Fault,OSError) as exc:
            return str(exc)
        return None

    def get(self,id,section="candidates",cursor=0):
        if section not in SECTIONS:
            raise Fault("请选择 plan、steps、sources、gaps、hits、candidates、comparison、reviews 或 signature")
        with self.ws.lock:
            spec = self.ws.require(self.topic,id)
            doc = self.ws.require("job",id)
            stale = self._reason(spec,doc)
            task = self.ws.require("agent",spec["task_id"])
            human = self.ws.get("human",doc.get("review_id",""),{})
            notes = []
            if not doc["verified"]:
                notes.append("当前只显示已完成来源，调查结束前不能签署")
            if not doc["files"]:
                notes.append("缺少明确来源，请选择已登记的检材或先导入题目所指向的文件")
            if spec["plan"]["method"]=="receipt" and not spec["plan"]["proof"]:
                notes.append("请先选择匹配题型的资金核算凭证")
            if doc["verified"] and not doc["candidates"]:
                notes.append("没有可签署候选，请检查命中原文、结构化字段、附件、历史和未解析来源")
            if doc.get("conflict"):
                notes.append("不同候选值须由人工明确复核，同值记录不代表来源相互独立")

            def rows(begin):
                if section=="plan":
                    if not begin:
                        yield 0,encode(dict(spec["plan"],case=spec["case"],revision=spec["revision"],
                                            seal=spec["seal"],version=spec["version"])).decode()
                elif section=="comparison":
                    for n,(token,count,sources,first) in enumerate(self.ws.db.execute("""SELECT value_hash,count(*),
                            count(DISTINCT source),min(seq) FROM investigation_rows
                            WHERE job=? AND section='candidates' AND unit<? GROUP BY value_hash
                            ORDER BY min(seq) LIMIT 51 OFFSET ?""",(id,doc["done"],begin)),begin):
                        yield n,encode(dict(value=_candidate(self.ws,spec,first)["value"],value_sha256=token,
                                            occurrences=count,source_files=sources,first_candidate=first)).decode()
                elif section=="reviews":
                    yield from self.ws.db.execute("""SELECT seq,body FROM docs WHERE topic='human'
                        AND json_extract(body,'$.investigation')=? AND seq>=? ORDER BY seq LIMIT 51""",(id,begin))
                elif section=="signature":
                    if doc.get("answer_id") and not begin:
                        yield 0,encode(self.ws.require("human_signature",doc["answer_id"])).decode()
                else:
                    yield from self.ws.db.execute("""SELECT seq,body FROM investigation_rows WHERE job=? AND
                        section=? AND seq>=? AND unit<? ORDER BY seq LIMIT 51""",(id,section,begin,doc["done"]))

            return indexed_page("调查记录与证据范围",rows,cursor,job=doc,task_state=task["state"],
                                stale=bool(stale),stale_reason=(stale or "")[:100],review_state=human.get("state"),
                                verified=doc["verified"],notes=notes)

    def sign(self,id,candidate,digest,reviewer,reason):
        ws = self.ws
        reviewer,reason = clean_note(reviewer,120,multiline=False),clean_note(reason,900)
        with self.engine.lock, ws.transaction():
            spec = ws.require(self.topic,id)
            doc = ws.require("job",id)
            task = ws.require("agent",spec["task_id"])
            if (not doc["verified"] or doc["state"]!="SUCCEEDED" or task["state"]!="REVIEW"
                    or doc["done"]!=doc["files"] or doc.get("answer_id")):
                raise Fault("未完成、已取消或已签署的调查不能重复签署")
            if stale := self._reason(spec,doc):
                raise Fault(stale)
            selected = _candidate(ws,spec,candidate)
            if digest!=selected["digest"]:
                raise Fault("签署的候选摘要与当前记录不符，请收齐原始候选")
            signature = dict(job=id,task_id=task["id"],candidate=candidate,candidate_digest=digest,
                             reviewer=reviewer,reason=reason,ts=now(),coverage_gaps=doc["warnings"],
                             plan_sha256=spec["seal"],distinct_values=doc.get("distinct_values"),
                             comparison=_comparison_proof(ws,spec))
            if doc.get("review_id") or doc.get("conflict"):
                review = ws.get("human",doc.get("review_id",""),{})
                if review.get("state")!="RESOLVED" or review.get("investigation")!=id:
                    raise Fault("存在分歧或待处理的文字协查，请先完成人工复核")
                for uri in review["uris"]:
                    ws.resolve(uri)
                signature.update(review_id=review["id"],review_digest=identity(review),review_text=review["text"])
            params = _bound(selected)
            checked = self.verify(id,candidate,digest)["data"]
            if not checked["signable"]:
                raise Fault("原始字段或计算依据无法复核，请重新调查")
            answer = self.service.questions.submit(spec["qid"],command="调查 "+id+" · 人工复核",
                                                   signature=signature,**params)
            if not answer["data"].get("accepted"):
                raise Fault("门禁拒绝签署")
            aid = answer["data"]["id"]
            task.update(state="SUCCEEDED",answer_id=aid,updated=now())
            ws.put("agent",task["id"],task)
            ws.emit("AGENT_TASK",task)
            self.engine._update(doc,answer_id=aid)
            return result("已核对原始证据并登记人工签署",dict(id=id,qid=doc["qid"],answer_id=aid,
                          signature=answer["data"]["signature"],verification=answer["data"]["verification"]))
