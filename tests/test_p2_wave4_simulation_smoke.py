"""Synthetic, case-local inputs. No guest, network or installed hypervisor required."""
import hashlib
import json
import os
import shutil
import stat
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from forendock.mcp import content, response
from forendock.protocol import BUDGET, FRAME, Fault, encode
from forendock.service import Service
from forendock.simulation import Simulation
from forendock.tools import Runner
from forendock.workspace import digest, fingerprint
from scripts.gen_fixtures import android_sparse
from tests.virtual_cases import qcow as standalone_qcow


RAW = b"FD-SYNTH" + bytes(65536 - 8)
PARENT, OVERLAY, CLONE = "source-copy.vmdk", "session.qcow2", "protected.vmdk"


def descriptor(filename, parent=None):
    body = f'# Disk DescriptorFile\nversion=1\nRW 128 SPARSE "{filename}"\n'
    if parent is not None:
        body += f'parentFileNameHint="{parent}"\n'
    header = struct.pack("<4sI20xQQ", b"KDMV", 1, 1, 1)
    return header.ljust(512, b"\0") + body.encode().ljust(512, b"\0")


def qcow(parent=PARENT):
    data = bytearray(512)
    struct.pack_into(">4sIQIIQ", data, 0, b"QFI\xfb", 3, 128 if parent else 0, len(parent), 9, len(RAW))
    struct.pack_into(">I", data, 100, 104)
    data[128:128+len(parent)] = parent.encode()
    return data


class Child:
    def __init__(self, pid):
        self.pid = pid
        self.calls = []
        self.stubborn = False
        self.returncode = None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.calls.append("terminate")
        if not self.stubborn:
            self.returncode = 0

    def kill(self):
        self.calls.append("kill")
        self.returncode = -9

    def wait(self, timeout):
        self.calls.append(("wait", timeout))
        if self.returncode is None:
            raise subprocess.TimeoutExpired("simulated", timeout)
        return self.returncode


class OfflineRunner:
    def __init__(self):
        self.calls, self.launches, self.children = [], [], []
        self.output = b"boot\x00\xff\r\n" + "原始串口".encode()
        self.after_write = None

    def __call__(self, argv, *, cwd, timeout):
        self.calls.append((argv, cwd, timeout))
        out = Path(argv[-1])
        if argv[1] == "convert":
            copy = Path(argv[-2])
            self.copy = copy.read_bytes(), stat.S_IMODE(copy.stat().st_mode)
            out.write_bytes(descriptor(out.name))
        else:
            parent = argv[argv.index("-b")+1]
            out.write_bytes(qcow(parent) if out.name == OVERLAY else descriptor(out.name, parent))
        if self.after_write:
            self.after_write(out)
        return 0, ""

    def popen(self, argv, **opts):
        self.launches.append((argv, opts))
        child = Child(4200+len(self.children))
        self.children.append(child)
        view = memoryview(self.output)
        while view:
            view = view[os.write(opts["stdout"], view):]
        os.write(opts["stderr"], b"diagnostic only\n")
        return child


