"""An isolated live daemon, CLI and stdio MCP process helpers."""
import json
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from forendock.ipc import LocalServer
from forendock.project_hub import ProjectHub
from forendock.protocol import BUDGET, FIELDS, ROOT, encode


class LiveSession(unittest.TestCase):
    watch = False

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.hub = ProjectHub(self.root, watch=self.watch)
        self.addCleanup(self.hub.close)
        self.server = LocalServer(self.hub).start()
        self.thread = threading.Thread(target=self.server.serve)
        self.thread.start()
        self.addCleanup(self.stop)
        self.service = self.hub.services[self.hub.active]
        self.case = self.service.ws.root
        self.entry = [str(ROOT/"fdock"), "--workspace", str(self.root)]

    def stop(self):
        self.server.stop()
        self.thread.join(3)
        self.server.close()
        self.assertFalse(self.thread.is_alive())

    def check_reply(self, reply):
        self.assertEqual(set(reply), FIELDS)
        self.assertLessEqual(len(encode(reply["data"])), BUDGET)
        return reply

    def cli(self, *args, code=0):
        p = subprocess.run([*self.entry, *args], shell=False, timeout=12, capture_output=True)
        self.assertEqual(p.returncode, code, (p.stdout, p.stderr))
        self.assertEqual(p.stderr, b"")
        return self.check_reply(json.loads(p.stdout))

    def mcp(self, messages, argv=None):
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                           "clientInfo": {"name": "fixture", "version": "1"}}}
        data = [init, {"jsonrpc": "2.0", "method": "notifications/initialized"}, *messages]
        packets = b"".join((obj if isinstance(obj, bytes) else encode(obj))+b"\n" for obj in data)
        p = subprocess.run(argv or [*self.entry, "mcp"], shell=False, timeout=12,
                           input=packets, capture_output=True, cwd=self.root)
        self.assertEqual(p.returncode, 0, p.stderr)
        replies = [json.loads(row) for row in p.stdout.splitlines()]
        self.assertEqual(len(replies), len(messages)+1, p.stdout[:400])
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2025-11-25")
        return replies[1:]
