"""Source-bound conversation navigation. A message count is never a deduplicated person count."""
from __future__ import annotations

import sqlite3
from contextlib import closing

from forendock.mobile.observations import Batch
from forendock.protocol import Fault
from tests.device_cases import DeviceCase


class Conversations(DeviceCase):
    def rooms(self,section="rooms",**params):
        return self.rows("mobile.threads",section=section,**params)

    def messages(self,room,**params):
        return self.rooms("messages",thread_id=room["thread_id"],**params)

    def seed(self,relative="phone-a/synthetic",n=8):
        main=self.ws.register(self.file(relative,"教学用静态投影"))
        batch=Batch(main,context=dict(device="课堂",account_id="0002",user_space="primary"))
        def add(i,chat,**kwargs):
            row=dict(chat_id=chat,msg_id=100+i,sender_name="同名",sender_id=i%3,
                     sent_ts=1_700_000_000+i//4,sent_ns=(3-i%4)*101,chat_name="同名群",
                     body_text=f"第{i}行",fields=dict(number=i))
            row.update(kwargs)
            return batch.add("demo",dict(table="talk",line=i+1,key=dict(id=i)),
                             dict(id=i,body=f"原始{i}",comment="期末核对" if i==2 else "零"),**row)
        for i in range(n):
            add(i,1)
        add(n,1,sent_ts=None,sent_ns=0,source_kind="draft",record_status="partial")
        add(n+1,"1")
        add(n+2,"01")
        add(n+3,None)
        add(n+4,1,source_kind="identity_table",event_type="contact")
        add(n+5,1,source_kind="group_member",event_type="membership")
        add(n+6,1,row_conflicts=[dict(field="chat_id",candidates=[{"value":1},{"value":2}])])
        batch.context["account_id"]="0003"
        add(n+7,1,account_id="0003")
        batch.context["account_id"]="0002"
        return self.s.mobile.store.publish_run(main,**batch.result())

    def test_native_keys_namespaces_layers_and_disagreement(self):
        first=self.seed()
        other=self.seed("phone-b/synthetic")
        sources=self.rooms("sources")
        self.assertEqual({s["run_id"] for s in sources},{first["run_id"],other["run_id"]})
        self.assertTrue(all((s["threads"],s["records"])==(6,14) for s in sources))
        rooms=self.rooms(run_id=first["run_id"])
        self.assertEqual(len(rooms),6)
        self.assertEqual({r["chat_id"] for r in rooms},{1,"1","01",None})
        self.assertEqual(sorted(r["identity"] for r in rooms),["conflict","native","native","native","native","unknown"])
        self.assertTrue(set(r["thread_id"] for r in rooms).isdisjoint(
                        r["thread_id"] for r in self.rooms(run_id=other["run_id"])))
        room,=[r for r in rooms if r["records"]==9]
        self.assertEqual((room["primary_rows"],room["undated"],room["chat_id"]),(8,1,1))
        self.assertEqual(self.rooms(user_space="secondary"),[])
        self.assertEqual(len(self.rooms(text="同名群",app_family="demo")),12)
        self.assertEqual(self.messages(room,layer="draft")[0]["msg_id"],108)
        self.assertEqual([r["msg_id"] for r in self.messages(room,layer="primary")],[103,102,101,100,107,106,105,104])
        self.assertEqual([r["msg_id"] for r in self.messages(room,sender="2",descending=True)],[105,102,108])
        self.assertEqual([r["msg_id"] for r in self.messages(room,sender="2",layer="primary",descending=True)],
                         [105,102])
        self.assertEqual([r["msg_id"] for r in self.messages(room,since="1700000000.000000101",
                                                            until="1700000000.000000202")],[102,101])
        self.assertEqual([r["msg_id"] for r in self.messages(room,descending=True)][-1],108)
        hit,=self.messages(room,text="期末")
        self.assertEqual(hit["hits"][0]["path"],["raw_fields","comment"])
        self.assertEqual(hit["hits"][0]["value"],"期末核对")
        self.assertEqual(self.record(hit)["raw_fields"]["body"],"原始2")
        with self.assertRaises(Fault):
            self.messages(room,run_id=other["run_id"])

    def test_seeking_reopen_and_version_refusal(self):
        run=self.seed(n=255)
        room=next(r for r in self.rooms() if r["records"]==256)
        rows=self.messages(room)
        self.assertEqual(len(rows),len({r["obs_id"] for r in rows}))
        self.assertEqual(len(rows),256)
        selected=rows[178]
        doc=self.call("mobile.threads",section="messages",thread_id=room["thread_id"],anchor=selected["obs_id"])
        self.assertEqual((doc["anchor_index"],doc["start"]),(178,168))
        self.assertEqual(doc["items"][0]["obs_id"],rows[168]["obs_id"])
        near=self.messages(room,anchor=selected["obs_id"])
        self.assertEqual(near[10]["msg_id"],selected["msg_id"])
        version=doc["state_version"]
        self.s.close()
        self.open()
        self.assertEqual(self.messages(room,expected_version=version),rows)
        self.s.mobile.store.publish_run(self.ws.node(run["source_uri"]),[],parser_version="replacement")
        self.assertEqual(self.rooms(),[])
        with self.assertRaises(Fault):
            self.messages(room,expected_version=version)
        with self.assertRaises(Fault):
            self.messages(room)

    def test_original_chat_snapshots_and_raw_locations(self):
        path=self.base/"writer"
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE messages_v2(mid INTEGER PRIMARY KEY, uid, date, body, note)")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("INSERT INTO messages_v2 VALUES(17,41,1700000000,'原文','同名')")
            db.commit()
            db.execute("UPDATE messages_v2 SET body='修订内容'")
            db.commit()
            db.execute("INSERT INTO messages_v2 VALUES(18,41,1700000002,'不同记录','同名')")
            db.commit()
            name="device1/android/data/user/0/org.telegram.messenger/account12/chat.db"
            self.file(name,path.read_bytes())
            self.file(name+"-wal",path.with_name(path.name+"-wal").read_bytes())
        self.submit()
        room,=self.rooms()
        self.assertEqual(room["chat_id"],"user:41")
        a,b=self.messages(room)
        self.assertEqual((a["body_text"],b["body_text"]),("修订内容","不同记录"))
        history=self.rooms("versions",thread_id=room["thread_id"],obs_id=a["obs_id"])
        self.assertEqual([r["event"] for r in history],["inserted","updated"])
        self.assertEqual(history[1]["diff"]["body"],{"before":"原文","after":"修订内容"})
        self.assertEqual(history[0]["locator"]["row_commit"],1)
        self.assertEqual(history[1]["locator"]["row_commit"],2)
        self.assertEqual(self.record(history[0])["raw_fields"]["body"],"原文")
        self.assertEqual(len(self.rooms("versions",thread_id=room["thread_id"],obs_id=b["obs_id"])),1)
        self.assertEqual(self.messages(room,text="原文"),[])
        with self.assertRaises(Fault):
            self.rooms("versions",thread_id=room["thread_id"],obs_id=history[0]["obs_id"])

    def test_large_field_open_on_demand_retains_every_entry_and_raw_control_values(self):
        src=self.ws.register(self.file("messages-copy",b"opaque-test-record"))
        batch=Batch(src)
        text="同名\n字段\u0000"+"四月"*3015
        batch.add("demo",dict(table="input",line=1),{"a.b":text,"c":"来源"},
                  msg_id=1,chat_id="00",body_text=text,fields={"正文":text,"状态":None})
        self.s.mobile.store.publish_run(src,**batch.result())
        thread,=self.rooms()
        entry,=self.messages(thread)
        self.assertEqual((entry["body_preview"],entry["body_characters"]),(text[:640],len(text)))
        ref=dict(run_id=entry["run_id"],obs_id=entry["obs_id"])
        version=self.call("mobile.threads")["state_version"]
        header=self.rows("activity.get",**ref,view="inspect",expected_version=version)
        full=self.rows("activity.get",**ref)
        self.assertEqual(len(header),len(full))
        self.assertEqual({i for i,r in enumerate(header) if r.get("deferred")},{0,2,4})
        self.assertEqual(full[2]["value"]["value"],text)
        for i,item in enumerate(header):
            if item.get("deferred"):
                self.assertEqual(i,item["deferred"]["entry"])
                expanded,=self.rows("activity.get",**ref,view="item",entry=i,expected_version=version)
                self.assertEqual(expanded,full[i])
            else:
                self.assertEqual(item,full[i])
        for bad in (dict(view="item",entry=7),dict(expected_version=version-1),
                    dict(view="item"),dict(view="inspect",entry=2)):
            with self.assertRaises(Fault):
                self.call("activity.get",**ref,**bad)

    def test_existing_case_and_cursor_cross_undated_boundary(self):
        self.seed(n=38)
        room=next(r for r in self.rooms() if r["records"]==39)
        data=self.messages(room,descending=True)
        listing=self.call("mobile.threads",thread_id=room["thread_id"],section="messages",descending=True)
        self.assertEqual(len(data),39)
        self.assertEqual(data[-1]["layer"],"draft")
        self.assertEqual([r["obs_id"] for r in self.messages(room,anchor=data[-1]["obs_id"],descending=True)],
                         [r["obs_id"] for r in data[-11:]])
        # Recreate the previous release's case schema in this temporary directory.
        with self.ws.transaction():
            for tab in ("mobile_threads","mobile_thread_rows","mobile_thread_versions"):
                self.ws.db.execute(f"DROP TABLE {tab}")
            self.ws.db.execute("DELETE FROM docs WHERE topic='schema' AND id='mobile_threads'")
        self.s.close()
        self.open()
        self.assertEqual(self.messages(room,descending=True),data)
        self.s.mobile.store.thread_anchors.clear()
        cursor=listing["next"]
        self.assertIsNotNone(cursor)
        page=self.call("mobile.threads",thread_id=room["thread_id"],section="messages",
                       descending=True,cursor=cursor)
        self.assertEqual(page["items"][0],data[len(listing["items"])])
