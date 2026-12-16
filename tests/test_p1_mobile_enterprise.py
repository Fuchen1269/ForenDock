"""Dispatch 06. Exercise the import pipeline with byte-built, case-local backups."""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import struct
import tarfile
import tempfile
import unittest
import zipfile
import zlib
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from forendock.mobile import vendor_backups
from forendock.mobile.store import MobileStore
from forendock.protocol import BUDGET, FRAME, encode
from forendock.service import Service
from forendock.workspace import digest
from scripts.blind_collect import pages
from scripts.gen_fixtures import adb_backup, dispatch06_samples, enterprise_sqlite
from tests.device_cases import DeviceCase
from tests.kv_cases import string

APP = "apps/com.tencent.mm/"
PREF = b'<map><string name="lesson">course-6</string></map>'
MIUI = "MIUI BACKUP\n2\ncom.tencent.mm 课堂\n-1\n".encode()
PLAIN = b"ANDROID BACKUP\n5\n0\nnone\n"


def _sealed():
    return b"\n".join([b"ANDROID BACKUP", b"5", b"1", b"AES-256", b"0A"*64, b"0b"*64,
                       b"10000", b"0C"*16, b"ab"*96, b""])


class VendorBackupTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.src = self.root / "device"
        self.svc = Service(self.root / "case")
        self.addCleanup(self.svc.close)
        self.ws = self.svc.ws

    def write(self, relative, body):
        path = self.src / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)

    def ingest(self):
        def identity():
            return {p: (digest(p), p.stat().st_mtime_ns) for p in self.src.rglob("*") if p.is_file()}
        before = identity()
        job = self.svc.engine.submit(self.src, wait=True)["data"]
        self.assertEqual(before, identity())
        self.assertEqual(job["state"], "SUCCEEDED", job)
        return job

    def facts(self, kind="mobile_backup_container"):
        cursor = 0
        results = []
        while cursor is not None:
            reply = self.svc.call("analysis.search", dict(track="mobile", kind=kind, cursor=cursor))
            self.assertLessEqual(len(encode(reply)), FRAME)
            self.assertLessEqual(len(encode(reply["data"])), BUDGET)
            results.extend(reply["data"]["items"])
            cursor = reply["data"]["next"]
        return results

    def test_adb_auto_dispatch_sqlite_preferences_mmkv_and_provenance(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.executescript("""CREATE TABLE message(msgId,talker,content,createTime);
                       INSERT INTO message VALUES(1,'wx_2','周二课程',1700000000000);""")
            body = db.serialize()
        pairs = string(b"lesson") + string(b"course-6")
        mmkv = struct.pack("<I", len(pairs)) + pairs
        samples = [(APP+"db/class.db", body), (APP+"sp/course.xml", PREF),
                   (APP+"d_sp/course.xml", PREF), (APP+"f/mmkv/class", mmkv)]
        for compressed in (True, False):
            self.write(f"{int(compressed)}.ab", adb_backup(samples, compressed))
        self.assertEqual(self.ingest()["warnings"], 0)
        facts = self.facts()
        self.assertEqual(len(facts), 2)
        for item in facts:
            record = item["data"]
            self.assertEqual((record["vendor"], record["format_version"], record["encryption"]),
                             ("android_adb", 5, "none"))
            self.assertIs(record["compressed"], item["name"] == "1.ab")
            self.assertEqual(record["member_count"], len(samples))
            self.assertEqual(record["packages"], ["com.tencent.mm"])
        messages = list(pages(self.svc, "mobile.messages", dict(view="raw_only", text="周二课程")))
        self.assertEqual(len(messages), 2)
        for row in messages:
            node = self.ws.node(row["source_uri"])
            self.assertEqual(node["relative"], samples[0][0])
            path = self.ws.resolve(node["uri"])
            self.assertEqual(path.read_bytes(), body)
            proof = json.loads(Path(str(path)+".provenance.json").read_text())
            self.assertEqual((proof["source"], proof["source_sha256"], proof["sha256"]),
                             (node["source"], self.ws.node(node["source"])["sha256"], digest(path)))
            self.assertEqual(proof["details"]["member"], node["relative"])
            self.assertEqual(proof["details"]["data_offset"], 512)
        rows = list(MobileStore(self.ws).observations())
        self.assertEqual([r["fields"]["value"] for r in rows
                          if r["event_type"] == "android_preference"], ["course-6"]*4)
        self.assertEqual([r["fields"]["value_text"] for r in rows
                          if r["fields"].get("key_text") == "lesson"], ["course-6"]*2)
        self.assertEqual(self.ingest()["cached"], 2)

    def test_multichunk_pax_names_and_versions(self):
        data = hashlib.shake_256(b"backup-06").digest(280001)
        archive = io.BytesIO()
        name = APP+"f/"+("课堂/"*20)+"file.bin"
        with tarfile.open(fileobj=archive, mode="w", format=tarfile.PAX_FORMAT) as arc:
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            arc.addfile(entry, io.BytesIO(data))
        for version in range(1, 6):
            self.write(f"renamed{version}", f"ANDROID BACKUP\n{version}\n1\nnone\n".encode()
                       + zlib.compress(archive.getvalue()))
        self.assertEqual(self.ingest()["warnings"], 0)
        cases = self.facts()
        self.assertEqual(sorted(row["data"]["format_version"] for row in cases), list(range(1, 6)))
        for row in cases:
            member, = self.ws.get("coverage", row["uri"])["members"]
            self.assertEqual(member["path"], name)
            self.assertEqual(self.ws.resolve(member["child_uri"]).read_bytes(), data)

    def test_total_counts_tar_padding_and_metadata(self):
        self.write("too-large.ab", adb_backup([("first", b"ok")]))
        with patch.object(vendor_backups, "MAX_TOTAL", 4096):
            self.assertEqual(self.ingest()["warnings"], 1)
        self.assertIn("总量", self.facts()[0]["data"]["reason"])
        self.assertFalse(self.ws.nodes(area="derived")["data"]["items"])

    def test_adb_protected_header_does_not_dispatch_payload(self):
        inner = adb_backup([(APP+"sp/file.xml", PREF)])
        self.write("sealed.ab", _sealed()+inner)
        self.write("inner.bak", MIUI+b"0\n"+_sealed()+inner)
        self.write("sealed.bak", MIUI+b"1\n"+inner)
        self.write("ambiguous.bak", b"MIUI BACKUP\n2\ncom.tencent.mm\n1\n0\n"+inner)
        self.write("sealed.ozip", b"OPPOENCRYPT!"+inner)
        self.assertEqual(self.ingest()["warnings"], 0)
        facts = {item["name"]: item["data"] for item in self.facts()}
        self.assertEqual(len(facts), 5)
        self.assertTrue(facts["ambiguous.bak"]["ambiguous_miui_header"])
        for record in facts.values():
            self.assertTrue(record["encrypted"])
            self.assertEqual(record["status"], "protected")
        for key in ("sealed.ab", "inner.bak"):
            record = facts[key]
            self.assertEqual(record["encryption"], "AES-256")
            self.assertEqual(record["pbkdf2_rounds"], 10000)
            self.assertEqual((record["user_salt"], record["master_key_checksum_salt"], record["user_iv"]),
                             ("0A"*64, "0b"*64, "0C"*16))
            self.assertEqual(record["master_key_blob_bytes"], 96)
            self.assertNotIn("ab"*96, json.dumps(record))
        self.assertEqual(facts["sealed.ozip"]["encryption_state"], "oppo_ozip_encrypted")
        self.assertFalse(self.ws.nodes(area="derived")["data"]["items"])

    def test_miui_nested_adb_tar_zip_with_short_and_feature_headers(self):
        name = APP+"shared_prefs/course.xml"
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr(zipfile.ZipInfo(name), PREF, compress_type=zipfile.ZIP_DEFLATED)
        self.write("adb.bak", MIUI+b"0\n"+adb_backup([(name, PREF)]))
        self.write("tar.bak", MIUI+b"0\n"+adb_backup([(name, PREF)], False)[len(PLAIN):])
        self.write("zip.bak", b"MIUI BACKUP\n1\ncom.tencent.mm\n0\n"+archive.getvalue())
        self.assertEqual(self.ingest()["warnings"], 0)
        facts = {item["name"]: item["data"] for item in self.facts()}
        self.assertEqual(len(facts), 3)
        self.assertEqual(facts["adb.bak"]["adb_version"], 5)
        self.assertEqual(facts["tar.bak"]["feature"], -1)
        self.assertEqual(facts["zip.bak"]["payload_format"], "zip")
        for record in facts.values():
            self.assertEqual(record["vendor"], "xiaomi_miui")
            self.assertEqual(record["package_name"], "com.tencent.mm")
            self.assertEqual(record["member_count"], 1)
        prefs = [r for r in MobileStore(self.ws).observations() if r["event_type"] == "android_preference"]
        self.assertEqual([r["fields"]["value"] for r in prefs], ["course-6"]*3)

    def test_manifest_namespaces_ini_vivo_packages_and_paging(self):
        self.write("info.xml", b"<info><title>Ordinary</title></info>")
        self.write("HiSuite/info.xml", b'<backup isEncrypted="1" backupTime="2026-03-04T05:06:07+08:00">'
                   b'<app packageName="com.example.h"/><app packageName="com.example.h"/></backup>')
        self.write("backupinfo.ini", b"[backup]\nEncrypted=0\nPackageName=com.example.i\nTime=1234\n")
        self.write("descript.xml", b"<backup><date>1700000000000</date><packages><package>"
                   b"<packageName>com.example.m</packageName></package></packages></backup>")
        self.write("backupManifest.xml", b'<backup xmlns="urn:oppo"><package name="com.example.o"/></backup>')
        self.write("vivo_backup/manifest.xml", b"<manifest><pkg>com.example.v</pkg></manifest>")
        packages = [f"com.example.local{i}" for i in range(400)]
        self.write("EasyShare/manifest.json", encode({"apps": [{"packageName": p} for p in packages],
                                                     "backupTime": "2026-01-02 13:14:15", "encrypted": True}))
        self.assertEqual(self.ingest()["warnings"], 0)
        items = {item["relative"]: item["data"] for item in self.facts()}
        self.assertEqual(len(items), 6)
        self.assertNotIn("info.xml", items)
        for path, family, letter in (("HiSuite/info.xml", "huawei_hisuite", "h"),
                                     ("backupinfo.ini", "huawei_hisuite", "i"),
                                     ("descript.xml", "xiaomi_miui", "m"),
                                     ("backupManifest.xml", "oppo_coloros", "o"),
                                     ("vivo_backup/manifest.xml", "vivo_easyshare", "v")):
            row = items[path]
            self.assertEqual((row["vendor"], row["packages"], row["package_count"]),
                             (family, ["com.example."+letter], 1))
        self.assertEqual(items["HiSuite/info.xml"]["backup_time_raw"], "2026-03-04T05:06:07+08:00")
        self.assertEqual(items["HiSuite/info.xml"]["encryption_state"], "encrypted")
        self.assertEqual(items["backupinfo.ini"]["encryption_state"], "none")
        vivo = items["EasyShare/manifest.json"]
        self.assertEqual(vivo["backup_time_raw"], "2026-01-02 13:14:15")
        self.assertEqual(vivo["package_count"], len(packages))
        full = list(vivo["packages"])
        for item in self.facts("mobile_backup_packages"):
            self.assertEqual(item["data"]["start"], len(full))
            full.extend(item["data"]["packages"])
        self.assertEqual(full, packages)

    def test_invalid_headers_truncation_checksum_tail_paths_and_ratio_roll_back(self):
        good = adb_backup([("first", b"read"), ("second", b"me")])
        tar = adb_backup([("first", b"read"), ("second", b"me")], False)[len(PLAIN):]
        bad = [_sealed()[:-2], _sealed().replace(b"10000", b"0"), _sealed().replace(b"0A", b"GG"),
               good.replace(b"\n5\n", b"\n6\n"), good.replace(b"\n1\n", b"\n2\n"),
               good.replace(b"none", b"unknown"), good[:-1], good+b"trailing",
               good[:-1]+bytes([good[-1] ^ 1]), PLAIN+tar[:2048], PLAIN+tar[:1024]+b"x"+tar[1025:],
               adb_backup([("first", b"ok"), ("../outside", PREF)]),
               adb_backup([("first", b"ok"), ("first", b"duplicate")]),
               adb_backup([("large", bytes(500000))])]
        for i, body in enumerate(bad):
            self.write(f"{i}.ab", body)
        self.write("descript.xml", b"<!DOCTYPE a><a/>")
        self.assertEqual(self.ingest()["warnings"], len(bad)+1)
        facts = self.facts()
        self.assertEqual(len(facts), len(bad)+1)
        self.assertTrue(all(f["data"]["status"] == "invalid" and f["data"]["reason"] for f in facts))
        self.assertFalse(self.ws.nodes(area="derived")["data"]["items"])
        self.assertFalse(list(self.ws.derived.rglob("*.provenance.json")))
        self.assertFalse((self.root/"outside").exists())

    def test_member_limits_unsafe_zip_and_tar_symlink(self):
        self.write("many.ab", adb_backup([("ok", b"ok"), ("also", b"ok")]))
        self.write("large.ab", adb_backup([("large", b"123456789")]))
        links = io.BytesIO()
        with tarfile.open(fileobj=links, mode="w") as arc:
            link = tarfile.TarInfo("bad")
            link.type, link.linkname = tarfile.SYMTYPE, "escape"
            arc.addfile(link)
        self.write("link.ab", PLAIN+links.getvalue())
        unsafe = io.BytesIO()
        with zipfile.ZipFile(unsafe, "w") as arc:
            arc.writestr(zipfile.ZipInfo("../outside"), b"bad")
        self.write("unsafe.bak", MIUI+b"0\n"+unsafe.getvalue())
        with patch.multiple(vendor_backups, MAX_MEMBER=8, MAX_MEMBERS=1):
            self.assertEqual(self.ingest()["warnings"], 4)
        self.assertFalse(self.ws.nodes(area="derived")["data"]["items"])

    def test_miui_bad_zip_magic_and_tar_extended_header_limits(self):
        self.write("misnamed.zip", MIUI+b"0\n"+adb_backup([(APP+"sp/p.xml", PREF)]))
        self.write("broken.bak", MIUI+b"0\nPK\x03\x04"+bytes(1024))
        for size in (0, 16385):
            ext = tarfile.TarInfo("extended")
            ext.type, ext.size = tarfile.XHDTYPE, size
            self.write(f"{size}.ab", PLAIN+ext.tobuf()+bytes(1024))
        long_archive = io.BytesIO()
        with tarfile.open(fileobj=long_archive, mode="w", format=tarfile.PAX_FORMAT) as arc:
            for i in range(5):
                arc.addfile(tarfile.TarInfo(f"{i}/"+("section/"*120)+"file"))
        self.write("paths.ab", PLAIN+long_archive.getvalue())
        with patch.object(vendor_backups, "MAX_MEMBERS", 4):
            self.assertEqual(self.ingest()["warnings"], 4)
        facts = {item["name"]: item["data"] for item in self.facts()}
        self.assertEqual(facts["misnamed.zip"]["payload_format"], "tar")
        self.assertEqual(facts["broken.bak"]["status"], "invalid")
        for item in ("0.ab", "16385.ab"):
            self.assertIn("扩展头", facts[item]["reason"])
        self.assertIn("成员数", facts["paths.ab"]["reason"])
        row, = self.ws.nodes(area="derived")["data"]["items"]
        self.assertEqual(row["relative"], APP+"sp/p.xml")


class EnterpriseIMTests(DeviceCase):
    def test_backup_to_typed_rooms_and_computer_timeline_after_restart(self):
        inputs = dispatch06_samples()
        self.assertEqual(inputs, dispatch06_samples())
        for name, body in inputs.items():
            self.file(name, body)
        self.submit()
        for attempt in range(2):
            if attempt:
                self.s.close()
                self.open()
                self.assertEqual(self.submit()["cached"], len(inputs))
            container, = self.rows("analysis.search", kind="mobile_backup_container")
            self.assertEqual(container["data"]["packages"], ["com.alibaba.android.rimet"])
            rooms = self.rows("mobile.threads", app_family="dingtalk")
            self.assertEqual(len(rooms), 2)
            messages = self.rows("mobile.messages", app_family="dingtalk", layer="primary")
            self.assertEqual({m["body_text"] for m in messages}, {"甲消息", "乙消息"})
            for message in messages:
                node = self.ws.node(message["source_uri"])
                self.assertEqual(node["source"], container["uri"])
                self.assertEqual(node["relative"], "apps/com.alibaba.android.rimet/db/lesson.db")
            self.assertEqual({e["data"]["kind"] for e in self.rows("analysis.timeline", track="computer")},
                             {"prefetch_entry", "shortcut", "recycle_bin_entry"})

    def test_typed_chat_and_message_keys_survive_confirmed_mapping(self):
        self.database("apps/com.tencent.wework/db/ids.db", """
            CREATE TABLE message(org_id, chat_id, msg_id, content);
            INSERT INTO message VALUES(1,1,1,'甲'),(1,'1',1,'乙'),(1,1,'1','丙');
        """)
        self.submit()
        self.assertEqual(len(self.rows("mobile.threads", app_family="wecom")), 2)
        for mapped in (False, True):
            if mapped:
                self.call("mobile.decide", action="confirm_mapping", target_id=self.events("wecom_user_message")[0]["uri"],
                          mapping={"canonical_namespace": "shared"}, reason="复核带类型键",
                          expected_version=self.call("mobile.inventory")["state_version"])
            rows = self.rows("mobile.messages", app_family="wecom", layer="primary", msg_id="1")
            self.assertEqual({(r["chat_id"], r["msg_id"], r["body_text"]) for r in rows},
                             {(1, 1, "甲"), ("1", 1, "乙"), (1, "1", "丙")})
            self.assertEqual(len({r["target_id"] for r in rows}), 3)

    def test_single_file_package_hint_does_not_register_neighbours(self):
        source = self.file("apps/com.alibaba.android.rimet/db/current.db", enterprise_sqlite())
        self.file("apps/com.alibaba.android.rimet/db/other.db", enterprise_sqlite())
        self.assertEqual(self.call("case.import", path=str(source), wait=True)["state"], "SUCCEEDED")
        rows = self.events("dingtalk_user_message")
        self.assertEqual(len(rows), 2)
        self.assertEqual({e["relative"] for e in rows}, {"current.db"})
        self.assertEqual({e["package"] for e in rows}, {"com.alibaba.android.rimet"})

    def test_packages_ios_and_desktop_routing_with_reused_keys(self):
        origins = {
            "apps/com.alibaba.android.rimet/db/main.db": ("android", "dingtalk", "PACKAGE"),
            "data/user/0/com.ss.android.lark/databases/main.db": ("android", "feishu", "PACKAGE"),
            "android/com.larksuite.lark/db/main.sqlite": ("android", "feishu", "PACKAGE"),
            "android/com.tencent.wework/main.db": ("android", "wecom", "PACKAGE"),
            "ios/AppDomain-com.laiwang.DingTalk/Documents/data.sqlite": ("ios", "dingtalk", "PACKAGE"),
            "desktop/DingTalk/renamed.db": ("desktop_export", "dingtalk", "CANDIDATE"),
        }
        for path in (*origins, "unrelated/example.db", "android/com.tencent.mm/DingTalk/other.db"):
            self.file(path, enterprise_sqlite())
        self.submit()
        rows = [r for r in self.events() if r["event"].endswith("_user_message")
                and r["family"] in {"wecom", "dingtalk", "feishu"}]
        self.assertEqual({r["relative"] for r in rows}, set(origins))
        self.assertEqual(len(rows), 2 * len(origins))
        self.assertEqual(len(self.rows("mobile.threads", app_family="dingtalk")), 6)
        self.assertEqual(len(self.rows("mobile.messages", app_family="feishu", layer="primary")), 4)
        for path, (platform, family, state) in origins.items():
            with self.subTest(path=path):
                records = [self.record(e) for e in rows if e["relative"] == path]
                self.assertEqual(len({r["namespace"] for r in records}), 2)
                self.assertEqual({r["fields"]["org_id"] for r in records}, {"A", "B"})
                for row in records:
                    self.assertEqual((row["platform"], row["app_family"], row["attribution"]["state"]),
                                     (platform, family, state))
                    self.assertEqual(row["sender_name"], row["body_text"][0])
                    self.assertEqual(row["extra_fields"]["org_id"], row["raw_fields"]["org_id"])
                    self.assertEqual((row["sender_id"], row["chat_id"], row["msg_id"]), ("u", "c", 1))
                    self.assertEqual(row["source_fields"]["sender_name"]["table"], "employee")

    def test_typed_composite_scope_survives_manual_alias_and_room_index(self):
        self.database("android/com.tencent.wework/main.db", """
            CREATE TABLE corp(corp_id, name); INSERT INTO corp VALUES(1,'一企'),('1','同名另企');
            CREATE TABLE department(corp_id, department_id, name); INSERT INTO department VALUES(1,5,'编辑部');
            CREATE TABLE contact(Corp_ID, tenant_id, user_id, name);
            INSERT INTO contact VALUES(1,'A','u','甲'),('1','A','u','乙'),(1,'B','u','丙');
            CREATE TABLE session(tenant_id, corp_id, session_id, title);
            INSERT INTO session VALUES('A',1,'c','甲组'),('A','1','c','乙组'),('B',1,'c','丙组');
            CREATE TABLE tbmsg(corp_id, tenant_id, session_id, msg_id, sender_id, content, send_time);
            INSERT INTO tbmsg VALUES(1,'A','c',2,'u','甲消息',1704067200001000001),
                ('1','A','c',2,'u','乙消息',1704067200001000002),(1,'B','c',2,'u','丙消息',1704067200001000003);
            CREATE TABLE space_file(corp_id, tenant_id, file_id, msg_id, file_name, file_path, size);
            INSERT INTO space_file VALUES(1,'B','f',2,'图片','files/a.png',3),('1','B','f',2,'孤立','files/b.png',3);
            """)
        self.file("android/com.tencent.wework/files/a.png", b"123")
        self.submit()
        self.assertEqual(len(self.events("wecom_organization")), 2)
        self.assertEqual(len(self.events("wecom_department")), 1)
        posts = self.events("wecom_user_message")
        self.assertEqual([r["nano"] for r in posts], [1000001, 1000002, 1000003])
        for post in posts:
            row = self.record(post)
            label = row["body_text"][0]
            self.assertEqual((row["sender_name"], row["chat_name"]), (label, label + "组"))
            self.assertEqual(row["extra_fields"], {k: row["raw_fields"][k] for k in ("corp_id", "tenant_id")})
            links = self.details(post, "relations")
            self.assertEqual([r["target"]["name"] for r in links if r["relation"] == "contact_key"], [label])
            self.assertEqual({r["target_kind"] for r in links if r["relation"] == "im_key"}, {"dialog", "contact"})
            roster = self.rows("activity.roster", run_id=post["run_id"], obs_id=post["obs_id"])
            self.assertEqual([(r["actor"], r["posts"]) for r in roster], [("u", 1)])
        rooms = self.rows("mobile.threads", app_family="wecom")
        self.assertEqual({r["chat_name"] for r in rooms}, {"甲组", "乙组", "丙组"})
        self.assertEqual({r["primary_rows"] for r in rooms}, {1})
        self.assertEqual(len({r["thread_id"] for r in rooms}), 3)
        media = {e["preview"]: e for e in self.events("wecom_file")}
        edge, = self.details(media["图片"], "relations")
        self.assertEqual(self.record(edge["target"])["body_text"], "丙消息")
        self.assertTrue(self.details(media["图片"], "attachments")[0]["mapped_uri"])
        self.assertIsNone(self.record(media["孤立"])["parent_msg_id"])
        self.assertIn("missing_fk", {r["error"] for r in self.details(media["孤立"], "unknowns")})
        seen = {e["obs_id"]: self.record(e)["im_scope"] for e in self.events() if e["family"] == "wecom"}
        pairs = self.rows("mobile.links", kind="identity")
        self.assertTrue(pairs)
        for pair in pairs:
            self.assertEqual(seen[pair["left"]["obs_id"]], seen[pair["right"]["obs_id"]])
        self.call("mobile.decide", action="confirm_mapping", target_id=posts[0]["uri"],
                  mapping={"canonical_namespace": "shared"}, reason="合成多租户同源测试",
                  expected_version=self.call("mobile.inventory")["state_version"])
        current = self.rows("mobile.messages", app_family="wecom", layer="primary")
        self.assertEqual({r["body_text"] for r in current}, {"甲消息", "乙消息", "丙消息"})
        self.assertEqual(len({r["target_id"] for r in current}), 3)

    def test_absent_null_ambiguous_and_mistyped_references(self):
        self.database("apps/com.ss.android.lark/db/demo.sqlite", """
            CREATE TABLE tenant(tenant_id, name); INSERT INTO tenant VALUES('T','合成租户');
            CREATE TABLE user(tenant_id, uid, name);
            INSERT INTO user VALUES ('T',1,'甲'),('T',1,'冲突'),('T','1','乙'),(NULL,1,'未知');
            CREATE TABLE chat(tenant_id, id, title); INSERT INTO chat VALUES('T',8,'组');
            CREATE TABLE chat_msg(tenant_id, chat_id, mid, sender_id, body, timestamp);
            INSERT INTO chat_msg VALUES ('T',8,1,1,'歧义','未知'),('T',8,2,'1','文本',1704067200),
                 (NULL,8,1,1,'无一',0),(NULL,8,1,1,'无二',0),('',8,1,1,'空',0);
            CREATE TABLE message(chat_id, mid, sender_id, body);
            INSERT INTO message VALUES(8,1,1,'缺列');
            CREATE TABLE file(file_id, name); INSERT INTO file VALUES(3,'无租户文件');
            CREATE TABLE attachment(tenant_id, id, url); INSERT INTO attachment VALUES('T',5,'https://example.invalid');
            CREATE TABLE conversation(label); INSERT INTO conversation VALUES('同名无关键字段');
            """)
        self.submit()
        posts = {e["preview"]: e for e in self.events("feishu_user_message")}
        self.assertEqual(len(posts), 6)
        self.assertEqual(len(self.events("feishu_file")), 2)
        self.assertEqual(len(self.events("feishu_dialog")), 1)
        self.assertEqual(self.record(posts["文本"])["sender_name"], "乙")
        self.assertEqual({r["error"] for r in self.details(posts["歧义"], "unknowns")}, {"ambiguous_fk", "unknown_time"})
        for name in ("歧义", "无一", "无二", "空", "缺列"):
            self.assertIsNone(self.record(posts[name])["sender_name"])
        for name in ("无一", "无二", "空"):
            self.assertIn("invalid_tenant_key", {r["error"] for r in self.details(posts[name], "unknowns")})
        self.assertEqual(len(self.rows("mobile.threads", app_family="feishu")), 5)
        self.assertEqual(self.record(posts["缺列"])["extra_fields"], {})

    def test_non_sqlite_diagnostic_and_unrelated_inputs(self):
        for path in ("com.tencent.wework/opaque.db", "com.alibaba.android.rimet/data.sqlite",
                     "apps/com.larksuite.lark/db/protected.DB", "unrelated/not.db", "com.tencent.wework/a.bin"):
            self.file(path, bytes(range(256)))
        self.file("com.tencent.wework/damaged.db", b"xxxx" + enterprise_sqlite()[4:])
        self.submit()
        rows = self.rows("analysis.search", kind="enterprise_database_issue")
        self.assertEqual({r["data"]["app_family"] for r in rows}, {"wecom", "dingtalk", "feishu"})
        self.assertEqual(len(rows), 4)
        self.assertFalse(self.rows("analysis.search", kind="repair"))
        self.assertFalse(self.rows("vfs.list", area="derived"))
        self.assertEqual({r["data"]["code"] for r in rows}, {"ENCRYPTED_DATABASE"})
        self.assertFalse(self.events())

    def test_wal_preimages_stay_in_their_tenants(self):
        path = "apps/com.larksuite.lark/db/readable.db"
        writer = self.base/"writer.db"
        with closing(sqlite3.connect(writer, isolation_level=None)) as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                PRAGMA wal_autocheckpoint=0;
                CREATE TABLE messages(pk INTEGER PRIMARY KEY, tenant_id, msg_id, chat_id, sender_id, body);
                INSERT INTO messages VALUES(1,'A',1,'c','u','甲旧'),(2,'B',1,'c','u','乙旧');
                PRAGMA wal_checkpoint(TRUNCATE);
                UPDATE messages SET body=substr(body,1,1)||'新';""")
            self.file(path, writer.read_bytes())
            self.file(path+"-wal", writer.with_name(writer.name+"-wal").read_bytes())
        self.submit()
        rows = self.rows("mobile.messages", app_family="feishu", msg_id="1", include_history=True)
        self.assertEqual({r["body_text"] for r in rows}, {"甲旧", "甲新", "乙旧", "乙新"})
        scopes = {r["body_text"]: r["namespace"] for r in rows}
        self.assertEqual(scopes["甲新"], scopes["甲旧"])
        self.assertEqual(scopes["乙新"], scopes["乙旧"])
        self.assertNotEqual(scopes["甲新"], scopes["乙新"])
        self.assertEqual({r["body_text"] for r in rows if r["version_tag"] == "current"}, {"甲新", "乙新"})

    def test_large_record_coordinate_replay_and_rpc_budget(self):
        body = "企业消息逐字复查" * 500
        self.database("apps/com.alibaba.android.rimet/db/readable.sqlite", f"""
            CREATE TABLE org(org_id, org_name); INSERT INTO org VALUES('0001','合成组织');
            CREATE TABLE conversation(org_id, conversation_id, title);
            INSERT INTO conversation VALUES('0001','c','部门');
            CREATE TABLE Message(Org_ID, conversation_id, msg_id, sender_id, Content, sent_at);
            INSERT INTO Message VALUES('0001','c','m','u','{body}',1704067200123456);""")
        original = self.s.call

        def checked(method, params):
            reply = original(method, params)
            self.assertLessEqual(len(encode(reply["data"])), BUDGET)
            self.assertLessEqual(len(encode(dict(jsonrpc="2.0", id=1, result=reply))), FRAME)
            return reply

        with patch.object(self.s, "call", checked):
            self.submit()
            post, = self.events("dingtalk_user_message")
            row = self.record(post)
            self.assertEqual(row["extra_fields"], {"Org_ID": "0001"})
            self.assertEqual(row["raw_fields"]["Content"], body)
            self.assertEqual((post["sec"], post["nano"]), (1704067200, 123456000))
            self.assertEqual(row["source_fields"]["body_text"]["column"], "Content")
            self.assertEqual(row["source_fields"]["chat_name"]["table"], "conversation")
            message, = self.rows("mobile.messages", layer="primary", text="逐字复查")
            self.assertEqual(message["body_text"], body)
            self.assertEqual(message["locator"]["table"], "Message")

    def test_null_business_keys_do_not_fall_back_to_row_ids(self):
        self.database("apps/com.tencent.wework/db/demo.db", """
            CREATE TABLE contact(id, user_id, corp_id, name);
            INSERT INTO contact VALUES(42,NULL,'A','空联系人');
            CREATE TABLE conversation(id, conversation_id, corp_id, name);
            INSERT INTO conversation VALUES(42,NULL,'A','空会话');
            CREATE TABLE messages(id, msg_id, chat_id, sender_id, user_id, corp_id, body);
            INSERT INTO messages VALUES(42,NULL,42,42,19,'A','空消息号'),(43,3,42,NULL,42,'A','空发送方');
            CREATE TABLE attachment(corp_id, msg_id, name);
            INSERT INTO attachment VALUES('A',42,'孤立引用');
            """)
        self.submit()
        for kind in ("contact", "dialog"):
            event, = self.events("wecom_" + kind)
            self.assertEqual(self.details(event, "unknowns")[0]["error"], "missing_identity_key")
        posts = {e["preview"]: e for e in self.events("wecom_user_message")}
        row = self.record(posts["空消息号"])
        self.assertEqual(row["raw_fields"]["id"], 42)
        self.assertIsNone(row["msg_id"])
        self.assertIsNone(row["chat_name"])
        self.assertIsNone(row["sender_name"])
        self.assertIsNone(self.record(posts["空发送方"])["sender_id"])
        attachment, = self.events("wecom_file")
        self.assertIsNone(self.record(attachment)["parent_msg_id"])
        self.assertTrue(all(edge["status"] == "UNRESOLVED" for event in (*posts.values(), attachment)
                            for edge in self.details(event, "relations")))

    def test_specific_native_or_cache_layout_precedes_weak_enterprise_path(self):
        from forendock.mobile.app_tables import Tables
        from forendock.mobile.observations import Batch
        from forendock.mobile.routing import plan

        cases = (
            ("desktop/DingTalk/cache4.db", "messages(mid,uid,date,body)", "telegram"),
            ("desktop/WeCom/MicroMsg.db", "message(msgid,talker,content)", "wechat"),
            ("desktop/Feishu/msgstore.db", "message(_id,key_remote_jid,message_type,text)", "whatsapp"),
            ("ios/AppDomain-com.tencent.wework/Library/SMS/sms.db",
             "message(id,is_from_me,guid,handle_id,text)", "ios_sms"),
            ("ios/AppDomain-com.tencent.wework/Library/Cache/data.db", "message(id,content)", "cache_only"),
            ("apps/com.ss.android.lark/db/data.db", "messages(mid,uid,body)", "feishu"),
            ("apps/com.alibaba.android.rimet/db/main.db", "message(id,sender_id,chat_id,body)", "dingtalk"),
            ("apps/com.tencent.wework/db/main.db", "message(corp_id,msgid,talker,content)", "wecom"),
        )
        for path, layout, expected in cases:
            with self.subTest(path=path), closing(sqlite3.connect(":memory:")) as db:
                db.execute("CREATE TABLE " + layout)
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA query_only=ON")
                batch = Batch(dict(name=path.split("/")[-1], relative=path, kind="sqlite"))
                routes = plan(Tables(db, batch), batch, False)
                self.assertEqual(dict(routes), {expected: {layout.split("(")[0]}})
