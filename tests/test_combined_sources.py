"""Independent combinations for X3 and X6."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from forendock.native.database import table_page
from forendock.protocol import Fault
from forendock.service import Service
from scripts.blind_collect import pages
from scripts.verify_recovery import create
from tests.s15_cases import identity
from tests.test_large_sources import history_source
from tests.test_wechat_layers import FTS, ROOM, sample


class CombinedSources(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.svc = Service(self.root/"case")
        self.addCleanup(self.svc.close)

    def call(self,method,**params):
        return self.svc.call(method,params)["data"]

    def test_x3_equal_text_in_three_evidence_layers(self):
        path = sample(self.root/"input","drafts")
        original = path.parent/"chat-archive"
        _,live = create(original,4096,False)
        key,text,_ = sorted(live)[0]
        with closing(sqlite3.connect(path)) as db,db:
            db.execute(FTS)
            db.execute("INSERT INTO FTS5IndexMessage VALUES(?,?,?)",(key,ROOM,text))
            db.execute("UPDATE drafts SET msgId=?,content=?", (key,text))
        before = identity(path),identity(original)
        job = self.svc.engine.submit(self.root/"input",wait=True)["data"]
        self.assertFalse(job["warnings"])
        records = list(pages(self.svc,"mobile.messages",dict(text=text)))
        self.assertCountEqual([r["layer"] for r in records],["draft","index"])
        self.assertFalse(any(r["record_status"]=="deleted_row" for r in records))
        self.assertFalse(list(pages(self.svc,"mobile.messages",dict(text=text,layer="primary"))))
        uri = self.call("vfs.list",filter="chat-archive")["items"][0]["uri"]
        scan = self.call("sql.recover",uri=uri,wait=True)
        matches = [r for r in pages(self.svc,"sql.recovered",dict(id=scan["id"],state="LIVE_DUPLICATE"))
                   if text in r["values"]]
        self.assertEqual(len(matches),1)
        self.assertEqual((matches[0]["rowid"],matches[0]["matching_live_tables"]), (str(key),["LedgerMemo"]))
        self.assertEqual((identity(path),identity(original)),before)

    def test_x6_version_65_raw_location_derived_answer_and_mapping_revocation(self):
        path,wal = history_source(self.root,70)
        before = identity(path),identity(wal)
        self.svc.engine.submit(path.parent,wait=True)
        uri = next(n["uri"] for n in self.call("vfs.list")["items"] if n["kind"]=="sqlite")
        self.call("questions.import",text="Q1 [mobile] 第六十五次提交的正文")
        version = self.call("mobile.inventory")["state_version"]
        decision = self.call("mobile.decide",target_id=uri,expected_version=version,reason="核对本案映射",
                             action="confirm_mapping",mapping={"canonical_namespace":"teaching","chat_id":"user:12"})
        proof = dict(qid="Q1",uri=uri,table="messages_v2",line=1,evidence=dict(kind="cell",column="body",commit=65))
        for index in (64,70):
            self.assertFalse(self.call("answer.verify",value=f"版次{index}",**proof)["accepted"])
        answer = self.call("answer.submit",value="版次65",command="sql.locate",**proof)
        self.assertTrue(answer["accepted"])
        selected = self.call("sql.snapshot",uri=uri,commit=65)
        page = table_page(self.svc.ws.resolve(selected["data_uri"]),"messages_v2",0,5)
        self.assertIn("版次65",page["rows"][0])
        self.assertEqual(self.call("sql.finance",uri=uri,table="messages_v2",column="cents",commit=65)["net_cents"],"845")
        cell = self.call("sql.locate",uri=uri,table="messages_v2",line=1,commit=65)["items"][0]
        start,end = cell["byte_range"]
        self.assertIn("版次65".encode(),wal.read_bytes()[start:end])
        self.call("mobile.decide",target_id=uri,action="revert",reason="取消同源推断",expected_version=decision["version"])
        self.assertEqual(self.call("questions.list")["items"][0]["state"],"STALE")
        self.assertEqual(self.call("answer.evidence",id=answer["id"])["state"],"STALE")
        self.assertEqual((identity(path),identity(wal)),before)
