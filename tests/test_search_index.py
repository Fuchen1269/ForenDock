"""S5, including sparse and dense matches, duplicate identities, and all RPC pages."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from forendock.mobile import lookup
from forendock.mobile.observations import observation
from forendock.protocol import encode
from forendock.service import Service


class IndexedSearch(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.svc = Service(self.root/"case")
        self.addCleanup(self.svc.close)
        self.store = self.svc.mobile.store

    def publish(self, label, entries, role="vendor_report", **detail):
        path = self.root/label
        path.write_text(label)
        node = self.svc.ws.register(path)
        self.store.publish_run(node,entries,context=dict(source_role=role,device="A",user_space="main",account_id="u"),
                               **detail)
        return node["uri"]

    @staticmethod
    def row(obs, mid, body, **opts):
        fields = dict(msg_id=mid, chat_id="009", body_text=body, namespace="device",
                      sent_ts="1700000000.000000001")
        fields.update(opts)
        return observation(str(obs), "wechat", {"line":1}, {"文本":body}, **fields)

    def compare(self, **filters):
        cursor = 0
        while cursor is not None:
            args = dict(filters, cursor=cursor)
            indexed = self.svc.call("mobile.messages", args)
            with patch.object(lookup,"candidates",return_value=None), patch.object(lookup,"prefix",return_value=None):
                complete = self.svc.call("mobile.messages", args)
            self.assertEqual(indexed, complete, (filters, cursor))
            self.assertLessEqual(len(encode(indexed["data"])), 4000)
            cursor = indexed["data"]["next"]

    def decide(self, target, action, **kwargs):
        self.svc.call("mobile.decide", dict(target_id=target,action=action,reason="S5 合成复核",
                                             expected_version=self.store.version(),**kwargs))

    def test_sparse_equivalence_across_mapping_and_revoke(self):
        sha = "04"*32
        first = self.publish("a", [self.row("a", "0007", '罕见词\\X"甲'),
                                   self.row("b","2","另一个",sent_ts=1700000001)],
                             attachments=[dict(obs_index=0,path="照相文件/封面.jpg",sha256=sha)],
                             field_values=[dict(obs_index=0,field="补录说明",value="甲方项目035")])
        second = self.publish("b",[self.row("c",None,"罕见值"+"🌱"*1800, namespace="other")])
        for stage in range(3):
            if stage==1:
                self.decide(first,"confirm_mapping",mapping=dict(canonical_namespace="linked"))
                self.decide("c","confirm_mapping",source_uri=second,mapping=dict(canonical_namespace="linked",msg_id="0007"))
            elif stage==2:
                self.decide("c","revert")
                self.decide(first,"revert")
            for params in [dict(msg_id="0007"),dict(msg_id="07"),dict(text="罕见"),dict(text="罕见词"),
                           dict(text="另一个"),dict(text='\\x"'),dict(text="035"),dict(text="补录说明"),
                           dict(text="罕见值"),dict(text="raw_fields.文本"),dict(text="封面.jpg"),dict(text="attachment"),
                           dict(since="1700000000.000000001",until="1700000000.000000001"),
                           dict(attachment_sha256=sha),{},dict(text=sha),dict(text="🌱🌱🌱")]:
                self.compare(**params)
            self.assertIsNotNone(lookup.candidates(self.svc.ws.db,msg_id="0007",start=None,end=None,text=""))
            self.assertEqual(self.svc.ws.db.execute("SELECT count(*) FROM mobile_alias").fetchone()[0],int(stage==1))

    def test_all_pages_deferred_edits_and_weak_matches(self):
        base = [self.row(i,str(i),"公共文本"+str(i),edit_ts=1700000001 if i%11==0 else None)
                for i in range(69)]
        a = self.publish("a",[self.row("zero",None,"公共文本"+"长"*1500),*base],role="raw_db")
        b = self.publish("b",[self.row("s"+str(i),str(i),"公共文本副本"+str(i),
                                         edit_ts=1700000003 if i%11==0 else None) for i in range(69)])
        self.decide(a,"confirm_mapping",mapping=dict(canonical_namespace="scope"))
        self.decide(b,"confirm_mapping",mapping=dict(canonical_namespace="scope"))
        for q in ({},dict(text="公共"),dict(text="公共文本"),dict(text="文"),dict(view="raw_only"),
                  dict(view="report_only"),dict(since="1699999999")):
            self.compare(**q)

    def test_ambiguous_direct_mapping_uses_all_owners(self):
        self.publish("a",[self.row("a","7","稀有键",namespace="A")])
        source = self.publish("b",[self.row("b","7","另一端",namespace="B")])
        self.publish("c",[self.row("c","8","干扰项",namespace="A",user_space="clone")])
        self.decide(source,"confirm_mapping",value="A")
        self.compare(msg_id="7")
        self.compare(text="稀有键")
        self.compare(text="另一端")

    def test_seek_cached_deep_ranges_restart_and_version_guard(self):
        from forendock.mobile import reconcile
        from forendock.protocol import Fault
        base = [self.row("a"+str(i),str(i),"近邻"+str(i)) for i in range(800)]
        base[334]["body_text"] = "文"*19000
        source = self.publish("large",base)
        version = self.store.version()
        offsets = [778,245,334,382,800,622,55,0,2,124,520]
        expected = {}
        with patch.object(lookup,"candidates",return_value=None), patch.object(lookup,"prefix",return_value=None):
            for pos in offsets:
                expected[pos] = self.svc.call("mobile.messages",dict(cursor=pos))
        for pos in offsets:
            self.assertEqual(self.svc.call("mobile.messages",dict(cursor=pos,expected_version=version)),expected[pos])
        with patch.object(reconcile,"_Evidence",side_effect=AssertionError("replayed a hot window")):
            for pos in reversed(offsets):
                hit = self.svc.call("mobile.messages",dict(cursor=pos))
                self.assertEqual(hit,expected[pos])
                hit["data"]["items"].clear()
        self.assertEqual(self.svc.call("mobile.messages",dict(cursor=334)),expected[334])
        self.decide(source,"confirm_mapping",mapping=dict(canonical_namespace="scope"))
        with self.assertRaises(Fault):
            self.svc.call("mobile.messages",dict(cursor=778,expected_version=version))
        self.decide(source,"revert")
        self.svc.close()
        self.svc = Service(self.root/"case")
        self.addCleanup(self.svc.close)
        actual = self.svc.call("mobile.messages",dict(cursor=778))
        self.assertGreater(actual["data"]["state_version"],version)
        self.assertEqual(actual["data"]["items"],expected[778]["data"]["items"])

    def test_hash_candidates_include_other_occurrences_and_isolate_versions(self):
        sha = "F0"*32
        first = self.publish("src",[self.row("p","7","甲")],role="raw_db",
                             attachments=[dict(obs_index=0,path="file",sha256=sha)])
        other = self.publish("second",[self.row("s","7","乙"),self.row("t","8","干扰")])
        for source in (first,other):
            self.decide(source,"confirm_mapping",mapping=dict(canonical_namespace="scope"))
        self.compare(attachment_sha256=sha.lower())
        hits = lookup.candidates(self.svc.ws.db,msg_id=None,start=None,end=None,text="",attachment_sha256=sha)
        self.assertEqual(len(hits),2)
        self.assertEqual(lookup.candidates(self.svc.ws.db,msg_id=None,start=None,end=None,text="",
                                           attachment_sha256="ee"*32),[])
        self.compare(attachment_sha256=sha,text="乙")
        self.decide(other,"revert")
        self.compare(attachment_sha256=sha,text="乙")

    def test_eviction_mid_piece_weak_edit_and_source_filter(self):
        from forendock.mobile import message_pages
        self.publish("skip",[self.row("n","42","无关")],role="raw_db")
        for n in range(3):
            rows=[self.row(f"r{n}-{i}",str(i),"可见"+("字"*3500 if i==25 else "")+str(n),
                           edit_ts=1700001000+n if i%7==0 else None) for i in range(132)]
            rows.insert(5,self.row("weak"+str(n),None,"可见单列"+str(n)))
            self.publish("src"+str(n),rows)
        with (patch.object(message_pages,"MAX_BYTES",8000), patch.object(message_pages,"MAX_WINDOWS",1),
              patch.object(message_pages,"MAX_POSITIONS",3), patch.object(message_pages,"MAX_QUERIES",1)):
            for text in ("","可","可见","见单",""):
                for offset in (156,0,8,24,156,310,26,140):
                    params=dict(view="report_only",text=text,cursor=offset)
                    actual=self.svc.call("mobile.messages",params)
                    with patch.object(lookup,"candidates",return_value=None), patch.object(lookup,"prefix",return_value=None):
                        self.assertEqual(actual,self.svc.call("mobile.messages",params),(text,offset))
                    cache=self.svc.mobile.message_pages
                    self.assertLessEqual(cache.bytes,8000)
                    self.assertLessEqual(len(cache.windows),1)
                    self.assertLessEqual(len(cache.plans),1)

    def test_source_loss_retires_cached_page(self):
        from forendock.protocol import Fault
        self.publish("primary",[self.row("p"+str(i),str(i),"快照") for i in range(151)])
        hit = self.svc.call("mobile.messages",dict(cursor=50))["data"]
        self.assertTrue(hit["items"])
        (self.root/"primary").write_text("changed after ingestion")
        with self.assertRaises(Fault):
            self.svc.call("mobile.messages",dict(cursor=50,expected_version=hit["state_version"]))
        self.assertEqual(self.svc.call("mobile.messages",dict(cursor=50))["data"]["items"],[])
        self.assertEqual(self.svc.mobile.message_pages.bytes,0)

    def test_trigram_intersection_is_only_a_candidate_and_can_rebuild(self):
        from forendock.mobile.store import MobileStore
        if not self.store.fts:
            self.skipTest("SQLite build lacks trigram")
        schema = self.svc.ws.db.execute("SELECT sql FROM sqlite_schema WHERE name='mobile_obs_fts'").fetchone()[0]
        self.assertIn("detail=none",schema)
        value = '线索🧭Straße\x00"Q"\\DELTA\r\nABCD'+"对照"*230
        self.publish("input",[self.row("a","1",value),
                              self.row("b","2","ABC…BCD 线索🧭 另一个")])
        for term in ("strasse","ABC","ABCD","BCＤ",'"Q"\\DELTA',"\x00\"Q", "🧭str", "对照"*230, "Q\"\\DELTA\r\n"):
            indexed = self.store.observations(query=term)
            self.store.fts = False
            try:
                self.assertEqual(indexed,self.store.observations(query=term))
            finally:
                self.store.fts = True
            self.compare(text=term)
        self.assertEqual([r["obs_id"] for r in self.store.observations(query="ABCD")],["a"])
        self.store.fts = False
        self.publish("new",[self.row("c","3","新增核对值")])
        reopened = MobileStore(self.svc.ws)
        self.assertTrue(reopened.fts)
        self.assertEqual([r["obs_id"] for r in reopened.observations(query="新增核对值")],["c"])
        self.assertEqual([r["obs_id"] for r in reopened.observations(query="ABCD")],["a"])

    def test_folded_text_projection_and_legacy_full_index(self):
        from forendock.workspace import CaseWorkspace
        columns = {r[1]:r[6] for r in self.store.db.execute("PRAGMA table_xinfo(mobile_observations)")}
        self.assertEqual(columns["search"],2)
        self.publish("new-case",[self.row("normal","1","中文与 ORIGINAL"),
                                 self.row("folded","2","原值 Straße Σς")])
        data = list(self.store.db.execute("SELECT body,search,search_override FROM mobile_observations ORDER BY rowid"))
        self.assertIsNone(data[0][2])
        self.assertEqual(data[1][2],data[1][1])
        self.assertEqual([body.casefold() for body,_,_ in data],[actual for _,actual,_ in data])
        self.assertEqual([r["obs_id"] for r in self.store.observations(query="strasse")],["folded"])
        self.assertEqual([r["obs_id"] for r in self.store.observations(query="original")],["normal"])
        # Create a previous-release schema from scratch, without changing any user's case.
        ws = CaseWorkspace(self.root/"old-case")
        self.addCleanup(ws.close)
        ws.db.execute("""CREATE TABLE mobile_observations(run_id TEXT NOT NULL,obs_id TEXT NOT NULL,
            ordinal INTEGER NOT NULL,body TEXT NOT NULL,search TEXT NOT NULL,
            UNIQUE(run_id,obs_id), UNIQUE(run_id,ordinal))""")
        if self.store.fts:
            ws.db.execute("""CREATE VIRTUAL TABLE mobile_obs_fts USING
                         fts5(search,content='mobile_observations',tokenize='trigram')""")
        from forendock.mobile.store import MobileStore
        old = MobileStore(ws)
        old.publish_run(ws.register(self.root/"new-case"),[self.row("legacy","1","甲🧭 Straße N001")])
        self.assertEqual(old.observations(query="甲🧭 strasse")[0]["obs_id"],"legacy")
        self.assertEqual([r[1] for r in ws.db.execute("PRAGMA table_xinfo(mobile_observations)")],
                         ["run_id","obs_id","ordinal","body","search"])

    def test_numeric_false_positives_reuse_only_after_source_and_version_check(self):
        from forendock.mobile import reconcile
        from forendock.protocol import Fault

        rows=[self.row(f"a{i}",str(i),f"000-{i}-001-01-") for i in range(95)]
        rows[19]=self.row("right","19","记录 00000001-种子")
        src=self.publish("numbers",rows)
        query=dict(text="00000001-")
        version=self.store.version()
        expected=self.svc.call("mobile.messages",query)
        self.assertEqual([m["msg_id"] for m in expected["data"]["items"]],["19"])
        with (patch.object(lookup,"candidates",side_effect=AssertionError("rebuilt hot candidate list")),
              patch.object(reconcile,"_Evidence",side_effect=AssertionError("rebuilt hot projection"))):
            again=self.svc.call("mobile.messages",dict(query,expected_version=version))
            self.assertEqual(expected,again)
            again["data"]["items"].clear()
            self.assertEqual(self.svc.call("mobile.messages",query),expected)
        self.decide(src,"confirm_mapping",mapping=dict(canonical_namespace="counter"))
        with self.assertRaises(Fault):
            self.svc.call("mobile.messages",dict(query,expected_version=version))
        self.compare(**query)
        self.decide(src,"revert")
        self.compare(**query)
        (self.root/"numbers").write_text("外部改动")
        self.assertFalse(self.svc.call("mobile.messages",query)["data"]["items"])

    def test_reference_scan_does_not_seed_optimized_plan(self):
        from scripts.verify_search import reference
        self.publish("independent",[self.row(str(i), str(i),"内容") for i in range(20)])
        params = dict(msg_id="3")
        truth = reference(self.svc,params)
        with patch.object(lookup,"candidates",wraps=lookup.candidates) as choose:
            self.assertEqual(self.svc.call("mobile.messages",params)["data"],truth(0))
            choose.assert_called_once()
            self.assertEqual(self.svc.call("mobile.messages",params)["data"],truth(0))
            choose.assert_called_once()

    def test_seek_after_point_queries_with_history_and_without_window_bodies(self):
        from forendock.mobile import message_pages,reconcile
        data=[self.row(str(i),str(i),"普通记录"+str(i)) for i in range(1300)]
        data[125]=self.row("125","125","早前版本",version_tag="v1",source_kind="wal_history")
        self.publish("reports",data)
        with (patch.object(message_pages,"MAX_WINDOWS",0),patch.object(message_pages,"MAX_KEYS",5000)):
            for history in (False,True):
                params=dict(cursor=1220,include_history=history)
                original=self.svc.call("mobile.messages",params)
                for i in range(35):
                    self.svc.call("mobile.messages",dict(msg_id=str(i),include_history=history))
                cache=self.svc.mobile.message_pages
                self.assertFalse(cache.windows)
                with patch.object(reconcile,"_Evidence",wraps=reconcile._Evidence) as reads:
                    self.assertEqual(self.svc.call("mobile.messages",params),original)
                    self.assertEqual(reads.call_count,1)
                    self.assertLessEqual(len(reads.call_args.kwargs["focus"]),512)
                with patch.object(lookup,"prefix",return_value=None):
                    self.assertEqual(self.svc.call("mobile.messages",params),original)
