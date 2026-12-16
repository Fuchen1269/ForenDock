import hashlib
import json
import tempfile
import threading
import time
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from forendock.engine import DAG, TERMINAL
from forendock.ipc import DESCRIPTOR, LocalServer, call
from forendock.project_hub import ProjectHub
from forendock.protocol import Fault, encode
from scripts.gen_fixtures import OUTPUT, generate


class ProjectTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "hub"
        self.hub = ProjectHub(self.root, watch=False)
        self.addCleanup(lambda: self.hub.close())
        self.first = self.hub.active
        self.s = self.hub.services[self.first]
        self.source = OUTPUT / "sample"

    def query(self, method, **params):
        return self.hub.call(method, params)["data"]

    def wait_job(self, id):
        until = time.monotonic() + 5
        while time.monotonic() < until:
            info = self.query("job.get", id=id)
            if info["state"] in TERMINAL:
                return info
            time.sleep(0.01)
        self.fail("job took more than 5 seconds")

    def test_isolation(self):
        for name in ("raw_evidence", "derived", "overlays", "imports", "logs", "agent_sessions"):
            self.assertTrue((self.s.ws.root/name).is_dir())
        orig = self.s.ws.register(self.source/"label.jpg")
        self.query("clue.add", text="第一组")
        self.query("settings.update", patch={"model": "local"})
        second = self.query("project.create", name="另案")["id"]
        new = self.hub.services[second].ws
        copy = new.register(self.source/"label.jpg")
        self.assertNotEqual(orig["uri"], copy["uri"])
        self.assertEqual(orig["sha256"], copy["sha256"])
        self.assertEqual(self.query("clue.list")["items"], [])
        self.assertEqual(self.query("settings.get")["values"]["model"], "")
        with self.assertRaises(Fault):
            self.query("vfs.resolve", uri=orig["uri"])
        for path in (self.s.ws.root/"case.db", self.s.ws.raw, self.s.ws.derived,
                     self.root, self.s.ws.logs, self.root/"projects.json", self.base):
            with self.subTest(path=path), self.assertRaises(Fault):
                self.query("case.import", path=str(path))
        with self.assertRaises(Fault):
            self.hub.call("clue.add", {"text": "过期请求"}, project=self.first)
        self.query("project.open", id=self.first)
        self.assertEqual(self.query("clue.list")["items"][0]["text"], "第一组")

    def test_manage_and_restore(self):
        self.query("project.edit", id=self.first, name="杭州", description="西湖")
        with self.assertRaises(Fault):
            self.query("project.archive", id=self.first)
        other = self.query("project.create", name="嘉兴")["id"]
        self.query("project.archive", id=self.first)
        with self.assertRaises(Fault):
            self.query("project.open", id=self.first)
        self.hub.close()
        self.hub = ProjectHub(self.root, watch=False)
        self.assertEqual(self.hub.active, other)
        self.query("project.archive", id=self.first, restore=True)
        self.query("project.open", id=self.first)
        self.assertEqual(self.query("case.status")["name"], "杭州")
        self.query("project.open", id=other)
        self.query("project.archive", id=self.first)
        with self.assertRaises(Fault):
            self.query("project.delete", id=self.first, confirm="wrong")
        self.query("project.delete", id=self.first, confirm="杭州")
        self.assertEqual(len(self.query("project.list")["items"]), 1)
        self.assertTrue((self.root/"trash"/self.first/"case.db").exists())

    def test_scoped_auth(self):
        server = LocalServer(self.hub).start()
        t = threading.Thread(target=server.serve, daemon=True)
        t.start()
        try:
            folder = self.s.ws.root
            second = call(self.root, "project.create", {"name": "B"})["data"]["id"]
            path2 = self.hub.services[second].ws.root
            def token(path):
                return json.loads((path/DESCRIPTOR).read_bytes())["auth"]
            self.assertNotEqual(token(folder), token(path2))
            self.assertNotEqual(token(folder), token(self.root))
            call(folder, "clue.add", {"text": "专属"})
            self.assertEqual(call(self.root, "clue.list")["data"]["items"], [])
            self.assertEqual(call(folder, "case.status")["data"]["project"], self.first)
            with self.assertRaises(Fault):
                call(folder, "project.open", {"id": second})
            with self.assertRaises(Fault):
                call(folder, "settings.reset", {"scope": "global"})
            raw = self.s.ws.register(self.source/"mobile.apk", kind="apk")
            job = self.s.call("tools.launch", {"uri": raw["uri"], "id": "android-emulator",
                                              "prepare": True, "background": True})["data"]["job"]
            self.s.engine.scheduler.submit(lambda: None).result(timeout=4)
            self.assertEqual(self.s.engine.get(job)["data"]["state"], "SUCCEEDED")
            with self.assertRaisesRegex(Fault, "工作台"):
                call(folder, "job.retry", {"id": job})
            with self.assertRaises(Fault):
                call(self.root, "case.status", project=self.first)
            self.query("project.archive", id=self.first)
            self.assertFalse((folder/DESCRIPTOR).exists())
        finally:
            server.stop()
            t.join(3)
            server.close()

    def test_settings(self):
        defaults = self.query("settings.get")["values"]
        self.query("settings.update", scope="global", patch={"workers": 2, "projects_dir": "other",
                                                           "endpoint": "http://localhost:8080/v1"})
        self.query("settings.update", patch={"workers": 3, "agent": "pi"})
        self.assertEqual(self.query("settings.get")["values"]["workers"], 3)
        self.assertEqual(self.query("settings.get", scope="global")["values"]["workers"], 2)
        created = self.query("project.create", name="second")
        self.assertEqual(created["folder"], "other")
        self.assertEqual(self.query("settings.get")["values"]["workers"], 2)
        self.hub.close()
        self.hub = ProjectHub(self.root, watch=False)
        self.query("project.open", id=self.first)
        self.assertEqual(self.query("settings.get")["values"]["agent"], "pi")
        self.query("settings.reset")
        self.assertEqual(self.query("settings.get")["values"]["workers"], 2)
        self.query("settings.reset", scope="global")
        self.assertEqual(self.query("settings.get")["values"], defaults)
        for change in [{"workers": True}, {"workers": 20}, {"timezone": "UTC+25:00"},
                       {"agent": "unregistered"}, {"endpoint": "https://user:x@example.test"},
                       {"projects_dir": "../escape"}, {"endpoint": "file:///tmp/a"}]:
            with self.assertRaises(Fault):
                self.query("settings.update", patch=change, scope="global")

    def test_ingest_and_export(self):
        first = self.query("case.import", path=str(self.source), wait=True)
        self.assertEqual(first["state"], "SUCCEEDED", first)
        self.assertEqual(first["progress"], 100)
        self.assertEqual(first["stages"].keys(), DAG.keys())
        index = json.loads(self.s.engine.index.path.read_bytes())
        self.assertEqual(len(index["items"]), first["files"]+2+22+1)  # FAT, archives and iOS mapping
        self.assertEqual(len({row["uri"] for row in index["items"]}), len(index["items"]))
        self.assertEqual(self.query("review.list")["items"][0]["status"], "pending")
        second = self.query("case.import", path=str(self.source), wait=True)
        self.assertEqual(second["cached"], first["files"])
        count = 0
        cursor = 0
        while cursor is not None:
            data = self.query("analysis.search", cursor=cursor)
            self.assertLessEqual(len(encode(data)), 4000)
            count += len(data["items"])
            cursor = data["next"]
        self.assertEqual(count, self.query("analysis.stats")["total"])
        self.assertTrue(self.query("analysis.search", filter="shop.example.test")["items"])
        events = self.s.ws.db.execute("SELECT count(*) FROM events WHERE kind='JOB_PROGRESS'").fetchone()[0]
        self.assertGreater(events, 5)
        package = self.hub.call("project.export", {"id": self.first})["artifact_path"]
        with zipfile.ZipFile(package) as z:
            self.assertIn("case_manifest.json", z.namelist())
            self.assertIn("evidence.jsonl", z.namelist())
            audit = [json.loads(row) for row in z.read("audit.jsonl").splitlines()]
            self.assertGreater(len(audit), 1)
            self.assertEqual(audit[0]["checksum"], audit[1]["previous"])
            for name in ("case.db", DESCRIPTOR, "ledger.sqlite"):
                self.assertNotIn(name, z.namelist())

    def test_export_uses_current_case_snapshot_instead_of_old_files(self):
        label = self.base/"view.jpg"
        label.write_bytes((self.source/"label.jpg").read_bytes())
        self.query("case.import", path=str(label), wait=True)
        uri = self.query("vfs.list", filter=label.name)["items"][0]["uri"]
        self.query("questions.import", text="Q1 [鉴伪] 图片编号")
        self.query("answer.submit", qid="Q1", value="A11", command="初查", uri=uri)
        self.query("report.export", format="json")
        self.query("answer.submit", qid="Q1", value="A17", command="复查", uri=uri)
        root = self.s.ws.root
        (root/"writeup.md").write_text("上一次导出")
        (root/"case_manifest.json").write_text("{}")
        data = self.hub.call("project.export", {"id": self.first})
        self.assertTrue(data["data"]["reports"])
        with zipfile.ZipFile(data["artifact_path"]) as z:
            self.assertEqual(json.loads(z.read("answers.json")), {"Q1": "A17"})
            self.assertIn("A17", z.read("writeup.md").decode())
            self.assertEqual(len(json.loads(z.read("answer.json"))), 2)
            manifest = json.loads(z.read("case_manifest.json"))
            self.assertEqual(manifest["items"][0]["uri"], uri)
            self.assertEqual(z.read("audit.jsonl"), (root/"logs/audit.jsonl").read_bytes())
            sums = dict(line.split("  ")[::-1] for line in z.read("SHA256SUMS").decode().splitlines())
            self.assertEqual(set(sums), set(z.namelist()) - {"SHA256SUMS"})
            for name, checksum in sums.items():
                self.assertEqual(hashlib.sha256(z.read(name)).hexdigest(), checksum)
        self.assertEqual(json.loads((root/"answers.json").read_bytes()), {"Q1": "A11"})
        self.assertEqual((root/"writeup.md").read_text(), "上一次导出")

        label.write_bytes(b"changed")
        invalid = self.hub.call("project.export", {"id": self.first})
        self.assertFalse(invalid["data"]["reports"])
        self.assertIn("复核", invalid["hints"][-1])
        with zipfile.ZipFile(invalid["artifact_path"]) as z:
            self.assertFalse(json.loads(z.read("report_status.json"))["reports"])
            self.assertEqual(len(json.loads(z.read("answer.json"))), 2)
            self.assertFalse(any(name.startswith(("answers.", "writeup.")) for name in z.namelist()))

    def test_export_refuses_damaged_audit_and_never_publishes_partial_zip(self):
        self.query("clue.add", text="演示线索")
        self.s.ws.db.execute("UPDATE events SET body='{}' WHERE kind='CLUE_ADDED'")
        with self.assertRaisesRegex(Fault, "事件内容"):
            self.hub.call("project.export", {"id": self.first})
        self.s.ws.db.execute("UPDATE audit SET previous='bad' WHERE seq=1")
        with self.assertRaisesRegex(Fault, "审计摘要"):
            self.hub.call("project.export", {"id": self.first})
        self.assertEqual(list((self.root/"exports").iterdir()), [])

    def test_export_keeps_original_case_pinned_without_blocking_other_cases(self):
        self.query("clue.add", text="第一案")
        entered, release = threading.Event(), threading.Event()
        write = self.s.engine.index.write_manifest

        def pause(db, stream):
            entered.set()
            self.assertTrue(release.wait(5))
            write(db, stream)

        with patch.object(self.s.engine.index, "write_manifest", pause), ThreadPoolExecutor(1) as pool:
            pending = pool.submit(self.hub.call, "project.export", {"id": self.first})
            try:
                self.assertTrue(entered.wait(2))
                self.query("project.create", name="另一案")
                self.query("clue.add", text="只在第二案")
                self.assertFalse(pending.done())
                with self.assertRaisesRegex(Fault, "活动请求"):
                    self.query("project.archive", id=self.first)
            finally:
                release.set()
            with zipfile.ZipFile(pending.result(timeout=2)["artifact_path"]) as z:
                self.assertEqual([r["text"] for r in json.loads(z.read("clue.json"))], ["第一案"])
        self.query("project.archive", id=self.first)

    def test_job_state_and_retry(self):
        empty = self.base/"empty"
        empty.mkdir()
        job = self.query("case.import", path=str(empty), wait=True)
        self.assertEqual(job["state"], "FAILED")
        (empty/"test").write_text("now present")
        retried = self.wait_job(self.query("job.retry", id=job["id"])["id"])
        self.assertEqual(retried["state"], "SUCCEEDED")
        self.assertEqual(retried["retry_of"], job["id"])
        started, release = threading.Event(), threading.Event()
        def delayed(path, base, check):
            started.set()
            release.wait(3)
            check()
        with patch.object(self.s.engine, "_fingerprint", side_effect=delayed):
            running = self.query("case.import", path=str(empty))["id"]
            self.assertTrue(started.wait(2))
            queued = self.query("case.import", path=str(empty))["id"]
            self.query("job.cancel", id=queued)
            self.query("job.cancel", id=running)
            release.set()
            self.assertEqual(self.wait_job(queued)["state"], "CANCELLED")
            self.assertEqual(self.wait_job(running)["state"], "CANCELLED")

    def test_import_stability(self):
        sample = self.s.ws.imports/"回流.txt"
        sample.write_text("a")
        (self.s.ws.imports/"unsafe").symlink_to(self.source/"ledger.sqlite")
        (self.s.ws.imports/"still.part").write_text("a")
        def scan():
            return self.s.engine.scan(stability=True)["data"]["queued"]
        self.assertFalse(scan())
        sample.write_text("ab")
        self.assertFalse(scan())
        jobs = scan()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(self.wait_job(jobs[0])["origin"], "imports")
        self.assertFalse(scan())
        self.assertFalse(self.query("imports.scan")["queued"])
        sample.write_text("abc")
        self.assertEqual(len(self.query("imports.scan")["queued"]), 1)

    def test_deployment_variants_wait_for_stable_inbox_and_ignore_staging(self):
        inbox = self.s.ws.imports
        for name in (".env.production.local", ".env.part", ".env.production.TMP", ".env.test.swp",
                     ".env.production~", ".hidden"):
            (inbox/name).write_bytes(b"APP_PORT=8080\n")
        def stable_jobs():
            return self.s.engine.scan(stability=True)["data"]["queued"]
        self.assertFalse(stable_jobs())
        (inbox/".env.production.local").write_bytes(b"APP_PORT=8111\nAPP_NAME=west\n")
        self.assertFalse(stable_jobs())
        job, = stable_jobs()
        self.assertEqual(self.wait_job(job)["state"], "SUCCEEDED")
        self.assertFalse(self.query("imports.scan")["queued"])
        node, = self.query("vfs.list")["items"]
        self.assertEqual(node["name"], ".env.production.local")
        facts = self.query("analysis.search", kind="environment_entry", uri=node["uri"])["items"]
        self.assertEqual([(f["line"], f["data"]["value"]) for f in facts], [(1, "8111"), (2, "west")])

    def test_returned_subdirectories_and_staging(self):
        inbox = self.s.ws.imports
        staged = inbox/".pending"/"irrelevant.jpg"
        staged.parent.mkdir()
        staged.write_bytes(b"staging")
        for name in ("one", "two"):
            config = inbox/name/"etc"/"os-release"
            config.parent.mkdir(parents=True)
            config.write_bytes((self.source/"computer/UOS/etc/os-release").read_bytes())
        ids = self.query("imports.scan")["queued"]
        self.assertEqual(len(ids), 2)
        for job in ids:
            self.assertEqual(self.wait_job(job)["state"], "SUCCEEDED")
        rows = self.query("vfs.list")["items"]
        self.assertEqual({r["relative"] for r in rows}, {"one/etc/os-release", "two/etc/os-release"})
        os_fact, = self.query("analysis.search", kind="os", filter="two/etc")["items"]
        self.assertEqual(os_fact["relative"], "two/etc/os-release")
        retry = self.query("job.retry", id=ids[0])
        self.assertEqual(self.wait_job(retry["id"])["origin"], "imports")

    def test_demo_catalog_only_and_modified_source_refused(self):
        root = self.base/"demo"
        fixtures = root/"tests/fixtures"
        hashes = generate(fixtures)["sha256"]
        source = fixtures/"sample"
        (source/"unrelated.dat").write_text("private")
        with patch("forendock.project_hub.ROOT", root):
            result = self.query("project.demo")
            job = self.wait_job(result["job"]["id"])
            self.assertEqual((job["state"], job["origin"], job["files"]), ("SUCCEEDED", "demo", len(hashes)))
            self.assertEqual(self.query("vfs.list", filter="unrelated")["items"], [])
            original_uri = self.query("vfs.list", filter="disk.raw")["items"][0]["uri"]
            # The same demo is shipped both in source form and in a native application.
            other = self.base/"bundle"
            self.assertEqual(generate(other/"tests/fixtures")["sha256"], hashes)
            with patch("forendock.project_hub.ROOT", other):
                reopened = self.query("project.demo")
                self.assertEqual(reopened["project"], result["project"])
                self.assertEqual(self.wait_job(reopened["job"]["id"])["cached"], len(hashes))
                self.assertEqual([n["uri"] for n in self.query("vfs.list", filter="disk.raw")["items"]], [original_uri])
            (source/"disk.raw").write_bytes(b"modified")
            with self.assertRaises(Fault):
                self.query("job.retry", id=job["id"])
            self.query("project.open", id=self.first)
            with self.assertRaises(Fault):
                self.query("project.demo")
            self.assertEqual(self.hub.active, self.first)
            self.assertFalse(self.query("job.list")["items"])
