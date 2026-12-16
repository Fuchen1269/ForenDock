"""S7, V02 and X5. Prove the input records, formula and question actually belong together."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from forendock.protocol import BUDGET, FIELDS, Fault, encode
from forendock.service import Service
from scripts.blind_collect import pages
from tests.s15_cases import identity


class Settlement(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.src = self.root/"source"/"reports"
        self.src.mkdir(parents=True)
        self.before = {}
        self.addCleanup(self.unchanged)
        self.s = self.enterContext(closing(Service(self.root/"case")))
        self.ws = self.s.ws
        self.agreement = dict(kind="agreement",project="青禾",currency="CNY",unit="cents",amount=696)
        self.paid = dict(self.agreement,kind="payment",account="007",channel="bank",source_kind="statement",
                         tx_id="0001",status="posted",direction="out",amount=348)
        self.returned = dict(self.paid,kind="refund",direction="in",tx_id="0002",amount=13)

    def unchanged(self):
        self.assertEqual(self.before,{p:identity(p) for p in self.before})

    def rpc(self, method, **args):
        response = self.s.call(method,args)
        self.assertEqual(set(response),FIELDS)
        self.assertLessEqual(len(encode(response["data"])),BUDGET)
        return response["data"]

    def ingest(self, path):
        self.before[path] = identity(path)
        result = self.s.engine.submit(path,wait=True)["data"]
        self.assertEqual(result["state"],"SUCCEEDED",result)
        return next(n["uri"] for n in self.ws.nodes(filter=path.name)["data"]["items"] if n["name"]==path.name)

    def write(self,name,rows):
        path = self.src/name
        path.write_bytes(encode(dict(records=rows)))
        return self.ingest(path)

    def proof(self,*uris,**params):
        spec = dict(field="outstanding",project="青禾",currency="CNY",unit="cents",reason="逐笔核对")
        return self.rpc("ledger.certify",uris=list(uris),**{**spec,**params})

    def rows(self,proof,section="rows"):
        return list(pages(self.s,"ledger.inspect",dict(proof=proof["proof"],section=section)))

    def answer(self,qid,value,proof,submit=False,**kwargs):
        args = dict(qid=qid,value=value,uri=proof["uri"],rule={"proof":proof["proof"]})
        if submit:
            args.update(command="核对来源及算法")
        return self.rpc("answer.submit" if submit else "answer.verify",**{**args,**kwargs})

    def test_s7_question_scope_mismatches_and_signed_net_replay(self):
        uri = self.write("合同.json",[self.agreement,self.paid])
        dbfile = self.src/"改名.未知"
        with closing(sqlite3.connect(dbfile)) as db,db:
            db.execute("CREATE TABLE t(amt,status,currency)")
            db.executemany("INSERT INTO t VALUES(?,?,?)",[(348,"posted","CNY"),(312,"posted","USD"),(17,"failed","CNY")])
        sqluri = self.ingest(dbfile)
        preview = self.rpc("mobile.ledger",entries=[self.agreement,self.paid])
        self.rpc("questions.import",text="""Q1 [mobile] 项目“青禾”尚欠多少，单位分，币种人民币
