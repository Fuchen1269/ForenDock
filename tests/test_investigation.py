"""Production question workflow over registered, synthetic offline evidence."""
from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from forendock.investigation import Investigation
from forendock.protocol import BUDGET, Fault, encode
from forendock.service import Service
from scripts.blind_collect import pages
from tests.s15_cases import identity


class InvestigationTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.src = self.base/"reports"
        self.src.mkdir()
        self.inputs = {}
        self.addCleanup(self.unchanged)
        self.open()
        self.addCleanup(lambda:self.s.close())

    def open(self):
        self.s = Service(self.base/"case")
        self.ws = self.s.ws

    def unchanged(self):
        self.assertEqual(self.inputs,{p:identity(p) for p in self.inputs})

    def call(self,method,**params):
        data = self.s.call(method,params)["data"]
        self.assertLessEqual(len(encode(data)),BUDGET)
        return data

    def rows(self,job,section="candidates"):
        return list(pages(self.s,"investigation.get",dict(id=job["id"],section=section)))

    def start(self,qid="Q1",**params):
        job = self.call("investigation.start",qid=qid,wait=True,**params)
        self.assertEqual(job["state"],"SUCCEEDED",job)
        return job

    def sign(self,job,row,**opts):
        params = dict(id=job["id"],candidate=row["index"],digest=row["digest"],reviewer="观察员甲",reason="回看原件")
        return self.call("investigation.sign",**{**params,**opts})

    def dbs(self,count=2):
        for i in range(count):
            path = self.src/f"日志{i}.db"
            with closing(sqlite3.connect(path)) as db,db:
                db.execute('CREATE TABLE "笔记"(id INTEGER PRIMARY KEY,"编号",备注)')
                db.execute('INSERT INTO "笔记" VALUES(1,?,?)',(f"00{i%2}","🧭"*1600))
            self.inputs[path]=identity(path)
        self.s.engine.submit(self.src,wait=True)
        self.uris = [r["uri"] for r in self.ws.nodes()["data"]["items"]]
        self.call("questions.import",text='Q1 [mobile] 字段“编号”的原始值是什么\nQ2 [mobile] 未指明调查对象')

    def test_conflict_wait_for_text_and_separate_signature_replay(self):
        self.dbs(3)
        job = self.start(scope="database",table="笔记")
        self.assertEqual((job["candidates"],job["distinct_values"],job["conflict"]),(3,2,True))
        self.assertEqual(self.rows(job,"plan")[0]["evidence_type"],"数据库")
        self.assertEqual(len(self.rows(job,"steps")),3)
        self.assertEqual(sorted(r["occurrences"] for r in self.rows(job,"comparison")),[1,2])
        self.assertTrue(all("sha256" in r for r in self.rows(job,"sources")))
        self.assertTrue(all("suggestion" in r for r in self.rows(job,"gaps")))
        review, = self.rows(job,"reviews")
        self.assertEqual((review["kind"],review["investigation"]),("text",job["id"]))
        self.assertEqual(self.ws.require("question","Q1")["state"],"WAITING_HUMAN")
        row = self.rows(job)[1]
        with self.assertRaisesRegex(Fault,"人工复核"):
            self.sign(job,row)
        self.call("human.cancel",id=review["id"])
        with self.assertRaises(Fault):
            self.sign(job,row)
        human = self.call("investigation.review",id=job["id"],question="分歧如何取舍")
        self.call("human.respond",id=human["id"],text="核对第 2 份来源")
        with self.assertRaisesRegex(Fault,"摘要"):
            self.sign(job,row,digest="0"*64)
        proof = self.sign(job,row)
        self.assertEqual(proof["verification"]["level"],"SOURCE_MATCH")
        signed, = self.rows(job,"signature")
        self.assertEqual((signed["reviewer"],signed["review_text"]),("观察员甲","核对第 2 份来源"))
        self.assertIn("人工复核与签署",self.s.reports.markdown(self.s.reports.snapshot(True)))
        with self.assertRaises(Fault):
            self.sign(job,row)
        signed["candidate"]=0
        with self.ws.transaction():
            self.ws.put("human_signature",proof["answer_id"],signed)
        with self.assertRaisesRegex(Fault,"签署"):
            self.s.reports.snapshot(True)

    def test_compare_more_than_eight_references_then_change_an_unselected_one(self):
        self.dbs(12)
        job = self.start(scope="database",table="笔记")
        review, = self.rows(job,"reviews")
        self.assertEqual(review["uris"],[])
        self.call("human.respond",id=review["id"],text="核对清单，采用第一项")
        candidates = self.rows(job)
        proof = self.sign(job,candidates[0])
        receipt, = self.rows(job,"signature")
        self.assertEqual(receipt["comparison"]["sources"],12)
        self.assertEqual(job["ended"],self.ws.require("job",job["id"])["ended"])
        self.assertEqual(self.call("answer.evidence",id=proof["answer_id"])["state"],"CURRENT")
        self.s.reports.snapshot(True)
        changed = candidates[-1]["uri"]
        self.assertNotEqual(changed,candidates[0]["uri"])
        path = self.ws.resolve(changed)
        self.unchanged()
        path.write_bytes(path.read_bytes()+b"external change")
        self.inputs[path]=identity(path)
        self.assertEqual(self.call("answer.evidence",id=proof["answer_id"])["state"],"STALE")
        with self.assertRaises(Fault):
            self.s.reports.snapshot(True)
        self.s.engine.submit(self.src,wait=True)
        self.assertEqual(self.ws.require("question","Q1")["state"],"STALE")

    def test_no_evidence_never_suggests_absence_and_text_review_without_image(self):
        self.call("questions.import",text="Q1 什么设备？")
        job = self.start()
        self.assertEqual((job["files"],job["candidates"],job["partial"]),(0,0,True))
        response = self.call("investigation.get",id=job["id"])
        self.assertIn("缺少明确来源","".join(response["notes"]))
        human = self.call("human.review",qid="Q1",question="请说明归属")
        self.assertEqual(human["uris"],[])
        self.assertEqual(self.call("job.get",id=human["id"])["stage"],"review")
        with self.assertRaises(Fault):
            self.call("human.review",qid="Q1",question="重复")
        self.call("human.respond",id=human["id"],text="补充检材清单")
        self.assertEqual(self.call("clue.list")["items"][0]["tag"],"人工文字复核")
        self.assertEqual(self.ws.require("question","Q1")["state"],"OPEN")

    def test_explicit_agent_inputs_respect_scope_and_reject_stale_source(self):
        self.dbs()
        task = self.call("agent.task",host="codex",qid="Q1",uri=self.uris[0],text="核对原列")
        with self.assertRaises(Fault):
            self.start(qid="Q2",task_id=task["id"])
        with self.assertRaises(Fault):
            self.start(task_id=task["id"],uri=self.uris[1])
        job = self.start(task_id=task["id"],scope="database")
        candidate, = self.rows(job)
        self.assertEqual(candidate["uri"],self.uris[0])
        self.assertEqual(self.ws.require("agent",task["id"])["investigation"],job["id"])
        self.call("agent.update",id=task["id"],state="CANCELLED")
        self.assertEqual(self.call("job.get",id=job["id"])["state"],"SUCCEEDED")
        with self.assertRaises(Fault):
            self.sign(job,candidate)
        self.call("agent.update",id=task["id"],state="QUEUED")
        path = self.ws.resolve(candidate["uri"])
        self.unchanged()
        path.write_bytes(path.read_bytes())
        self.inputs[path] = identity(path)
        self.assertTrue(self.call("investigation.get",id=job["id"])["stale"])
        with self.assertRaises(Fault):
            self.sign(job,candidate)

    def test_hash_clock_and_proof_calculate_results_from_source(self):
        path = self.src/"summary.txt"
        path.write_bytes(b"synthetic invoice")
        self.inputs[path] = identity(path)
        self.s.engine.submit(path,wait=True)
        uri = self.ws.nodes()["data"]["items"][0]["uri"]
        self.call("questions.import",text="""Q1 summary.txt 的 SHA-256 第 2 到 9 位，大写
Q2 summary.txt 的 MD5 后 4 位
Q3 1704067200 的北京时间
Q4 已付金额，单位分""")
        for q,expected in (("Q1",hashlib.sha256(path.read_bytes()).hexdigest()[1:9].upper()),
                           ("Q2",hashlib.md5(path.read_bytes()).hexdigest()[-4:]),("Q3","2024-01-01 08:00:00")):
            job = self.start(q,**({"uri":uri} if q=="Q3" else {}))
            row, = self.rows(job)
            self.assertEqual(row["value"],expected)
            if q!="Q3":
                self.assertEqual(self.sign(job,row)["verification"]["level"],"CALCULATED")
        source = self.src/"entries.json"
        source.write_bytes(encode([dict(kind="payment",source_kind="statement",currency="CNY",amount="490",unit="cents",
                                        direction="out",account="008",tx_id="9",channel="bank",status="posted")]))
        self.inputs[source]=identity(source)
        self.s.engine.submit(source,wait=True)
        ledger = self.ws.nodes(filter=source.name)["data"]["items"][0]["uri"]
        pending = self.start("Q4",uri=ledger)
        self.assertEqual(pending["candidates"],0)
        proof = self.call("ledger.certify",uris=[ledger],currency="CNY",unit="cents",field="paid",reason="指定文件")
        job = self.start("Q4",proof=proof["proof"])
        row, = self.rows(job)
        self.assertEqual(row["value"],"490")
        self.sign(job,row)

    def test_telegram_original_fields_and_partial_observations(self):
        path = self.src/"result.json"
        path.write_bytes(encode(dict(name="现场",id=12,type="personal_chat",messages=[
            dict(id=17,text="按时交付",date_unixtime="1704067200"),
            dict(id=18,text="补全说明"+"甲"*3300,date_unixtime="1704067201")])))
        self.inputs[path]=identity(path)
        self.s.engine.submit(self.base/"reports",wait=True)
        self.call("questions.import",text="Q1 消息 ID 17 的正文\nQ2 消息内容")
        job = self.start()
        row, = self.rows(job)
        self.assertEqual(row["value"],"按时交付")
        self.assertEqual(row["evidence"]["path"],["body_text"])
        self.sign(job,row)
        other = self.start("Q2",query="补全说明",scope="messages")
        self.assertEqual(other["candidates"],0)
        self.assertTrue(any(len(str(r["value"]))>3300 for r in self.rows(other,"hits")))

    def test_pause_cancel_reopen_resume_preserves_completed_prefix(self):
        self.dbs(5)
        gate, arrived = threading.Event(),threading.Event()
        original = Investigation._unit

        def waiting(obj,spec,doc,*args):
            if doc["done"]==1:
                arrived.set()
                gate.wait(6)
            original(obj,spec,doc,*args)

        with patch.object(Investigation,"_unit",waiting):
            job = self.call("investigation.start",qid="Q1",scope="database")
            ident = job["id"]
            self.assertTrue(arrived.wait(5))
            self.call("job.pause",id=ident)
            partial = self.call("investigation.get",id=ident)
            self.assertFalse(partial["verified"])
            self.assertEqual(len(partial["items"]),1)
            with self.assertRaises(Fault):
                self.sign(job,partial["items"][0])
            gate.set()
            with self.ws.changed:
                self.assertTrue(self.ws.changed.wait_for(lambda:self.ws.require("job",ident)["state"]=="PAUSED",5))
        self.call("job.cancel",id=ident)
        self.s.close()
        self.open()
        self.assertEqual(self.call("job.get",id=ident)["state"],"CANCELLED")
        done = self.call("job.resume",id=ident,wait=True)
        self.assertEqual((done["state"],done["id"],done["done"],done["candidates"]),("SUCCEEDED",ident,5,5))
        self.assertEqual([r["attempt"] for r in self.rows(job,"steps")],[1,2,2,2,2])
        self.assertEqual([r["index"] for r in self.rows(job)],list(range(5)))
        self.assertEqual(self.call("investigation.get",id=ident)["task_state"],"REVIEW")
