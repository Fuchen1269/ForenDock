import json
import tempfile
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
