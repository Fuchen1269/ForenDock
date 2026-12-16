"""S8. Streamed, scoped review material and independent answer reconstruction."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from forendock.project_hub import ProjectHub
from forendock.protocol import BUDGET, Fault, encode
from tests.s15_cases import identity


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.open()
        self.addCleanup(lambda:self.hub.close())

    def open(self):
        self.hub = ProjectHub(self.base/"hub",watch=False)
        self.id = self.hub.active
        self.ws = self.hub.services[self.id].ws

    def call(self,method,**params):
        data = self.hub.call(method,params)["data"]
        self.assertLessEqual(len(encode(data)),BUDGET)
        return data

    def export(self,include=False):
        reply = self.hub.call("project.export",dict(id=self.id,include_evidence=include))
        path = Path(reply["artifact_path"])
        doc = reply["data"]
        self.assertEqual(doc["sha256"],hashlib.sha256(path.read_bytes()).hexdigest())
        return path,doc["package"]

    def verify(self,package,**params):
        return self.call("project.verify",id=self.id,package=package,**params)

    def install(self,path,body):
        path.write_bytes(encode(dict(name="离线谈话",id=12,type="personal_chat",messages=[
            dict(id=17,text=body,date_unixtime="1704067200")])))
        original = identity(path)
        job = self.call("case.import",path=str(path),wait=True)
        self.assertEqual(job["state"],"SUCCEEDED")
        self.assertEqual(identity(path),original)
        return self.call("vfs.list",filter=path.name)["items"][0]["uri"]

    def test_round_trip_a_b_a_answers_historical_files_and_reopen(self):
        src = self.base/"result.json"
        uri = self.install(src,"版本甲")
        before = identity(src)
        self.call("questions.import",text="Q1 [mobile] 消息 ID 17 的正文\nQ2 [mobile] 其他设备")
        job = self.call("investigation.start",qid="Q1",uri=uri,wait=True)
        candidate, = self.call("investigation.get",id=job["id"])["items"]
        self.call("investigation.sign",id=job["id"],candidate=0,digest=candidate["digest"],reviewer="教员",
                  reason="对回原始记录")
        for entry in ("账户=示例","token=示例","password=示例","session=示例","校验值=示例"):
            self.call("clue.add",text=entry,uri=uri)
        index,ip = self.export()
        with zipfile.ZipFile(index) as z:
            self.assertEqual(len(json.loads(z.read("clue.json"))),5)
            self.assertFalse(any(name.startswith("objects/") for name in z.namelist()))
        self.assertTrue(self.verify(ip)["answers_rebuilt"])
        full,fp = self.export(True)
        with zipfile.ZipFile(full) as z:
            info = json.loads(z.read("delivery.json"))
            self.assertEqual(info["review"]["human_signature"],1)
            self.assertGreaterEqual(info["review"]["mobile_observations"],1)
            self.assertTrue(json.loads(z.read("review/human_signature.jsonl"))["body"]["reviewer"])
            self.assertEqual(json.loads(z.read("answers.json")),{"Q1":"版本甲","Q2":""})
            self.assertEqual(z.read("objects/"+self.ws.node(uri)["sha256"]),src.read_bytes())
            self.assertNotIn("case.db",z.namelist())
        self.assertEqual(identity(src),before)
        self.install(src,"版本乙")
        stale,sp = self.export()
        self.assertFalse(self.verify(sp)["answers_rebuilt"])
        with zipfile.ZipFile(stale) as z:
            self.assertNotIn("answers.json",z.namelist())
            self.assertEqual(json.loads(z.read("answer.json"))[0]["value"],"版本甲")
        self.install(src,"版本甲")
        self.hub.close()
        self.open()
        self.assertEqual(self.ws.require("question","Q1")["state"],"STALE")
        old = self.verify(fp)
        self.assertTrue(old["verified"] and old["answers_rebuilt"])
        self.assertEqual(old["contained"],old["current"])
        self.assertGreater(old["unavailable"],0)
        self.assertFalse(old["case_restorable"])
        self.assertEqual(len(self.call("project.packages",id=self.id)["items"]),3)
        self.assertEqual(self.ws.db.execute("PRAGMA quick_check").fetchone()[0],"ok")

    def test_deduplicated_content_retains_all_sources_and_derived_proof(self):
        raw = b"\xff\x00\x1a"+bytes(range(256))*150
        nodes = []
        for name in ("中文名称","second","third"):
            file = self.base/name
            file.write_bytes(raw)
            nodes.append(self.ws.register(file))
        derived = self.ws.derive(nodes[0]["uri"],"sample.bin",lambda out:out.write(raw),"unknown",
                                 metadata={"operation":"复核副本"})
        original = identity(Path(derived["path"]))
        full,package = self.export(True)
        checked = self.verify(package)
        self.assertEqual((checked["current"],checked["contained"],checked["unavailable"]),(4,4,0))
        with zipfile.ZipFile(full) as z:
            self.assertEqual(len([p for p in z.namelist() if p.startswith("objects/")]),1)
            entries = list(map(json.loads,z.read("evidence.jsonl").splitlines()))
            self.assertEqual(len({item["uri"] for item in entries}),4)
            self.assertEqual(json.loads(z.read(entries[-1]["provenance"]))["source"],nodes[0]["uri"])
        self.assertEqual(identity(Path(derived["path"])),original)
        Path(nodes[0]["path"]).write_bytes(b"outside")
        self.assertEqual(self.verify(package)["unavailable"],2)
        with self.assertRaisesRegex(Fault,"复读"):
            self.export(True)
        self.assertEqual(len(self.call("project.packages",id=self.id)["items"]),1)

    def test_s8_event_retention_and_audit_continuity(self):
        with self.ws.transaction():
            initial = self.ws.db.execute("SELECT max(seq) FROM events").fetchone()[0] or 0
            for seq in range(initial,10240):
                self.ws.emit("INDEX_UPDATED",dict(ordinal=seq))
        self.assertTrue(self.call("events.poll")["gap"])
        self.assertEqual(self.ws.db.execute("SELECT min(seq),count(*) FROM events").fetchone()[:],(241,10000))
        _,package = self.export()
        self.assertEqual(self.verify(package)["audit_rows"],10240)

    def test_reject_unregistered_paths_modified_bundles_and_cross_case(self):
        file,package = self.export()
        with self.assertRaises(Fault):
            self.verify("../"+package)
        other = self.call("project.create",name="新案件")
        with self.assertRaises(Fault):
            self.call("project.verify",id=other["id"],package=package)
        original = file.read_bytes()
        file.write_bytes(original[:-12]+bytes(12))
        with self.assertRaisesRegex(Fault,"整体摘要"):
            self.verify(package)

    def test_missing_issues_have_replayable_pages(self):
        for i in range(33):
            path = self.base/f"source{i}"
            path.write_bytes(encode(i))
            self.ws.register(path)
            path.write_bytes(b"external")
        _,package = self.export()
        report = self.verify(package)
        self.assertEqual(report["unavailable"],33)
        self.assertEqual(report["issues"],67)
        seen = report["items"][:]
        with self.assertRaises(Fault):
            self.verify(package,cursor=report["next"])
        while report["next"] is not None:
            report = self.verify(package,cursor=report["next"],check=report["check"])
            seen.extend(report["items"])
        self.assertEqual(len(seen),67)
