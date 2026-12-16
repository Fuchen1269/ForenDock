"""S1 / V01. Android-shaped static provider layouts, no physical device claim."""
from forendock.protocol import Fault
from scripts.gen_fixtures import abx
from tests.device_cases import DeviceCase
from tests.test_routing import WX


class AndroidTests(DeviceCase):
    def test_long_inventory_packages_properties_abx_and_typed_preferences(self):
        self.file("deviceA/android/build.prop",b"ro.product.model=Demo\r\n"+b"# filler\n"*8300+
                  b"custom.key=002\r\ncustom.key=004\r\nwrong\xff\nlast=ok")
        self.file("deviceA/android/data/system/packages.list",
                  "app.first 1012345 0 /data/user/10/app.first default 1015 1 12 0 sample.store\n"
                  "app.second 10040 0 /data/user/10/app.second more\nmissing\n")
        self.file("deviceA/android/system/renamed.bin","<packages>"+"".join(
            f'<package name="demo.x{i}" userId="10500" ft="18cc251f400" ut="18cc251f412" it="18cc251f400" custom="{i}"/>'
            for i in range(513))+"</packages>")
        self.file("deviceA/android/data/system/users/10/package-restrictions.xml",
                  '<package-restrictions><pkg name="app.first" installed="false" /></package-restrictions>')
        self.file("deviceA/android/data/system/users/10.xml",
                  '<user id="10" profileGroupId="0" type="android.os.usertype.profile.CLONE"><name>工作</name></user>')
        self.file("deviceA/android/data/user/10/app.first/shared_prefs/renamed",
                  '<map><long name="a" value="9223372036854775807"/><boolean name="a" value="false"/>'
                  '<set name="值"><string>甲</string><string>乙</string></set><string>缺键</string></map>')
        self.file("deviceA/android/data/user/10/app.first/shared_prefs/form.xml",abx())
        self.submit()
        self.assertEqual([r["preview"] for r in self.events("android_property",text="custom.key")],["002","004"])
        self.assertEqual(len(self.events("android_unparsed")),2)
        tail, = self.events("android_property",text="last=ok")
        self.assertGreater(tail["locator"]["offset"],65536)
        self.assertEqual(len(self.events("android_installed")),513)
        last, = self.events("android_installed",package="demo.x512")
        self.assertEqual(last["sec"],1704067200)
        self.assertEqual(self.record(last)["raw_fields"]["attributes"]["custom"],"512")
        user, = self.events("android_user",user_space="user/10")
        self.assertTrue(self.record(user)["fields"]["declared_clone"])
        self.assertEqual(self.record(user)["fields"]["name"],"工作")
        installed, = self.events("android_package_state")
        self.assertTrue(self.record(installed)["fields"]["snapshot_only"])
        self.assertEqual(self.events("android_package_event"),[])
        package, = self.events("android_package_list",package="app.first")
        self.assertEqual(package["user_space"],"user/10")
        self.assertEqual(self.record(package)["fields"]["app_id"],12345)
        self.assertEqual(self.events("android_package_list",package="app.second")[0]["status"],"partial")
        prefs = self.events("android_preference",package="app.first")
        self.assertEqual(len(prefs),7)
        by_name = [self.record(e)["fields"] for e in prefs]
        self.assertEqual([r["value"] for r in by_name if r["key"]=="a"],[9223372036854775807,False])
        self.assertIn(["甲","乙"],[r.get("value") for r in by_name])
        self.assertIn(17,[r.get("value") for r in by_name])
        self.assertEqual(len([r for r in prefs if "event_index" in r["locator"]]),3)
        self.assertEqual(len([r for r in prefs if r["status"]=="partial"]),1)
        self.s.close()
        self.open()
        self.assertEqual(self.events("android_installed",package="demo.x512"),[last])

    def test_scope_usage_notification_and_primary_clone_messages(self):
        root = "deviceA/android/data/"
        for space in (0,10):
            self.database(root+f"user/{space}/com.tencent.mm/databases/messages",WX.replace("1700000000000","1704067200000"))
        self.file(root+"system/usagestats/10/daily/1704067200000",
                  '<usagestats version="1"><packages><package package="com.tencent.mm" timeActive="202" lastTimeActive="70"/>'
                  '</packages><event-log><event package="com.tencent.mm" time="3" type="1"/></event-log></usagestats>')
        self.file(root+"system/usagestats/0/daily/undated",
                  '<usagestats><event-log><event package="com.tencent.mm" time="3" type="1"/></event-log></usagestats>')
        self.file(root+"system/system-events.xml",'<package-events><event package="test.x" action="uninstall" time="1704067200123"/>'
                  '<event package="test.x" action="reinstall" time="1704067200125"/></package-events>')
        self.database(root+"user/10/com.android.systemui/databases/events.odd","""
            CREATE TABLE notification_history(_id INTEGER PRIMARY KEY,pkg,title,text,posted_time_ms);
            INSERT INTO notification_history VALUES(1,'com.tencent.mm','课程','课表',1704067200010);""")
        self.submit()
        scope = dict(platform="android",device="deviceA",user_space="user/10",package="com.tencent.mm",
                     since="1704067200",until="2024-01-01T08:00:00.010+08:00",with_messages=True)
        events = self.events(**scope)
        self.assertEqual([e["nano"] for e in events],[0,3000000,10000000],events)
        self.assertEqual(events[0]["preview"],"跑步课")
        self.assertEqual(events[1]["clock"]["base_ms"],1704067200000)
        self.assertEqual(events[2]["evidence_state"],"NOTIFICATION_ONLY")
        missing, = self.events("android_usage",user_space="primary")
        self.assertIsNone(missing["sec"])
        self.assertEqual(missing["status"],"partial")
        changes = self.events("android_package_event")
        self.assertEqual([self.record(r)["fields"]["change"] for r in changes],["removed","reinstalled"])
        with self.assertRaises(Fault):
            self.events(since="1704067200",until="1")

    def test_contacts_calls_messages_relations_and_nonmatching_types(self):
        root = "deviceK/android/data/user/0/com.android.providers."
        self.database(root+"contacts/db/a.dat","""
            CREATE TABLE contacts(_id INTEGER PRIMARY KEY,display_name,photo_id);
            INSERT INTO contacts VALUES(1,'春风',2),(2,'春风',3);
            CREATE TABLE raw_contacts(_id INTEGER PRIMARY KEY,contact_id,account_id,deleted);
            INSERT INTO raw_contacts VALUES(8,2,100,0);
            CREATE TABLE data(_id INTEGER PRIMARY KEY,raw_contact_id,mimetype_id,data1,custom);
            INSERT INTO data VALUES(4,8,17,'0017',x'00ff'),(5,'8',19,NULL,'不同类型');
            CREATE TABLE mimetypes(_id,mimetype);
            INSERT INTO mimetypes VALUES(17,'电话'),(17,'另一类型');
            CREATE TABLE calls(_id,number,duration,date,type);
            INSERT INTO calls VALUES(9,'0017',0,1704067200023,3);""")
        self.database(root+"telephony/db/renamed","""
            CREATE TABLE sms(_id INTEGER PRIMARY KEY,thread_id,address,date,body,type,read);
            INSERT INTO sms VALUES(3,2,'0017',1704067200001,'收到',1,1),(4,2,'0017',1704067200002,'暂存',3,0),
                (5,77,'0017',1704067200003,NULL,2,0);
            CREATE TABLE threads(_id INTEGER PRIMARY KEY,date,recipient_ids);
            INSERT INTO threads VALUES(2,1704067200001,'7 8');
            CREATE TABLE addr(_id INTEGER PRIMARY KEY,msg_id,address);
            INSERT INTO addr VALUES(11,27,'004');""")
        self.database("deviceB/android/not_this", "CREATE TABLE sms(_id,label); INSERT INTO sms VALUES(1,'误导');")
        self.submit()
        contacts = self.events("android_contact")
        self.assertEqual(len(contacts),2)
        number,other = self.events("android_contact_data")
        self.assertEqual(self.record(number)["raw_fields"]["custom"]["hex"],"00ff")
        refs = self.details(number,"relations")
        self.assertEqual([r["status"] for r in refs],["MATCHED","AMBIGUOUS","AMBIGUOUS"])
        self.assertEqual(self.details(other,"relations")[0]["status"],"UNRESOLVED")
        self.assertEqual(other["status"],"partial")
        call, = self.events("android_call")
        self.assertEqual(self.record(call)["fields"]["call_type"],"missed")
        self.assertEqual(call["nano"],23000000)
        messages = self.events("android_sms")
        self.assertEqual(len(messages),3)
        self.assertEqual([self.record(m)["direction"] for m in messages],["RECEIVED","UNKNOWN","SENT"])
        self.assertEqual(messages[1]["kind"],"draft")
        self.assertEqual(self.details(messages[2],"relations")[0]["status"],"UNRESOLVED")
        self.assertEqual(len(self.rows("activity.groups",device="deviceK",user_space="primary")),8)
        self.call("questions.import",text="Q1 [mobile] 短信正文")
        evidence = dict(kind="mobile",run_id=messages[0]["run_id"],obs_id=messages[0]["obs_id"],path=["raw_fields","body"])
        answer = self.call("answer.submit",qid="Q1",command="原始行",value="收到",uri=messages[0]["uri"],evidence=evidence)
        self.assertEqual(answer["verification"]["level"],"SOURCE_MATCH")
        self.s.reports.snapshot(True)

    def test_browsing_media_wifi_and_location(self):
        self.database("deviceA/android/data/user/0/app.example/internal","""
            CREATE TABLE urls(id INTEGER PRIMARY KEY,url,title,last_visit_time);
            INSERT INTO urls VALUES(4,'https://example.invalid','本地样本',13348540800000001);
            CREATE TABLE visits(id,url,visit_time);
            INSERT INTO visits VALUES(7,4,13348540800000002);
            CREATE TABLE downloads(uri,status,lastmod,total_bytes,current_bytes);
            INSERT INTO downloads VALUES('file:///sample',192,1704067200002,50,21);
            CREATE TABLE files(_id,_display_name,date_added,_size,is_trashed);
            INSERT INTO files VALUES(1,'n.png',1704067200,31,1);
            CREATE TABLE locations(id,latitude,longitude,timestamp_ms);
            INSERT INTO locations VALUES(8,'30.250','120.0',1704067200044),(9,'200',0,1704067200000);
            CREATE TABLE wifi_events(ssid,state,timestamp_ms);
            INSERT INTO wifi_events VALUES('离线教室','disconnected',1704067200111);
            CREATE TABLE usage_events(pkg,event_type,timestamp_ms);
            INSERT INTO usage_events VALUES('abc.demo',7,1704067200122);""")
        self.submit()
        visit, = self.events("android_browser_visit")
        self.assertEqual((visit["sec"],visit["nano"]),(1704067200,2000))
        self.assertEqual(self.details(visit,"relations")[0]["status"],"MATCHED")
        self.assertEqual(self.record(self.events("android_download")[0])["fields"]["received_bytes"],21)
        bad,good = self.events("android_location")
        self.assertEqual((bad["status"],self.record(good)["fields"]["coordinates"]["latitude"]),("partial","30.250"))
        self.assertEqual(self.record(self.events("android_media")[0])["fields"]["trashed"],1)
        self.assertEqual(self.record(self.events("android_wifi")[0])["fields"]["event"],"disconnected")
        self.assertEqual(self.record(self.events("android_usage")[0])["fields"]["usage_type"],"user_interaction")

    def test_invalid_xml_dtd_and_partial_tail(self):
        folder = "phone01/android/data/user/0/demo.app/shared_prefs/"
        self.file(folder+"a.xml",'<map><string name="first">保留</string><int name="noend"')
        self.file(folder+"b.xml",'<!DOCTYPE map [<!ENTITY word "示例">]><map><string name="x">&word;</string></map>')
        self.file(folder+"c.xml",'<map>'+"<set>"*70+"</set>"*70+'</map>')
        self.submit()
        row, = self.events("android_preference")
        self.assertEqual(self.record(row)["fields"]["value"],"保留")
        issues = self.events("android_unparsed")
        self.assertEqual(len(issues),3)
        self.assertTrue(all(self.details(r,"unknowns") for r in issues))

    def test_renamed_input_nano_boundary_and_retired_binding(self):
        db = self.database("deviceC/android/data/user/0/com.android.phone/db/source.abc",
                "CREATE TABLE sms(_id INTEGER PRIMARY KEY,address,body,date,type);"
                "INSERT INTO sms VALUES(1,'_','复核时点','1704067200001.000001',1);")
        self.file("deviceC/offline/file.dat","ro.product.model=课件\n")
        self.file("deviceC/offline/catalog","<packages><package name='sample.data' it='18cc251f400'/></packages>")
        self.submit()
        self.assertEqual(self.events("android_property")[0]["preview"],"课件")
        self.assertEqual(len(self.events("android_installed")),1)
        point = "2024-01-01T08:00:00.001000001+08:00"
        sms, = self.events("android_sms",since=point,until=point,with_messages=True)
        self.assertEqual(sms["nano"],1000001)
        self.assertEqual(self.events("android_sms",until="1704067200.001000000"),[])
        self.assertEqual(self.events("android_sms",since="1704067200.001000002"),[])
        sibling = self.file(str(db.relative_to(self.root))+"-wal",b"INVALID")
        self.call("case.import",path=str(sibling),wait=True)
        with self.assertRaises(Fault):
            self.record(sms)
        self.assertNotIn(sms,self.events("android_sms"))
        self.assertEqual(self.events("android_property")[0]["preview"],"课件")
