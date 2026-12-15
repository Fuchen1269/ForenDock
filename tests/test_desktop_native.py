"""Exercise the real desktop server against Python IPC, without relying on a browser profile."""
import http.client
import json
import secrets
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from forendock.ipc import LocalServer
from forendock.project_hub import ProjectHub
from forendock.protocol import encode
from forendock.workspace import digest
from scripts.build_native import PREVIEW
from scripts.gen_fixtures import OUTPUT


class DesktopNative(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name).resolve()
        self.hub = ProjectHub(self.tmp/"cases", watch=False)
        self.addCleanup(self.hub.close)
        self.server = LocalServer(self.hub).start()
        self.worker = threading.Thread(target=self.server.serve)
        self.worker.start()
        self.addCleanup(self.stop)
        self.project = self.hub.active
        dist = self.tmp/"dist"
        dist.mkdir()
        (dist/"index.html").write_text("ForenDock")
        self.proc = subprocess.Popen([PREVIEW, self.hub.root, dist, "0"], shell=False,
                                     stdout=subprocess.PIPE, stdin=subprocess.PIPE)
        self.addCleanup(self.exit)
        self.token = secrets.token_hex(32)
        self.proc.stdin.write((self.token+"\n").encode())
        self.proc.stdin.flush()
        self.origin = self.proc.stdout.readline().decode().rstrip("\n/")
        self.host = urlsplit(self.origin).netloc
        self.ws = self.hub.services[self.project].ws

    def stop(self):
        self.server.stop()
        self.worker.join(timeout=3)
        self.server.close()

    def exit(self):
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
            self.fail("preview remained running after EOF")
        finally:
            self.proc.stdout.close()

    def request(self, path, data=None, status=200, headers=None):
        conn = http.client.HTTPConnection(self.host, timeout=6)
        try:
            options = {"Origin": self.origin, "X-ForenDock": self.token,
                       "Content-Type": "application/json", **(headers or {})}
            conn.request("POST" if data is not None else "GET", path, encode(data) if data is not None else None,
                         headers=options)
            with conn.getresponse() as response:
                raw = response.read()
            self.assertEqual(response.status, status, raw[:240])
            self.assertIn("frame-ancestors 'none'", response.getheader("Content-Security-Policy"))
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            if response.getheader("Content-Type").startswith("application/json"):
                return json.loads(raw)
            return raw
        finally:
            conn.close()

    def test_auth_session_and_stale_project(self):
        self.assertEqual(self.request("/"), b"ForenDock")
        self.request("/../cases/projects.json", status=400)
        req = {"method": "case.status", "params": {}}
        for headers in ({"Origin": "https://other.invalid"}, {"X-ForenDock": "incorrect"}, {"Host": "localhost"}):
            self.request("/rpc", req, 403, headers)
        self.assertEqual(self.request("/rpc", req)["data"]["project"], self.project)
        self.request("/rpc", {"method": "project.create", "params": {"name": "未绑定"}}, 400)
        self.hub.create("第二案")
        self.request("/rpc", {**req, "project": self.project}, 400)

    def test_rejected_requests_keep_response(self):
        data = {"method": "case.status", "params": {"note": "x"*8192}}
        for _ in range(16):
            reply = self.request("/rpc", data, 403, {"X-ForenDock": "invalid"})
            self.assertIn("本机工作台连接无效", reply["message"])

    def test_locate_line(self):
        path = self.tmp/"rows.txt"
        path.write_bytes(b"first\r\n"+b"x"*67000+b"\nlast")
        req = {"project": self.project, "uri": self.ws.register(path, kind="text")["uri"], "line": 3}
        pos = self.request("/locate", req)
        self.assertEqual(pos, {"offset": 67008, "encoding": "utf-8"})
        self.assertEqual(self.request("/window", {**req, **pos}), b"last")
        self.request("/locate", {**req, "line": 4}, 400)
        self.request("/locate", {**req, "project": ""}, 400)

    def test_direct_window_image_and_table(self):
        metrics = self.ws.register(OUTPUT/"sample/metrics.sqlite", kind="sqlite")["uri"]
        page = self.request("/table", {"project": self.project, "uri": metrics, "table": "session_stats"})
        self.assertEqual(page["columns"], ["file_hash", "token_count", '分词 "结果"'])
        self.assertEqual(page["rows"][0][2], "文"*899+"末尾校验 🧭")
        image = OUTPUT/"sample/label.jpg"
        uri = self.ws.register(image, kind="jpeg")["uri"]
        req = {"project": self.project, "uri": uri}
        self.assertEqual(self.request("/window", {**req, "offset": 8}), image.read_bytes()[8:4104])
        self.assertEqual(self.request("/image", req), image.read_bytes())
        self.request("/window", {**req, "length": 65537}, 400)
        self.request("/window", {"project": self.project, "path": str(image)}, 400)
        path = self.tmp/"流水 ?#%.db"
        shutil.copyfile(OUTPUT/"sample/ledger.sqlite", path)
        sha = digest(path)
        req = {**req, "uri": self.ws.register(path, kind="sqlite")["uri"], "table": "transfers",
               "limit": 1, "offset": 2}
        page = self.request("/table", req)
        self.assertEqual(page["next"], 3)
        self.assertEqual(page["rows"][0][2], "-10")
        self.assertEqual(len(page["columns"]), 6)
        self.assertEqual(digest(path), sha)
        self.request("/image", req, 400)
        self.request("/table", {**req, "table": "sqlite_schema"}, 400)
        self.assertFalse(Path(str(path)+"-shm").exists())
        Path(str(path)+"-wal").write_bytes(b"active")
        self.request("/table", req, 400)
        path.write_bytes(b"changed fixture")
        self.request("/window", req, 400)
