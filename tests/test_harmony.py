"""S1/V03/V11. Compare package defaults, backups and registered HarmonyOS user directories."""
import hashlib
import json

from forendock.mobile.apps import file_kind
from forendock.mobile.context import HARMONY_PACKAGES, classify_source
from forendock.mobile.harmony import META_BYTES
from forendock.mobile.routing import attribution
from forendock.mobile.store import MobileStore
from forendock.protocol import encode
from tests.device_cases import DeviceCase
from tests.test_backup_dispatch import db_bytes
from tests.test_expansion import pack


def app(user=100):
    return f"deviceA/data/app/el2/{user}/base/com.course.reader/"


def module(name="entry",bundle="com.course.reader"):
    return ("{app:{bundleName:'"+bundle+"',versionCode:8,versionName:'2.0'},module:{name:'"+
            name+"',type:'entry',deviceTypes:['phone'],mainElement:'Lesson'}}").encode()


class HarmonyTests(DeviceCase):
    def test_next_bundle_index_and_shared_media_scope(self):
        # Independent enumeration in AC order. AC 441 has two distinct package domains.
        packages = (
            "com.tencent.mqq", "com.tencent.wechat", "com.alipay.mobile.client", "com.ctrip.harmonynext",
            "com.qunar.hos", "com.baidu.baiduapp", "com.sankuai.hmeituan", "com.sankuai.dianping",
            "com.qiyi.video.hmy", "com.kuaishou.hmapp", "com.sogou.input", "com.ss.hm.ugc.aweme",
            "com.tencent.wework.hmos", "com.dangdang.buy2.hm", "yylx.danmaku.bili", "com.zhihu.hmos",
            "com.kuaishou.hmnebula", "com.uc.mobile", "com.tencent.mtthm", "com.sina.weibo.stage",
            "com.ccb.mobilebank.hm", "com.alicloud.hmdatabox", "com.ohos.medialibrary.medialibrarydata",
            "com.larus.nova.hm")
        self.assertCountEqual(HARMONY_PACKAGES,packages)
        for package in packages:
            ctx = classify_source({"relative":f"deviceA/{package}/app.db"})
            self.assertEqual((ctx["platform"],ctx["app_package"]),("harmony",package))
            self.assertEqual(ctx["app_family"],HARMONY_PACKAGES[package])
        cloud,media = packages[21:23]
        for package in (cloud,media):
            self.database(f"deviceA/{package}/common.db",
                          "CREATE TABLE kv(key,value); INSERT INTO kv VALUES('01','同一内容');")
        self.submit()
        shared, = self.events("kv_record",platform="harmony",package=media)
        provider, = self.events("kv_record",platform="harmony",package=cloud)
        fields = self.record(shared)["fields"]
        self.assertEqual((fields["bundle"],fields["package_family"]),(media,"shared_media_domain"))
        self.assertNotEqual(fields["package_family"],self.record(provider)["fields"]["package_family"])
        self.assertNotEqual(provider["run_id"],shared["run_id"])
        for path,platform in [("ios/AppDomain-com.tencent.mqq","ios"),("data/user/0/com.tencent.mqq","android")]:
            self.assertEqual(classify_source({"relative":path+"/app.db"})["platform"],platform)

    def test_compatible_variants_keep_package_and_conflicting_schema(self):
        for family,packages in {
            "qq":["com.tencent.tim","com.tencent.qqlite","com.tencent.minihd.qq","com.tencent.mobileqqi","com.tencent.eim"],
            "telegram":["org.thunderdog.challegram","org.telegram.messenger.web","org.telegram.plus",
                        "tw.nekomimi.nekogram","com.tgcn.messenger","org.telegram.csc.messenger","com.iMe.android"]
        }.items():
            for package in packages:
                ctx = classify_source({"relative":f"android/data/user/0/{package}/renamed"})
                self.assertEqual(ctx["app_family"],family)
                proof = attribution(ctx,family,"layout")
                self.assertEqual((proof["state"],proof["basis"]),("COMPATIBLE",["layout",package]))
                self.assertEqual(attribution(ctx,"wechat","layout")["state"],"CONFLICT")
        self.database("com.tencent.tim/message.db","CREATE TABLE mr_chat(msgid,frienduin,senderuin,msg,msgtime);"
                      "INSERT INTO mr_chat VALUES(1,'8','9','TIM',1700000000);")
        self.database("org.telegram.plus/cache4.db","CREATE TABLE messages_v2(mid,uid,body,date);"
                      "INSERT INTO messages_v2 VALUES(1,8,'Plus',1700000000);")
        self.submit()
        self.assertCountEqual([(r["app_family"],r["attribution"]["state"]) for r in self.rows("mobile.messages")],
                              [("qq","COMPATIBLE"),("telegram","COMPATIBLE")])

    def test_next_same_account_and_database_separate_instances(self):
        layout = "CREATE TABLE message(msgId INTEGER PRIMARY KEY,talker,content,createTime);" \
                 "INSERT INTO message VALUES(7,'A','同号同文',1700000000000);"
        for folder in ("com.tencent.wechat/instance_1","+clone-2+com.tencent.wechat","com.tencent.wechat/appIndex/3"):
            self.database(f"deviceA/data/app/el2/100/database/{folder}/haps/entry/account_7/chat.db",layout)
        self.database("deviceA/com.tencent.mqq/chat.db","CREATE TABLE mr_chat(msgid,frienduin,senderuin,msg,msgtime);"
                      "INSERT INTO mr_chat VALUES(7,'8','9','QQ',1700000000);")
        self.submit()
        store = MobileStore(self.ws)
        rows = [r for r in store.observations() if r["app_family"]=="wechat"]
        self.assertEqual(len(rows),3)
        self.assertEqual(len({r["sha256"] for r in rows}),1)
        for key in ("source_group","namespace","obs_id","user_space"):
            self.assertEqual(len({r[key] for r in rows}),3)
        groups = [r for r in self.rows("analysis.coverage",level="app_instance") if r["app_family"]=="wechat"]
        self.assertCountEqual([(g["user_space"],g["total"]) for g in groups],
                              [(f"ohos/100/instance/{n}",1) for n in (1,2,3)])
        for row in rows:
            ctx = row["harmony"]
            scope = f'ohos/100/instance/{ctx["instance_id"]}'
            self.assertEqual((ctx["module"],row["account_id"],row["user_space"]),("entry","7",scope))
            item, = self.rows("mobile.messages",app_family="wechat",user_space=scope)
            self.assertEqual((item["msg_id"],item["attribution"]["state"]),(7,"PACKAGE"))
        qq, = [r for r in store.observations() if r["app_family"]=="qq"]
        self.assertEqual((qq["platform"],qq["attribution"]["state"]),("harmony","PACKAGE"))
        self.assertEqual(self.submit()["cached"],4)

    def test_named_backup_descriptors_match_typed_fields_not_filenames(self):
        valid = {
            "backup_info.json":{"backupVersion":"001","device":{"model":"教学机"}},
            "backup_info_2026.json":{"backupVersion":2,"ohosVersion":"5.0"},
            "backup_info__module.json":{"backupVersion":3,"bundleName":"com.tencent.mqq",
                                        "moduleName":"entry","appIndex":0},
            "backupinfo.json":{"backupVersion":3,"deviceInfo":{"osVersion":"HarmonyOS NEXT","model":"A"}},
            "backup.json":{"backupVersion":4,"bundleInfos":[{"bundleName":"com.tencent.wechat","appIndex":1},
                                                         {"bundleName":"com.tencent.wechat","appIndex":2}]},
        }
        for name,doc in valid.items():
            self.file("deviceA/backup/"+name,encode(doc))
            self.file("deviceB/android/data/com.sample.app/"+name,encode({
                "version":"1","device":"普通设备","nested":doc,"token":"值","backupVersion":"app"}))
        # A valid prefix alone must not be sufficient when the descriptor extends beyond the first read.
        self.file("deviceC/backup.json",b" "*70000+encode(valid["backup.json"]))
        self.file("deviceD/backup.json",encode(valid["backup.json"])+b" "*70000+b"{}")
        self.file("deviceE/com.tencent.wechat/backup.json",encode({"event":"open","title":"普通记录"}))
        self.file("deviceF/default.hap",pack(("module.json5",module()),("backup.json",encode(valid["backup.json"]))))
        self.submit()
        descriptors = self.events("backup_info")
        self.assertEqual(len(descriptors),len(valid)+1)
        for event in descriptors:
            self.assertEqual((event["origin"],event["platform"]),("backup_descriptor","harmony"))
            row = self.record(event)
            expected = valid[self.ws.node(event["uri"])["name"]]
            self.assertEqual(row["raw_fields"],expected)
            self.assertEqual(row["fields"]["backup_version"],expected["backupVersion"])
            if "appIndex" in expected:
                self.assertEqual(row["fields"]["declared_instance"],0)
        ordinary = [r for r in MobileStore(self.ws).observations() if r["device"]=="deviceB"]
        self.assertEqual(len(ordinary),len(valid))
        self.assertTrue(all(r["platform"]=="android" and r["raw_fields"]["token"]=="值" for r in ordinary))
        item, = self.events("verified_read_event",device="deviceE")
        self.assertEqual(item["preview"],"普通记录")
        self.assertTrue(self.events("package_default",device="deviceF"))

    def test_descriptor_rejects_bad_shapes_duplicate_keys_and_over_budget(self):
        for name in ("backupinfo.json","backup.json"):
            for extra in ({},{"apiVersion":35},{"apiVersion":35,"osVersion":"15"}):
                raw = encode({"backupVersion":1,"device":{"model":"普通手机"},**extra})
                node = dict(relative=name,name=name,size=len(raw))
                self.assertIsNone(file_kind(node,classify_source(node),raw))
        for name in ("backup_info.json","backupinfo.json","backup.json"):
            for payload in (b'{"backupVersion":true,"ohosVersion":12}', b'{"backupVersion":"v","device":true}',
                            b'{"backupVersion":"v","bundleInfos":[{"bundleName":null}]}',
                            b'{"backupVersion":1,"device":{"model":"A","osVersion":"Android 15"},"apiVersion":35}',
                            b'{"backupVersion":1,"backupVersion":2,"ohosVersion":"5"}',
                            b'{"backupVersion":1,"ohosVersion":"5"',b'{"backupVersion":1,"apiVersion":false}',
                            b'{"backupVersion":1,"ohosVersion":"5"}'+b" "*META_BYTES,
                            b'{"backupVersion":1,"ohosVersion":"5","k":'+b"["*70+b"]"*70+b"}"):
                node = dict(relative=name,name=name,size=len(payload))
                self.assertIsNone(file_kind(node,classify_source(node),payload))

    def test_same_bytes_are_packaged_defaults_backup_and_user_events(self):
        data = encode({"article/09":{"action":"open","title":"同一文本","at":1704067200}})
        db = db_bytes("CREATE TABLE notes(note_no TEXT PRIMARY KEY,title,data);"
                      """INSERT INTO notes VALUES('020','便签','{"blocks":[{"content":"段落"}]}');""")
        self.file("deviceA/harmony/install.hap",pack(("module.json5",module()),("el2/base/kv.json",data),
                  ("el2/database/notes.rdb",db),
                  ("el1/preferences/x.xml",b'<preferences><boolean key="visible" value="true"/></preferences>')))
        self.file("deviceA/backup/el2/100/base/com.course.reader/kv/reader.json",data)
        self.file(app()+"kvstore/x",data)
        self.file(app()+"notes.changed",db)
        self.file(app(101)+"kv/reader.json",data)
        self.submit()
        copies = self.events("verified_read_event",platform="harmony")
        self.assertCountEqual([(r["origin"],r["user_space"]) for r in copies],[
            ("expanded_backup","ohos/100"),("app_directory","ohos/100"),("app_directory","ohos/101")])
        group, = self.events("verified_read_event",origin="app_directory",user_space="ohos/100")
        self.assertEqual(group["package"],"com.course.reader")
        self.assertEqual(group["utc"],"2024-01-01T00:00:00+00:00")
        defaults = self.events("package_default")
        self.assertEqual(len(defaults),2)
        event, = [r for r in defaults if self.record(r)["fields"]["declared_action"]=="open"]
        self.assertEqual(event["evidence_state"],"PACKAGED_DEFAULT")
        self.assertEqual((event["sec"],event["device"],event["user_space"]),(None,"deviceA","unknown"))
        self.assertFalse(self.record(event)["fields"]["explicit_read"])
        self.assertEqual(self.details(event,"source")[0]["sha256"],hashlib.sha256(data).hexdigest())
        self.assertEqual(len(self.events("package_preference")),1)
        note, = self.events("note")
        self.assertEqual(self.record(note)["fields"]["value"]["blocks"][0]["content"],"段落")
        self.assertEqual(note["locator"]["key"],{"note_no":"020"})
        self.assertEqual(note["origin"],"app_directory")
        manifest, = self.events("module")
        self.assertEqual(self.record(manifest)["fields"]["versionName"],"2.0")
        self.assertEqual(self.submit()["cached"],5)

    def test_v11_typed_action_counts_order_and_conflicting_preload(self):
        self.file(app()+"kvstore/folder.data",encode({
            "article/a/read":{"action":"read","title":"早","at":1704067200},
            "article/a/next":{"event":"opened","title":"晚","at":1704067201},
            "article/a/download":{"event":"download","title":"文件","at":1704067240},
            "article/a/cache":{"action":"open","title":"缓存冲突","at":1704067260},
            "article/a/preload":{"title":"预载","at":1704067270},
            "article/b":{"title":"只存键"},
            "row/4":{"article_id":"004","action":"open","timestamp_ns":"1704067201000000001","title":"新"},
            "row/5":{"article_id":4,"action":"open","timestamp_ms":1704067200123,"title":"午"},
            "unknown":{"event":"read","title":"没有键"},
        }))
        self.file(app()+"kvstore/history.jsonl",b'{"event":"preload","article_id":"b"}\n{bad}\n'
                  b'{"action":"download","article_id":"a","at":1704067290}\n')
        self.submit()
        reads = self.events("verified_read_event",descending=True)
        self.assertEqual([r["preview"] for r in reads],["新","晚","午","早","没有键"])
        self.assertEqual(reads[0]["nano"],1)
        summary = {r["event"]:r for r in self.rows("activity.groups",origin="app_directory")}
        self.assertEqual([(summary[k]["records"],summary[k]["keyed"],summary[k]["resources"]) for k in
                          ("verified_read_event","download_event","cache_only","preload_cache")],
                         [(5,4,3),(2,2,1),(1,1,1),(2,2,2)])
        cache, = self.events("cache_only")
        self.assertEqual(cache["status"],"partial")
        self.assertFalse(self.record(cache)["fields"]["explicit_read"])
        self.assertTrue(self.details(cache,"unknowns"))
        err, = self.events("harmony_unparsed")
        self.assertEqual(err["locator"]["line"],2)
        self.assertEqual(self.events("download_event")[-1]["locator"]["line"],3)

    def test_renamed_bundle_nested_install_package_and_late_module(self):
        late = pack(*[(f"d/{i}.txt",b"ok") for i in range(261)],("module.json5",module("last")),
                    ("el1/base/kv.json",encode({"event":"open","title":"初始","at":1704067200})))
        self.file("deviceA/harmony/bundle.app",pack(("pack.info",b'{"summary":{"app":{"bundleName":"com.course.reader"}}}'),
                                                     ("base.hap",late),("additional.hap",pack(("module.json5",module("aux"))))))
        self.file("deviceA/alternate.odd",pack(("module.json5",module("renamed")),("data/k.json",b'{"action":"open"}')))
        self.submit()
        descriptors = self.events("module",origin="package")
        self.assertEqual(len(descriptors),4)
        self.assertEqual({self.record(e)["fields"].get("name") for e in descriptors},{"last","aux","renamed",None})
        self.assertEqual(len(self.events("package_default")),2)
        self.assertEqual(len(self.events("verified_read_event")),0)
        default, = self.events("package_default",text="初始")
        member = self.ws.node(default["uri"])
        self.assertEqual(self.ws.node(member["source"])["name"],"base.hap")
        self.assertEqual(member["relative"],"el1/base/kv.json")
        self.assertEqual(json.loads(self.ws.resolve(default["uri"]).read_bytes())["event"],"open")

    def test_descriptor_unknown_storage_invalid_nested_json_and_bad_preferences(self):
        self.file("deviceA/backup/renamed",encode({"backupVersion":"003.27","device":{"model":"课件",
                  "osVersion":"5.0.1-test","buildNumber":"A-7"},"apiVersion":15}))
        self.file(app()+"storage.rdb",b"unknown-version\0\xff\x80")
        self.file(app()+"preferences/settings",'<preferences><long key="n">-5</long>'
                  '<boolean key="bad">maybe</boolean><string key="bad">true</string></preferences>')
        self.file(app()+"preferences/broken.xml",'<preferences><unknown>')
        self.database(app()+"database/source.rdb","""
            CREATE TABLE kv(key TEXT,value BLOB);
            INSERT INTO kv VALUES('bad',x'ff00'),('broken','{"content":'),('ok','{"title":"小课","event":"download"}');
            CREATE TABLE notes(note_no); INSERT INTO notes VALUES(7);""")
        self.submit()
        desc, = self.events("backup_info")
        fields = self.record(desc)["fields"]
        self.assertEqual([fields[k] for k in ("backup_version","os_version","api_version","build")],
                         ["003.27","5.0.1-test",15,"A-7"])
        self.assertEqual(len(self.events("harmony_unparsed")),2)
        a,b,c = self.events("preference")
        self.assertEqual([self.record(e)["fields"]["value"] for e in (a,b,c)],[-5,"maybe","true"])
        self.assertEqual(b["status"],"partial")
        self.assertEqual([x["status"] for x in self.events("kv_record")],["partial","partial"])
        self.assertEqual(self.events("note")[0]["status"],"partial")
        ok, = self.events("download_event")
        self.assertEqual(ok["preview"],"小课")
        self.assertEqual(self.record(ok)["fields"]["embedded"],"json")

    def test_distributed_sqlite_preserves_binary_keys_and_unknown_flag_without_inferred_activity(self):
        data = encode({"title":"阅读表","action":"read","at":1704067200})
        self.database(app()+"kvstore/no_extension",f"""
            CREATE TABLE sync_data(key BLOB,value BLOB,timestamp,w_timestamp,flag,device,ori_device,hash_key);
            INSERT INTO sync_data VALUES(x'61727469636c652f303031',x'{data.hex()}',9007199254740993,7,0,'d-1','d-0',x'00ff'),
                (x'ff',x'{data.hex()}',9007199254740994,9,77,'d-2',NULL,x'01');
            CREATE TABLE meta_data(key,value);
            INSERT INTO meta_data VALUES('article/1',x'{data.hex()}');""")
        self.submit()
        record, = self.events("verified_read_event")
        row = self.record(record)
        self.assertEqual(record["kind"],"distributed_sqlite")
        self.assertEqual(row["raw_fields"]["value"]["hex"],data.hex())
        self.assertEqual(row["fields"]["key"],"article/001")
        self.assertEqual(row["fields"]["storage_timestamp"],9007199254740993)
        self.assertEqual(row["fields"]["resource_id"],"001")
        self.assertEqual(len(self.events("storage_metadata")),1)
        marked, = self.events("storage_flagged")
        self.assertIsNone(marked["sec"])
        self.assertEqual(self.record(marked)["raw_fields"]["key"]["hex"],"ff")
        self.assertEqual(self.record(marked)["fields"]["record_flag"],77)

    def test_partial_map_keeps_duplicates_before_invalid_tail_and_original_coordinates(self):
        self.file(app()+"kvstore/book.data",'{"a":{"title":"一"},"a":{"title":"二"},"c" : ')
        self.submit()
        rows = self.events("kv_record")
        self.assertEqual([x["preview"] for x in rows],["一","二"])
        for n,x in enumerate(rows):
            self.assertEqual(x["locator"]["member_ordinal"],n)
            lo,hi = x["locator"]["char_range"]
            text = self.ws.resolve(x["uri"]).read_text()[lo:hi]
            self.assertEqual(json.loads(text),self.record(x)["raw_fields"]["value"])
        self.assertEqual(len(self.events("harmony_unparsed")),1)

    def test_large_map_streams_beyond_report_record_limit_and_reopens(self):
        count = 20003
        source = "{" + ",".join(f'"article/{i}":{{"title":"章节 {i}","pad":"{"q"*180}"}}' for i in range(count))+"}"
        self.assertGreater(len(source.encode()),4*1024**2)
        self.file(app()+"kvstore/volume.data",source)
        self.submit()
        group, = self.rows("activity.groups",origin="app_directory")
        self.assertEqual((group["records"],group["resources"]),(count,count))
        last, = self.events("kv_record",text="章节 20002")
        lo,hi = last["locator"]["char_range"]
        self.assertEqual(json.loads(source[lo:hi])["title"],last["preview"])
        self.assertEqual(last["locator"]["member_ordinal"],count-1)
        self.s.close()
        self.open()
        self.assertEqual(self.events("kv_record",text="章节 20002"),[last])
        self.assertEqual(self.submit()["cached"],1)
