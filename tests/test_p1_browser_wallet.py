"""Synthetic browser profiles, public-chain observations and protected-field metadata."""
import json
import sqlite3
from contextlib import closing
from unittest.mock import patch

from forendock.native import desktop_browser
from forendock.protocol import Fault, encode
from forendock.timeline import Timeline
from tests.kv_cases import batch, log, sst
from tests.test_host_server_p0 import CaseTests

WEBKIT = 13348540800000000
UNIX_US = 1704067200000000
EXT = "nkbihfbeogaeaoehlefnkodbefgpgknn"
DIR = "Chrome/Default/Local Extension Settings/"+EXT+"/"
ADDRESS = "0x"+"aB"*20
OTHER = "0x"+"12"*20
TX = "0x"+"03"*32


class ChromiumTests(CaseTests):
    def test_visit_download_chain_and_timeline_microseconds(self):
        sha = bytes(range(32)).hex()
        self.db("Microsoft/Edge/User Data/Default/History", f"""
            CREATE TABLE URLs(ID INTEGER PRIMARY KEY, url TEXT, title TEXT, visit_count, typed_count);
            INSERT INTO URLs VALUES(400,'https://example.invalid/商品','商品页',9,2);
            CREATE TABLE visits(id INTEGER PRIMARY KEY,url,visit_time,from_visit,transition);
            INSERT INTO visits VALUES(501,400,{WEBKIT+123457},33,805306369);
            CREATE TABLE downloads(id INTEGER PRIMARY KEY,target_path,current_path,received_bytes,
                total_bytes,hash BLOB,danger_type,state,start_time,end_time);
            INSERT INTO downloads VALUES(55,'D:\\样本.bin','D:\\样本.part',17,20,X'{sha}',6,1,
                {WEBKIT+123456},{WEBKIT+999999});
            CREATE TABLE downloads_url_chains(id,chain_index,url);
            INSERT INTO downloads_url_chains VALUES(55,1,'https://cdn.invalid/终点'),
                (56,0,'https://other.invalid/'),(55,0,'https://example.invalid/来源');
        """)
        self.ingest()
        self.assertFalse(self.facts("browser_partial"))
        visit, = self.values("browser_visit")
        self.assertEqual((visit["browser"], visit["url_table"], visit["title"]), ("Edge", "URLs", "商品页"))
        self.assertEqual((visit["visit_count"], visit["from_visit"], visit["transition"]), (9, 33, 805306369))
        self.assertEqual((visit["url"], visit["url_line"]), ("https://example.invalid/商品", 1))
        self.assertEqual(visit["visit_time"], WEBKIT+123457)
        self.assertEqual(visit["visit_ticks"], str(WEBKIT+123457))
        self.assertEqual(visit["visit_utc"], "2024-01-01T00:00:00.123457Z")
        item, = self.values("browser_download")
        self.assertEqual(item["url_chain"], ["https://example.invalid/来源", "https://cdn.invalid/终点"])
        self.assertEqual([c["line"] for c in item["chain_rows"]], [3, 1])
        self.assertEqual(item["target_path"], r"D:\样本.bin")
        self.assertEqual((item["received_bytes"], item["total_bytes"], item["sha256"], item["danger_type"]),
                         (17, 20, sha, 6))
        events = self.pages("analysis.timeline", track="computer")
        self.assertEqual([r["data"]["epoch"] for r in events],
                         ["1704067200.123456", "1704067200.123457", "1704067200.999999"])
        self.assertEqual(events[0]["id"], events[2]["id"])
        self.assertEqual(events[1]["data"]["local"], "2024-01-01T08:00:00.123457+08:00")
        self.assertEqual(events[1]["line"], 1)
        self.assertEqual(self.detail(events[1]["id"])["data"], visit)
        self.assertEqual(self.pages("analysis.timeline", since="1704067200.123456999",
                                   until="1704067200.123457001"), [events[1]])
        ws = self.service.ws
        ws.put("schema", "timeline", 5)
        ws.db.execute("DELETE FROM clock_events")
        Timeline(ws, self.service.settings)
        self.assertEqual(self.pages("analysis.timeline", track="computer"), events)

    def test_protected_field_headers_and_zero_times(self):
        path = self.db("Brave-Browser/Default/Login Data", """
            CREATE TABLE logins(id INTEGER PRIMARY KEY,origin_url,action_url,username_value,password_value BLOB,
                date_created,date_last_used,times_used);
        """)
        signature = bytes.fromhex("01000000d08c9ddf0115d1118c7a00c04fc297eb")
        samples = [b"v10demo", b"v11demo", b"v20demo", signature+bytes(3), b"unknown-header", b"", None]
        with closing(sqlite3.connect(path)) as db, db:
            for i, data in enumerate(samples):
                db.execute("INSERT INTO logins VALUES (?,?,?,?,?,?,?,?)",
                           (i+1, "https://example.invalid", "https://example.invalid/submit", "教学账号",
                            data, WEBKIT+1 if not i else 0, WEBKIT+2 if not i else 0, 1))
        self.ingest()
        rows = self.values("browser_login")
        self.assertEqual([r["password_value"]["format"] for r in rows],
                         ["v10", "v11", "v20", "DPAPI", "unknown", "empty", "null"])
        self.assertEqual([r["password_value"]["byte_length"] for r in rows], [7, 7, 7, 23, 14, 0, None])
        self.assertNotIn(samples[0].hex(), json.dumps(rows))
        self.assertEqual((rows[0]["username_value"], rows[0]["browser"]), ("教学账号", "Brave"))
        self.assertEqual(rows[0]["action_url"], "https://example.invalid/submit")
        self.assertEqual([e["data"]["epoch"] for e in self.pages("analysis.timeline")],
                         ["1704067200.000001", "1704067200.000002"])

    def test_bookmarks_pointer_folders_and_long_paged_text(self):
        name = "中文书签"*1600
        leaf = dict(type="url", url="https://example.invalid/长书签", name=name, date_added=str(WEBKIT+5))
        doc = {"roots": {"a/b~": {"name": "收藏夹", "type": "folder", "children": [
            {"type": "folder", "name": "竞赛", "children": [leaf]}]}}}
        self.write("Google/Chrome/Default/Bookmarks", encode(doc))
        self.ingest()
        hit, = self.pages("analysis.search", kind="browser_bookmark")
        self.assertTrue(hit["data"]["detail_paged"])
        data = self.detail(hit["id"])["data"]
        self.assertEqual((data["name"], data["browser"]), (name, "Chrome"))
        self.assertEqual(data["folder_path"], ["收藏夹", "竞赛"])
        self.assertEqual(data["json_pointer"], "/roots/a~1b~0/children/0/children/0")
        stamp, = self.pages("analysis.timeline")
        self.assertEqual((stamp["id"], stamp["data"]["epoch"]), (hit["id"], "1704067200.000005"))

    def test_malformed_sqlite_storage_classes_keep_the_adjacent_row(self):
        self.db("Login Data", f"""
            CREATE TABLE Logins(Origin_URL, username_value, PASSWORD_VALUE, Date_Created);
            INSERT INTO Logins VALUES('https://example.invalid', 1e999, X'763131', 'bad'),
                                     (CAST(X'feff' AS TEXT), '合成', X'', {WEBKIT});
        """)
        self.ingest()
        first, second = self.values("browser_login")
        self.assertEqual(first["username_value"], {"real": "inf"})
        self.assertEqual(second["origin_url"], {"text_hex": "feff", "encoding": "invalid_utf8"})
        self.assertEqual(first["password_value"]["format"], "v11")
        event, = self.pages("analysis.timeline", track="computer")
        self.assertEqual(event["line"], 2)

    def test_duplicate_url_id_chain_gap_view_and_android_exclusion(self):
        self.db("Default/History", f"""
            CREATE TABLE urls(id,url,title); INSERT INTO urls VALUES(1,'x','a'),(1,'y','b');
            CREATE TABLE visits(id,url,visit_time); INSERT INTO visits VALUES(2,1,{WEBKIT});
            CREATE TABLE downloads(id,start_time,hash); INSERT INTO downloads VALUES(2,0,X'ff');
            CREATE TABLE downloads_url_chains(id,chain_index,url);
            INSERT INTO downloads_url_chains VALUES(2,1,'https://example.invalid');
        """)
        self.db("other/History", "CREATE VIEW visits AS SELECT 1 AS url, 1 AS visit_time;")
        self.db("android/com.android.chrome/History", "CREATE TABLE visits(url,visit_time);"
                "INSERT INTO visits VALUES(1,13348540800000000);")
        self.ingest()
        visit, = self.values("browser_visit")
        self.assertFalse(visit["linked"])
        self.assertNotIn("title", visit)
        item, = self.values("browser_download")
        self.assertFalse(item["chain_complete"])
        self.assertNotIn("source_url", item)
        self.assertNotIn("sha256", item)
        self.assertTrue(self.values("browser_partial"))

    def test_wal_only_change_replaces_visit_and_invalidates_old_id(self):
        writer = self.source.parent/"writer.sqlite"
        with closing(sqlite3.connect(writer)) as db:
            db.executescript(f"""
                CREATE TABLE urls(id INTEGER PRIMARY KEY, url, title);
                CREATE TABLE visits(id INTEGER PRIMARY KEY, url, visit_time);
                PRAGMA journal_mode=WAL;
                PRAGMA wal_autocheckpoint=0;
                INSERT INTO urls VALUES(2,'https://example.invalid','旧页');
                INSERT INTO visits VALUES(3,2,{WEBKIT+3});
            """)
            wal = writer.with_name(writer.name+"-wal")
            self.write("Default/History", writer.read_bytes())
            self.write("Default/History-wal", wal.read_bytes())
            self.ingest()
            old, = self.values("browser_visit")
            first, = self.pages("analysis.timeline", track="computer")
            self.assertEqual(old["title"], "旧页")
            db.executescript(f"UPDATE urls SET title='新页'; UPDATE visits SET visit_time={WEBKIT+7};")
            self.write("Default/History-wal", wal.read_bytes())
            self.ingest()
            new, = self.values("browser_visit")
            self.assertGreater(new["wal_snapshot"]["commit_index"], old["wal_snapshot"]["commit_index"])
            self.assertEqual(new["title"], "新页")
            latest, = self.pages("analysis.timeline", track="computer")
            self.assertEqual(latest["data"]["epoch"], "1704067200.000007")
            self.assertNotEqual(first["id"], latest["id"])
            with self.assertRaises(Fault):
                self.detail(first["id"])

    def test_truncated_place_index_cannot_prove_a_unique_link(self):
        self.db("History", f"""
            CREATE TABLE urls(id,url,title); INSERT INTO urls VALUES(1,'one','甲'),(2,'two','乙'),(1,'three','丙');
            CREATE TABLE visits(url,visit_time); INSERT INTO visits VALUES(1,{WEBKIT});
        """)
        with patch.object(desktop_browser, "TABLE_LIMIT", 2):
            self.ingest()
        visit, = self.values("browser_visit")
        self.assertFalse(visit["linked"])
        self.assertEqual([r["title"] for r in self.values("browser_url")], ["甲", "乙"])
        self.assertIn(3, [i.get("next_line") for i in self.values("browser_partial")[0]["issues"]])
        self.assertEqual(len(self.pages("analysis.timeline")), 1)

    def test_narrow_id_pass_recovers_only_proven_unique_prefix_links(self):
        self.db("History", f"""
            CREATE TABLE urls(id,url); INSERT INTO urls VALUES
                (1,'first'),(2,'second'),(3,'outside'),(2,'also second');
            CREATE TABLE visits(url,visit_time); INSERT INTO visits VALUES
                (1,{WEBKIT}),(2,{WEBKIT+1}),(3,{WEBKIT+2});
        """)
        with patch.object(desktop_browser, "TABLE_LIMIT", 2):
            self.ingest()
        first, second, third = self.values("browser_visit")
        self.assertEqual((first["linked"], first["url"], first["url_line"]), (True, "first", 1))
        self.assertFalse(second["linked"] or third["linked"])
        self.assertEqual([r["url"] for r in self.values("browser_url")], ["second"])
        self.assertTrue(self.values("browser_partial"))

    def test_truncated_identifier_pass_cannot_claim_uniqueness(self):
        self.db("places.sqlite", f"""
            CREATE TABLE moz_places(id,url);
            INSERT INTO moz_places VALUES(1,'one'),(2,'two'),(3,'three'),(4,'four');
            CREATE TABLE moz_historyvisits(place_id,visit_date);
            INSERT INTO moz_historyvisits VALUES(1,{UNIX_US});
        """)
        with patch.object(desktop_browser, "TABLE_LIMIT", 2), patch.object(desktop_browser, "ID_LIMIT", 3):
            self.ingest()
        visit, = self.values("browser_visit")
        self.assertFalse(visit["linked"])
        self.assertNotIn("url", visit)
        reasons = self.values("browser_partial")[0]["issues"]
        self.assertEqual([issue["next_line"] for issue in reasons if "next_line" in issue], [3, 4])

    def test_malformed_chain_element_disqualifies_just_its_download(self):
        self.db("History", """
            CREATE TABLE downloads(id,start_time); INSERT INTO downloads VALUES(1,0),(2,0),(3,0);
            CREATE TABLE downloads_url_chains(id,chain_index,url);
            INSERT INTO downloads_url_chains VALUES
                (1,0,'https://one.invalid/start'),(1,-1,'https://one.invalid/unknown'),
                (2,0,'https://two.invalid/start'),(3,0,NULL);
        """)
        self.ingest()
        first, second, third = self.values("browser_download")
        for row in (first, third):
            self.assertFalse(row["chain_complete"])
            self.assertNotIn("source_url", row)
        self.assertEqual({r["line"] for r in first["chain_rows"]}, {1, 2})
        self.assertTrue(second["chain_complete"])
        self.assertEqual(second["source_url"], "https://two.invalid/start")
        self.assertTrue(self.values("browser_partial"))

    def test_ambiguous_download_ids_do_not_manufacture_source_urls(self):
        self.db("History", """
            CREATE TABLE downloads(id, start_time); INSERT INTO downloads VALUES(7,0),(7,0);
            CREATE TABLE downloads_url_chains(id,chain_index,url);
            INSERT INTO downloads_url_chains VALUES(7,0,'https://example.invalid/source');
        """)
        self.ingest()
        items = self.values("browser_download")
        self.assertEqual(len(items), 2)
        for item in items:
            self.assertFalse(item["chain_complete"])
            self.assertNotIn("source_url", item)
            self.assertEqual(item["chain_rows"][0]["url"], "https://example.invalid/source")


