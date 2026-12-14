import json
import os
import subprocess
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from forendock.agents import HOSTS
from forendock.commands import ACTIONS
from forendock.ipc import call
from forendock.protocol import FRAME, METHODS, ROOT, Fault
from scripts.gen_fixtures import OUTPUT
from tests.live_session import LiveSession


class LocalCommands(LiveSession):
    def setUp(self):
        super().setUp()
        self.pic = self.service.ws.register(OUTPUT/"sample/label.jpg", kind="jpeg")["uri"]

    def test_complete_registry_and_errors(self):
        actual = set(self.hub.management) | set(self.service.handlers)
        self.assertEqual(actual, set(METHODS))
        self.assertEqual({method for g in ACTIONS.values() for method in g.values()}, actual)
        self.assertIn("mcp", self.cli("help")["data"])
        self.assertIn("qid", self.cli("answer", "--help")["data"]["submit"])
        for args in (("unknown",), ("focus", self.pic, "--line", "zero"),
                     ("clue", "delete", "fake"), ("settings", "update", "{")):
            self.assertLess(self.cli(*args, code=2)["data"]["error"], 0)
        self.assertEqual(self.cli("focus", self.pic, "--offset", "2")["data"]["offset"], 2)
        self.assertEqual(self.cli("clue", "标签 A17", "--uri", self.pic)["data"]["text"], "标签 A17")
        self.assertEqual(self.cli("settings", "update", '{"workers":3}')["data"]["values"]["workers"], 3)
        source = str(OUTPUT/"sample/trace.pcap")
        self.assertEqual(self.cli("case", "import", source, "--wait")["data"]["state"], "SUCCEEDED")
        self.assertTrue(self.cli("analyze", "search", "--track", "network_pcap")["data"]["items"])
        self.assertEqual(self.cli("gate", "beijing", "--value", "1704067200")["data"]["value"],
                         "2024-01-01 08:00:00")

    def test_desktop_command_parser(self):
        parse = self.service.agents.command
        self.assertEqual(parse("fdock case status")["data"], {"method": "case.status", "params": {}})
        self.assertIn("focus", parse("help")["data"])
        self.assertEqual(parse("./fdock clue 'Line 2; check'")["data"]["params"], {"text": "Line 2; check"})
        request = parse(f"ask-human 识读 {self.pic} --wait --timeout 5")
        self.assertEqual(request["data"]["params"], {"question": "识读", "uris": [self.pic]})
        self.assertFalse(self.service.ws.listing("human")["items"])
        for command in ("project list", "agent command x", "tools launch app x", "settings reset",
                        "human respond id A", "./other_command", "fdock case status | cat"):
            with self.subTest(command=command), self.assertRaises(Fault):
                parse(command)

    def test_cli_ask_blocks_without_holding_case_lock(self):
        with ThreadPoolExecutor(max_workers=1) as pool:
            answer = pool.submit(self.cli, "ask-human", "识读图片", "--uri", self.pic, "--timeout", "5")
            end = time.monotonic()+4
            while not (rows := call(self.root, "human.list")["data"]["items"]) and time.monotonic() < end:
                time.sleep(0.02)
            self.assertTrue(rows)
            self.assertFalse(answer.done())
            self.cli("human", "respond", rows[0]["id"], "A17")
            self.assertEqual(answer.result(timeout=5)["data"]["text"], "A17")
        self.assertEqual(self.cli("ask-human", "复核", self.pic, "--no-wait")["data"]["state"],
                         "WAITING_HUMAN")

    def test_mcp_correspondence_and_malformed_frames(self):
        def rpc(ident, name, **args):
            return {"jsonrpc": "2.0", "id": ident, "method": "tools/call",
                    "params": {"name": name, "arguments": args}}
        replies = self.mcp([{"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                            rpc(3, "fdock_case", action="status"),
                            rpc(4, "fdock_focus", uri=self.pic, offset=7),
                            rpc(5, "fdock_focus", uri="file:///unregistered"),
                            rpc(6, "fdock_ask_human", question="图片", uris=[self.pic], wait=False),
                            rpc(7, "unknown"), b"{", b"x"*(FRAME+2),
                            {"jsonrpc": "2.0", "id": 8, "method": "ping"}])
        tools = {row["name"]: row for row in replies[0]["result"]["tools"]}
        self.assertIn("fdock_project", tools)
        self.assertNotIn("respond", tools["fdock_human"]["inputSchema"]["properties"]["action"]["enum"])
        for r in replies[1:5]:
            item = r["result"]
            obj = self.check_reply(item["structuredContent"])
            self.assertEqual(obj, json.loads(item["content"][0]["text"]))
        self.assertEqual(replies[1]["result"]["structuredContent"]["data"]["project"], self.hub.active)
        self.assertEqual(replies[2]["result"]["structuredContent"]["data"]["offset"], 7)
        self.assertTrue(replies[3]["result"]["isError"])
        self.assertEqual([r["error"]["code"] for r in replies[5:8]], [-32602, -32700, -32600])
        self.assertEqual(replies[-1]["result"], {})

    def test_generated_configs_execute_with_case_scope(self):
        original = self.hub.active
        setups = [self.service.agents.setup(host)["data"] for host in HOSTS]
        call(self.root, "project.create", {"name": "并行案件"})
        for setup in setups:
            host, path = setup["host"], Path(setup["config"])
            self.assertTrue(path.is_relative_to(self.case/"agent_sessions"/host))
            self.assertTrue(Path(setup["guide"]).is_file())
            self.assertEqual(len(setup["skills"]), 9)
            folder = Path(setup["cwd"])
            for name in setup["skills"]:
                copy = folder/HOSTS[host][2]/"skills"/name/"SKILL.md"
                self.assertEqual(copy.read_bytes(), (ROOT/"skills"/name/"SKILL.md").read_bytes())
            if os.name == "posix":
                for cmd, result_code in [(["case", "status"], 0), (["project", "list"], 2)]:
                    run = subprocess.run(["./fdock", *cmd], cwd=folder, capture_output=True, timeout=8, shell=False)
                    self.assertEqual(run.returncode, result_code)
                    returned = self.check_reply(json.loads(run.stdout))
                    if not result_code:
                        self.assertEqual(returned["data"]["project"], original)
            self.assertNotIn(self.server.capability, path.read_text())
            if host == "codex":
                cfg = tomllib.loads(path.read_text())["mcp_servers"]["forendock"]
                argv = [cfg["command"], *cfg["args"]]
            elif host == "opencode":
                argv = json.loads(path.read_bytes())["mcp"]["servers"]["forendock"]["command"]
            else:
                cfg = json.loads(path.read_bytes())["mcpServers"]["forendock"]
                argv = [cfg["command"], *cfg["args"]]
            catalog, status = self.mcp([
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                 "params": {"name": "fdock_case", "arguments": {"action": "status"}}}], argv)
            self.assertNotIn("fdock_project", {tool["name"] for tool in catalog["result"]["tools"]})
            self.assertEqual(status["result"]["structuredContent"]["data"]["project"], original)
        with self.assertRaises(Fault):
            call(self.case, "project.open", {"id": self.hub.active})
        with self.assertRaises(Fault):
            call(self.case, "human.respond", {"id": "1", "text": "x"})

    def test_competing_daemon_does_not_recover_current_jobs(self):
        dummy = {"id": "live", "state": "RUNNING", "stage": "analyze"}
        self.service.ws.put("job", "live", dummy)
        proc = subprocess.run([str(ROOT/"forendock-daemon"), "--workspace", str(self.root)],
                              timeout=6, shell=False, capture_output=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("已有守护进程", proc.stderr.decode())
        self.assertEqual(self.service.ws.get("job", "live"), dummy)
        self.assertEqual(call(self.root, "case.status")["data"]["project"], self.hub.active)

    def test_collaboration_states(self):
        item = self.cli("agent", "task", "codex", "复核图片", "--uri", self.pic)["data"]
        for state in ("RUNNING", "FAILED", "QUEUED", "RUNNING", "SUCCEEDED"):
            result = self.cli("agent", "update", item["id"], state)["data"]
            self.assertEqual(result["state"], state)
        self.assertEqual(self.cli("agent", "list", "--host", "pi")["data"]["items"], [])
        with self.assertRaises(Fault):
            self.service.agents.update(item["id"], "RUNNING")
        with self.assertRaises(Fault):
            self.service.agents.skill("../PLAN")
