"""Full Desktop trees, original JSON coordinates, conflicting text and broken sibling records."""
from __future__ import annotations

import codecs
import json
from unittest.mock import patch

from forendock.field_proof import _mobile
from forendock.mobile.apps import parse_export
from forendock.protocol import encode
from tests.device_cases import DeviceCase


def export():
    return {"chats":{"list":[
        {"messages":[{"id":7,"text":["初",{"type":"bold","text":"稿"}],"text_entities":[{"type":"plain","text":"另一版"}],
                      "from":"赵","from_id":"user55","edited_unixtime":"1720000112","reply_to_message_id":9,
                      "reply_to_peer_id":"channel660","forwarded_from":"外部来源","forwarded_from_id":"channel900",
                      "via_bot":"bot_A","media_type":"video_file","file":"video/a.mp4","file_size":7,
                      "reactions":[{"type":"emoji","count":1,"emoji":"🌙"}]},
                     {"id":8,"type":"service","action":"pin_message","actor_id":"user55","message_id":7}],
         "name":"群聊","type":"public_supergroup","id":22}]},
        "left_chats":{"list":[{"name":"已退出频道","type":"public_channel","id":660,
                               "messages":[{"id":9,"text":"有记录","type":"message"}]}]},
        "personal_information":{"user_id":22,"first_name":"自己","bio":"简介保真"},
        "contacts":{"about":"导出范围","list":[{"user_id":55,"first_name":"赵","remark":"保留原备注"},
                                           {"first_name":"赵","other":"同名无编号"}]},
        "frequent_contacts":{"list":[{"type":"user","id":55,"name":"赵","rating":0.25}]},
        "profile_pictures":[{"photo":"photos/portrait.png","date_unixtime":"1111"}],
        "external_info":{"a/b~":"原始导出说明"}}


