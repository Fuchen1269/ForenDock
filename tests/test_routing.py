"""S1, S12. Schema routing and uncertainty are per table, never a database-wide first match."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from forendock.mobile.store import MobileStore
from forendock.service import Service
from scripts.blind_collect import pages
from tests.s15_cases import identity

WX = """CREATE TABLE message(msgId INTEGER PRIMARY KEY,talker,content,createTime);
INSERT INTO message VALUES(23,'wx_17','跑步课',1700000000000);"""
TG = """CREATE TABLE messages_v2(mid INTEGER PRIMARY KEY,uid,body,date);"""
TG_ROW = "INSERT INTO messages_v2 VALUES(23,12,'不同的课',1700000000);"
PH = "CREATE TABLE ZASSET(Z_PK INTEGER PRIMARY KEY,ZUUID,ZFILENAME);"


class RoutingTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source = self.root/"inputs"
        self.svc = Service(self.root/"case")
        self.addCleanup(self.svc.close)
        self.store = MobileStore(self.svc.ws)

    def db(self, rel, sql):
        path = self.source/rel
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path)
        try:
            conn.executescript(sql)
        finally:
            conn.close()
        return path

    def submit(self):
        def stamps():
            return {p: identity(p) for p in self.source.rglob("*") if p.is_file()}
        before = stamps()
        job = self.svc.engine.submit(self.source, wait=True)["data"]
        self.assertEqual(job["state"], "SUCCEEDED")
        self.assertEqual(job["warnings"], 0)
        self.assertEqual(stamps(), before)
        return job

    def rows(self, **params):
        return list(pages(self.svc, "mobile.messages", params))

    def tables(self):
        return list(pages(self.svc, "analysis.coverage", {"level": "table"}))

    def test_s12_four_contexts_and_empty_tables(self):
        for n, extra in enumerate(["", TG, TG+TG_ROW, PH]):
            self.db(f"device{n}/data/user/17/com.tencent.mm/MicroMsg.db", WX+extra)
        self.submit()
        self.assertEqual([r["body_text"] for r in self.rows(app_family="wechat")], ["跑步课"]*4)
        self.assertEqual({r["user_space"] for r in self.rows(app_family="wechat")}, {"user/17"})
        tg, = self.rows(app_family="telegram")
        self.assertEqual(tg["attribution"]["state"], "CONFLICT")
        self.assertIn("com.tencent.mm", tg["attribution"]["basis"])
        tables = self.tables()
        self.assertEqual(len(tables), 7)
        self.assertEqual(sum(r["state"] == "IDENTIFIED" for r in tables), 2)
        self.assertEqual([r["routing"]["parser"] for r in tables if r["table"] == "message"], ["wechat"]*4)
        self.assertTrue(all(r["routing"]["basis"] for r in tables))

    def test_mixed_nonempty_six_layouts_are_independent(self):
        self.db("renamed", WX + TG + TG_ROW + PH + """
            INSERT INTO ZASSET VALUES(6,'U','a.jpg');
            CREATE TABLE mr_chat(msgid,frienduin,senderuin,msg,msgtime);
            INSERT INTO mr_chat VALUES(23,'201','17','集体课',1700000000);
            CREATE TABLE messages(_id INTEGER PRIMARY KEY,key_id,key_remote_jid,text_data,message_type);
            INSERT INTO messages VALUES(1,'23','001@s.whatsapp.net','会话正文',0);
            CREATE TABLE CHATLOG(chat_id,msg_id,body_text,app_family);
            INSERT INTO CHATLOG VALUES('wx_17',23,'转述','wechat');
            CREATE TABLE metrics(msg_id INTEGER, body);
            INSERT INTO metrics VALUES(23, '统计干扰');
        """)
        self.submit()
        tables = {r["table"]: r for r in self.tables()}
        self.assertEqual(len(tables), 7)
        for table, app in [("message", "wechat"), ("messages_v2", "telegram"), ("ZASSET", "ios_photos"),
                           ("messages", "whatsapp"), ("mr_chat", "qq"), ("CHATLOG", "report")]:
            with self.subTest(table=table):
                self.assertEqual(tables[table]["routing"]["parser"], app)
                self.assertEqual((tables[table]["read"], tables[table]["projected"]), (1, 1))
        self.assertEqual(tables["metrics"]["state"], "UNPARSED")
        self.assertEqual(tables["metrics"]["routing"]["state"], "UNMATCHED")
        observations = self.store.observations()
        self.assertEqual(len(observations), 6)
        self.assertEqual(len({o["locator"]["table"] for o in observations}), 6)
        self.assertEqual([r["body_text"] for r in self.rows(view="report_only")], ["转述"])
        self.assertEqual({r.get("body_text") for r in self.rows(view="raw_only") if r.get("body_text")},
                         {"集体课", "会话正文", "不同的课", "跑步课"})
        self.assertEqual(self.submit()["cached"], 1)

    def test_s1_unknown_names_and_compatible_app_are_not_app_identity(self):
        self.db("moved", TG+TG_ROW)
        self.db("device2/data/user/0/com.other.compatible/renamed", TG+TG_ROW)
        self.db("device3/data/user/0/org.telegram.messenger/renamed", TG+TG_ROW)
        self.db("colliding", "CREATE TABLE messages_v2(flag, rate); INSERT INTO messages_v2 VALUES(1,5);")
        (self.source/"result.json").write_text(json.dumps({"messages": [{"id": 1, "text": "只有名称"}]}))
        self.submit()
        observations = self.store.observations()
        self.assertEqual(len(observations), 4)
        states = {r["relative"]: r["attribution"]["state"] for r in observations}
        self.assertEqual(states["moved"], "CANDIDATE")
        self.assertEqual(states["result.json"], "CANDIDATE")
        self.assertEqual(states["device2/data/user/0/com.other.compatible/renamed"], "COMPATIBLE")
        self.assertEqual(states["device3/data/user/0/org.telegram.messenger/renamed"], "PACKAGE")
        row, = [r for r in self.tables() if r["relative"] == "colliding"]
        self.assertEqual(row["state"], "UNPARSED")
        self.assertEqual(row["routing"]["state"], "UNMATCHED")
        self.assertTrue(any(r.get("value") == 5 or r.get("column") == "rate"
                            for r in pages(self.svc, "analysis.coverage",
                                           {"level": "field", "uri": row["source_uri"]})))
