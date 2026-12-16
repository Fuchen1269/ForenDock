"""S12, V03, V07. Original bytes, typed external keys, clock precision and missing dependencies."""
import plistlib
import sqlite3
from contextlib import closing

from forendock.protocol import Fault
from tests.device_cases import DeviceCase
from tests.test_backup_dispatch import db_bytes, hashed, manifest, reference, SMS

SMS_SCHEMA = """
    CREATE TABLE message(ROWID INTEGER PRIMARY KEY,guid,text,is_from_me,date,service,handle_id,attributedBody,date_read);
    INSERT INTO message VALUES(701,'i-1','一起看展',0,725760000000000027,'iMessage',27,NULL,725760003000000001),
        (703,'s-2','周六',1,725760001,'SMS',9,NULL,0),
        (705,NULL,NULL,9,725760000000,'other',NULL,x'0001ff',0);
    CREATE TABLE handle(id,service,country);
    INSERT INTO handle(rowid,id,service,country) VALUES(27,'007','iMessage','cn'),(42,'007','iMessage','cn');
    CREATE TABLE chat(ROWID INTEGER PRIMARY KEY,chat_identifier,display_name,service_name);
    INSERT INTO chat VALUES(11,'abc','看展组','iMessage');
    CREATE TABLE chat_message_join(chat_id,message_id);
    INSERT INTO chat_message_join VALUES(11,701),(11,703),(11,'701');
    CREATE TABLE chat_handle_join(chat_id,handle_id);
    INSERT INTO chat_handle_join VALUES(11,27);
    CREATE TABLE message_attachment_join(message_id,attachment_id);
    INSERT INTO message_attachment_join VALUES(701,32);
    CREATE TABLE attachment(ROWID INTEGER PRIMARY KEY,filename,mime_type,total_bytes);
    INSERT INTO attachment VALUES(32,'~/Library/SMS/Attachments/spring/x.png','image/png',3);
"""