class DesktopTests(DeviceCase):
    def read(self,doc,name="device/desktop/telegram/result.json"):
        raw = codecs.BOM_UTF8 + json.dumps(doc,ensure_ascii=False,indent=1).encode()
        path = self.file(name,raw)
        self.submit()
        run, = [r for r in self.s.mobile.store.runs() if self.ws.resolve(r["source_uri"])==path]
        rows = self.s.mobile.store.observations(run_id=run["run_id"])
        indexed = {r["locator"]["json_pointer"]:r for r in rows}
        self.assertEqual(len(indexed),len(rows))
        return raw, run, indexed

    def test_full_export_includes_left_chats_contacts_and_external_sections(self):
        self.file("device/desktop/telegram/video/a.mp4",b"clip123")
        self.file("device/desktop/telegram/photos/portrait.png",b"picture")
        with patch("forendock.mobile.stream_json.BLOCK",19):
            raw,run,rows=self.read(export())
        self.assertIn("/left_chats/list/0/messages/0",rows)
        self.assertEqual(run["context"]["account_id"],"22")
        self.assertEqual(rows["/left_chats/list/0/messages/0"]["fields"]["chat_collection"],"left_chats")
        for pointer,key,value in (("/personal_information","bio","简介保真"),
                                  ("/contacts/list/0","remark","保留原备注"),
                                  ("/contacts/list/1","other","同名无编号"),
                                  ("/frequent_contacts/list/0","rating","0.25"),
                                  ("/profile_pictures/0","photo","photos/portrait.png"),
                                  ("/contacts","about","导出范围")):
            row=rows[pointer]
            self.assertEqual(row["raw_fields"][key],value)
            values=self.s.mobile.store.field_values(run_id=run["run_id"],obs_id=row["obs_id"])
            col=next(r["locator"] for r in values if r["path"]==["raw_fields",key])
            self.assertEqual(col["json_pointer"],pointer+"/"+key)
            self.assertEqual(str(json.loads(raw[slice(*col["byte_range"])])),value)
        self.assertIsNone(rows["/contacts/list/1"]["sender_id"])
        self.assertEqual(rows["/contacts/list/0"]["sender_id"],"user55")
        self.assertTrue(any(v["status"]=="SUPPORTED" for v in self.rows("mobile.links",kind="identity")))
        result,=self.rows("mobile.messages",text="原始导出说明")
        self.assertEqual(result["hits"][0]["locator"]["json_pointer"],"/external_info/a~1b~0")
        self.assertEqual({a["path"] for a in self.s.mobile.store._rows("attachments") if a["mapped_uri"]},
                         {"video/a.mp4","photos/portrait.png"})

    def test_divergent_entities_current_text_reply_forward_and_pin_remain_separate(self):
        raw,run,rows=self.read(export())
        row=rows["/chats/list/0/messages/0"]
        self.assertEqual((row["sender_id"],row["body_text"],row["edit_ts"]),("user55","初稿","1720000112"))
        self.assertEqual(row["record_status"],"conflict")
        conflict,=row["row_conflicts"]
        self.assertEqual((conflict["field"],[v["value"] for v in conflict["candidates"]]),("body_text",["初稿","另一版"]))
        for c in conflict["candidates"]:
            self.assertEqual(json.loads(raw[slice(*c["byte_range"])]),row["raw_fields"][c["column"]])
        msg,=self.rows("mobile.messages",text="另一版")
        self.assertIn("body_text",msg["conflicts"])
        actual=next(hit for hit in msg["hits"] if hit["path"]==["raw_fields","text_entities",0,"text"])
        self.assertEqual(actual["value"],"另一版")
        self.assertEqual(actual["locator"]["json_pointer"],"/chats/list/0/messages/0/text_entities/0/text")
        relations={r["relation"]:r for r in self.s.mobile.store._rows("relations")}
        self.assertEqual((relations["reply_to"]["chat_id"],relations["reply_to"]["msg_id"]),("channel660",9))
        self.assertEqual(relations["forwarded_from"]["peer_id"],"channel900")
        self.assertEqual(relations["pin_message"]["msg_id"],7)
        self.assertEqual(row["fields"]["via_bot"],"bot_A")
        self.assertEqual(row["fields"]["reactions"][0]["emoji"],"🌙")

    def test_renamed_left_only_and_empty_chat_record(self):
        doc={"left_chats":{"list":[{"type":"private_group","id":22,"messages":[{"id":4,"text":"退出之前"}]},
                                    {"id":11,"name":"空频道","type":"public_channel","messages":[]}]}}
        raw,run,rows=self.read(doc,"device/other/changed.bin")
        self.assertEqual(rows["/left_chats/list/0/messages/0"]["body_text"],"退出之前")
        self.assertEqual(rows["/left_chats/list/1"]["chat_name"],"空频道")
        self.assertEqual(run["context"]["app_family"],"telegram")
        self.assertFalse(run["summary"].get("semantic_partial"))

    def test_bad_sibling_and_rich_parts_keep_other_evidence(self):
        doc={"chats":{"list":[{"id":14,"name":"缺数组"},False,
                              {"id":16,"messages":[{"id":1,"text":["前",False,{"type":"new","label":"未识别"},"后"]},
                                                   {"id":2,"text":"仍可见"},False,
                                                   {"id":3,"text":[{"type":"url","text":"x"},{"type":"url","text":"y"}]}]}]}}
        raw,run,rows=self.read(doc)
        self.assertEqual(rows["/chats/list/0"]["record_status"],"partial")
        self.assertEqual(rows["/chats/list/1"]["record_status"],"unparsed")
        item=rows["/chats/list/2/messages/0"]
        self.assertEqual((item["record_status"],item["raw_fields"]["text"][2]["label"]),("partial","未识别"))
        self.assertIsNone(item["body_text"])
        self.assertEqual(rows["/chats/list/2/messages/1"]["body_text"],"仍可见")
        self.assertEqual(rows["/chats/list/2/messages/2"]["record_status"],"unparsed")
        last=rows["/chats/list/2/messages/3"]["fields"]
        self.assertEqual(last["links"],["x","y"])
        self.assertNotIn("url",last)
        self.assertTrue(run["summary"]["semantic_partial"])
        self.assertIn("incomplete_desktop_text",{v["error"] for v in self.s.mobile.store._rows("unknowns")})
