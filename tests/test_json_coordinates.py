"""Compare recorded physical windows with independent lexemes, including multi-byte code points."""
from __future__ import annotations

import codecs
import io
import json
from unittest.mock import patch

from forendock.mobile.stream_json import read_json
from tests.device_cases import DeviceCase


class JSONCoordinates(DeviceCase):
    def test_desktop_array_exact_raw_member_and_escaped_pointer(self):
        one='{"id":17,"text":"🧭原文","date_unixtime":"1660000000"}'
        two='{\n "id":9007199254740993, "a/b~" :  "四\\u6708🧭", "text":"报表尾", "n":2.9500e+3 }'
        for i,(codec,prefix) in enumerate([("utf-8",codecs.BOM_UTF8),("gb18030",b"")]):
            raw=prefix+('{\n"chats": {"list":[{"messages":[\n   '+one+',\r\n\t'+two+
                        '],"id":"room","type":"personal_chat","name":"研讨会"}]}}').encode(codec)
            path=self.file(f"device{i}/desktop/telegram/result.json",raw)
            with patch("forendock.mobile.stream_json.BLOCK",17):
                self.submit()
            run=next(r for r in self.s.mobile.store.runs() if self.ws.resolve(r["source_uri"])==path)
            a,b=self.s.mobile.store.observations(run_id=run["run_id"])
            for item,expected,line in ((a,one,3),(b,two,4)):
                loc=item["locator"]
                start,end=loc["byte_range"]
                self.assertEqual((loc["offset"],loc["line"]),(start,line))
                self.assertEqual(raw[start:end],expected.encode(codec))
            self.assertEqual(b["raw_fields"]["a/b~"],"四月🧭")
            self.assertEqual(b["raw_fields"]["n"],"2.9500e+3")
            values=self.s.mobile.store.field_values(run_id=run["run_id"],obs_id=b["obs_id"])
            data={r["path"][1]:r["locator"] for r in values if r["path"][0]=="raw_fields"}
            for key,lexeme in (("n","2.9500e+3"),("id","9007199254740993"),("a/b~",'"四\\u6708🧭"')):
                loc=data[key]
                start,end=loc["byte_range"]
                self.assertEqual(loc["offset"],start)
                self.assertEqual(raw[start:end],lexeme.encode(codec))
                self.assertEqual(loc["line"],5)
            self.assertEqual(data["a/b~"]["json_pointer"],"/chats/list/0/messages/1/a~1b~0")

    def test_array_and_jsonl_keep_bytes_when_previous_line_failed(self):
        row='{"chat_id":"03","msg_id":9,"body":"主值"}'
        for kind,text in (("jsonl"," \t{bad}\r\n\n   "+row+"\r\n"),("json"," [\r\n    "+row+"  ] ")):
            raw=codecs.BOM_UTF8+text.encode()
            with read_json(io.BytesIO(raw),lambda:None,lines=kind=="jsonl") as doc:
                records=list(doc["records"])
            if kind=="jsonl":
                self.assertIn("reason",records[0])
                self.assertEqual(records[0]["byte_range"],[0,raw.index(b"\n")+1])
            result=records[-1]
            self.assertEqual(result["value"],json.loads(row))
            begin,end=result["byte_range"]
            self.assertEqual((begin,raw[begin:end]),(raw.index(row.encode()),row.encode()))

    def test_record_over_block_boundary_and_invalid_tail(self):
        first='{"text":"'+"你"*32001+'","id":1}'
        source=('{ "messages": ['+first+', {"bad": }]}').encode()
        with read_json(io.BytesIO(source),lambda:None) as doc:
            array=doc["document"]["messages"]
            (row,loc,positions),=array.located()
            self.assertEqual(list(array),[row])
            self.assertEqual(doc["issue"]["complete_prefix"],1)
            self.assertGreaterEqual(doc["issue"]["offset"],loc["byte_range"][1])
            start,end=positions["text"]["byte_range"]
            self.assertEqual(source[start:end],('"'+row["text"]+'"').encode())

    def test_version_replaces_small_and_segmented_runs_with_exact_invalidation(self):
        from forendock.protocol import Fault
        self.file("exports/result.json",'{"id":7,"messages":[{"id":1,"text":"核对"}]}')
        self.file("reports/report.jsonl",('{"chat_id":7,"msg_id":1,"body":"第二"}\n')*530)
        self.database("device/android/data/user/0/org.telegram.messenger/chat.db",
                      "CREATE TABLE messages_v2(mid INTEGER PRIMARY KEY, uid, body, data);"
                      "INSERT INTO messages_v2 VALUES(15,13,'库内',NULL);")
        self.file("control.txt","对照")
        self.submit()
        self.assertEqual(self.submit()["cached"],4)
        def runs():
            return {r["context"]["relative"].split("/")[-1]:r for r in self.s.mobile.store.runs()}
        before=runs()
        self.assertEqual(set(before),{"result.json","report.jsonl","chat.db"})
        self.call("questions.import",text="Q1 [mobile] 导出\nQ2 [mobile] 原库")
        for qid,name in (("Q1","result.json"),("Q2","chat.db")):
            run=before[name]
            row,=self.s.mobile.store.observations(run_id=run["run_id"])
            self.call("answer.submit",qid=qid,value=row["body_text"],uri=run["source_uri"],command="原始消息",
                      evidence=dict(kind="mobile",run_id=run["run_id"],obs_id=row["obs_id"],path=["body_text"]))
        def states():
            return [q["state"] for q in self.call("questions.list")["items"]]
        self.assertEqual(states(),["SUBMITTED","SUBMITTED"])
        with patch("forendock.mobile.stream_json.PROJECTION_VERSION","next-json"):
            self.assertEqual(self.submit()["cached"],2)
            after=runs()
            for name in ("result.json","report.jsonl"):
                self.assertNotEqual(before[name]["run_id"],after[name]["run_id"])
                self.assertIn("next-json",after[name]["parser_version"])
            self.assertEqual(states(),["STALE","SUBMITTED"])
            with self.assertRaises(Fault):
                self.call("report.export",format="md")
            self.assertEqual(self.submit()["cached"],4)
            with patch("forendock.sqlite_values.STORAGE_VERSION","next-sql"):
                self.assertEqual(self.submit()["cached"],3)
                current=runs()
                self.assertIn("next-sql",current["chat.db"]["parser_version"])
                self.assertEqual(states(),["STALE","STALE"])
                self.assertEqual(self.submit()["cached"],4)

    def test_search_and_submission_point_to_real_lexeme_not_identical_text(self):
        from forendock.protocol import Fault
        raw=(' [\n { "chat_id":7, "msg_id":9, "body":"\\u56db月", "same":"四月",\n'
             '  "a/b~": [ "四月", {"签名" : "\\u56db月"}] }\n]').encode()
        self.file("report.json",raw)
        self.submit()
        run,=self.s.mobile.store.runs()
        item,=self.s.mobile.store.observations()
        doc,=self.rows("mobile.messages",text="四月")
        hits={tuple(hit["path"]):hit["locator"] for hit in doc["hits"]}
        for key,lexeme in (("body",b'"\\u56db'+ '月"'.encode()),("same",'"四月"'.encode())):
            pos=hits["raw_fields",key]
            self.assertEqual(pos["offset"],raw.index(lexeme))
            self.assertEqual(raw[slice(*pos["byte_range"])],lexeme)
        self.call("questions.import",text="Q1 [mobile] 嵌套\nQ2 [mobile] 正文")
        for qid,keys,offset,path in (("Q1",["raw_fields","a/b~",1,"签名"],raw.rindex(b'"\\u56db'),"/0/a~1b~0/1/签名"),
                                    ("Q2",["body_text"],raw.index(b'"\\u56db'),"/0/body")):
            args=dict(uri=run["source_uri"],qid=qid,value="四月",command="字节复读",
                      evidence=dict(kind="mobile",run_id=run["run_id"],obs_id=item["obs_id"],path=keys))
            with self.assertRaises(Fault):
                self.call("answer.submit",offset=raw.index('"四月"'.encode()),**args)
            answer=self.call("answer.submit",offset=offset,**args)
            parts=[]
            pos=0
            while pos is not None:
                page=self.call("answer.evidence",id=answer["id"],cursor=pos)
                pos=page["next"]
                parts.append(page["text"])
            ref=json.loads("".join(parts))["source_lexeme"]
            self.assertEqual((ref["json_pointer"],ref["offset"]),(path,offset))
            self.assertEqual(raw[slice(*ref["byte_range"])],'"\\u56db月"'.encode())
            self.assertEqual(ref["line"],3 if qid=="Q1" else 2)
        self.call("report.export",format="md")
