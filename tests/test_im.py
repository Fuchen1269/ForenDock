"""G21 · real SQLite engines, synthetic app layouts. The device directory is the only source."""
import hashlib
import sqlite3
from unittest.mock import patch
from contextlib import closing

from forendock.protocol import BUDGET, FRAME, Fault, encode
from scripts.gen_fixtures import g21_payload
from tests.device_cases import DeviceCase
from tests.s15_cases import identity

WA = "device11/android/data/user/0/com.whatsapp/account_1/databases"
MM = "phone43/android/data/user/0/com.mattermost.rn/account_5"
QQ = "phone66/android/data/user/10/com.tencent.mobileqq/account_42"


def ref(event):
    return {k:event[k] for k in ("obs_id","run_id")}


class IMTests(DeviceCase):
    def test_v06_two_nonidentical_sets_of_109_and_111(self):
        common = {f"m{i}" for i in range(108)}
        keys = (common|{"x"},common|{"y","z","w"})
        for n,path in enumerate((WA+"/A/main",WA+"/B/relabelled")):
            db = self.database(path,"CREATE TABLE message(_id INTEGER PRIMARY KEY,key_id,key_remote_jid,message_type,"
                               "text_data,deleted,timestamp);")
            with closing(sqlite3.connect(db)) as con,con:
                con.executemany("INSERT INTO message VALUES(?,?,'12@g.us',?,?,?,?)",
                         [(i+1+1000*n,k,7 if k=="y" else 15 if k=="z" else 0,"内容"+k,int(k=="w"),1700000000001+i)
                          for i,k in enumerate(sorted(keys[n]))])
                con.execute("INSERT INTO message VALUES(10001,'x','outside',0,'另一会话',0,0)")
            self.inputs[db]=identity(db)
        self.submit()
        sources = sorted(self.rows("mobile.inventory",app_family="whatsapp"),key=lambda r:r["relative"])
        self.assertEqual(len(sources),2)
        ids = [s["source_uri"] for s in sources]
        for n,uri in enumerate(ids):
            rows = [e for e in self.events(uri=uri) if e["msg_id"]!="x" or e["preview"]!="另一会话"]
            self.assertEqual(len(rows),len(keys[n]))
            self.assertEqual({r["msg_id"] for r in rows},keys[n])
            self.call("mobile.decide",action="confirm_mapping",target_id=uri,mapping={"canonical_namespace":"team"},
                      reason="两份合成库的对齐",expected_version=self.call("mobile.inventory")["state_version"])
        from forendock.mobile.service import compare_sources
        with patch("forendock.mobile.service.compare_sources",wraps=compare_sources) as actual_compare:
            compare = self.rows("mobile.diff",left_uri=ids[0],right_uri=ids[1],chat_id="12@g.us")
            self.assertEqual(actual_compare.call_count,1)
            self.assertEqual(len([r for r in compare if "status" in r]),112)
            self.assertTrue(any("detail" in r for r in compare))
            self.call("mobile.decide",action="confirm_mapping",target_id=ids[0],mapping={"canonical_namespace":"other"},
                      reason="复核时修改范围",expected_version=self.call("mobile.inventory")["state_version"])
            updated = self.call("mobile.diff",left_uri=ids[0],right_uri=ids[1],chat_id="12@g.us")
            self.assertEqual(updated["summary"]["total_keys"],0)
            self.assertEqual(actual_compare.call_count,2)
        for name,expected in (("only_left",keys[0]-keys[1]),("only_right",keys[1]-keys[0])):
            self.assertEqual({r["msg_id"] for r in compare if r.get("status")==name},expected)
        actual = {e["msg_id"]:e["event"] for e in self.events(uri=ids[1]) if e["msg_id"] in keys[1]-keys[0]}
        self.assertEqual(actual,{"y":"whatsapp_system_event","z":"whatsapp_revoked_placeholder","w":"whatsapp_deleted_row"})

    def test_jid_media_scope_and_cross_database_contacts_retire_on_late_companion(self):
        self.database(WA+"/messages.no_ext","""
            CREATE TABLE jid(_id,raw_string); INSERT INTO jid VALUES(1,'room@g.us'),(2,'u@lid');
            CREATE TABLE chat(_id,jid_row_id); INSERT INTO chat VALUES(3,1);
            CREATE TABLE message(_id INTEGER PRIMARY KEY,chat_row_id,sender_jid_row_id,key_id,message_type,
                                  from_me,text_data,timestamp);
            INSERT INTO message VALUES(71,3,2,'a',0,0,'可读内容',1700000000001);
            CREATE TABLE message_media(message_row_id,file_path,file_size);
            INSERT INTO message_media VALUES(71,'files/media.mp4',4),('71','bad.mp4',4);
            CREATE TABLE message_quoted(message_row_id,key_id,text_data);
            INSERT INTO message_quoted VALUES(71,'original','引文');
            CREATE TABLE group_participant_user(group_jid_row_id,user_jid_row_id);
            INSERT INTO group_participant_user VALUES(1,2);""")
        self.file(WA+"/files/media.mp4",b"test")
        sql = "CREATE TABLE wa_contacts(_id,jid,display_name);INSERT INTO wa_contacts VALUES(4,'u@lid','{}');"
        self.database(WA+"/contacts",sql.format("正确联系人"))
        for n,part,new in ((1,"device11","device22"),(2,"user/0","user/10"),(3,"account_1","account_2"),
                           (4,"com.whatsapp","com.whatsapp.w4b")):
            self.database(WA.replace(part,new)+"/contacts",sql.format("干扰"+str(n)))
        self.submit()
        e, = self.events("whatsapp_user_message")
        self.assertEqual((e["sec"],e["nano"],e["sender"]),(1700000000,1000000,"u@lid"))
        row = self.record(e)
        self.assertEqual((row["chat_id"],row["fields"]["from_me"]),("room@g.us",False))
        self.assertIsNone(row["sender_name"])
        self.assertEqual(row["direction"],"RECEIVED")
        links = self.details(e,"relations")
        actor, = [r for r in links if r["relation"]=="contact_key"]
        self.assertEqual((actor["status"],actor["target"]["name"]),("MATCHED","正确联系人"))
        self.assertEqual(self.record(actor["target"])["raw_fields"]["jid"],"u@lid")
        self.assertEqual({r["target_kind"] for r in links if r["relation"]=="im_key"},{"chat","jid"})
        media = {r["preview"]:r for r in self.events("whatsapp_message_media")}
        valid,broken = media["files/media.mp4"],media["bad.mp4"]
        self.assertEqual(self.record(valid)["sender_id"],"u@lid")
        self.assertEqual(self.details(valid,"attachments")[0]["sha256"],hashlib.sha256(b"test").hexdigest())
        self.assertIsNone(self.record(broken)["sender_id"])
        self.assertEqual(self.details(broken,"relations")[0]["status"],"UNRESOLVED")
        quote, = self.events("whatsapp_message_quoted")
        self.assertEqual(self.record(quote)["fields"]["quoted_key"],"original")
        roster = self.call("activity.roster",**ref(e))
        self.assertEqual(roster["summary"]["members"],1)
        self.assertEqual(roster["summary"]["posters"],1)
        journal = self.file(WA+"/contacts-journal",b"unfinished")
        self.call("case.import",path=str(journal),wait=True)
        self.assertFalse(any(r["relation"]=="contact_key" for r in self.details(e,"relations")))
        with self.assertRaises(Fault):
            self.record(actor["target"])

    def test_ambiguous_or_invalid_foreign_key_unclassified_type_and_missing_scope(self):
        self.database("com.whatsapp/relabelled","""
            CREATE TABLE jid(_id,raw_string); INSERT INTO jid VALUES(1,'one'),(1,'two'),(2,'author');
            CREATE TABLE chat(_id,jid_row_id); INSERT INTO chat VALUES(1,1);
            CREATE TABLE message(chat_row_id,sender_jid_row_id,message_type,raw_data,deleted);
            INSERT INTO message VALUES(1,2,8181,X'FF',0),(1,2,7,NULL,1);""")
        self.database("com.whatsapp/second","CREATE TABLE wa_contacts(jid,display_name);INSERT INTO wa_contacts VALUES('author','姓名')")
        self.submit()
        bad, = self.events("whatsapp_unclassified")
        row = self.record(bad)
        self.assertIsNone(row["chat_id"])
        self.assertIsNone(row["msg_id"])
        self.assertTrue({"unknown_message_type","no_native_message_id","uninterpreted_object","missing_jid"}<=
                        {r["error"] for r in self.details(bad,"unknowns")})
        chat, = self.events("whatsapp_chat")
        self.assertEqual(self.details(chat,"relations")[0]["status"],"AMBIGUOUS")
        removed, = self.events("whatsapp_deleted_row")
        self.assertEqual(len(self.record(removed)["fields"]["category_basis"]),2)
        contact, = [r for r in self.details(removed,"relations") if r["relation"]=="contact_key"]
        self.assertEqual(contact["status"],"CANDIDATE")
        self.assertFalse(self.rows("mobile.links",kind="identity",status="SUPPORTED"))
        with self.assertRaises(Fault):
            self.call("activity.roster",**ref(bad))

    def test_zwamessage_cocoa_clock_and_file_backwards_reference(self):
        root="phone78/ios/AppDomain-net.whatsapp.WhatsApp/Documents"
        self.database(root+"/renamed", """
            CREATE TABLE ZWACHATSESSION(Z_PK,ZCONTACTJID,ZPARTNERNAME);
            INSERT INTO ZWACHATSESSION VALUES(9,'ios@g.us','读书会');
            CREATE TABLE ZWAGROUPMEMBER(Z_PK,ZCHATSESSION,ZMEMBERJID);
            INSERT INTO ZWAGROUPMEMBER VALUES(2,9,'a@lid');
            CREATE TABLE ZWAMESSAGE(Z_PK,ZCHATSESSION,ZSTANZAID,ZGROUPMEMBER,ZISFROMME,ZMESSAGEDATE,
                                    ZMESSAGETYPE,ZTEXT,ZMEDIAITEM);
            INSERT INTO ZWAMESSAGE VALUES(71,9,'m2',2,0,'1.000000009',0,'正文',3);
            CREATE TABLE ZWAMEDIAITEM(Z_PK,ZMESSAGE,ZMEDIALOCALPATH,ZFILESIZE);
            INSERT INTO ZWAMEDIAITEM VALUES(3,71,'files/1.jpg',4);""")
        self.file(root+"/files/1.jpg",b"test")
        self.submit()
        row, = self.events("whatsapp_user_message")
        self.assertEqual((row["platform"],row["sec"],row["nano"],row["sender"]),("ios",978307201,9,"a@lid"))
        media, = self.events("whatsapp_zwamediaitem")
        self.assertIn(media["obs_id"],[r["target"]["obs_id"] for r in self.details(row,"relations")])
        self.assertEqual(self.record(media)["parent_msg_id"],"m2")
        self.assertEqual(self.details(media,"relations")[0]["target"]["obs_id"],row["obs_id"])

    def test_v08_declarations_former_authors_native_video_and_orphan_keys(self):
        self.database(MM+"/changed-name","""
            CREATE TABLE ChannelMembers(ChannelId,UserId,DeleteAt);
            INSERT INTO ChannelMembers VALUES('C1','live',0),('C1','mute',0),('C1','left',9),
                ('C1',4,0),('C1','conflict',0),('C1','conflict',8),('C1','unclear','?'),('C2','other',0);
            CREATE TABLE Users(Id,Username);
            INSERT INTO Users VALUES('left','清风'),('live','清风'),('mute','未发言'),('N','1'),('N','2'),('4','four');
            CREATE TABLE Posts(Id,ChannelId,UserId,Message,Type,CreateAt,DeleteAt);
            INSERT INTO Posts VALUES('P1','C1','left','视频','',1001,0),('P2','C1','live','收到','',1002,0),
                ('P3','C1','4','历史','',1003,0),('P4','C2','mute','他群','',1004,0),
                ('P5','C1','N','双方','',1005,10),('P6','C1','mute','入群','system_join_channel',1006,0),
                ('P7','C1',NULL,'匿名','',1007,0),('P8','C1','left','第二条','',1008,0);
            CREATE TABLE Files(Id,PostId,Path,Nickname,Size);
            INSERT INTO Files VALUES('F1','P1','files/clip.mp4','清风',3),('F2','missing','files/orphan.mp4','清风',4),
                ('F3','P5','files/ambiguous.mp4','1',8);""")
        self.file(MM+"/files/clip.mp4",b"one")
        self.file(MM+"/files/orphan.mp4",b"test")
        self.submit()
        files = {r["locator"]["line"]:r for r in self.events("mattermost_file")}
        file = files[1]
        row = self.record(file)
        self.assertEqual((row["sender_id"],row["sender_name"],row["parent_msg_id"]),("left","清风","P1"))
        fields = {r["field"]:r for r in self.details(file,"field_values")}
        self.assertEqual([fields[k]["locator"]["table"] for k in ("Path","post_user_id","linked_user_id")],
                         ["Files","Posts","Users"])
        self.assertEqual(self.details(file,"attachments")[0]["sha256"],hashlib.sha256(b"one").hexdigest())
        chain = [r for r in self.details(file,"relations") if r["relation"]=="im_key"]
        self.assertEqual(chain[0]["target"]["obs_id"],chain[1]["via"])
        self.assertEqual(self.record(chain[0]["target"])["body_text"],"视频")
        self.assertEqual(self.record(chain[1]["target"])["raw_fields"]["Id"],"left")
        for broken,reason in ((files[2],"missing_fk"),(files[3],"ambiguous_fk")):
            self.assertIsNone(self.record(broken)["sender_id"])
            self.assertIn(reason,{r["error"] for r in self.details(broken,"unknowns")})
        scope = ref(file)
        doc = self.call("activity.roster",**scope)
        self.assertTrue(doc["coverage"]["membership"]["complete"])
        self.assertEqual(doc["coverage"]["messages"]["rows_read"],8)
        self.assertEqual(doc["summary"],dict(identities=8,members=4,posters=3,former=2,uncertain=1,
                         posters_without_membership=2,members_without_posts=3,conflicts=1,other_authors=1,without_actor=1))
        for mode,expected in (("members",{"live","mute",4,"conflict"}),("only_posters",{"left","4"}),
                              ("silent",{"mute",4,"conflict"}),("conflicts",{"conflict","unclear"}),("markers",{"N"})):
            entries = self.rows("activity.roster",**scope,mode=mode)
            self.assertEqual({r["actor"] for r in entries},expected)
        out, = [r for r in self.rows("activity.roster",**scope) if r["actor"]=="left"]
        self.assertEqual((out["posts"],out["former"]),(2,1))
        self.assertEqual(self.record(out["refs"]["post"])["msg_id"],"P1")
        self.assertEqual(self.record(out["refs"]["former"])["raw_fields"]["DeleteAt"],9)
        for args in (dict(mode="default"),dict(obs_id="gone"),dict(run_id="old")):
            with self.assertRaises(Fault):
                self.call("activity.roster",**{**scope,**args})
        self.s.close()
        self.open()
        self.assertEqual(self.call("activity.roster",**scope),doc)

    def test_qq_large_forward_with_nested_columns_and_room_count(self):
        children = [dict(sender="成员"+str(i),id=i,text=f"记录 {i}") for i in range(2053)]
        children[-1]["file"]="files/tail"
        body = encode(dict(MultiMsg=dict(items=children)))
        source = self.database(QQ+"/renamed","""
            CREATE TABLE troopmemberinfo(troopuin,memberuin,troopnick);
            INSERT INTO troopmemberinfo VALUES('A','origin','群名'),('A','silent','同名');
            CREATE TABLE Friends(uin,nickname); INSERT INTO Friends VALUES('origin','转发人');
            CREATE TABLE troop(troopuin,troopname);INSERT INTO troop VALUES('A','测试群');
            CREATE TABLE mr_troop(msgid,frienduin,senderuin,msgdata,msgtype,time,issend);""")
        with closing(sqlite3.connect(source)) as db,db:
            db.execute("INSERT INTO mr_troop VALUES(42,'A','origin',?,'MultiMsg',1700000000101,1)",(body,))
        self.inputs[source] = identity(source)
        self.file(QQ+"/files/tail",b"tail")
        self.submit()
        parent, = self.events("qq_merged_forward")
        q = ref(parent)
        main = self.record(parent)
        self.assertEqual(main["forward_child_count"],len(children))
        self.assertEqual((main["sent_ts"],main["sent_ns"],main["direction"]),(1700000000,101000000,"SENT"))
        self.assertEqual(main["raw_fields"]["msgdata"]["hex"],body.hex())
        contact, = [r for r in self.details(parent,"relations") if r["relation"]=="contact_key"]
        self.assertEqual(contact["target"]["name"],"转发人")
        last, = self.events("qq_forward_child",text="记录 2052")
        event = self.record(last)
        self.assertEqual(event["locator"]["json_pointer"],"/MultiMsg/items/2052")
        self.assertEqual(event["raw_fields"],children[-1])
        self.assertEqual(event["original_sender"],"成员2052")
        self.assertEqual(self.details(last,"relations")[0]["target"],q)
        self.assertTrue(self.details(last,"attachments")[0]["mapped_uri"])
        row, = [r for r in self.details(last,"field_values") if r["path"]==["raw_fields","text"]]
        self.assertEqual(row["locator"]["column"],"msgdata")
        roster = self.rows("activity.roster",**q)
        self.assertEqual({r["actor"]:r["posts"] for r in roster},{"origin":1,"silent":0})
        count, = self.ws.db.execute("SELECT count(*) FROM mobile_positions WHERE run_id=? AND table_name='mr_troop'",
                                    (q["run_id"],)).fetchone()
        self.assertEqual(count,1)

    def test_qq_bad_binary_incomplete_forward_repeated_xml_and_following_row(self):
        self.database(QQ+"/messages.db","""
            CREATE TABLE msg(msgid,frienduin,senderuin,msgdata,msgtype,time);
            INSERT INTO msg VALUES(7,'A','s',X'FF8001','MultiMsg',1),
               (8,'A','s','<MultiMsg><msg sender="o"><text>甲</text><text>乙</text></msg></MultiMsg>','MultiMsg',2),
               (9,'A','s','{"children":[','merged_forward',3),
               (10,'A','s',X'089601','object-v99',4),
               (11,'A','s','跟随正文','text',5);""")
        self.submit()
        parents = self.events("qq_merged_forward")
        self.assertEqual([r["msg_id"] for r in parents],[7,8,9])
        for index in (0,2):
            self.assertIn("unreadable_multimsg",{r["error"] for r in self.details(parents[index],"unknowns")})
        child, = self.events("qq_forward_child")
        self.assertEqual(self.record(child)["raw_fields"]["text"],["甲","乙"])
        self.assertEqual(self.record(child)["locator"]["element_index"],0)
        unknown, = self.events("qq_unclassified")
        self.assertIsNone(self.record(unknown)["body_text"])
        _,field = self.rows("analysis.structure",**ref(unknown),uri=unknown["uri"],column="msgdata",codec="protobuf")
        self.assertEqual(field["value"],150)
        last, = self.events("qq_user_message")
        self.assertEqual(last["preview"],"跟随正文")
        self.assertNotIn("membership",self.call("activity.roster",**ref(last))["coverage"])

    def test_typed_roster_paging_interference_and_late_wal(self):
        producer = self.database("deviceB/changed","""
            CREATE TABLE MR_G(msgId,friendUin,senderUin,msg);
            WITH RECURSIVE i(id) AS (VALUES(1) UNION ALL SELECT id+1 FROM i WHERE id<132)
                INSERT INTO MR_G SELECT id,'room',id,'text' FROM i;
            INSERT INTO MR_G VALUES(200,'room','2','文字');
            CREATE TABLE Users(Id,Name);CREATE TABLE Files(Id,PostId,Path);
            INSERT INTO Files VALUES('F','P','collision');
            CREATE TABLE message_media(id,label);""")
        self.submit()
        self.assertFalse(self.events("mattermost_file"))
        self.assertFalse(self.events("whatsapp_message_media"))
        event, = self.events("qq_user_message",text="文字")
        q = ref(event)
        rows = self.rows("activity.roster",**q)
        self.assertEqual({r["actor"] for r in rows},set(range(1,133))|{"2"})
        side = self.file(str(producer.relative_to(self.root))+"-wal",b"truncated")
        self.call("case.import",path=str(side),wait=True)
        with self.assertRaises(Fault):
            self.call("activity.roster",**q)