class FirefoxTests(CaseTests):
    def test_places_visit_and_download_annotations(self):
        metadata = json.dumps({"endTime": 1704067200123, "fileSize": 401, "state": 1})
        self.db("Firefox/places.sqlite", f"""
            CREATE TABLE moz_places(id INTEGER PRIMARY KEY, url, title, visit_count);
            INSERT INTO moz_places VALUES(3,'https://example.invalid/file','文件',7);
            CREATE TABLE moz_historyvisits(id INTEGER PRIMARY KEY, place_id, visit_date, visit_type, from_visit);
            INSERT INTO moz_historyvisits VALUES(20,3,{UNIX_US+721},7,19);
            CREATE TABLE moz_anno_attributes(id INTEGER PRIMARY KEY, name);
            INSERT INTO moz_anno_attributes VALUES(1,'downloads/destinationFileURI'),
                (2,'downloads/metaData'),(3,'bookmarkProperties/description');
            CREATE TABLE moz_annos(id INTEGER PRIMARY KEY, place_id, anno_attribute_id, content, dateAdded);
            INSERT INTO moz_annos VALUES(2,3,1,'file:///example/报告.pdf',{UNIX_US+722}),
                (3,3,2,'{metadata}',{UNIX_US+723}), (4,3,3,'ordinary',{UNIX_US+724});
        """)
        self.ingest()
        visit, = self.values("browser_visit")
        self.assertEqual((visit["visit_type"], visit["from_visit"], visit["visit_count"]), (7, 19, 7))
        self.assertEqual(visit["visit_utc"], "2024-01-01T00:00:00.000721Z")
        self.assertEqual(visit["browser"], "Firefox")
        dest, meta = self.values("browser_download_annotation")
        self.assertEqual(dest["destination_uri"], "file:///example/报告.pdf")
        self.assertEqual(meta["metadata"]["fileSize"], 401)
        self.assertEqual(meta["url"], "https://example.invalid/file")
        times = self.pages("analysis.timeline", track="computer")
        self.assertEqual([r["data"]["epoch"] for r in times],
                         ["1704067200.000721", "1704067200.000722", "1704067200.000723", "1704067200.123"])
        self.assertEqual(self.detail(times[-1]["id"])["data"], meta)

    def test_firefox_milliseconds_and_malformed_neighbour(self):
        row = dict(id=1, hostname="https://example.invalid", encryptedUsername="demo-A",
                   encryptedPassword="demo-BB", encType=1, timeCreated=1704067200001, timeLastUsed=1704067200100)
        self.write("Firefox/logins.json", encode(dict(logins=[None, row])))
        self.ingest()
        data, = self.values("browser_login")
        self.assertEqual((data["hostname"], data["encType"]), (row["hostname"], 1))
        self.assertEqual([data[k]["byte_length"] for k in ("encryptedUsername", "encryptedPassword")], [6, 7])
        self.assertNotIn("demo-", json.dumps(data))
        self.assertEqual(data["json_pointer"], "/logins/1")
        self.assertTrue(self.values("browser_partial"))
        times = self.pages("analysis.timeline", track="computer")
        self.assertEqual([e["data"]["epoch"] for e in times], ["1704067200.001", "1704067200.1"])

    def test_invalid_field_types_have_exact_json_coordinates(self):
        bad = dict(hostname="https://course.invalid", encryptedUsername=["meta"], encryptedPassword=1.5)
        good = dict(hostname="https://lab.invalid", encryptedUsername="甲", encryptedPassword="b"*1201)
        self.write("profile/logins.json", encode(dict(logins=[bad, good])))
        self.ingest()
        first, second = self.values("browser_login")
        self.assertEqual(first["encryptedUsername"], {"type": "array", "count": 1})
        self.assertEqual(first["encryptedPassword"]["type"], "number")
        self.assertEqual(second["encryptedUsername"]["byte_length"], 3)
        self.assertEqual(second["encryptedPassword"]["byte_length"], 1201)
        partial, = self.values("browser_partial")
        self.assertEqual([issue["json_pointer"] for issue in partial["issues"]],
                         ["/logins/0/encryptedUsername", "/logins/0/encryptedPassword"])
        for hit in self.pages("analysis.search", kind="browser_login"):
            self.assertIn(self.detail(hit["id"])["data"], [first, second])

    def test_duplicate_keys_invalid_date_and_no_fake_epoch(self):
        self.write("Profile/logins.json", b'{"logins":[],"logins":[]}')
        self.write("broken/Bookmarks", b'{"roots":'+b"["*70+b"0"+b"]"*70+b"}")
        self.db("Profile/places.sqlite", """
            CREATE TABLE moz_places(id,url); INSERT INTO moz_places VALUES(1,'https://example.invalid/');
            CREATE TABLE moz_historyvisits(place_id,visit_date);
            INSERT INTO moz_historyvisits VALUES(1,'bad'), (1,9223372036854775807);
        """)
        self.ingest()
        self.assertEqual(len(self.values("browser_partial")), 2)
        self.assertEqual(len(self.values("browser_visit")), 2)
        self.assertFalse(self.pages("analysis.timeline", track="computer"))