class SimulationSmoke(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.runner = OfflineRunner()
        self.service = Service(root/"case", runner=self.runner, which=lambda _: None)
        self.addCleanup(self.service.close)
        self.ws = self.service.ws
        self.path = self.ws.raw/'原件 "lab".raw'
        self.path.write_bytes(RAW)
        self.item = self.ws.register(self.path, kind="raw")
        self.addCleanup(self.check_original)
        self.directory = self.ws.overlays/"lab"
        self.plan("lab")

    def check_original(self):
        self.assertEqual(fingerprint(self.path.lstat()), self.item["stamp"])
        self.assertEqual(digest(self.path), self.item["sha256"])

    def rpc(self, method, **params):
        reply = self.service.call(method, params)
        self.assertLessEqual(len(encode(response(1, reply))), FRAME)
        self.assertLessEqual(len(encode(response(1, content(reply)))), FRAME)
        self.assertLessEqual(len(encode(reply["data"])), BUDGET)
        if method in ("vm.plan", "vm.control"):
            self.assertLessEqual(len(encode(reply["data"])), BUDGET - 256)
        return reply

    def plan(self, node, item=None):
        return self.rpc("vm.plan", node=node, uri=(item or self.item)["uri"])["data"]

    def control(self, action, *, node="lab", actor="agent", **extra):
        return self.rpc("vm.control", node=node, actor=actor, action=action, **extra)["data"]

    def test_full_cycle_and_lossless_atomic_seal(self):
        plan = self.rpc("vm.detail", node="lab")["data"]
        snap = self.control("snapshot", name="baseline")["snapshots"]
        vm = self.control("prepare")
        self.assertTrue(vm["prepared"] and vm["prepared_ts"])
        self.assertEqual(vm["state"], "prepared")
        parent, overlay = self.directory/PARENT, self.directory/OVERLAY
        self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o400)
        self.assertEqual(vm["parent_sha256"], digest(parent))
        self.assertEqual(self.runner.copy, (RAW, 0o400))
        self.assertEqual([Path(a[-1]).name for a, _, _ in self.runner.calls], [PARENT, OVERLAY, CLONE])
        for argv, cwd, timeout in self.runner.calls:
            self.assertEqual((cwd, timeout), (str(self.directory), 120))
            self.assertNotIn(str(self.path), str(argv))
        self.assertFalse(Path(self.runner.calls[0][0][-2]).exists())
        self.assertEqual(self.rpc("vm.detail", node="lab")["data"], plan)
        launched = self.control("launch_offline")
        self.assertEqual((launched["mode"], launched["state"], launched["pid"]),
                         ("isolated-exec", "running_offline", self.runner.children[0].pid))
        argv, opts = self.runner.launches[0]
        self.assertEqual(argv[1:5], ["-nodefaults", "-no-user-config", "-nic", "none"])
        self.assertNotIn(str(self.path), str(argv))
        block = json.loads(argv[argv.index("-blockdev")+1])
        self.assertIs(block["backing"]["read-only"], True)
        self.assertIs(block["backing"]["file"]["read-only"], True)
        self.assertEqual(block["backing"]["file"]["filename"], str(parent))
        self.assertEqual(block["file"]["filename"], str(overlay))
        self.assertFalse(opts["shell"])
        self.assertTrue(opts["start_new_session"])
        self.assertEqual((opts["cwd"], opts["stdin"]), (str(self.directory), subprocess.DEVNULL))
        for action in ("launch_offline", "seal_artifact", "stop", "rollback"):
            with self.subTest(action=action), self.assertRaises(Fault):
                self.control(action, name="baseline")
        with overlay.open("ab") as out:
            out.write(b"session change")
        stopped = self.control("terminate")
        self.assertEqual(stopped["state"], "stopped_offline")
        self.assertNotIn("pid", stopped)
        self.assertEqual(self.runner.children[0].calls, ["terminate", ("wait", 3)])
        self.assertFalse(self.service.vm.runtime.sessions)
        reply = self.rpc("vm.control", node="lab", action="seal_artifact", actor="agent")
        ref = reply["data"]["last_sealed"]
        self.assertEqual(ref["tag"], "final")
        receipt = self.ws.resolve(ref["receipt_uri"])
        serial = self.ws.resolve(ref["serial_uri"])
        self.assertEqual(reply["artifact_path"], str(receipt))
        self.assertEqual((receipt.name, serial.name), ("vm-lab-final-receipt.json", "vm-lab-final-serial.log"))
        self.assertEqual(serial.read_bytes(), self.runner.output)
        record = json.loads(receipt.read_bytes())
        self.assertEqual(record["node"], "lab")
        self.assertEqual(record["source_uri"], self.item["uri"])
        self.assertEqual(record["snapshots"], snap)
        self.assertEqual(record["serial_uri"], ref["serial_uri"])
        self.assertEqual(record["serial_sha256"], digest(serial))
        self.assertEqual(record["overlay_bytes"], overlay.stat().st_size)
        self.assertEqual(record["overlay_sha256"], digest(overlay))
        self.assertEqual(bytes.fromhex(record["overlay_header_hex"]), overlay.read_bytes()[:104])
        self.assertTrue(record["network_isolated"] and record["source_sha256_verified"])
        self.assertTrue(record["sealed_ts"] and record["parent_sha256_verified"])
        for path in (serial, receipt):
            proof = json.loads(Path(str(path)+".provenance.json").read_bytes())
            self.assertEqual(proof["source"], self.item["uri"])
            self.assertEqual(proof["sha256"], digest(path))
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o400)
        self.assertEqual(len(self.ws.outputs(self.item["uri"])), 2)
        events = self.ws.poll()["data"]["items"]
        self.assertEqual(events[-1]["kind"], "VM_UPDATED")
        self.assertEqual(events[-1]["payload"]["receipt_sha256"], digest(receipt))
        self.assertEqual(self.rpc("vm.list")["data"]["items"][0]["last_sealed"], ref)

    def test_missing_tools_and_export_required(self):
        with patch.object(self.service.tools, "runner", Runner()), self.assertRaisesRegex(Fault, "dry-run"):
            self.control("prepare")
        for action in ("launch_offline", "terminate", "seal_artifact"):
            with self.subTest(action=action), self.assertRaises(Fault):
                self.control(action)
        sparse = self.ws.raw/"sparse.img"
        sparse.write_bytes(android_sparse(RAW))
        self.plan("sparse", self.ws.register(sparse, kind="android_sparse"))
        with self.assertRaisesRegex(Fault, "多段或稀疏容器"):
            self.control("prepare", node="sparse")
        self.assertFalse(self.runner.calls or self.runner.launches)

    def test_local_converter_if_available(self):
        # Exercise the actual descriptor spelling where ToolHub has a converter.
        # The emulator is always a fake, including on hosts with QEMU installed.
        tools = self.service.tools
        with patch.object(tools, "which", shutil.which):
            if tools.adapter("qemu-img").path:
                with patch.object(tools, "runner", Runner()), \
                        patch.object(subprocess, "run", wraps=subprocess.run) as run:
                    self.control("prepare")
                self.assertEqual(len(run.call_args_list), 3)
                for call in run.call_args_list:
                    self.assertFalse(call.kwargs["shell"])
                    self.assertEqual(call.kwargs["timeout"], 120)
                    self.assertEqual(call.kwargs["cwd"], str(self.directory))
                    self.assertNotIn(str(self.path), str(call.args[0]))
            else:
                self.control("prepare")
        self.assertEqual(self.control("launch_offline")["state"], "running_offline")
        self.assertEqual(self.control("terminate")["state"], "stopped_offline")
        self.assertEqual(len(self.runner.children), 1)

    def test_native_popen_contract_without_executing_a_guest(self):
        self.control("prepare")
        tool = self.ws.root.parent/"qemu-system-x86_64"
        tool.write_bytes(b"mock only")
        tool.chmod(0o700)
        with patch.object(self.service.tools, "runner", Runner()), \
                patch.object(subprocess, "Popen", side_effect=self.runner.popen) as popen:
            with self.assertRaisesRegex(Fault, "qemu-system"):
                self.control("launch_offline")
            popen.assert_not_called()
            with patch.object(self.service.tools, "which", return_value=str(tool)):
                self.control("launch_offline")
            popen.assert_called_once()
            self.assertEqual(popen.call_args.args[0][0], str(tool))
            self.assertIs(popen.call_args.kwargs["shell"], False)
            self.assertEqual(popen.call_args.kwargs["stdin"], subprocess.DEVNULL)
            self.assertEqual(popen.call_args.kwargs["cwd"], str(self.directory))
            self.assertTrue(popen.call_args.kwargs["start_new_session"])
            self.control("terminate")

    def test_configuration_source_recheck_and_publish_rollback(self):
        for filename in ("plan.json", "protected.vmx"):
            path = self.directory/filename
            original = path.read_bytes()
            path.write_bytes(original+b" ")
            with self.assertRaisesRegex(Fault, "计划已变化"):
                self.control("prepare")
            path.write_bytes(original)
        self.assertFalse(self.runner.calls)

        def changed(path):
            return "f"*64 if path == self.path else digest(path)

        with patch("forendock.simulation_runtime.digest", side_effect=changed), \
                self.assertRaisesRegex(Fault, "SHA-256"):
            self.control("prepare")
        self.assertEqual(len(self.runner.calls), 3)
        with patch.object(self.ws, "emit", side_effect=Fault("event")), self.assertRaisesRegex(Fault, "event"):
            self.control("prepare")
        self.assertEqual(sorted(p.name for p in self.directory.iterdir()), ["plan.json", "protected.vmx"])
        self.assertEqual(self.ws.require("vm", "lab")["state"], "planned")
        self.control("prepare")
        for action in ("launch_offline", "seal_artifact"):
            with patch("forendock.simulation_runtime.digest", side_effect=changed), \
                    self.assertRaisesRegex(Fault, "SHA-256"):
                self.control(action)
        self.assertFalse(self.runner.launches)

    def test_changed_source_fingerprint_and_no_pid_adoption(self):
        original = self.path.lstat()

        def replaced(item):
            return "changed" if os.path.samestat(original, item) else fingerprint(item)

        with patch("forendock.workspace.fingerprint", side_effect=replaced), \
                self.assertRaisesRegex(Fault, "检材已变化"):
            self.control("prepare")
        self.assertFalse(self.runner.calls)
        self.control("prepare")
        self.control("launch_offline")
        other = Simulation(self.ws, self.service.tools)
        self.addCleanup(other.close)
        with self.assertRaisesRegex(Fault, "受控离线进程"):
            other.control("lab", "terminate", "agent")
        child = self.runner.children[0]
        self.assertFalse(child.calls)
        with patch("forendock.workspace.fingerprint", side_effect=replaced), \
                self.assertRaisesRegex(Fault, "检材已变化"):
            self.control("terminate")
        self.assertEqual(child.calls, ["terminate", ("wait", 3)])
        self.assertNotIn("pid", self.ws.require("vm", "lab"))
        with self.assertRaises(Fault):
            self.control("seal_artifact")

    def test_virtual_source_is_flattened_and_large_snapshot_list_stays_bounded(self):
        path = self.ws.raw/"guest.qcow2"
        path.write_bytes(standalone_qcow(RAW))
        item = self.ws.register(path, kind="qcow2")
        node = "n"*40
        self.plan(node, item)
        for i in range(12):
            self.control("snapshot", name=f"s{i:039}", node=node)
        vm = self.control("prepare", node=node)
        self.assertLess(len(encode(vm)), BUDGET - 256)
        self.assertEqual(self.runner.calls[0][0][2:4], ["-f", "raw"])
        self.assertEqual(self.runner.copy, (RAW, 0o400))
        self.control("launch_offline", node=node)
        self.control("terminate", node=node)
        ref = self.control("seal_artifact", node=node, name="t"*40)["last_sealed"]
        receipt = json.loads(self.ws.resolve(ref["receipt_uri"]).read_bytes())
        self.assertEqual(len(receipt["snapshots"]), 12)
        self.assertEqual(digest(path), item["sha256"])
        self.assertEqual(fingerprint(path.lstat()), item["stamp"])

    def test_preflight_and_command_allowlist_even_with_matching_plan_digest(self):
        self.control("prepare")
        plan = self.rpc("vm.detail", node="lab")["data"]
        for change in ("storage", "blocker", "nic", "defaults", "config", "extra", "readonly", "source"):
            candidate = json.loads(encode(plan))
            argv, info = candidate["boot"], candidate["preflight"]
            if change == "storage":
                info["recommended_storage"] = "unresolved"
            elif change == "blocker":
                info["boot_blockers"] = ["BitLocker"]
            elif change == "nic":
                argv[argv.index("-nic")+1] = "user"
            elif change == "defaults":
                argv.remove("-nodefaults")
            elif change == "config":
                argv.remove("-no-user-config")
            elif change == "extra":
                argv.extend(["-nic", "user"])
            else:
                index = argv.index("-blockdev")+1
                block = json.loads(argv[index])
                if change == "readonly":
                    block["backing"]["read-only"] = False
                else:
                    block["file"]["filename"] = str(self.path)
                argv[index] = encode(block).decode()
            body = encode(candidate)
            (self.directory/"plan.json").write_bytes(body)
            vm = self.ws.require("vm", "lab")
            vm.update(preflight=info, plan_sha256=hashlib.sha256(body).hexdigest())
            self.ws.put("vm", "lab", vm)
            with self.subTest(change=change), self.assertRaises(Fault):
                self.control("launch_offline")
        self.assertFalse(self.runner.launches)

    def test_post_launch_failure_reaps_and_parent_mutation_invalidates_stop(self):
        self.control("prepare")
        log = self.directory / "serial.log"
        log.write_bytes(b"previous")
        with patch.object(self.ws, "emit", side_effect=Fault("interrupted")), \
                self.assertRaisesRegex(Fault, "interrupted"):
            self.control("launch_offline")
        self.assertEqual(self.runner.children[0].returncode, 0)
        self.assertEqual(self.ws.require("vm", "lab")["state"], "prepared")
        self.assertEqual(log.read_bytes(), b"previous")
        self.assertFalse((self.directory/"qemu.err").exists())
        self.control("launch_offline")
        parent = self.directory/PARENT
        parent.chmod(0o600)
        with parent.open("ab") as out:
            out.write(b"changed")
        parent.chmod(0o400)
        with self.assertRaisesRegex(Fault, "SHA-256"):
            self.control("terminate")
        self.assertEqual(self.runner.children[-1].returncode, 0)
        vm = self.ws.require("vm", "lab")
        self.assertEqual(vm["state"], "stopped_unverified")
        self.assertNotIn("pid", vm)
        for action in ("launch_offline", "seal_artifact"):
            with self.assertRaisesRegex(Fault, "SHA-256"):
                self.control(action)

    def test_empty_capture_limit_and_changed_serial(self):
        self.control("prepare")
        self.runner.output = b""
        self.control("launch_offline")
        self.control("terminate")
        ref = self.control("seal_artifact", name="empty")["last_sealed"]
        self.assertIsNone(ref["serial_uri"])
        self.assertIsNone(json.loads(self.ws.resolve(ref["receipt_uri"]).read_bytes())["serial_uri"])
        log = self.directory/"serial.log"
        log.write_bytes(b"changed")
        with self.assertRaisesRegex(Fault, "串口"):
            self.control("seal_artifact")
        self.runner.output = b"X" * (4*1024**2+1)
        self.control("launch_offline")
        stopped = self.control("terminate")
        self.assertTrue(stopped["serial_truncated"])
        self.assertEqual(log.stat().st_size, 4*1024**2)
        with self.assertRaisesRegex(Fault, "4 MiB"):
            self.control("seal_artifact")
        self.assertEqual(len(self.ws.outputs(self.item["uri"])), 1)

    def test_lock_stubborn_child_and_workspace_close(self):
        self.control("take", actor="human")
        for action in ("prepare", "launch_offline", "terminate", "seal_artifact"):
            with self.subTest(action=action), self.assertRaisesRegex(Fault, "键鼠"):
                self.control(action)
        self.control("prepare", actor="human")
        self.control("launch_offline", actor="human")
        child = self.runner.children[0]
        child.stubborn = True
        with self.assertRaisesRegex(Fault, "键鼠"):
            self.control("terminate")
        self.assertFalse(child.calls)
        self.control("release", actor="human")
        self.control("terminate")
        self.assertEqual(child.calls, ["terminate", ("wait", 3), "kill", ("wait", 3)])
        self.control("launch_offline")
        self.service.close()
        self.assertEqual(self.runner.children[-1].calls, ["terminate", ("wait", 3)])
        self.assertFalse(self.service.vm.runtime.sessions)

    def test_guest_shutdown_and_multi_node_close_with_integrity_fault(self):
        self.control("prepare")
        self.control("launch_offline")
        first = self.runner.children[0]
        first.returncode = 0
        with self.ws.changed:
            self.assertTrue(self.ws.changed.wait_for(
                lambda: self.ws.require("vm", "lab")["state"] == "stopped_offline", timeout=1))
        self.assertEqual(first.calls, [("wait", 3)])
        self.assertNotIn("pid", self.ws.require("vm", "lab"))
        self.control("launch_offline")
        self.plan("second")
        self.control("prepare", node="second")
        self.control("launch_offline", node="second")
        (self.directory/"protected.vmx").write_bytes(b"changed")
        self.service.vm.close()
        self.assertFalse(self.service.vm.runtime.sessions)
        for child in self.runner.children[1:]:
            self.assertEqual(child.calls, ["terminate", ("wait", 3)])
        self.assertEqual(self.ws.require("vm", "lab")["state"], "stopped_unverified")
        self.assertEqual(self.ws.require("vm", "second")["state"], "stopped_offline")

    def test_strict_parent_chain_link_and_partial_failure(self):
        for file, data in ((OVERLAY, qcow("")), (OVERLAY, qcow("../"+PARENT)), (CLONE, descriptor(CLONE)),
                           (CLONE, descriptor(CLONE, "other")), (PARENT, descriptor(PARENT, CLONE))):
            def replace(path):
                if path.name == file:
                    path.write_bytes(data)

            self.runner.after_write = replace
            with self.subTest(file=file), self.assertRaises(Fault):
                self.control("prepare")
            self.assertEqual(sorted(p.name for p in self.directory.iterdir()), ["plan.json", "protected.vmx"])

        def fail(path):
            if path.name == OVERLAY:
                raise subprocess.TimeoutExpired("command", 120)

        self.runner.after_write = fail
        with self.assertRaisesRegex(Fault, "Timeout"):
            self.control("prepare")
        self.runner.after_write = None
        self.control("prepare")
        with self.assertRaises(Fault):
            self.control("prepare")
        os.link(self.directory/OVERLAY, self.directory/"alias")
        with self.assertRaisesRegex(Fault, "硬链接"):
            self.control("launch_offline")
        self.assertFalse(self.runner.launches)

    def test_serial_link_size_and_transaction_boundaries(self):
        self.control("prepare")
        log = self.directory/"serial.log"
        with self.assertRaises(Fault):
            self.control("seal_artifact")
        for tag in ("", "../a", "x"*41):
            with self.assertRaisesRegex(Fault, "标签"):
                self.control("seal_artifact", name=tag)
        other = self.ws.root/"keep"
        other.write_bytes(b"unchanged")
        for link in (lambda: log.symlink_to(other), lambda: os.link(other, log)):
            link()
            for action in ("seal_artifact", "launch_offline"):
                with self.assertRaises(Fault):
                    self.control(action)
            log.unlink()
            self.assertEqual(other.read_bytes(), b"unchanged")
        with log.open("wb") as out:
            out.truncate(4*1024**2+1)
        with self.assertRaisesRegex(Fault, "4 MiB"):
            self.control("seal_artifact")
        log.write_bytes(b"offline\x00")
        with patch.object(self.ws, "bind_inputs", side_effect=Fault("rollback")), \
                self.assertRaisesRegex(Fault, "rollback"):
            self.control("seal_artifact")
        self.assertFalse(self.ws.outputs(self.item["uri"]))
        self.assertFalse(list(self.ws.derived.rglob("vm-*")))
        ref = self.control("seal_artifact", name="copy-1")["last_sealed"]
        self.assertEqual(self.ws.resolve(ref["serial_uri"]).read_bytes(), b"offline\x00")
        self.assertFalse(json.loads(self.ws.resolve(ref["receipt_uri"]).read_bytes())["session_executed"])

    def test_duplicate_tag_never_overwrites_or_detaches_sealed_evidence(self):
        self.control("prepare")
        log = self.directory/"serial.log"
        log.write_bytes(b"first")
        ref = self.control("seal_artifact")["last_sealed"]
        original = self.ws.resolve(ref["receipt_uri"]).read_bytes()
        log.write_bytes(b"second")
        with self.assertRaises(Fault):
            self.control("seal_artifact")
        self.assertEqual(self.ws.require("vm", "lab")["last_sealed"], ref)
        second = self.control("seal_artifact", name="next")["last_sealed"]
        self.assertEqual(self.ws.resolve(ref["receipt_uri"]).read_bytes(), original)
        self.assertEqual(self.ws.resolve(second["serial_uri"]).read_bytes(), b"second")
        # Changing a derived input also invalidates its receipt, independently
        # of the still-intact original and the other generation.
        old_log = self.ws.resolve(ref["serial_uri"])
        old_log.chmod(0o600)
        old_log.write_bytes(b"other")
        with self.assertRaises(Fault):
            self.ws.resolve(ref["receipt_uri"])
        self.assertTrue(self.ws.resolve(second["receipt_uri"]).is_file())