Q2 t 表内 posted 记录净额，单位分，币种人民币
Q3 已付金额，单位分
Q4 应付余额，单位元
Q5 项目“槐树”尚欠多少
Q6 尚欠，币种美元
Q7 账号“008”尚欠
Q8 t 表内 posted 记录总收入""")
        outstanding = self.proof(uri)
        self.assertEqual(outstanding["amount"],str(696-348))
        self.assertEqual(outstanding["proof"],self.proof(uri)["proof"])
        paid = self.proof(uri,field="paid")
        self.assertEqual(paid["amount"],outstanding["amount"])
        self.assertNotEqual(paid["proof"],outstanding["proof"])
        self.assertEqual(paid["input_digest"],outstanding["input_digest"])
        self.assertTrue(self.answer("Q1","348",outstanding,True)["accepted"])
        self.assertFalse(self.answer("Q1","347",outstanding)["accepted"])
        self.assertTrue(self.answer("Q3","348",paid,True)["accepted"])
        for q in ("Q2","Q3","Q4","Q5","Q6","Q7"):
            with self.subTest(q=q),self.assertRaises(Fault):
                self.answer(q,"348",outstanding)
        with self.assertRaisesRegex(Fault,"手填"):
            self.answer("Q2","348",dict(preview,uri=uri))
        with self.assertRaisesRegex(Fault,"不一致"):
            self.answer("Q1","348",outstanding,uri=sqluri)
        self.assertFalse(self.answer("Q1","348",outstanding,line=1)["accepted"])
        spec = dict(uri=sqluri,table="t",column="amt",status="posted",field="net_cents")
        net = self.rpc("sql.finance",**spec)
        self.assertEqual((net["count"],net["net_cents"],net["currency_column"]),(1,"348","currency"))
        self.assertEqual(self.rpc("sql.finance",currency="USD",**spec)["net_cents"],"312")
        self.assertTrue(self.answer("Q2","348",dict(net,uri=sqluri),True)["accepted"])
        for q in ("Q1","Q8"):
            with self.assertRaises(Fault):
                self.answer(q,"348",dict(net,uri=sqluri))
        self.assertEqual(len(self.s.reports.snapshot(True)),8)
        doc = self.ws.require("calculation",net["proof"])
        doc["result"]["net_cents"]="400"
        with self.ws.transaction():
            self.ws.put("calculation",net["proof"],doc)
        with self.assertRaisesRegex(Fault,"复算"):
            self.s.reports.snapshot(True)

    def test_v02_real_rows_repeated_voucher_and_refund(self):
        contract = dict(self.agreement,amount=50,unit="wan",source_kind="chat")
        one = dict(self.paid,amount="5",unit="wan",note="甲🧭"*4100)
        two = dict(self.paid,amount="100000.00",unit="yuan",tx_id="B")
        ignored = [dict(one,source_kind="screenshot"),dict(one,tx_id="C",status="failed"),dict(one),
                   dict(two,project="别处"),dict(two,currency="USD"),dict(two,account="001")]
        a = self.write("约定.json",[contract])
        b = self.write("流水.json",[ignored[0],one,two,*ignored[1:]])
        c = self.write("退款.json",[dict(self.returned,amount=2_000_000)])
        before = self.proof(a,b,unit="wan",account="007")
        self.assertEqual(before["amount"],str(50-5-10))
        after = self.proof(a,b,c,unit="wan",account="007")
        self.assertEqual(after["amount"],str(50-5-10+2))
        self.assertEqual(after["counts"],dict(included=4,excluded=6,pending_review=0))
        rows = self.rows(after)
        self.assertEqual(rows[1]["attached_to"],2)
        self.assertEqual(rows[2]["raw"],one)
        self.assertEqual(rows[3]["location"]["locator"]["json_pointer"],"/records/2")
        self.assertEqual([x["exclusion_reason"] for x in self.rows(after,"excluded")],
                         ["duplicate_voucher","failed","duplicate_transaction"]+["out_of_scope"]*3)
        receipt, = self.rows(after,"receipt")
        self.assertEqual(receipt["policy"]["identity"],["channel","account","tx_id"])
        self.assertEqual(receipt["args"]["account"],"007")
        for field,amount in (("agreed","50"),("paid","15"),("refund","2"),("net_paid","13")):
            self.assertEqual(self.proof(a,b,c,field=field,unit="wan",account="007")["amount"],amount)
        self.rpc("questions.import",text="项目“青禾”应付余额，单位万元，保留 2 位小数")
        saved = self.answer("Q1","37.00",after,True)
        self.assertEqual(saved["verification"]["level"],"CALCULATED")
        self.assertIn("proof",saved["rule"])
        self.s.reports.export("json")
        with self.ws.transaction():
            self.ws.db.execute("UPDATE ledger_rows SET body='{}' WHERE proof=? AND seq=1",(after["proof"],))
        with self.assertRaisesRegex(Fault,"逐笔"):
            self.s.reports.snapshot(True)

    def test_conflict_unverified_row_missing_kind_unit_direction_and_incomplete_evidence(self):
        cases = [[dict(self.paid,source_kind="screenshot")],[self.paid,dict(self.paid,amount=312)],
                 [self.paid,dict(self.paid,source_kind="screenshot",amount=400)],
                 [self.paid,self.agreement],[self.paid,dict(self.paid,tx_id_reliable=False)],
                 [dict(self.paid,direction="in")],[dict(self.paid,amount="1.011",unit="yuan")],
                 [dict(self.paid,source_kind="unverified")],[self.paid,dict(self.returned,amount=400)]]
        for key in ("amount","project","currency","unit","kind","direction","tx_id","status","account"):
            cases.append([{k:v for k,v in self.paid.items() if k!=key}])
        self.rpc("questions.import",text="尚欠多少")
        for i,rows in enumerate(cases):
            with self.subTest(i=i):
                uri = self.write(f"样本{i}.json",[self.agreement,*rows])
                pending = self.proof(uri)
                self.assertEqual((pending["amount"],pending["status"]),(None,"pending_evidence"))
                self.assertTrue(pending["issues"])
                self.assertEqual([r["raw"] for r in self.rows(pending)],[self.agreement,*rows])
                with self.assertRaisesRegex(Fault,"不足"):
                    self.answer("Q1","0",pending)
        with self.assertRaises(Fault):
            self.proof(uri,uri)
        with self.assertRaises(Fault):
            self.proof(uri,expected_version=self.s.mobile.store.version()+1)
        with self.assertRaises(Fault):
            self.proof(uri,mapping={"amount":"unit"})

    def test_sqlite_renamed_columns_exact_large_values_and_reversals(self):
        src = self.src/"支付改名.bin"
        columns = ["kind","project","currency","unit","channel","account","tx_id","status","source_kind","direction",
                   "amount","already_reflected_in_net"]
        big = 10**28+123456789
        reversal = dict(self.returned,kind="reversal",tx_id="rev",amount=31,already_reflected_in_net=True)
        data = [dict(self.agreement,amount=str(big)),self.paid,reversal,
                dict(reversal,tx_id="rev2",already_reflected_in_net=False)]
        with closing(sqlite3.connect(src)) as db,db:
            db.execute(f"CREATE TABLE 明细({','.join(columns[:-2])},金额 TEXT,already_reflected_in_net,备注 BLOB)")
            db.executemany("INSERT INTO 明细 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           [[r.get(k) for k in columns]+[b"\x00\xff"] for r in data])
        uri = self.ingest(src)
        spec = dict(table="明细",mapping={"amount":"金额"})
        proof = self.proof(uri,**spec)
        self.assertEqual(proof["amount"],str(big-348+31))
        self.assertEqual(self.proof(uri,field="reversal",**spec)["amount"],"31")
        rows = self.rows(proof)
        self.assertEqual(rows[0]["raw"]["备注"]["hex"],"00ff")
        self.assertEqual(rows[1]["location"]["rowid"],2)
        self.assertEqual(rows[2]["exclusion_reason"],"already_reflected_in_net")
        self.rpc("questions.import",text='Q1 表名“明细”项目“青禾”应付余额，单位分')
        self.assertTrue(self.answer("Q1",str(big-348+31),proof,True)["accepted"])
        self.s.reports.snapshot(True)
        with self.assertRaises(Fault):
            self.proof(uri,table="wrong")

    def test_x5_multi_source_split_replacement_and_original_bytes_restored(self):
        a = self.write("约定.json",[self.agreement])
        b = self.write("收付款.json",[self.paid,self.returned])
        c = self.write("另一项目.json",[self.agreement,self.paid])
        self.rpc("questions.import",text="Q1 尚欠\nQ2 已付金额\nQ3 退款金额\nQ4 尚欠")
        for q,field,value in (("Q1","outstanding","361"),("Q2","paid","348"),("Q3","refund","13")):
            proof = self.proof(a,b,field=field)
            self.assertTrue(self.answer(q,value,proof,True)["accepted"])
        self.answer("Q4","348",self.proof(c),True)
        self.s.reports.snapshot(True)
        self.unchanged()
        src = self.src/"收付款.json"
        original = src.read_bytes()
        for data in (encode(dict(records=[dict(self.paid,amount=10)])),original):
            src.write_bytes(data)
            self.ingest(src)
            self.assertEqual([self.ws.require("question",f"Q{i}")["state"] for i in range(1,5)],
                             ["STALE","STALE","STALE","SUBMITTED"])
            with self.assertRaisesRegex(Fault,"STALE"):
                self.s.reports.snapshot(True)
            with self.assertRaises(Fault):
                self.answer("Q3","13",proof)

    def test_direct_jsonl_without_filename_hint_and_partial_array(self):
        data = [self.agreement,self.paid]
        raw = self.src/"业务导出.改名"
        raw.write_bytes(b"\n".join(map(encode,data)))
        proof = self.proof(self.ingest(raw))
        self.assertEqual(proof["cents"],"348")
        self.assertEqual([row["location"]["locator"]["line"] for row in self.rows(proof)],[1,2])
        partial = self.src/"破损明细"
        partial.write_bytes(encode(data)[:-1]+b',{"amount":')
        incomplete = self.proof(self.ingest(partial))
        self.assertEqual(incomplete["status"],"pending_evidence")
        self.assertEqual([row["raw"] for row in self.rows(incomplete,"included")],data)
        self.assertEqual(self.rows(incomplete,"pending_review")[0]["location"]["locator"]["complete_prefix"],2)

    def test_published_report_inputs_are_replayed_at_gate(self):
        path = self.src/"汇总.json"
        path.write_bytes(encode(dict(records=[self.agreement,self.paid])))
        self.before[path] = identity(path)
        self.s.engine.submit(self.src.parent,wait=True)
        uri = self.ws.nodes()["data"]["items"][0]["uri"]
        proof = self.proof(uri)
        rows = self.rows(proof)
        self.assertTrue(rows[0]["location"]["run_id"])
        self.rpc("questions.import",text="Q1 尚欠")
        self.assertTrue(self.answer("Q1","348",proof)["accepted"])
        with self.ws.transaction():
            self.ws.db.execute("""UPDATE mobile_observations SET body=json_set(body,'$.raw_fields.amount',300)
                                 WHERE run_id=? AND ordinal=1""",(rows[1]["location"]["run_id"],))
        with self.assertRaisesRegex(Fault,"规则发生变化"):
            self.answer("Q1","348",proof)