def wallet_doc():
    return {"data": {
        "PreferencesController": {"selectedAddress": ADDRESS, "identities": {ADDRESS: {"name": "账户甲"}}},
        "AccountsController": {"internalAccounts": {
            "accounts": {"id/2": {"address": OTHER}}, "selectedAccount": "id/2"}},
        "NetworkController": {
            "providerConfig": {"chainId": "0x1", "rpcTarget": "https://primary.invalid/api"},
            "networkConfigurationsByChainId": {"0x42": {"name": "测试链", "rpcEndpoints": [
                {"url": "https://custom.invalid/rpc"}, {"url": "wss://ws.invalid:8546/stream"}]}}},
        "TransactionController": {"transactions": [
            {"id": "test", "time": 1704067200123, "hash": TX, "status": "confirmed", "chainId": "0x42",
             "txParams": {"from": ADDRESS, "to": OTHER, "value": "0xde0b6b3a7640000"}}]},
        "KeyringController": {"vault": json.dumps(dict(cipher="synthetic-opaque", iv="iv-demo", salt="salt-demo",
                                                        keyMetadata={"algorithm": "fixture"}))}}}


class ExtensionTests(CaseTests):
    def test_fragmented_log_delete_and_event_location(self):
        doc = wallet_doc()
        doc["padding"] = "a"*34000
        value = encode(doc)
        raw = log(batch(111, [(b"data", value), (b"data", None)]))
        self.write(DIR+"000003.log", raw)
        self.ingest()
        self.assertFalse(self.values("browser_partial"))
        addresses = self.values("wallet_address")
        self.assertEqual({r["address"] for r in addresses}, {ADDRESS, OTHER})
        self.assertEqual(addresses[-1]["json_pointer"], "/data/AccountsController/internalAccounts/accounts/id~12")
        self.assertTrue(addresses[-1]["selected"])
        networks = self.values("wallet_network")
        self.assertEqual({r["rpc_url"] for r in networks if r["chain_id"] == "0x42"},
                         {"https://custom.invalid/rpc", "wss://ws.invalid:8546/stream"})
        tx, = self.values("wallet_transaction")
        self.assertEqual((tx["hash"], tx["from"], tx["to"]), (TX, ADDRESS, OTHER))
        self.assertEqual(tx["value_wei"], "1000000000000000000")
        self.assertEqual(tx["extension_id"], EXT)
        self.assertFalse(tx["current_state_known"])
        self.assertEqual(tx["sequence"], 111)
        self.assertEqual(tx["checksum"], "CRC32C")
        self.assertEqual(len(tx["storage"]["value_ranges"]), 2)
        self.assertEqual(b"".join(raw[a:b] for a, b in tx["storage"]["value_ranges"]), value)
        event, = self.pages("analysis.timeline", track="computer")
        self.assertEqual(event["data"]["epoch"], "1704067200.123")
        self.assertEqual(event["offset"], tx["storage"]["offset"])
        self.assertEqual(self.detail(event["id"])["data"], tx)
        vault, = self.values("wallet_vault_metadata")
        self.assertTrue(vault["encrypted_vault"])
        self.assertEqual({k: v.get("byte_length") for k, v in vault["fields"].items()},
                         {"iv": 7, "salt": 9, "cipher": 16, "keyMetadata": None})
        self.assertNotIn("synthetic-opaque", json.dumps(vault))

    def test_sst_and_snappy_ldb_keep_coordinate_systems_separate(self):
        values = wallet_doc()["data"]
        content = encode(values["TransactionController"])
        items = [(b"TransactionController", 42, 1, content)]
        raw = sst([items])
        self.write(DIR+"000005.sst", raw)
        self.write(DIR+"000006.ldb", sst([items], compression=1))
        self.ingest()
        rows = {r["compression"]: r for r in self.values("wallet_transaction")}
        self.assertEqual(set(rows), {"snappy", "none"})
        frame = rows["snappy"]["storage"]
        self.assertEqual(frame["coordinates"], "decoded_block")
        self.assertEqual(frame["offset"], frame["block_range"][0])
        self.assertNotIn("value_ranges", frame)
        start, last = rows["none"]["storage"]["value_ranges"][0]
        self.assertEqual(raw[start:last], content)
        self.assertEqual(rows["none"]["sequence"], 42)
        self.assertEqual(len(self.pages("analysis.timeline", track="computer")), 2)

    def test_corrupt_checksum_and_bad_batch_are_not_interpreted(self):
        obj = encode(wallet_doc())
        raw = log(batch(1, [(b"data", obj)]))
        self.write(DIR+"000012.log", bytes([raw[0] ^ 1])+raw[1:])
        self.write(DIR+"000013.log", log(batch(3, [(b"data", obj)])+b"?"))
        self.write(DIR+"000014.sst", sst([[(b"data", 4, 1, obj)]], corrupt=0))
        self.write(DIR+"000015.ldb", sst([[(b"data", 7, 0, b"")]]))
        self.ingest()
        self.assertEqual(len(self.values("browser_partial")), 3)
        self.assertFalse(self.facts("wallet_address"))
        self.assertFalse(self.facts("wallet_transaction"))
        self.assertFalse(self.pages("analysis.timeline", track="computer"))

    def test_exported_state_and_chain_amount_without_float(self):
        data = wallet_doc()["data"]
        tx = data["TransactionController"]["transactions"][0]
        tx["txParams"]["value"] = "0x"+"f"*64
        tx["timestamp"] = 1704067200
        del tx["time"]
        self.write("export.json", encode({"state": json.dumps(data)}))
        self.ingest()
        row, = self.values("wallet_transaction")
        self.assertIsNone(row["extension_id"])
        self.assertEqual(row["epoch"], str(tx["timestamp"]))
        self.assertEqual(row["value_wei"], str(2**256-1))
        self.assertEqual(row["json_pointer"], "/state/TransactionController/transactions/0")
        self.assertEqual(self.values("wallet_network")[0]["rpc_url"], "https://primary.invalid/api")

    def test_malformed_controller_and_incomplete_envelope(self):
        data = {"KeyringController": {"vault": {"salt": "example"}},
                "AccountsController": {"internalAccounts": {"id": {"address": "0xshort"}}},
                "TransactionController": {"transactions": ["text", {}, {"txParams": None}]},
                "NetworkController": {"providerConfig": {"chainId": "0x7", "rpcTarget": "not-a-url"}}}
        self.write("metamask.json", encode(data))
        self.write("ordinary.json", encode({"selectedAddress": ADDRESS, "vault": {"iv": "unused"}}))
        self.ingest()
        self.assertFalse(self.facts("wallet_address"))
        self.assertFalse(self.facts("wallet_transaction"))
        self.assertFalse(self.facts("wallet_network"))
        self.assertFalse(self.values("wallet_vault_metadata")[0]["encrypted_vault"])
        self.assertEqual(len(self.values("browser_partial")), 1)

    def test_numeric_lexeme_does_not_confirm_a_wallet_envelope(self):
        vault = dict(data="文"*2000, iv=2.5, salt="fixture", keyMetadata={"version": 1})
        self.write("metamask.json", encode({"KeyringController": {"vault": vault}}))
        self.ingest()
        row, = self.values("wallet_vault_metadata")
        self.assertFalse(row["encrypted_vault"])
        self.assertEqual(row["fields"]["iv"], {"type": "number"})
        self.assertEqual(row["fields"]["data"]["byte_length"], 6000)
        hit, = self.pages("analysis.search", kind="wallet_vault_metadata")
        self.assertEqual(self.detail(hit["id"])["data"], row)

    def test_independent_physical_versions_and_file_budget(self):
        events = []
        for version in (1, 2):
            doc = wallet_doc()
            doc["data"]["TransactionController"]["transactions"][0]["time"] += version
            events.append((b"data", encode(doc)))
        self.write(DIR+"000007.log", log(batch(41, events)))
        self.ingest()
        self.assertEqual([r["sequence"] for r in self.values("wallet_transaction")], [41, 42])
        self.assertEqual(len(self.pages("analysis.timeline", track="computer")), 2)
        self.write("metamask.json", encode(wallet_doc()))
        with patch.object(desktop_browser, "FILE_LIMIT", 64):
            self.ingest()
        self.assertEqual(len(self.values("wallet_transaction")), 2)
        self.assertTrue(self.values("browser_partial"))
