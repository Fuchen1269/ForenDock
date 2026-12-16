"""S17. Count primary records, physical FTS, drafts and quotes independently."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from forendock.mobile.store import MobileStore
from forendock.mobile.wechat import XML_DEPTH, XML_NODES, _xml
from forendock.protocol import BUDGET, FRAME, Fault, encode
from forendock.service import Service
from scripts.blind_collect import pages
from tests.device_cases import DeviceCase
from tests.s15_cases import identity

ROOM = "music@chatroom"
BASE = """CREATE TABLE rcontact(username TEXT, nickname TEXT);
INSERT INTO rcontact VALUES ('wx_11','小白'),('wx_22','小白'),('music@chatroom','合唱课');
CREATE TABLE message(msgId INTEGER PRIMARY KEY,msgSvrId INTEGER,talker TEXT,content TEXT,createTime INTEGER,
                     sender TEXT,isSend INTEGER,type INTEGER,isDeleted INTEGER,imgPath TEXT);"""
CARD = "<msg><appmsg><type>57</type><refermsg><svrid>{}</svrid></refermsg></appmsg></msg>"
FTS = "CREATE VIRTUAL TABLE FTS5IndexMessage USING fts5(msgId,talker,content);"
ROWS = [(1, 9001, "wx_11:\n排练", "wx_22", 0, 1, 0, "cover.jpg"),
        (2, 9002, CARD.format(9001), None, 1, 49, 0, None),
        (3, 9003, CARD.format(1), None, 0, 49, 0, None),
        (4, 9004, "<msg><appmsg>bad", None, 0, 49, 0, None),
        (5, 9005, "<appmsg><wcpayinfo><feedesc>￥12.01</feedesc></wcpayinfo></appmsg>", None, 0, 49, 0, None),
        (6, 9006, "取消排练", None, 0, 1, 1, None),
        (7, 9007, "入群提示", None, None, 10000, 0, None)]


def sample(root, variant):
    path = root/"phone1/data/user/10/com.tencent.mm/MicroMsg/account18/MicroMsg.db"
    path.parent.mkdir(parents=True)
    db = sqlite3.connect(path)
    try:
        with db:
            db.executescript(BASE)
            db.executemany("INSERT INTO message VALUES(?,?,'music@chatroom',?,1700000001000,?,?,?,?,?)", ROWS)
            if variant in ("integer", "text"):
                db.execute(FTS)
                db.executemany("INSERT INTO FTS5IndexMessage VALUES(?,?,?)",
                               [(1 if variant == "integer" else "1", ROOM, "索引排练"), (8, ROOM, "仅在索引")])
            if variant == "external":
                db.executescript("""CREATE VIRTUAL TABLE FTS5IndexMessage USING
                      fts5(msgId,talker,content,content=message,content_rowid=msgId);
                      INSERT INTO FTS5IndexMessage(FTS5IndexMessage) VALUES('rebuild');""")
            if variant in ("drafts", "notes"):
                db.execute(f"CREATE TABLE {variant}(msgId,talker,content)")
                db.execute(f"INSERT INTO {variant} VALUES(1,?,'草稿专用词')", (ROOM,))
    finally:
        db.close()
    return path


class WechatLayers(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def load(self, variant="integer", extra=None):
        base = self.root/variant
        path = sample(base/"src", variant)
        if extra:
            extra(path)
        start = identity(path)
        svc = self.svc = Service(base/"case")
        self.addCleanup(svc.close)
        job = svc.engine.submit(base/"src", wait=True)["data"]
        self.assertEqual((job["state"], job["warnings"]), ("SUCCEEDED", 0))
        self.assertEqual(identity(path), start)
        self.store = MobileStore(svc.ws)

    def rows(self, **params):
        return list(pages(self.svc, "mobile.messages", params))

    def test_s17_five_independent_variants(self):
        for variant, expected in [("integer", (2, 1, 8, 1)), ("text", (2, 2, 9, 0)),
                                  ("external", (0, 0, 7, 0)), ("drafts", (0, 0, 7, 0)), ("notes", (0, 0, 7, 0))]:
            with self.subTest(variant=variant):
                self.load(variant)
                run, = self.store.runs()
                summary = run["summary"]
                self.assertEqual(summary["primary_count"], 7)
                links = [r for r in self.store.relations() if r["relation"] == "indexes"]
                self.assertEqual((summary["fts_count"], summary["fts_supplemental_count"],
                                  summary["deduplicated_count"], len(links)), expected)
                self.assertEqual(len(self.rows(layer="primary")), 7)
                index = self.rows(layer="index")
                self.assertEqual(len(index), expected[0])
                self.assertTrue(all(r["source_kind"] == "fts_index" and
                                    r["locator"]["storage_table"] == "FTS5IndexMessage_content" for r in index))
                self.assertEqual(len(self.rows(chat_id=ROOM, layer="primary", msg_id="1")), 1)
                if variant == "external":
                    self.assertTrue(summary["partial"])
                    self.assertEqual(summary["coverage_issues"]["FTS5IndexMessage"], "fts_content_unavailable")
                if variant == "drafts":
                    draft, = self.rows(text="草稿专用词")
                    self.assertEqual((draft["layer"], draft["event_type"], draft["record_status"]),
                                     ("draft", "draft", "draft"))
                    self.assertFalse(self.rows(text="草稿专用词", layer="primary"))
                if variant == "notes":
                    self.assertFalse(self.rows(text="草稿专用词"))
                self.assertEqual(len(self.rows(layer="identity")), 3)
                self.assertEqual(self.rows(layer="primary", msg_id="1")[0]["body_text"], "排练")

    def test_server_key_in_quote_not_local_key_or_index(self):
        self.load()
        messages = {r["msg_id"]: r for r in self.rows(layer="primary")}
        self.assertEqual((messages[1]["local_msg_id"], messages[1]["server_msg_id"]), (1, 9001))
        self.assertEqual(messages[1]["direction"], "RECEIVED")
        self.assertEqual(messages[2]["direction"], "SENT")
        self.assertEqual(messages[7]["direction"], "UNKNOWN")
        self.assertEqual(messages[1]["sender_id"], "wx_11")
        self.assertEqual(messages[1]["sender_candidates"], ["wx_11", "wx_22"])
        self.assertTrue(messages[1]["sender_conflict"])
        self.assertEqual(messages[4]["record_status"], "partial")
        self.assertEqual(messages[6]["event_type"], "deleted_row")
        self.assertEqual(messages[7]["event_type"], "system_event")
        raw = {r["msg_id"]: r for r in self.store.observations() if r["source_kind"] == "primary_table"}
        self.assertIs(raw[5]["fields"]["settlement_confirmed"], False)
        self.assertEqual(raw[1]["raw_fields"]["content"], "wx_11:\n排练")
        self.assertEqual(raw[1]["raw_fields"]["sender"], "wx_22")
        for key, count in [(2, 1), (3, 0)]:
            trace = list(pages(self.svc, "mobile.trace", {"obs_id": messages[key]["obs_id"]}))
            related = [r["value"] for r in trace if r["section"] == "related" and
                       r["value"].get("source_kind") == "primary_table" and r["value"].get("msg_id") == 1]
            self.assertEqual(len(related), count)
            relation, = [r["value"] for r in trace if r["section"] == "relations"
                         and r["value"].get("obs_id") == messages[key]["obs_id"] and
                         r["value"]["relation"] == "quote_reply"]
            self.assertEqual(relation["key_type"], "server_msg_id")
            self.assertEqual(relation["resolution"], "RESOLVED" if count else "MISSING")
        with self.assertRaises(Fault):
            self.rows(layer="invalid")

    def test_group_members_types_and_ambiguous_server_target(self):
        def extra(path):
            db = sqlite3.connect(path)
            with db:
                db.executescript("""CREATE TABLE chatroom(chatroomname,memberlist,roomowner,displayname);
                    INSERT INTO chatroom VALUES('music@chatroom','wx_11;wx_22','wx_11','甲;乙');
                    INSERT INTO message VALUES(9,9001,'music@chatroom','另一记录',1,NULL,1,1,0,NULL);""")
                card = "<appmsg><type>6</type><title>歌词.pdf</title><appattach><totallen>300</totallen></appattach></appmsg>"
                db.executemany("INSERT INTO message VALUES(?,NULL,'wx_22',?,1,NULL,0,?,0,NULL)",
                               [(10, card, 49), (11, None, 34), (12, None, 43), (13, None, 3)])
            db.close()
        self.load("extra", extra)
        members = self.rows(layer="member")
        self.assertEqual({r["sender_id"] for r in members}, {"wx_11", "wx_22"})
        self.assertEqual({r["sender_name"] for r in members}, {"小白"})
        self.assertEqual({r["chat_id"] for r in members}, {ROOM})
        self.assertEqual({r["msg_id"]: r["media_type"] for r in self.rows(layer="primary", chat_id="wx_22")},
                         {10: "file", 11: "voice", 12: "video", 13: "image"})
        quote = next(r for r in self.store.relations() if r.get("msg_id") == "9001")
        self.assertEqual(quote["resolution"], "AMBIGUOUS")
        self.assertNotIn("target_obs_id", quote)

    def test_same_name_without_virtual_storage_is_only_a_candidate(self):
        def extra(path):
            db = sqlite3.connect(path)
            with db:
                db.executescript("""CREATE TABLE FTS5IndexMessage(msgId, talker, content);
                  INSERT INTO FTS5IndexMessage VALUES(1,'music@chatroom','待核索引');
                  CREATE TABLE chatroom_member(room_id,member_id);
                  INSERT INTO chatroom_member VALUES('music@chatroom','wx_11');""")
            db.close()
        self.load("candidate", extra)
        self.assertEqual(self.store.runs()[0]["summary"]["fts_count"], 0)
        self.assertFalse(self.rows(layer="index"))
        item, = self.rows(layer="index_candidate")
        self.assertEqual((item["body_text"], item["record_status"]), ("待核索引", "candidate"))
        member, = self.rows(layer="member")
        self.assertEqual((member["chat_id"], member["sender_id"]), (ROOM, "wx_11"))
        self.assertTrue(any(u["error"] == "unverified_index_structure" for u in self.store.unknowns()))


class WechatCards(DeviceCase):
    def messages(self, *contents, extra=""):
        db = self.database("phone10/data/user/0/com.tencent.mm/MicroMsg/account11/MicroMsg.db", BASE + extra)
        with closing(sqlite3.connect(db)) as con, con:
            con.executemany("INSERT INTO message VALUES(?,?,?, ?,1700000000123,NULL,0,49,0,NULL)",
                            [(i, 9000+i, ROOM, value) for i, value in enumerate(contents, 1)])
        self.inputs[db] = identity(db)
        self.submit()
        self.store = MobileStore(self.ws)
        self.assertEqual(self.store.runs()[0]["summary"]["primary_count"], len(contents))
        return [r for r in self.store.observations() if r["source_kind"] == "primary_table"]

    def test_ordered_xml_forwarded_items_paths_attributes_and_embedded_text(self):
        inner = ("<recordinfo><datalist count='2'><dataitem datatype='1'><text>首</text>"
                 "<text>次</text><secret>0001</secret></dataitem>间隔"
                 "<dataitem datatype='6'><title>文件.pdf</title><title>同名</title></dataitem></datalist></recordinfo>")
        card = ("<msg><appmsg><type>19</type><title>A</title><des>描述</des><title>B</title>"
                f"<recorditem>{inner}</recorditem><recorditem><![CDATA[{inner}]]></recorditem>"
                "</appmsg></msg>")
        message, = self.messages("wx_11:\n"+card)
        self.assertEqual((message["event_type"], message["sender_id"]), ("merged_forward", "wx_11"))
        self.assertEqual(message["raw_fields"]["content"], "wx_11:\n"+card)
        fields = message["fields"]
        self.assertEqual(fields["title"], ["A", "B"])
        self.assertEqual(len(fields["recorditem"]), 2)
        for item in fields["recorditem"]:
            first, second = item["recordinfo"]["datalist"]["dataitem"]
            self.assertEqual((first["text"], first["secret"], second["title"]), (["首", "次"], "0001", ["文件.pdf", "同名"]))
        nodes = {tuple(n["xml_path"]): n for n in fields["xml_nodes"]}
        self.assertEqual(len(nodes), len(fields["xml_nodes"]))
        base = ("msg", "appmsg", "recorditem")
        self.assertEqual(nodes[base+(1,)]["text"], inner)
        self.assertTrue(nodes[base+(1,)]["embedded"])
        for i in range(2):
            path = base+(i, "recordinfo", "datalist", "dataitem", 0)
            self.assertEqual((nodes[path]["attributes"], nodes[path]["tail"]), ({"datatype": "1"}, "间隔"))
            self.assertEqual(nodes[path+("text", 1)]["text"], "次")
        details = self.details(message, "field_values")
        locator, = [d["locator"] for d in details if d["field"] == "recorditem"]
        self.assertEqual(locator["column"], "content")
        self.assertEqual(locator["xml_paths"], [[*base, 0], [*base, 1]])
        self.assertEqual(self.record(message)["fields"], fields)
        cursor = 0
        while cursor is not None:
            page = self.s.call("activity.get", dict(obs_id=message["obs_id"], run_id=message["run_id"], cursor=cursor))
            self.assertLessEqual(len(encode(page["data"])), BUDGET)
            self.assertLessEqual(len(encode(page)), FRAME)
            following = page["data"]["next"]
            self.assertTrue(following is None or following > cursor)
            cursor = following

    def test_multi_record_pat_in_system_and_app_message(self):
        records = [dict(fromUser="wx_11", pattedUser="wx_22", template="甲拍乙", createTime="001", svrId="09"),
                   dict(fromUser="wx_22", pattedUser="wx_11", template="乙拍甲", createTime="002", svrId="10")]
        payload = "".join("<record>"+"".join(f"<{k}>{v}</{k}>" for k, v in r.items())+"</record>" for r in records)
        pat = f"<patmsg><session>{ROOM}</session><records>{payload}</records></patmsg>"
        messages = self.messages(f"<sysmsg type='pat'>{pat}</sysmsg>", f"<msg><appmsg>{pat}</appmsg></msg>")
        self.assertEqual(len(messages), 2)
        for message in messages:
            fields = message["fields"]
            self.assertEqual(message["event_type"], "pat_message")
            self.assertEqual(fields["patmsg"]["session"], ROOM)
            self.assertEqual(fields["patmsg"]["records"]["record"], records)
            self.assertIsNone(message["parent_msg_id"])
            self.assertEqual([n["xml_path"][-2] for n in fields["xml_nodes"] if n["xml_path"][-1] == "svrId"], [0, 1])

    def test_only_outer_quote_can_create_a_server_edge(self):
        inner = "<refermsg><svrid>9002</svrid><wcpayinfo><paysubtype>3</paysubtype></wcpayinfo></refermsg>"
        quote = f"<refermsg><svrid>9001</svrid>{inner}<content><![CDATA[<appmsg>{inner}</appmsg>]]></content></refermsg>"
        parent, reply, ambiguous, repeated = self.messages("原消息", f"<appmsg>{quote}</appmsg>",
            f"<appmsg>{inner}{quote}</appmsg>", "<appmsg><refermsg><svrid>9001</svrid><svrid>9002</svrid></refermsg></appmsg>")
        self.assertEqual(reply["parent_msg_id"], "9001")
        nested = reply["fields"]["refermsg"]
        self.assertEqual(nested["refermsg"], nested["content"]["appmsg"]["refermsg"])
        self.assertNotIn("payment_state", reply["fields"])
        edge, = self.store.relations()
        self.assertEqual((edge["obs_id"], edge["target_obs_id"]), (reply["obs_id"], parent["obs_id"]))
        for row in (ambiguous, repeated):
            self.assertEqual((row["record_status"], row["parent_msg_id"]), ("partial", None))
        self.assertEqual(repeated["fields"]["refermsg"]["svrid"], ["9001", "9002"])

    def test_transfer_states_and_receipts_require_a_statement(self):
        card = ("<appmsg><type>2000</type><wcpayinfo><paysubtype>{}</paysubtype><feedesc>￥12.01</feedesc>"
                "<transferid>0009</transferid><invalidtime>1</invalidtime><begintransfertime>0</begintransfertime>"
                "<pay_memo>已确认收款</pay_memo>{}</wcpayinfo></appmsg>")
        red = "<appmsg><type>2001</type><wcpayinfo><paysubtype>10001</paysubtype><sendid>001</sendid></wcpayinfo></appmsg>"
        records = self.messages(*(card.format(code, "") for code in ("1", "3", "4")),
                                card.format("1", "<paystatus>expired</paystatus>"), red, card.format("999", ""),
                                card.format("1", "<paysubtype>3</paysubtype>"))
        self.assertEqual([r["fields"]["payment_state"] for r in records],
                         ["initiated", "receipt_confirmed", "returned", "expired", "red_packet", "unknown", "unknown"])
        self.assertTrue(all(r["event_type"] == "payment_card" and r["fields"]["settlement_confirmed"] is False
                            for r in records))
        self.assertEqual(records[0]["fields"]["wcpayinfo"],
                         dict(paysubtype="1", feedesc="￥12.01", transferid="0009", invalidtime="1",
                              begintransfertime="0", pay_memo="已确认收款"))
        self.assertEqual(records[4]["fields"]["wcpayinfo"]["sendid"], "001")
        self.assertEqual(records[-1]["fields"]["wcpayinfo"]["paysubtype"], ["1", "3"])
        vouchers = [dict(r["fields"]["ledger_voucher"], account="甲") for r in records[:2]]
        self.assertTrue(all(v["kind"] == "voucher" and v["tx_id"] == "0009" for v in vouchers))
        agreement = dict(kind="agreement", amount=5000, unit="cents")
        pending = self.call("mobile.ledger", entries=[agreement, *vouchers])
        self.assertEqual((pending["status"], pending["totals"][0]["confirmed_payment_cents"]), ("pending_evidence", 0))
        payment = dict(kind="payment", amount=1201, unit="cents", channel="wechat", account="甲", tx_id="0009",
                       source_kind="statement", direction="out", status="posted")
        settled = self.call("mobile.ledger", entries=[agreement, *vouchers, payment])
        self.assertEqual(settled["counts"], dict(included=2, excluded=2, pending_review=0))
        self.assertEqual(settled["totals"][0]["outstanding_cents"], 3799)

    def test_bounded_xml_keeps_raw_bad_cards_and_valid_neighbors(self):
        malformed = ["<appmsg>"+"<x>"*XML_DEPTH+"值"+"</x>"*XML_DEPTH+"</appmsg>",
                     "<appmsg>"+"<x/>"*XML_NODES+"</appmsg>",
                     '<!DOCTYPE appmsg [<!ENTITY t "未展开">]><appmsg><title>&t;</title></appmsg>',
                     "<appmsg><title>保留</title><recorditem><![CDATA[<recordinfo>]]></recorditem></appmsg>"]
        records = self.messages(*malformed, "尾行")
        self.assertEqual([r["raw_fields"]["content"] for r in records], [*malformed, "尾行"])
        self.assertEqual([r["record_status"] for r in records], ["partial"]*4+["present"])
        self.assertEqual(records[-2]["fields"]["title"], "保留")
        self.assertEqual(len([u for u in self.store.unknowns() if u["error"] == "invalid_appmsg"]), 4)
        with self.assertRaises(Fault):
            _xml("<appmsg>"+"文"*350000+"</appmsg>")

    def test_repeated_business_tags_do_not_override_derived_fields(self):
        card = ("<msg><title>外层</title><appmsg><title>业务标题</title>"
                "<settlement_confirmed>true</settlement_confirmed><settlement_confirmed>text</settlement_confirmed>"
                "<wcpayinfo><paysubtype>3</paysubtype></wcpayinfo>"
                "<wcpayinfo><paysubtype>1</paysubtype></wcpayinfo></appmsg></msg>")
        row, = self.messages(card)
        fields = row["fields"]
        self.assertEqual(fields["appmsg_extra"]["settlement_confirmed"], ["true", "text"])
        self.assertIs(fields["settlement_confirmed"], False)
        self.assertEqual(fields["payment_state"], "unknown")
        self.assertEqual(fields["wcpayinfo"], [dict(paysubtype="3"), dict(paysubtype="1")])
        self.assertNotIn("tx_id", fields["ledger_voucher"])
        title, = [d for d in self.details(row, "field_values") if d["field"] == "title"]
        self.assertEqual((title["value"], title["locator"]["xml_path"]), ("业务标题", ["msg", "appmsg", "title"]))

    def test_social_records_have_separate_ids_and_layers(self):
        self.messages("同号聊天", extra="""
           CREATE TABLE SnsInfo(snsId, userName, createTime, content, url, md5);
           INSERT INTO SnsInfo VALUES(1, '作者', 1700000000, '动态', 'https://example.invalid/post', '0123456789abcdef0123456789abcdef');
           CREATE TABLE SnsComment(snsId, commentId, fromUser, createTime, comment);
           INSERT INTO SnsComment VALUES(1, '001', '回复人', 1700000001001, '评论');
           CREATE TABLE FavItemInfo(favId, sourceUserName, createTime, title, sourceUrl, attachmentMD5);
           INSERT INTO FavItemInfo VALUES(1,'来源账号',1700000002,'收藏','https://example.invalid/fav','a123456789abcdef0123456789abcdef');
        """)
        summary = self.store.runs()[0]["summary"]
        self.assertEqual(summary["deduplicated_count"], 1)
        self.assertEqual(summary["wechat_layers"], dict(primary_table=1, social_feed=1, social_comment=1, favorite_item=1))
        self.assertEqual(len(self.rows("mobile.messages", msg_id="1")), 1)
        self.assertEqual(len(self.rows("mobile.messages", layer="primary")), 1)
        self.assertEqual(len(self.events()), 3)
        self.assertEqual(len(self.events(with_messages=True)), 4)
        for event, text, author in [("social_feed", "动态", "作者"), ("social_comment", "评论", "回复人"),
                                    ("favorite_item", "收藏", "来源账号")]:
            activity, = self.events(event)
            mobile, = self.rows("mobile.messages", layer=event)
            self.assertEqual((mobile["source_kind"], mobile["event_type"], mobile["obs_id"]),
                             (event, event, activity["obs_id"]))
            self.assertEqual((activity["sender"], activity["preview"]), (author, text))
            record = self.record(activity)
            self.assertIsNone(record["msg_id"])
            fields = record["fields"]
            if event == "social_comment":
                self.assertEqual((fields["sns_id"], fields["comment_id"]), (1, "001"))
                self.assertEqual((activity["sec"], activity["nano"]), (1700000001, 1000000))
            else:
                self.assertEqual(fields["sns_id" if event == "social_feed" else "favorite_id"], 1)
                self.assertEqual(fields["url"], record["raw_fields"]["url" if event == "social_feed" else "sourceUrl"])
                self.assertEqual(fields["attachment_md5"], record["raw_fields"]["md5" if event == "social_feed" else "attachmentMD5"])

    def test_social_names_without_matching_layout_are_not_chat_or_activity(self):
        self.messages("唯一消息", extra="""
            CREATE TABLE SnsInfo(id, content); INSERT INTO SnsInfo VALUES('x','无业务键或来源列');
            CREATE TABLE SnsComment(snsId, unknown); INSERT INTO SnsComment VALUES(1,'缺内容与来源');
            CREATE TABLE FavItemInfo(favId, z); INSERT INTO FavItemInfo VALUES(1,'无业务列');
        """)
        self.assertFalse(self.events())
        self.assertEqual(self.store.runs()[0]["summary"]["wechat_layers"], {"primary_table": 1})

    def test_social_table_name_does_not_promote_a_virtual_index(self):
        self.messages("主消息", extra="""
            CREATE VIRTUAL TABLE SnsInfo USING fts5(snsId, userName, content);
            INSERT INTO SnsInfo VALUES(1,'作者','仅存索引');
        """)
        self.assertFalse(self.events())
        index, = self.rows("mobile.messages", layer="index")
        self.assertEqual((index["body_text"], index["record_status"]), ("仅存索引", "indexed"))
        self.assertFalse(self.rows("mobile.messages", layer="social_feed"))
        summary = self.store.runs()[0]["summary"]
        self.assertEqual((summary["fts_count"], summary["deduplicated_count"]), (0, 1))
        self.assertEqual(summary["wechat_layers"]["social_index"], 1)
