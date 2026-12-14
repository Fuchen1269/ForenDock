import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from forendock.protocol import Fault
from forendock.service import Service
from forendock.tool_hub import CATEGORIES
from forendock.workspace import digest
from scripts.gen_fixtures import OUTPUT


class FakeRunner:
    def __init__(self):
        self.calls = []

    def __call__(self, args, *, timeout):
        self.calls.append((args, timeout))
        return 0, "Fixture v2.4.0"


class ToolTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.runner = FakeRunner()
        self.service = Service(self.base/"case", runner=self.runner, which=lambda _: None)
        self.addCleanup(self.service.close)
        self.ws, self.tools = self.service.ws, self.service.tools
        self.pcap = self.ws.register(OUTPUT/"sample/trace.pcap", kind="pcap")
        self.raw = self.ws.register(OUTPUT/"sample/disk.raw", kind="raw")

    def test_all_domains(self):
        self.assertEqual(len(set(CATEGORIES.values()))-1, 8)
        self.assertGreaterEqual(len(CATEGORIES)-4, 30)
        cursor, ids = 0, set()
        while cursor is not None:
            page = self.tools.list(cursor)["data"]
            ids.update(item["id"] for item in page["items"])
            cursor = page["next"]
        self.assertEqual(ids, set(CATEGORIES))
        self.assertEqual(len(self.tools.probe_all()["data"]["statuses"]), len(ids))
        self.assertEqual(self.runner.calls, [])

    def test_gui_disposable_copy(self):
        app = self.base/"wireshark"
        app.write_bytes(b"fake placeholder")
        app.chmod(0o700)
        self.tools.set_path("wireshark-gui", str(app))
        src = Path(self.pcap["path"])
        preview = self.tools.launch("wireshark-gui", self.pcap["uri"])
        self.assertFalse(Path(preview["data"]["argv"][-1]).exists())
        self.assertFalse(preview["data"]["executed"])
        output = self.tools.launch("wireshark-gui", self.pcap["uri"], True)
        self.assertTrue(output["data"]["executed"])
        copy = Path(output["artifact_path"])
        self.assertTrue(copy.is_relative_to(self.ws.derived))
        self.assertEqual(self.runner.calls, [([str(app), str(copy)], 15)])
        self.assertEqual(digest(copy), digest(src))
        copy.write_bytes(b"modified by mock")
        self.assertEqual(digest(src), self.pcap["sha256"])
        self.assertTrue(Path(str(copy)+".provenance.json").is_file())
        with self.assertRaises(Fault):
            self.tools.launch("wireshark-gui", self.raw["uri"])
        with self.assertRaises(Fault):
            self.tools.set_path("winhex", str(app))
        with patch.object(self.tools, "gui_path", return_value=None):
            self.assertFalse(self.tools.launch("winhex", self.raw["uri"], True)["data"]["executed"])

    def test_cli_result(self):
        with patch.object(self.tools, "which", return_value="/opt/example/capinfos"):
            out = self.tools.run("capinfos", self.pcap["uri"])
        self.assertEqual(self.runner.calls[0][0][1:3], ["-c", "-u"])
        self.assertTrue(Path(out["artifact_path"]).is_relative_to(self.ws.derived))
        self.assertEqual(self.ws.node(out["data"]["uri"])["source"], self.pcap["uri"])
        self.assertFalse(self.tools.run("capinfos", self.pcap["uri"])["data"]["available"])

    def test_fixed_template_per_binary_and_type(self):
        with patch.object(self.tools, "which", side_effect=lambda name: "/opt/fake/"+name):
            self.assertEqual(self.tools.describe("tsk")["template"], ["mmls", "-B", "<copy>"])
            job = self.tools.run("tsk", self.raw["uri"])
            self.assertTrue(job["data"]["available"])
            self.assertEqual(self.runner.calls[-1][0][0:2], ["/opt/fake/mmls", "-B"])
            self.assertNotIn(self.raw["path"], self.runner.calls[-1][0])
            detail = json.loads(Path(job["artifact_path"]).read_bytes())
            self.assertEqual(detail["sha256"], self.raw["sha256"])
            self.assertEqual(detail["lines"], ["Fixture v2.4.0"])
            with self.assertRaisesRegex(Fault, "格式"):
                self.tools.run("tsk", self.pcap["uri"])
            image = self.base/"sample.E01"
            image.write_bytes(b"EVF\x09\x0d\x0a\xff\x00"+bytes(32))
            ewf = self.ws.register(image, kind="ewf")
            self.tools.run("ewfmount", ewf["uri"])
            self.assertEqual(self.runner.calls[-1][0][0:2], ["/opt/fake/ewfinfo", "-m"])
        with patch.object(self.tools, "which", side_effect=lambda n: "/opt/fake/"+n if n in ("fls", "ewfmount") else None):
            for id, node in [("tsk", self.raw), ("ewfmount", ewf)]:
                self.assertEqual(self.tools.describe(id)["mode"], "inventory")
                self.assertFalse(self.tools.run(id, node["uri"])["data"]["available"])
        self.assertEqual(len(self.runner.calls), 2)

    def test_queued_cli_cancellation_retry_and_result(self):
        engine = self.service.engine
        started, release = threading.Event(), threading.Event()
        real = self.tools._working_copy
        def hold(*args):
            started.set()
            release.wait(3)
            return real(*args)
        def drain():
            engine.scheduler.submit(lambda: None).result(timeout=4)
        request = {"id": "capinfos", "uri": self.pcap["uri"]}
        with patch.object(self.tools, "which", return_value="/opt/fake/capinfos"), \
                patch("forendock.engine.ASYNC_COPY_SIZE", 1):
            with patch.object(self.tools, "_working_copy", side_effect=hold):
                queued = self.service.call("tools.run", request)["data"]
                self.assertTrue(queued["queued"])
                self.assertTrue(started.wait(3))
                engine.cancel(queued["job"])
                release.set()
                drain()
                self.assertEqual(engine.get(queued["job"])["data"]["state"], "CANCELLED")
                self.assertFalse(self.runner.calls)
            retry = engine.retry(queued["job"])["data"]
            drain()
            done = engine.get(retry["id"])
            self.assertEqual(done["data"]["state"], "SUCCEEDED", done)
            self.assertEqual(set(done["data"]["stages"]), {"copy", "verify", "invoke", "recheck"})
            self.assertEqual(done["data"]["retry_of"], queued["job"])
            self.assertEqual(self.ws.resolve(done["data"]["output_uri"]), Path(done["artifact_path"]))
        self.assertFalse(list(self.ws.derived.glob("cli-*")))

    def test_vm(self):
        vm = self.service.vm
        out = vm.plan(self.raw["uri"], "web-1")
        plan = json.loads(Path(out["artifact_path"]).read_text())
        self.assertTrue(plan["dry_run"])
        self.assertEqual(vm.detail("web-1")["data"], plan)
        with self.assertRaises(Fault):
            vm.detail("../bad")
        self.assertNotIn(self.raw["path"], str(plan["boot"]))
        self.assertIn("session.qcow2", str(plan["boot"]))
        self.assertIn("qcow2", plan["create"])
        self.assertFalse(plan["network"]["connected"])
        self.assertFalse(Path(out["data"]["overlay"]).exists())
        vmx = Path(out["data"]["vmx"]).read_text()
        self.assertIn("independent-nonpersistent", vmx)
        self.assertNotIn(self.raw["path"], vmx)
        self.assertTrue(out["data"]["linked"])
        parent, child = Path(plan["vmware_prepare"][-1]), Path(plan["vmware_link"][-1])
        self.assertEqual(parent.parent, Path(out["artifact_path"]).parent)
        self.assertEqual(parent.parent, child.parent)
        self.assertEqual(plan["vmware_prepare"][-2], self.raw["path"])
        link = plan["vmware_link"]
        self.assertEqual(link[link.index("-F")+1], "vmdk")
        self.assertEqual(link[link.index("-b")+1], parent.name)
        self.assertNotIn(self.raw["path"], link)
        self.assertNotIn(parent.name, vmx)
        self.assertIn('fileName = "' + child.name + '"', vmx)
        self.assertFalse(parent.exists() or child.exists())
        self.assertEqual(digest(Path(out["artifact_path"])), out["data"]["plan_sha256"])
        self.assertEqual(digest(Path(out["data"]["vmx"])), out["data"]["vmx_sha256"])
        self.assertEqual(vm.plan(self.raw["uri"], "web-1")["data"]["owner"], "agent")
        vm.control("web-1", "take", "human")
        for action in ("start", "release", "snapshot", "rollback"):
            with self.assertRaises(Fault):
                vm.control("web-1", action, "agent")
        vm.control("web-1", "start", "human")
        vm.control("web-1", "snapshot", "human", "baseline")
        vm.control("web-1", "stop", "human")
        restored = vm.control("web-1", "rollback", "human", "baseline")
        self.assertEqual(restored["data"]["state"], "preview")
        vm.control("web-1", "release", "human")
        with self.assertRaises(Fault):
            vm.plan(self.raw["uri"], "../../root")
        with self.assertRaises(Fault):
            vm.plan(self.pcap["uri"], "bad")
        self.assertFalse(self.runner.calls)

    def test_vm_preview_detects_modified_configuration_and_preserves_existing_files(self):
        vm = self.service.vm
        for field in ("plan", "vmx"):
            entry = vm.plan(self.raw["uri"], field)["data"]
            vm.control(field, "take", "human")
            target = Path(entry[field])
            target.write_bytes(target.read_bytes()+b" ")
            with self.assertRaisesRegex(Fault, "计划已变化"):
                vm.detail(field)
            with self.assertRaisesRegex(Fault, "计划已变化"):
                vm.control(field, "start", "human")
            self.assertEqual(vm.control(field, "release", "human")["data"]["owner"], "agent")
            with self.assertRaises(Fault):
                vm.plan(self.raw["uri"], field)
        directory = self.ws.overlays/"unmanaged"
        directory.mkdir()
        prior = directory/"protected.vmx"
        prior.write_bytes(b"keep")
        with self.assertRaisesRegex(Fault, "已有其他配置"):
            vm.plan(self.raw["uri"], "unmanaged")
        self.assertEqual(prior.read_bytes(), b"keep")
        self.assertFalse(self.runner.calls)

    def test_cli_never_hands_off_the_original(self):
        src = Path(self.pcap["path"])

        def replace_copy(args, timeout):
            path = Path(args[-1])
            self.assertTrue(path.is_relative_to(self.ws.derived))
            self.assertEqual(path.read_bytes(), src.read_bytes())
            self.assertFalse(path.samefile(src))
            path.write_bytes(b"tool output")
            return 0, "ok"

        with patch.object(self.tools, "which", return_value="/opt/fake/capinfos"), \
                patch.object(self.tools, "runner", replace_copy):
            with self.assertRaisesRegex(Fault, "副本"):
                self.tools.run("capinfos", self.pcap["uri"])
        self.assertEqual(digest(src), self.pcap["sha256"])
        self.assertFalse(list(self.ws.derived.glob("cli-*")))

    def test_handoff_and_all_native_categories(self):
        from forendock.tool_hub import NATIVE
        entries, cursor = [], 0
        while cursor is not None:
            page = self.service.call("tools.native", {"cursor": cursor})["data"]
            entries.extend(page["items"])
            cursor = page["next"]
        self.assertEqual(len({r["id"] for r in entries}), 24)
        self.assertEqual({r["category"] for r in entries}, set(NATIVE))
        apk = self.ws.register(OUTPUT/"sample/mobile.apk", kind="apk")
        planned = self.tools.launch("android-emulator", apk["uri"], prepare=True)
        self.assertFalse(planned["data"]["executed"])
        self.assertTrue(planned["data"]["prepared"])
        doc = json.loads(Path(planned["artifact_path"]).read_bytes())
        self.assertEqual(doc["imports"], str(self.ws.imports))
        self.assertEqual(doc["source"], apk["uri"])
        self.assertNotIn(apk["path"], doc["argv"])
        self.assertEqual(digest(Path(doc["sample"])), apk["sha256"])
        self.assertEqual(json.loads(Path(doc["sample"]+".provenance.json").read_bytes())["source_sha256"],
                         apk["sha256"])
        with self.assertRaises(Fault):
            self.tools.launch("android-emulator", apk["uri"], True, True)
        self.assertFalse(self.runner.calls)

    def test_scoped_binding_and_probe_results(self):
        apps = self.base/"trusted"
        for scope in ("global", "case"):
            folder = apps/scope/"tools"
            folder.mkdir(parents=True)
            for id, name in [("capinfos", "capinfos"), ("wireshark-gui", "wireshark")]:
                tool = folder/name
                tool.write_text("fake path")
                tool.chmod(0o700)
                self.tools.set_path(id, str(tool), scope)
                effective = self.tools.describe(id)
                self.assertEqual(effective["path"], str(tool))
                self.assertEqual(effective["origin"], scope)
                self.assertEqual(effective["binding"], str(tool) if scope == "case" else "")
                self.assertEqual(self.tools.describe(id, "global")["path"], str(apps/"global/tools"/name))
        for scope in ("global", "case"):
            data = self.tools.probe("capinfos", scope)["data"]
            self.assertEqual(data["version"], "2.4.0")
            self.assertEqual(self.runner.calls[-1][0][0], str(apps/scope/"tools/capinfos"))
        self.tools.set_path("capinfos", "", "case")
        self.assertEqual(self.tools.describe("capinfos")["origin"], "global")
        self.assertEqual(self.tools.describe("capinfos")["binding"], "")
        with self.assertRaises(Fault):
            self.tools.list(scope="another-case")