class IOSSystemTest(DeviceCase):
    def test_sms_layout_relations_types_time_and_attachment(self):
        self.database("deviceA/ios/HomeDomain/Library/SMS/replaced",SMS_SCHEMA)
        self.file("deviceA/ios/HomeDomain/Library/SMS/Attachments/spring/x.png",b"ABC")
        self.file("deviceB/ios/HomeDomain/Library/SMS/Attachments/spring/x.png",b"DEF")
        self.database("deviceB/ios/unrelated","CREATE TABLE message(ROWID INTEGER PRIMARY KEY,text,date);"
                      "INSERT INTO message VALUES(1,'无归属',725760000);")
        self.submit()
        first,second,bad = self.events("ios_sms")
        self.assertEqual(first["preview"],"一起看展")
        self.assertEqual((first["sec"],first["nano"]),(1704067200,27))
        self.assertEqual(self.record(first)["fields"]["other_clocks"][0]["nano"],1)
        self.assertEqual(first["clock"]["raw"],725760000000000027)
        self.assertEqual(self.record(first)["direction"],"RECEIVED")
        self.assertEqual(second["clock"]["unit"],"cocoa_s")
        self.assertIsNone(bad["sec"])
        self.assertEqual(bad["status"],"partial")
        self.assertEqual(self.record(bad)["raw_fields"]["attributedBody"]["hex"],"0001ff")
        self.assertEqual(self.events("ios_sms",since="1704067200.000000027",until="1704067200.000000027"),[first])
        self.assertEqual(self.events("ios_sms",descending=True),[second,first,bad])
        links = self.details(first,"relations")
        self.assertEqual([r["status"] for r in links],["MATCHED"]*3)
        self.assertEqual(self.record(links[0]["target"])["locator"]["rowid"],27)
        self.assertEqual(self.details(second,"relations")[0]["status"],"UNRESOLVED")
        join = self.events("ios_chat_message_join")[-1]
        self.assertEqual(self.details(join,"relations")[1]["status"],"UNRESOLVED")
        attachment = self.details(self.events("ios_attachment")[0],"attachments")[0]
        self.assertEqual(self.ws.resolve(attachment["mapped_uri"]).read_bytes(),b"ABC")

    def test_hashed_sms_file_matches_expanded_by_content_and_locator(self):
        raw = db_bytes(SMS_SCHEMA)
        self.file("deviceP/ios/Manifest.db",manifest([reference("HomeDomain",SMS,raw)]))
        self.file("deviceP/ios/"+hashed("HomeDomain",SMS),raw)
        self.file("deviceQ/ios/HomeDomain/"+SMS,raw)
        self.submit()
        rows = self.events("ios_sms",text="一起看展")
        self.assertEqual(len(rows),2)
        expanded,logical = sorted(rows,key=lambda r:"payload_uri" in r["locator"])
        self.assertEqual(self.record(expanded)["raw_fields"],self.record(logical)["raw_fields"])
        self.assertEqual(logical["locator"]["logical_path"],"HomeDomain/"+SMS)
        self.assertEqual(logical["device"],"deviceP")
        self.assertEqual(expanded["device"],"deviceQ")
        self.assertEqual(self.ws.resolve(logical["locator"]["payload_uri"]).read_bytes(),raw)
        self.assertEqual(self.details(logical,"source")[0]["sha256"],self.details(expanded,"source")[0]["sha256"])
        self.s.close()
        self.open()
        self.assertEqual(self.events("ios_sms",text="一起看展"),rows)

    def test_address_book_call_safari_and_usage_profiles(self):
        base = "deviceC/ios/HomeDomain/Library/"
        self.database(base+"AddressBook/AddressBook.sqlitedb","""
            CREATE TABLE ABPerson(ROWID INTEGER PRIMARY KEY,First,Last,CreationDate,Organization);
            INSERT INTO ABPerson VALUES(55,'明','小',725760000.125,'甲'),(57,'明','小',0,'乙');
            CREATE TABLE ABMultiValue(UID,record_id,property,label,value);
            INSERT INTO ABMultiValue VALUES(8,57,3,2,'00007'),(9,55,3,2,'00008'),(10,NULL,3,2,NULL);
            CREATE TABLE ABMultiValueLabel(value);
            INSERT INTO ABMultiValueLabel(ROWID,value) VALUES(2,'工作');""")
        self.database(base+"CallHistoryDB/call.data","""
            CREATE TABLE ZCALLRECORD(Z_PK,ZDATE,ZADDRESS,ZORIGINATED,ZANSWERED,ZDURATION);
            INSERT INTO ZCALLRECORD VALUES(7,725760000.25,'00007',0,0,0);""")
        self.database(base+"Safari/History.db","""
            CREATE TABLE history_items(id INTEGER PRIMARY KEY,url,visit_count);
            INSERT INTO history_items VALUES(8,'https://example.invalid/doc',123);
            CREATE TABLE history_visits(id,history_item,title,visit_time,load_successful);
            INSERT INTO history_visits VALUES(7,8,'读书',725760000.5,1),(9,88,'缺失',725760000.6,0);""")
        self.database(base+"CoreDuet/Knowledge/knowledgeC.db","""
            CREATE TABLE ZOBJECT(Z_PK,ZSTREAMNAME,ZVALUESTRING,ZSTARTDATE,ZENDDATE);
            INSERT INTO ZOBJECT VALUES(3,'/app/usage','app.reader',725760000.2,725760002.7),
                (4,'/display/isBacklit','app.reader',725760000.3,725760000.6);""")
        self.submit()
        self.assertEqual(len(self.events("ios_contact")),2)
        row = self.events("ios_contact_value",text="00007")[0]
        ref,label = self.details(row,"relations")
        self.assertEqual(self.record(ref["target"])["fields"]["organization"],"乙")
        self.assertEqual(self.record(label["target"])["raw_fields"]["value"],"工作")
        self.assertEqual(len(self.events("ios_contact_value")),3)
        entry, = self.events("ios_call")
        self.assertEqual((entry["nano"],self.record(entry)["fields"]["answered"]),(250000000,0))
        visit,absent = self.events("ios_safari_visit")
        self.assertEqual(visit["nano"],500000000)
        self.assertEqual(self.details(absent,"relations")[0]["status"],"UNRESOLVED")
        item = self.details(visit,"relations")[0]["target"]
        self.assertEqual(self.record(item)["fields"]["declared_visit_count"],123)
        use, = self.events("ios_usage",package="app.reader")
        self.assertEqual(self.record(use)["fields"]["other_clocks"][0]["nano"],700000000)
        self.assertEqual(use["evidence_state"],"USAGE_STREAM")

    def test_legacy_and_modern_note_projection_keeps_uninterpreted_payload(self):
        self.database("deviceD/ios/Library/Notes/notes.sqlite","""
            CREATE TABLE ZNOTE(Z_PK INTEGER PRIMARY KEY,ZTITLE,ZBODY,ZMODIFICATIONDATE,ZCREATIONDATE);
            INSERT INTO ZNOTE VALUES(6,'会议',8,725760000.025,725760000);
            CREATE TABLE ZNOTEBODY(Z_PK INTEGER PRIMARY KEY,ZOWNER,ZCONTENT);
            INSERT INTO ZNOTEBODY VALUES(8,6,'<p>格式未改</p>');""")
        self.database("deviceD/ios/AppDomainGroup-group.com.apple.notes/NoteStore.sqlite","""
            CREATE TABLE ZICCLOUDSYNCINGOBJECT(Z_PK INTEGER PRIMARY KEY,Z_ENT,ZTITLE1,ZSNIPPET,
                ZNOTEDATA,ZFOLDER,ZMODIFICATIONDATE1,ZMARKEDFORDELETION);
            INSERT INTO ZICCLOUDSYNCINGOBJECT VALUES(18,12,'会议','提纲',22,5,725760000.250,1),
                (5,9,'会议',NULL,NULL,NULL,NULL,0);
            CREATE TABLE ZICNOTEDATA(Z_PK,ZNOTE,ZDATA);
            INSERT INTO ZICNOTEDATA VALUES(22,18,x'1f8b08');""")
        self.submit()
        note, = self.events("ios_note")
        self.assertEqual(self.record(note)["fields"]["other_clocks"][0]["sec"],1704067200)
        self.assertEqual(self.record(self.details(note,"relations")[0]["target"])["body_text"],"<p>格式未改</p>")
        obj,folder = self.events("ios_note_object")
        self.assertEqual(self.record(folder)["fields"]["object_role"],"unspecified")
        self.assertEqual(self.record(obj)["fields"]["marked_for_deletion"],1)
        a,b = self.details(obj,"relations")
        self.assertEqual(self.record(b["target"])["obs_id"],folder["obs_id"])
        content = self.record(a["target"])
        self.assertEqual(content["raw_fields"]["ZDATA"]["hex"],"1f8b08")
        self.assertEqual(content["record_status"],"partial")

    def test_v03_typed_plist_uid_and_descending_read_vs_download(self):
        self.file("deviceD/ios/Library/Preferences/renamed.data",plistlib.dumps({
            "$archiver":"NSKeyedArchiver","$top":{"root":plistlib.UID(1)},
            "$objects":["$null",{"关键":True,"数字":1,"字样":"true","反向":plistlib.UID(1),"越界":plistlib.UID(19)}]},
            fmt=plistlib.FMT_BINARY))
        self.database("deviceD/ios/AppDomain-reader/reader","""
            CREATE TABLE reading_events(book_id,title,action,read_at,download_at,is_preload);
            INSERT INTO reading_events VALUES('a','风','read',1704067200,NULL,0),
               ('a','风','download',NULL,1704067500,0),('b','花','open',1704067300,NULL,0),
               ('c','雪','open',1704067600,NULL,1),('d','月','cached',1704067700,NULL,0),
               ('z','缺','other',1704067800,NULL,0);""")
        self.submit()
        typed = {tuple(e["locator"]["key_path"]):e for e in self.events("preference")}
        root = self.details(typed["$top","root"],"relations")[0]["target"]
        self.assertEqual(self.record(root)["locator"]["key_path"],["$objects",1])
        self.assertEqual([self.record(typed["$objects",1,key])["fields"]["type"] for key in ("关键","数字","字样")],
                         ["bool","int","str"])
        self.assertEqual(typed["$objects",1,"越界"]["status"],"partial")
        self.assertEqual([r["preview"] for r in self.events("verified_read_event",descending=True)],["花","风"])
        self.assertEqual([r["preview"] for r in self.events("download_event")],["风"])
        self.assertEqual([r["preview"] for r in self.events("preload_cache")],["雪"])
        self.assertEqual([r["preview"] for r in self.events("cache_only")],["月"])
        self.assertEqual(self.events("reading_unclassified")[0]["status"],"partial")

    def test_late_manifest_retires_standalone_typed_file_and_preserves_unlisted(self):
        domain,path = "HomeDomain","Library/Preferences/lesson.plist"
        data = plistlib.dumps({"课程":"美术"},fmt=plistlib.FMT_BINARY)
        self.file("deviceE/ios/"+hashed(domain,path),data)
        self.file("deviceE/ios/"+"a"*40,plistlib.dumps({"课程":"生物"},fmt=plistlib.FMT_BINARY))
        self.submit()
        entry, = self.events("preference",text="美术")
        source = self.file("deviceE/ios/Manifest.db",manifest([reference(domain,path,data,Size=len(data)+1)]))
        result = self.call("case.import",path=str(source),wait=True)
        self.assertEqual(result["state"],"SUCCEEDED")
        with self.assertRaises(Fault):
            self.record(entry)
        self.assertEqual(self.events("preference",text="美术"),[])
        self.assertEqual(len(self.events("preference",text="生物")),1)

    def test_v07_renamed_assets_distinguish_trash_thumbnail_missing_and_conflict(self):
        base = "deviceK/ios/Media/"
        self.database(base+"PhotoData/archive.data","""
            CREATE TABLE ZASSET(Z_PK INTEGER PRIMARY KEY,ZUUID,ZDIRECTORY,ZFILENAME,ZADDITIONALATTRIBUTES,
               ZDATECREATED,ZADDEDDATE,ZTRASHEDSTATE,ZTRASHEDDATE);
            INSERT INTO ZASSET VALUES(1,'a','DCIM/A','first.jpg',12,'100.000000001','120.000000000',1,175),
                (2,'b','DCIM/B','second.jpg',30,100,120,0,NULL),
                (3,'c','DCIM/C','same.jpg',NULL,120,90,0,NULL),
                (4,'d','DCIM/D','same.jpg',NULL,100,100,NULL,NULL);
            CREATE TABLE ZADDITIONALASSETATTRIBUTES(Z_PK INTEGER PRIMARY KEY,ZASSET,ZORIGINALFILESIZE,ZORIGINALFILENAME);
            INSERT INTO ZADDITIONALASSETATTRIBUTES VALUES(12,1,3,'a0.jpg'),(30,77,8,'b0.jpg');""")
        self.file(base+"DCIM/A/first.jpg",b"abc")
        self.file(base+"PhotoData/Thumbnails/second.jpg",b"small")
        self.file(base+"DCIM/D/same.jpg",b"d")
        self.file(base+"Media/DCIM/D/same.jpg",b"a different file")
        self.submit()
        rows = {self.record(e)["fields"]["ZUUID"]:e for e in self.events("photo_asset")}
        self.assertEqual([rows[k]["status"] for k in "abcd"],
                         ["full_media_file","thumbnail_only","metadata_only","ambiguous_media"])
        a,b,c,d = [self.record(rows[k])["fields"] for k in "abcd"]
        self.assertEqual([x["within_20s_strict"] for x in (a,b,c,d)],[True,False,False,True])
        self.assertEqual(a["trash_status"],"marked_trashed")
        self.assertTrue(a["file_evidence"]["size_matches"])
        self.assertFalse(a["file_evidence"]["pixels_verified"])
        self.assertEqual(a["file_evidence"]["bytes"],3)
        self.assertEqual(a["asset_clocks"]["ZDATECREATED"]["nano"],1)
        self.assertNotIn("additional_attributes",b)
        self.assertIsNone(c["mapped_uri"])
        self.assertIsNone(d["mapped_uri"])
        self.assertEqual(len(self.events("unmatched_attributes")),1)

    def test_photo_wal_old_metadata_has_its_own_commit_and_no_current_file_claim(self):
        writer = self.base/"snapshots.db"
        with closing(sqlite3.connect(writer)) as db:
            db.execute("CREATE TABLE ZASSET(Z_PK INTEGER PRIMARY KEY,ZUUID,ZDIRECTORY,ZFILENAME,ZDATECREATED,ZADDEDDATE,ZTRASHEDSTATE)")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA wal_autocheckpoint=0")
            with db:
                db.execute("INSERT INTO ZASSET VALUES(7,'07','DCIM','x.jpg',725760000,725760010,0)")
            with db:
                db.execute("UPDATE ZASSET SET ZTRASHEDSTATE=1")
            with db:
                db.execute("DELETE FROM ZASSET")
            self.file("deviceM/ios/PhotoData/Photos.sqlite",writer.read_bytes())
            self.file("deviceM/ios/PhotoData/Photos.sqlite-wal",writer.with_name("snapshots.db-wal").read_bytes())
        self.file("deviceM/ios/DCIM/x.jpg",b"new")
        self.submit()
        self.assertEqual(self.events("photo_asset"),[])
        old = self.events("photo_history")
        self.assertGreaterEqual(len(old),2)
        gone, = [e for e in old if e["evidence_state"]=="DISAPPEARED"]
        row = self.record(gone)
        self.assertEqual(row["locator"]["row_commit"],2)
        self.assertEqual(row["locator"]["commit_index"],3)
        self.assertEqual(row["fields"]["trash_status"],"marked_trashed")
        self.assertIsNone(row["fields"]["mapped_uri"])
        self.assertEqual(row["fields"]["media_status"],"historical_metadata_only")

    def test_cache_copy_keeps_declared_action_without_proving_a_view(self):
        self.database("deviceD/HomeDomain/Library/Caches/reader.copy","""
            CREATE TABLE reading_events(title,action,read_at);
            INSERT INTO reading_events VALUES('原题','open',1704067200);""")
        self.submit()
        event, = self.events("cache_only")
        self.assertEqual(event["evidence_state"],"CACHE_ONLY")
        self.assertEqual(self.events("verified_read_event"),[])
        self.assertEqual(self.record(event)["raw_fields"]["action"],"open")