class IMStructureTests(DeviceCase):
    def test_nt_fts_storage_versions_do_not_recount_postings(self):
        tables = [f"Search_{n}" for n in (3,4,5)]
        sql = """CREATE TABLE buddy_msg(msg_id,peer_uid,elements);
                 INSERT INTO buddy_msg VALUES(12,'peer','主表');"""
        for table in tables:
            sql += f"""CREATE VIRTUAL TABLE {table} USING fts{table[-1]}(Msg_ID,peer_uid,content);
                       INSERT INTO {table} VALUES(12,'peer','索引{table}');"""
        self.database(QQ+"/nt_msg.db", sql)
        self.submit()
        main, = self.rows("mobile.messages",layer="primary")
        indexes = self.rows("mobile.messages",layer="index")
        self.assertEqual(len(indexes), len(tables))
        by_name = {r["table"]: r for r in self.rows("analysis.coverage",level="table")}
        for index in indexes:
            name = index["locator"]["table"]
            entry = by_name[name]
            self.assertEqual(entry["fts_version"], int(name[-1]))
            self.assertEqual(entry["index_storage"]["source_kind"], "fts_index")
            self.assertIn(name+"_content", entry["index_storage"]["tables"])
            self.assertGreater(len(entry["index_storage"]["tables"]), 1)
            self.assertEqual(index["locator"]["storage_table"], name+"_content")
            self.assertEqual(self.record(index)["raw_fields"]["Msg_ID"], 12)
            edge, = self.details(index, "relations")
            self.assertEqual((edge["relation"], edge["target"]), ("indexes", ref(main)))

    def _replay(self, event, column, payload, commit):
        uri = event["uri"]
        loc = event["locator"]
        params = dict(uri=uri, column=column)
        mobile = dict(params, **ref(event))
        cell = dict(params, table=loc["table"], line=loc["line"], commit=commit)
        record = self.record(event)
        self.assertEqual(record["raw_fields"][column], dict(blob_bytes=len(payload), hex=payload.hex()))
        trace = self.rows("mobile.trace", obs_id=event["obs_id"])
        occurrence, = [r["value"] for r in trace if r["section"] == "occurrences"
                       and r["value"]["obs_id"] == event["obs_id"] and r["value"]["version_tag"] == "current"]
        doc = record["fields"]["blob_structures"][column]
        self.assertEqual(occurrence["fields"]["blob_structures"][column], doc)
        header, *nodes = self.rows("analysis.structure", **cell)
        observed, *replay = self.rows("analysis.structure", **mobile)
        self.assertEqual(header["proof"]["snapshot"]["commit_index"], commit)
        if commit:
            snapshot = observed["proof"]["snapshot"]
            self.assertEqual(snapshot["commit_index"], commit)
            for key, value in snapshot.items():
                self.assertEqual(header["proof"]["snapshot"][key], value)
        for key in ("table", "key", "line", "rowid", "column"):
            self.assertEqual(observed["proof"]["locator"][key], header["proof"][key])
        digest = hashlib.sha256(payload).hexdigest()
        self.assertEqual(doc["blob_sha256"], digest)
        self.assertEqual(nodes, replay)
        self.assertEqual(doc["nodes"], nodes)
        for origin, query in ((header, cell), (observed, mobile)):
            self.assertEqual((origin["blob_sha256"], origin["selection_sha256"]), (digest, digest))
            page = self.call("analysis.structure", **query)
            for key in ("codec", "range", "state", "issue", "node_count", "unknown"):
                self.assertEqual(page[key], doc[key])
        self.assertEqual((doc["codec"], doc["state"], doc["unknown"]), ("protobuf", "PARTIAL", 1))
        self.assertEqual(doc["range"], [0, len(payload)])
        for node in nodes:
            a, b = node["offset"], node["end"]
            self.assertEqual(b-a, node["size"])
            self.assertEqual(payload[a:b][:16].hex(), node["head_hex"])
        value, = [n for n in nodes if n.get("key_path") == ["proof", "args", 1]]
        self.assertEqual((value["coordinates"], value["value"]), ("container", "复核"))
        self.assertEqual([value["offset"], value["end"]], [4, len(payload)-7])
        failed, = [n for n in nodes if n.get("issue")]
        a,b = failed["unread_payload_range"]
        self.assertEqual(payload[a:b], b"{bad}")
        for rows in (self.details(event, "unknowns"), [r["value"] for r in trace if r["section"]=="unknowns"]):
            warning, = [r for r in rows if r.get("error")=="blob_structure" and r["column"]==column]
            self.assertEqual((warning["blob_sha256"], warning["node_ids"], warning["unknown"]),
                             (digest, [failed["id"]], 1))

    def test_same_blob_across_im_physical_columns_activity_and_trace(self):
        raw = g21_payload()
        samples = (
            (QQ+"/legacy.db", "mr_g", "msgId,friendUin,senderUin,msg,MsgData", "12,'r','s','旧库'", "MsgData"),
            (QQ+"/nt_msg.db", "c2c_msg_table", "msg_id,peer_uid,sender_uid,msg_time,elements",
             "12,'u_r','u_s',1700000000", "elements"),
            (WA+"/msgstore.db", "message", "key_id,key_remote_jid,message_type,text_data,raw_data",
             "'12','r@g.us',0,'正文'", "raw_data"),
            ("phone7/android/data/user/0/com.tencent.mm/MicroMsg.db", "message",
             "msgId,talker,content,createTime,BytesExtra", "12,'r','正文',1700000000000", "BytesExtra"),
            (MM+"/mattermost.db", "Posts", "Id,ChannelId,UserId,Message,Props", "'12','r','s','正文'", "Props"),
        )
        for path, table, schema, values, column in samples:
            self.database(path, f"CREATE TABLE {table}({schema}); INSERT INTO {table} VALUES({values},X'{raw.hex()}');")
        original = self.s.call

        def checked(method, params):
            reply = original(method, params)
            self.assertLessEqual(len(encode(reply["data"])), BUDGET)
            self.assertLessEqual(len(encode(dict(jsonrpc="2.0", id=1, result=reply))), FRAME)
            return reply

        # Check every page, including split JSON values from activity.get and mobile.trace.
        with patch.object(self.s, "call", checked):
            self.submit()
            events = {e["relative"]:e for e in self.events(with_messages=True) if e["kind"]=="primary_table"}
            self.assertEqual(set(events), {sample[0] for sample in samples})
            for path, _, _, _, column in samples:
                with self.subTest(source=path):
                    self._replay(events[path], column, raw, 0)
            hits = self.rows("mobile.messages", layer="primary", text="复核")
            self.assertEqual(len(hits), len(samples))
            for row in hits:
                marker, = [hit for hit in row["hits"] if hit["locator"].get("key_path")==["proof","args",1]]
                self.assertEqual(marker["locator"]["byte_range"], [4, len(raw)-7])
                self.assertEqual(marker["locator"]["column"], marker["path"][2])

    def test_late_wal_changes_payload_and_retires_cached_observation(self):
        path = WA+"/msgstore.db"
        writer = self.base/"writer.sqlite"
        raw = g21_payload()
        with closing(sqlite3.connect(writer, isolation_level=None)) as db:
            db.executescript("""PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;
                CREATE TABLE message(_id INTEGER PRIMARY KEY,key_id,key_remote_jid,message_type,text_data,raw_data);
                INSERT INTO message VALUES(71,'m','room@g.us',0,'主库',X'0801');
                PRAGMA wal_checkpoint(TRUNCATE);""")
            db.execute("UPDATE message SET raw_data=?,text_data='已提交'", (raw,))
            self.file(path, writer.read_bytes())
            wal = writer.with_name(writer.name+"-wal").read_bytes()
        self.submit()
        first, = self.events("whatsapp_user_message")
        previous = dict(uri=first["uri"], column="raw_data", **ref(first))
        self.assertEqual(self.rows("analysis.structure", **previous)[1]["value"], 1)
        side = self.file(path+"-wal", wal)
        self.assertEqual(self.call("case.import", path=str(side), wait=True)["state"], "SUCCEEDED")
        for method, params in (("analysis.structure", previous), ("activity.get", ref(first))):
            with self.assertRaises(Fault):
                self.call(method, **params)
        current, = self.events("whatsapp_user_message")
        self.assertNotEqual(first["run_id"], current["run_id"])
        self.assertEqual(current["preview"], "已提交")
        self._replay(current, "raw_data", raw, 1)
        main, *nodes = self.rows("analysis.structure", uri=current["uri"], table="message",
                                 line=1, column="raw_data", commit=0)
        self.assertFalse(main["proof"]["snapshot"]["current"])
        self.assertEqual(nodes[0]["value"], 1)
        self.assertEqual(main["blob_sha256"], hashlib.sha256(b"\x08\x01").hexdigest())

    def test_blob_budget_unknown_ambiguous_and_fully_replayable_large_tree(self):
        from forendock.mobile.structures import AUTO_BYTES, inspect_blob
        raw = b"\x08\x01"*1800
        self.database(WA+"/msgstore.db", f"""CREATE TABLE message(key_id,key_remote_jid,text_data,raw_data,opaque,ambiguous);
            INSERT INTO message VALUES('m','r','保留原列',X'{raw.hex()}',X'FFEE',X'80');""")
        self.submit()
        event, = self.events("whatsapp_user_message")
        views = self.record(event)["fields"]["blob_structures"]
        self.assertEqual(views["ambiguous"]["state"], "REVIEW")
        self.assertEqual(views["opaque"]["state"], "UNPARSED")
        doc = views["raw_data"]
        self.assertEqual((doc["replay"], doc["node_count"]), ("analysis.structure", 1800))
        self.assertNotIn("nodes", doc)
        origin, *nodes = self.rows("analysis.structure", uri=event["uri"], column="raw_data", **ref(event))
        self.assertEqual(origin["selection_sha256"], doc["blob_sha256"])
        self.assertEqual([n["offset"] for n in nodes], list(range(0, len(raw), 2)))
        skipped = inspect_blob(bytes(AUTO_BYTES+1))
        self.assertEqual((skipped["state"], skipped["issue"]["unread_range"]), ("UNINSPECTED", [0, AUTO_BYTES+1]))
