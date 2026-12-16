"""S12 and X1. Compare actual content, mapping, sources and compound version changes."""
from __future__ import annotations

import hashlib
import json
import plistlib
import sqlite3
import tempfile
import unittest
from collections import Counter
from contextlib import closing
from pathlib import Path

from forendock.mobile.store import MobileStore
from forendock.protocol import Fault
from forendock.service import Service
from scripts.blind_collect import pages
from tests.s15_cases import NAME, generate, identity
from tests.test_expansion import pack

WECHAT = "AppDomain-com.tencent.xin"
DB = "Documents/MM.sqlite"
PREFS = "Library/Preferences/com.tencent.xin.plist"
SMS = "Library/SMS/sms.db"


def file_id(domain, path):
    return hashlib.sha1(f"{domain}-{path}".encode(), usedforsecurity=False).hexdigest()


def hashed(domain, path):
    value = file_id(domain, path)
    return value[:2]+"/"+value


def db_bytes(script):
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(script)
        return db.serialize()


def manifest(entries):
    with closing(sqlite3.connect(":memory:")) as db:
        with db:
            db.execute("CREATE TABLE Files(fileID,domain,relativePath,flags,file)")
            db.executemany("INSERT INTO Files VALUES(?,?,?,?,?)", entries)
        return db.serialize()


def reference(domain, path, data, **attrs):
    meta = dict(Size=len(data), Digest=hashlib.sha1(data, usedforsecurity=False).digest(), Domain=domain)
    meta.update(attrs)
    return file_id(domain, path), domain, path, 1, plistlib.dumps(meta, fmt=plistlib.FMT_BINARY)


class BackupDispatchTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.src = self.root/"device"
        self.svc = Service(self.root/"case")
        self.addCleanup(self.svc.close)
        self.ws = self.svc.ws
        self.data = db_bytes("""CREATE TABLE Chat_X(MesLocalID INTEGER PRIMARY KEY,Message,CreateTime);
                           INSERT INTO Chat_X VALUES(6,'借书通知',1720000000);""")
        self.pref = plistlib.dumps({"unread": 7, "notes": ["A", False, 0]}, fmt=plistlib.FMT_BINARY)
        self.sms = db_bytes("CREATE TABLE message(ROWID INTEGER PRIMARY KEY,text,date,is_from_me);"
                            "INSERT INTO message VALUES(5,'读书会',123,1);")

    def write(self, rel, data):
        p = self.src/rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def ingest(self, path=None):
        def originals():
            return {p: identity(p) for p in self.src.rglob("*") if p.is_file()}
        before = originals()
        job = self.svc.engine.submit(path or self.src, wait=True)["data"]
        self.assertEqual(before, originals())
        self.assertEqual(job["state"], "SUCCEEDED", job)
        return job

    def observations(self):
        return MobileStore(self.ws).observations()

    def mappings(self):
        return [r for r in self.observations() if r["source_kind"] == "backup_manifest"]

    def test_s12_equal_values_renamed_payloads_not_just_links(self):
        entries = []
        for domain, relative, data in [(WECHAT, DB, self.data), (WECHAT, PREFS, self.pref),
                                       ("HomeDomain", SMS, self.sms)]:
            self.write("expanded/"+domain+"/"+relative, data)
            self.write("ios/"+hashed(domain, relative), data)
            entries.append(reference(domain, relative, data))
        self.write("ios/Manifest.db", manifest(entries))
        self.assertEqual(self.ingest()["warnings"], 0)
        rows = self.mappings()
        self.assertEqual(len(rows), 3)
        for row in rows:
            f = row["fields"]
            self.assertTrue(f["name_verified"])
            self.assertEqual(f["mapping_status"], "VERIFIED")
            physical = self.ws.resolve(f["mapped_uri"])
            logical = self.ws.resolve(f["logical_uri"])
            self.assertNotEqual(physical, logical)
            self.assertEqual(identity(physical)[0], identity(logical)[0])
            proof = json.loads(Path(str(logical)+".provenance.json").read_text())
            self.assertEqual(proof["details"]["payload_uri"], f["mapped_uri"])
            self.assertEqual(proof["source"], row["source_uri"])
            self.assertEqual(proof["details"]["file_id"], f["file_id"])
            self.assertEqual(proof["details"]["locator"]["line"], row["locator"]["line"])
            self.assertEqual(self.ws.node(f["logical_uri"])["relative"], f["domain"]+"/"+f["path"])
        projections = [r for r in self.observations() if r["source_kind"] != "backup_manifest"]
        wc = [r for r in projections if r["app_family"] == "wechat"]
        self.assertEqual([(r["msg_id"], r["body_text"]) for r in wc], [(6, "借书通知")]*2)
        prefs = Counter((str(r["locator"]["key_path"]), json.dumps(r["raw_fields"], ensure_ascii=False))
                        for r in projections if r["source_kind"] == "plist")
        self.assertGreaterEqual(len(prefs), 5)
        self.assertEqual(set(prefs.values()), {2})
        paths = list(pages(self.svc, "analysis.coverage", {"level": "logical_path"}))
        mapped = [r for r in paths if r.get("mapped_uri")]
        self.assertEqual(len(mapped), 3)
        self.assertTrue(all(r.get("logical_uri") and r["state"] == "PARSED"
                            for r in mapped if r["domain"] == WECHAT))
        self.assertEqual(self.ingest()["cached"], 7)
        self.assertEqual(len(self.mappings()), 3)

    def test_wrong_domain_duplicate_missing_invalid_and_wrong_content(self):
        records = []
        for n in range(9):
            path = f"Library/{n}.plist"
            fields = list(reference(WECHAT, path, self.pref))
            if n != 0:
                self.write(hashed(WECHAT, path), self.pref)
            if n == 1:
                fields[1] = "HomeDomain"
            if n == 2:
                records.append(tuple(fields))
            if n == 3:
                self.write(fields[0], self.pref)
            if n == 4:
                fields = reference(WECHAT, path, self.pref, Size=9)
            if n == 5:
                fields = reference(WECHAT, path, self.pref, Digest=b"z"*20)
            if n == 6:
                fields[4] = b"bad binary plist"
            if n == 7:
                fields = reference(WECHAT, path, self.pref, Domain="AppDomain-com.other")
            if n == 8:
                fields[2] = None
            records.append(tuple(fields))
        records.append(reference(WECHAT, "../outside", self.pref))
        self.write("Manifest.db", manifest(records))
        self.ingest()
        mappings = self.mappings()
        self.assertEqual(len(mappings), len(records))
        self.assertEqual(Counter(r["fields"]["mapping_status"] for r in mappings),
                         Counter(["MISSING", "NAME_MISMATCH", "DUPLICATE", "DUPLICATE", "AMBIGUOUS",
                                  "SIZE_MISMATCH", "DIGEST_MISMATCH", "METADATA_INVALID", "DOMAIN_MISMATCH",
                                  "INVALID_PATH", "INVALID_PATH"]))
        self.assertFalse(any(r["fields"].get("logical_uri") for r in mappings))
        self.assertEqual(len([r for r in self.observations() if r["source_kind"] == "plist"]), 0)

    def test_late_payload_and_mutation_retire_only_its_logical_view(self):
        self.write("Manifest.db", manifest([reference(WECHAT, DB, self.data), reference(WECHAT, PREFS, self.pref)]))
        self.write(hashed(WECHAT, PREFS), self.pref)
        self.ingest()
        self.assertIn("MISSING", [r["fields"]["mapping_status"] for r in self.mappings()])
        payload = self.write(hashed(WECHAT, DB), self.data)
        self.assertEqual(self.ingest(payload)["related"], 1)
        old = next(r["fields"]["logical_uri"] for r in self.mappings() if r["fields"]["path"] == DB)
        self.assertEqual(len(list(pages(self.svc, "mobile.messages", {"text": "借书通知"}))), 1)
        payload.write_bytes(self.data+b"changed")
        self.assertFalse(list(pages(self.svc, "mobile.messages", {"text": "借书通知"})))
        with self.assertRaises(Fault):
            self.ws.resolve(old)
        self.assertTrue(any(r["source_kind"] == "plist" for r in self.observations()))
        self.ingest(payload)
        self.assertIn("SIZE_MISMATCH", [r["fields"]["mapping_status"] for r in self.mappings()])

    def test_x1_zip_replace_with_hash_wal_and_no_double_publication(self):
        generate(self.root/"samples")
        path = self.root/"samples"/"01-wal"/NAME
        domain, rel = "AppDomain-org.telegram.messenger", "Documents/cache4.db"
        data, wal = path.read_bytes(), Path(str(path)+"-wal").read_bytes()
        def archive(include):
            inputs = [(rel, data)] + ([(rel+"-wal", wal)] if include else [])
            return pack(("backup/Manifest.db", manifest([reference(domain, n, b) for n, b in inputs])),
                        *(("backup/"+hashed(domain, n), b) for n, b in inputs))
        self.write("backup.zip", archive(False))
        self.ingest()
        msg, = pages(self.svc, "mobile.messages", {"view": "raw_only", "app_family": "telegram"})
        self.assertEqual(msg["body_text"], "initial")
        self.assertEqual(self.ws.node(msg["source_uri"])["relative"], domain+"/"+rel)
        self.svc.call("questions.import", {"text": "Q1 [mobile] 请复核指定消息正文"})
        self.svc.call("answer.submit", {"qid": "Q1", "value": "initial", "uri": msg["source_uri"],
                                        "command": "逐值", "evidence": dict(kind="mobile", path=["body_text"],
                                            run_id=msg["run_id"], obs_id=msg["obs_id"])})
        self.write("backup.zip", archive(True))
        self.ingest()
        after, = pages(self.svc, "mobile.messages", {"view": "raw_only", "app_family": "telegram"})
        self.assertEqual(after["body_text"], "updated")
        self.assertTrue(after["wal_snapshot"]["wal_uri"])
        self.assertEqual(self.ws.get("question", "Q1")["state"], "STALE")
        with self.assertRaises(Fault):
            self.svc.reports.snapshot(strict=True)
        with self.assertRaises(Fault):
            self.ws.resolve(msg["source_uri"])

    def test_incremental_wal_invalidates_bound_field_but_other_signature_stays(self):
        generate(self.root/"inputs")
        path = self.root/"inputs"/"01-wal"/NAME
        domain, rel = "AppDomain-org.telegram.messenger", "Documents/cache4.db"
        data, wal = path.read_bytes(), Path(str(path)+"-wal").read_bytes()
        self.write("Manifest.db", manifest([reference(domain, rel, data), reference(WECHAT, DB, self.data)]))
        self.write(hashed(domain, rel), data)
        self.write(hashed(WECHAT, DB), self.data)
        self.ingest()
        for n, app in enumerate(("telegram", "wechat"), 1):
            msg, = pages(self.svc, "mobile.messages", {"app_family": app})
            self.svc.call("questions.import", {"text": f"Q{n} [mobile] 第 {n} 题"})
            self.svc.call("answer.submit", {"qid": f"Q{n}", "value": msg["body_text"], "uri": msg["source_uri"],
                                            "command": "复核字段", "evidence": dict(kind="mobile", path=["body_text"],
                                                run_id=msg["run_id"], obs_id=msg["obs_id"])})
        late = self.write(hashed(domain, rel+"-wal"), wal)
        self.ingest(late)
        self.assertEqual(self.ws.get("question", "Q1")["state"], "STALE")
        self.assertEqual(self.ws.get("question", "Q2")["state"], "SUBMITTED")
        self.assertEqual([m["body_text"] for m in pages(self.svc, "mobile.messages", {"app_family": "wechat"})],
                         ["借书通知"])
        self.assertFalse(list(pages(self.svc, "mobile.messages", {"app_family": "telegram"})))
        self.assertIn("COMPANION_UNRESOLVED", [r["fields"]["mapping_status"] for r in self.mappings()])
        self.ingest(self.write("Manifest.db", manifest([reference(domain, rel, data), reference(WECHAT, DB, self.data),
                                                        reference(domain, rel+"-wal", wal)])))
        msg, = pages(self.svc, "mobile.messages", {"app_family": "telegram"})
        self.assertEqual(msg["body_text"], "updated")
        self.assertEqual(self.ws.get("question", "Q1")["state"], "STALE")

    def test_unlisted_hash_like_name_reaches_ordinary_parser(self):
        unlisted = db_bytes("CREATE TABLE message(msgId,talker,content,createTime);"
                            "INSERT INTO message VALUES(1,'wx_2','独立读取',1700000000000);")
        self.write("Manifest.db", manifest([reference(WECHAT, PREFS, self.pref)]))
        self.write(hashed(WECHAT, PREFS), self.pref)
        self.write("f"*40, unlisted)
        self.ingest()
        row, = pages(self.svc, "mobile.messages", {"app_family": "wechat"})
        self.assertEqual(row["body_text"], "独立读取")
        self.assertFalse(self.ws.node(row["source_uri"])["source"])
        self.assertEqual(self.ingest()["cached"], 3)

    def test_missing_wal_payload_and_duplicate_hash_names_in_archive_hold_current(self):
        generate(self.root/"inputs")
        path = self.root/"inputs"/"01-wal"/NAME
        domain, rel = "AppDomain-org.telegram.messenger", "Documents/cache4.db"
        data, wal = path.read_bytes(), Path(str(path)+"-wal").read_bytes()
        self.write("Manifest.db", manifest([reference(domain, rel, data), reference(domain, rel+"-wal", wal)]))
        self.write(hashed(domain, rel), data)
        self.ingest()
        self.assertFalse(list(pages(self.svc, "mobile.messages", {"app_family": "telegram"})))
        self.ingest(self.write(hashed(domain, rel+"-wal"), wal))
        msg, = pages(self.svc, "mobile.messages", {"app_family": "telegram"})
        self.assertEqual(msg["body_text"], "updated")
        self.write("other.zip", pack(("Manifest.db", manifest([reference(WECHAT, DB, self.data)])),
                                     (hashed(WECHAT, DB), self.data), (file_id(WECHAT, DB), self.data)))
        self.ingest()
        self.assertIn("AMBIGUOUS", [r["fields"]["mapping_status"] for r in self.mappings()])
        self.assertFalse(list(pages(self.svc, "mobile.messages", {"app_family": "wechat"})))
