"""G21 NTQQ · typed joins, physically distinct index rows and element positions on one snapshot."""
import hashlib
import sqlite3
from contextlib import closing

from forendock.mobile.store import MobileStore
from forendock.protocol import Fault,encode
from tests.device_cases import DeviceCase
from tests.test_im import QQ,ref

MAIN = """
CREATE TABLE c2c_msg_table(msg_id,msg_seq,msg_random,chat_type,sender_uid,peer_uid,send_nick_name,msg_time,
                           elements,reply_msg_id);
"""
NUMERIC = """
CREATE TABLE group_msg_table("40001","40002","40003","40010","40020","40021","40033","40050","40800");
"""


def varint(n):
    result = bytearray()
    while n>127:
        result.append((n&127)|128)
        n >>= 7
    return bytes(result)+bytes([n])


def wire(number,value):
    if isinstance(value,bytes):
        return varint(number*8+2)+varint(len(value))+value
    return varint(number*8)+varint(value)


class NTQQTests(DeviceCase):
    def test_history_never_uses_a_later_directory_to_identify_a_prior_sender(self):
        writer = self.base/"writer.db"
        with closing(sqlite3.connect(writer, isolation_level=None)) as db:
            db.executescript("""PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;
                CREATE TABLE buddy_msg(msg_id INTEGER PRIMARY KEY,peer_uid,sender_uid,elements);
                INSERT INTO buddy_msg VALUES(1,'room','u_old','初始行');
                CREATE TABLE profile_info(uid TEXT PRIMARY KEY,uin);
                PRAGMA wal_checkpoint(TRUNCATE);
                BEGIN;
                UPDATE buddy_msg SET sender_uid='u_new',elements='更新行';
                INSERT INTO profile_info VALUES('u_old',101);
                COMMIT;
                UPDATE profile_info SET uin=202;""")
            self.file(QQ+"/nt_msg.db",writer.read_bytes())
            self.file(QQ+"/nt_msg.db-wal",writer.with_name("writer.db-wal").read_bytes())
        self.submit()
        current, = self.events("qq_user_message")
        trace = self.rows("mobile.trace",obs_id=current["obs_id"])
        versions = {r["value"]["version_tag"]:r["value"] for r in trace if r["section"]=="occurrences"}
        self.assertEqual(set(versions),{"current","commit:0"})
        old = versions["commit:0"]
        self.assertEqual((old["body_text"],old["sender_id"]),("初始行","u_old"))
        self.assertNotIn("sender_uin",old["fields"])
        self.assertNotIn("sender_uin",versions["current"]["fields"])

    def test_conflicting_peer_or_uin_aliases_do_not_fall_back_to_a_single_id(self):
        self.database(QQ+"/nt_msg.db","""
            CREATE TABLE buddy_msg(msg_id,peer_uid,sender_uid,sender_uin,"40033",elements);
            INSERT INTO buddy_msg VALUES(12,'u_peer','u_owner',101,202,'消息');
            CREATE TABLE buddy_list(uid,uin);
            INSERT INTO buddy_list VALUES('u_owner',101);
            CREATE TABLE buddy_msg_fts(msg_id,peer_uid,"40021",content);
            INSERT INTO buddy_msg_fts VALUES(12,'u_peer','u_other','不同会话');
        """)
        self.submit()
        main, = self.events("qq_user_message")
        index, = self.events("qq_index_record")
        self.assertNotIn("sender_uin",self.record(main)["fields"])
        for event in (main,index):
            self.assertIn("conflicting_columns",{w["error"] for w in self.details(event,"unknowns")})
            self.assertFalse(any(r.get("target_obs_id") for r in self.details(event,"relations")))

    def test_same_snapshot_legacy_nt_same_numbers_stay_separate(self):
        self.database(QQ+"/nt_msg.db",MAIN+"""
            INSERT INTO c2c_msg_table VALUES(9,28,100,1,'123','456','NT昵称',1700000000123,'NT正文',8);
            CREATE TABLE buddy_list(uid,uin,nick_name);
            INSERT INTO buddy_list VALUES('123','00078','NT联系人');
            CREATE TABLE msg(msgid,frienduin,senderuin,msg,time);
            INSERT INTO msg VALUES(9,'456','123','传统正文',1700000000);
            CREATE TABLE friends(uin,nickname);
            INSERT INTO friends VALUES('123','传统联系人');
        """)
        self.submit()
        nt, = self.events("qq_user_message",text="NT正文")
        old, = self.events("qq_user_message",text="传统正文")
        first,second = self.record(nt),self.record(old)
        self.assertEqual(first["app_family"],"qq")
        self.assertEqual((first["fields"]["layout"],second["fields"]["layout"]),("NTQQ / 1","QQ msg / mr / 2"))
        self.assertNotEqual(first["namespace"],second["namespace"])
        self.assertEqual(first["sender_id"],"123")
        self.assertEqual(first["sender_name"],"NT昵称")
        self.assertEqual(first["fields"]["sender_uin"],"00078")
        self.assertEqual(first["fields"]["msg_seq"],28)
        self.assertEqual((nt["sec"],nt["nano"]),(1700000000,123000000))
        self.assertEqual(first["reply_to_msg_id"],8)
        self.assertEqual(len(self.rows("mobile.messages",msg_id="9",chat_id="456",layer="primary")),2)
        for event,expected in ((nt,"NT联系人"),(old,"传统联系人")):
            actor, = [r for r in self.details(event,"relations") if r["relation"]=="contact_key"]
            self.assertEqual(actor["target"]["name"],expected)
            self.assertEqual(self.call("activity.roster",**ref(event))["coverage"]["messages"]["rows_read"],1)
            person, = self.rows("activity.roster",**ref(event))
            self.assertEqual(person["posts"],1)
            support, = self.rows("mobile.links",kind="identity",obs_id=event["obs_id"])
            self.assertEqual(support["status"],"CANDIDATE" if event==nt else "SUPPORTED")
            self.assertIn(expected,(support["left"]["label"],support["right"]["label"]))

    def test_uid_uin_pair_requires_typed_unique_local_witness(self):
        self.database(QQ+"/nt_msg.db",MAIN+"""
            INSERT INTO c2c_msg_table VALUES(1,1,2,1,'u_ok','u_peer','实称',1,'本地',NULL),
             (2,2,3,1,'u_conflict','u_peer',NULL,2,'重复',NULL),(3,3,4,1,'u_99','u_other',NULL,3,'无映射',NULL),
             (4,4,5,1,'7','u_other',NULL,4,'异型',NULL),(5,5,6,1,'u_bad','u_other',NULL,5,'非法',NULL);
            CREATE TABLE profile_info(uid,uin,nickname);
            INSERT INTO profile_info VALUES('u_ok',103,'名字'),('u_conflict',1,NULL),('u_conflict',2,NULL),
                ('u_99',NULL,NULL),(7,111,NULL),('u_bad','u_55',NULL);
            CREATE TABLE nt_uid_mapping_table("48901","48902","1002");
            INSERT INTO nt_uid_mapping_table VALUES(1,'u_peer',88);
            CREATE TABLE group_member(group_id,member_uid,member_uin);
            INSERT INTO group_member VALUES('room','u_ok',103);
        """)
        self.database(QQ+"/other.db","CREATE TABLE buddy_list(uid,uin,name); INSERT INTO buddy_list VALUES('u_99',99,'同目录');")
        self.submit()
        events = {r["msg_id"]:r for r in self.events("qq_user_message")}
        row = self.record(events[1])
        self.assertEqual((row["fields"]["sender_uin"],row["fields"]["peer_uin"]),(103,88))
        pairs = [r for r in self.details(events[1],"relations") if r["relation"]=="uid_uin"]
        self.assertEqual({r["uid"] for r in pairs},{"u_ok","u_peer"})
        for edge in pairs:
            kind = edge["field"].removesuffix("_uid")
            basis = row["fields"][kind+"_uin_basis"]
            self.assertEqual(edge["target"]["obs_id"],basis["obs_id"])
            self.assertEqual(self.record(edge["target"])["raw_fields"][basis["uin_column"]],edge["uin"])
        for n in (2,3,4,5):
            self.assertNotIn("sender_uin",self.record(events[n])["fields"])
        self.assertIn("ambiguous_uid_uin",{u["error"] for u in self.details(events[2],"unknowns")})
        self.assertEqual(self.record(events[3])["sender_id"],"u_99")
        self.assertFalse(any(r["relation"]=="uid_uin" for r in self.details(events[3],"relations")))

    def test_fts_typed_targets_members_and_mixed_table_coverage(self):
        self.database(QQ+"/nt_msg.db","""
            CREATE TABLE group_msg(msg_id,sender_uid,peer_uid,elements);
            INSERT INTO group_msg VALUES(7,'u_77','G','表正文'),(7,'u_77','H','别群正文');
            CREATE TABLE group_member(group_id,uid,uin,name);
            INSERT INTO group_member VALUES('G','u_77',77,'甲'),('G','u_8',8,'乙');
            CREATE VIRTUAL TABLE search USING fts5(msg_id,peer_uid,content);
            INSERT INTO search VALUES(7,'G','虚表正文'),('7','G','异型引用');
            CREATE TABLE group_msg_fts("40001","40021","41701");
            INSERT INTO group_msg_fts VALUES(7,'G','平铺索引');
            CREATE TABLE nt_fts_content(msg_id,text);
            INSERT INTO nt_fts_content VALUES(7,'不明会话');
        """)
        self.submit()
        run, = MobileStore(self.ws).runs()
        self.assertEqual(run["summary"]["top_level_count"],2)
        self.assertEqual(run["summary"]["ntqq"],dict(top_level_count=2,expanded_child_count=0,fts_count=4))
        self.assertEqual(len(self.rows("mobile.messages",layer="primary")),2)
        self.assertEqual(len(self.rows("mobile.messages",layer="index")),4)
        main, = self.events("qq_user_message",text="表正文")
        indexes = {r["preview"]:r for r in self.events("qq_index_record")}
        self.assertEqual(indexes["虚表正文"]["locator"]["storage_table"],"search_content")
        for name,status in (("虚表正文","MATCHED"),("平铺索引","MATCHED"),
                            ("异型引用","UNRESOLVED"),("不明会话","AMBIGUOUS")):
            event = indexes[name]
            row = self.record(event)
            self.assertEqual((row["source_kind"],row["record_status"]),("fts_index","indexed"))
            edge, = self.details(event,"relations")
            self.assertEqual((edge["relation"],edge["status"]),("indexes",status))
            if status=="MATCHED":
                self.assertEqual(edge["target"],ref(main))
            else:
                self.assertNotIn("target",edge)
        roster = self.call("activity.roster",**ref(main))
        self.assertEqual(roster["coverage"]["messages"]["rows_read"],2)
        self.assertEqual(roster["coverage"]["membership"]["rows_read"],2)
        self.assertEqual({p["actor"]:p["posts"] for p in self.rows("activity.roster",**ref(main))},{"u_77":1,"u_8":0})

    def test_numeric_codes_wire_ranges_and_unknowns(self):
        content = "原始分段".encode()
        md5 = bytes(range(16))
        payload = (wire(40800,wire(45002,1)+wire(45101,content)+wire(99999,b"unknown"))+
                   wire(40800,wire(45101,b"!")+wire(47401,8))+
                   wire(40800,wire(45402,b"a.jpg")+wire(45403,b"files/a.jpg")+wire(45405,3)+wire(45406,md5)))
        self.database(QQ+"/renamed",NUMERIC+f"""
            INSERT INTO group_msg_table VALUES(23,27,711,2,'u_a','1357',955,1700000000,X'{payload.hex()}');
        """)
        self.file(QQ+"/files/a.jpg",b"abc")
        self.submit()
        event, = self.events("qq_user_message")
        row = self.record(event)
        fields = row["fields"]
        self.assertEqual((row["msg_id"],row["sender_id"],row["chat_id"],row["sent_ts"]),(23,"u_a","1357",1700000000))
        self.assertEqual((fields["msg_random"],fields["msg_seq"],fields["chat_type"]),(27,711,2))
        self.assertEqual(fields["declared_sender_uin"],955)
        self.assertNotIn("sender_uin",fields)
        self.assertEqual(row["body_text"],"原始分段!")
        first,second,third = fields["element_parts"]
        self.assertEqual(second["quoted_id_candidate"],8)
        self.assertIsNone(row["reply_to_msg_id"])
        self.assertEqual((third["file_name"],third["file_size"],third["md5"]),("a.jpg",3,md5.hex()))
        attachment, = self.details(event,"attachments")
        self.assertTrue(attachment["mapped_uri"])
        obs = self.rows("analysis.structure",uri=event["uri"],**ref(event),column="40800")
        sql = self.rows("analysis.structure",uri=event["uri"],table="group_msg_table",line=1,column="40800")
        doc = fields["blob_structures"]["40800"]
        self.assertEqual(doc["blob_sha256"],hashlib.sha256(payload).hexdigest())
        for source in (obs,sql):
            self.assertEqual(source[0]["blob_sha256"],doc["blob_sha256"])
            self.assertEqual(source[1:],doc["nodes"])
        text = first["nodes"][1]
        self.assertEqual(payload[slice(*text["payload_range"])],content)
        unknown, = [r for r in self.details(event,"unknowns") if r["error"]=="unknown_nt_field"]
        self.assertEqual(unknown["field_number"],99999)
        for detail in (unknown,text):
            node = doc["nodes"][detail["node_id"]]
            self.assertEqual(detail["byte_range"],[node["offset"],node["end"]])
        side = self.file(QQ+"/renamed-wal",b"truncated")
        self.call("case.import",path=str(side),wait=True)
        with self.assertRaises(Fault):
            self.call("analysis.structure",uri=event["uri"],**ref(event),column="40800")

    def test_forward_is_one_post_three_children(self):
        children = [dict(sender_uid="u_"+str(i),msg_id=i,text="卡片"+str(i)) for i in range(3)]
        raw = encode(dict(elements=[dict(type="merged_forward",items=children)]))
        self.database(QQ+"/nt_msg.db",f"""
            CREATE TABLE buddy_msg(msg_id,peer_uid,sender_uid,elements);
            INSERT INTO buddy_msg VALUES(9,'u_a','u_b',X'{raw.hex()}');
        """)
        self.submit()
        run, = MobileStore(self.ws).runs()
        self.assertEqual((run["summary"]["top_level_count"],run["summary"]["expanded_child_count"]),(1,3))
        main, = self.events("qq_merged_forward")
        self.assertEqual(self.record(main)["forward_child_count"],3)
        self.assertEqual(len(self.rows("mobile.messages",layer="primary")),1)
        self.assertEqual(self.rows("activity.roster",**ref(main))[0]["posts"],1)
        events = self.events("qq_forward_child")
        self.assertEqual(len(events),3)
        for i,event in enumerate(events):
            row = self.record(event)
            self.assertEqual((row["parent_msg_id"],row["sender_id"]),(9,"u_"+str(i)))
            self.assertEqual(row["raw_fields"],children[i])
            self.assertEqual(row["locator"]["json_pointer"],"/elements/0/items/"+str(i))
            self.assertEqual(self.details(event,"relations")[0]["target"],ref(main))

    def test_conflicts_broken_segments_over_limit_and_following_row(self):
        raw = encode([dict(textElement=dict(content="后续正文")),dict(replyElement=dict(replyMsgId=10)),
                      dict(fileElement=dict(filePath="files/a",fileSize=3)),dict(extra="未知")])
        self.database(QQ+"/nt_msg.db",f"""
            CREATE TABLE group_msg(msg_id,"40001",sender_uid,peer_uid,elements,"40033");
            INSERT INTO group_msg VALUES(1,2,'u_c','x','主键冲突',NULL),(3,3,'u_c','x',X'FF',NULL),
                (4,4,'u_c','x','{{"children":[',NULL),(5,5,'u_c','x',zeroblob(1048577),NULL),
                (6,6,'u_c','x',X'{raw.hex()}',400);
            CREATE TABLE profile_info(uid,uin);
            INSERT INTO profile_info VALUES('u_c',500);
            CREATE TABLE c2c_msg_table(id,name); INSERT INTO c2c_msg_table VALUES(77,'碰撞');
        """)
        self.file(QQ+"/files/a",b"abc")
        self.submit()
        events = {e["msg_id"]:e for e in self.events() if e["event"] in ("qq_user_message","qq_unparsed_message")}
        self.assertEqual(set(events),{None,3,4,5,6})
        for mid,error in ((None,"conflicting_columns"),(3,"uninterpreted_object"),(4,"invalid_nt_elements"),
                          (5,"invalid_nt_elements"),(6,"conflicting_uid_uin"),(6,"unknown_nt_field")):
            errors = MobileStore(self.ws).unknowns(**ref(events[mid]))
            self.assertIn(error,{r["error"] for r in errors})
        row = self.record(events[6])
        self.assertNotIn("sender_uin",row["fields"])
        self.assertEqual((row["body_text"],row["reply_to_msg_id"]),("后续正文",10))
        self.assertEqual(row["raw_fields"]["elements"]["hex"],raw.hex())
        self.assertTrue(self.details(events[6],"attachments")[0]["mapped_uri"])

    def test_mixed_fts_and_ordinary_suffixes_are_not_nt_indexes(self):
        self.database(QQ+"/nt_msg.db",MAIN+"""
            INSERT INTO c2c_msg_table VALUES(7,1,5,1,'u_me','u_peer',NULL,1,'消息',NULL);
            CREATE TABLE drafts(msg_id,peer_uid,content);
            INSERT INTO drafts VALUES(7,'u_peer','草稿');
            CREATE TABLE gifts(msg_id,peer_uid,content);
            INSERT INTO gifts VALUES(7,'u_peer','礼物');
            CREATE VIRTUAL TABLE FTS5IndexMessage USING fts5(msgId,talker,content);
            INSERT INTO FTS5IndexMessage VALUES(7,'u_peer','微信索引');
            CREATE VIRTUAL TABLE group_msg USING fts5(msg_id,peer_uid,content);
            INSERT INTO group_msg VALUES(7,'u_peer','NT索引');
        """)
        self.submit()
        run, = MobileStore(self.ws).runs()
        self.assertEqual(run["summary"]["ntqq"],dict(top_level_count=1,expanded_child_count=0,fts_count=1))
        entry, = self.events("qq_index_record")
        self.assertEqual(entry["locator"]["storage_table"],"group_msg_content")
        self.assertEqual(entry["preview"],"NT索引")
        self.assertEqual(len(self.rows("mobile.messages",layer="index",app_family="wechat")),1)

    def test_multiple_payloads_and_repeated_fields_do_not_promote_a_winner(self):
        first = encode(dict(text="甲"))
        second = encode(dict(children=[dict(sender_uid="u_2",text="乙")]))
        repeated = wire(40800,wire(45101,b"a")+wire(45101,b"b")+wire(45002,1)+wire(45002,2))
        self.database(QQ+"/nt_msg.db",f"""
            CREATE TABLE buddy_msg(msg_id,peer_uid,sender_uid,elements,"40800");
            INSERT INTO buddy_msg VALUES(1,'u_p','u_s',X'{first.hex()}',X'{second.hex()}'),
                (2,'u_p','u_s',X'{repeated.hex()}',NULL),(3,'u_p','u_s',X'{first.hex()}',X'{first.hex()}');
            CREATE TABLE c2c_msg_table(msg_id,uid,elements);
            INSERT INTO c2c_msg_table VALUES(4,'u_anonymous','未标角色');
        """)
        self.submit()
        self.assertFalse(self.events("qq_forward_child"))
        by_id = {e["msg_id"]:e for e in self.events()}
        row = self.record(by_id[1])
        self.assertIsNone(row["body_text"])
        self.assertEqual(set(row["fields"]["blob_structures"]),{"elements","40800"})
        self.assertIn("conflicting_nt_payloads",{u["error"] for u in self.details(by_id[1],"unknowns")})
        self.assertEqual(self.record(by_id[2])["fields"]["element_parts"][0]["text"],["a","b"])
        self.assertEqual([u["name"] for u in self.details(by_id[2],"unknowns") if u["error"]=="repeated_nt_field"],
                         ["text","element_type"])
        self.assertEqual(self.record(by_id[3])["body_text"],"甲")
        unknown = self.record(by_id[4])
        self.assertEqual(unknown["fields"]["uid"],"u_anonymous")
        self.assertIsNone(unknown["sender_id"])
        self.assertNotIn("sender_uin",unknown["fields"])
