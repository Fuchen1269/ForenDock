import concurrent.futures
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from forendock.ipc import DESCRIPTOR, LocalServer, call, dispatch
from forendock.protocol import Fault, decode, encode
from forendock.service import Service
from forendock.tools import BY_ID, CATALOG, ToolRegistry
from forendock.workspace import digest, reader
from scripts.gen_fixtures import OUTPUT


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "case"
        self.service = Service(self.root, which=lambda _: None)
        self.ws = self.service.ws
        self.addCleanup(self.service.close)
        self.source = self.base / "源文件 #1.jpg"
        shutil.copyfile(OUTPUT / "sample/label.jpg", self.source)

    def serve(self, mode="auto"):
        server = LocalServer(self.service, mode).start()
        thread = threading.Thread(target=server.serve, daemon=True)
        thread.start()

        def cleanup():
            server.stop()
            thread.join(3)
            server.close()
            self.assertFalse(thread.is_alive())
            self.assertFalse((self.root / DESCRIPTOR).exists())

        self.addCleanup(cleanup)
        return server


class Workspace(Base):
    def test_registered_only_and_immutable(self):
        start = digest(self.source)
        node = self.ws.register(self.source)
        uri = node["uri"]
        self.assertEqual(node["sha256"], start)
        self.assertEqual(self.ws.resolve(uri), self.source)
        self.assertEqual(self.ws.resolve(uri.replace("vfs:", "db:")), self.source)
        for pointer in (uri+"/../", uri.replace("raw_evidence", "derived"), "file:///a",
                        "vfs://raw_evidence/../case.db", uri+"?x=y"):
            with self.assertRaises(Fault):
                self.ws.resolve(pointer)
        item = self.ws.derive(uri, "sample.txt", lambda f: f.write(b"test"), "text")
        self.assertTrue(Path(item["path"]).is_relative_to(self.ws.derived))
        record = json.loads(Path(item["path"] + ".provenance.json").read_bytes())
        self.assertEqual(record["source_sha256"], start)
        self.assertEqual(record["path"], str(self.source))
        for name in ("../raw", "a/b", "..", "sample.txt"):
            with self.subTest(name=name), self.assertRaises(Fault):
                self.ws.derive(uri, name, lambda f: f.write(b"other"), "bad")
        self.assertEqual(digest(self.source), start)
        self.source.rename(self.base / "renamed.jpg")
        self.source.write_bytes(b"fake")
        with self.assertRaises(Fault):
            self.ws.resolve(uri)

    def test_links_overlap_and_changes(self):
        other = self.base / "other"
        other.symlink_to(self.source)
        for path in (other, self.base, self.root, self.ws.overlays, self.ws.derived):
            with self.subTest(path=path), self.assertRaises(Fault):
                self.ws.import_root(path)
        with self.assertRaises(Fault), reader(self.source):
            self.source.write_bytes(b"changed")
        self.assertEqual(self.ws.import_root(self.ws.raw), self.ws.raw)

    def test_rollback_and_persistence(self):
        with self.assertRaises(RuntimeError), self.ws.transaction():
            self.service.board.add("取消的线索")
            raise RuntimeError
        self.assertEqual(self.ws.poll()["data"]["items"], [])
        self.assertEqual(self.service.board.list()["data"]["items"], [])
        clue = self.service.board.add("人工复核相片", tag="媒体")["data"]
        other = Service(self.root)
        try:
            self.assertEqual(other.board.list()["data"]["items"], [clue])
        finally:
            other.close()
        self.service.board.delete(clue["id"])
        pwd_clue = self.service.board.add("password: fixture")["data"]
        self.assertEqual(pwd_clue["text"], "password: fixture")
        self.service.board.delete(pwd_clue["id"])
        self.assertEqual([r["kind"] for r in self.ws.poll()["data"]["items"]],
                         ["CLUE_ADDED", "CLUE_DELETED", "CLUE_ADDED", "CLUE_DELETED"])

    def test_board_preserves_text_without_controls(self):
        text = "  compass: 17° · file_hash=12AB  "
        self.assertEqual(self.service.board.add(text)["data"]["text"], text)
        # A pasted evidence excerpt can be multiline and exceed the old 640-byte preview.
        for excerpt in ["a\nb", "🧭"*161, "🧭"*800]:
            self.assertEqual(self.service.board.add(excerpt)["data"]["text"], excerpt)
            self.assertEqual(self.service.board.list()["data"]["items"][0]["text"], excerpt)
        for invalid in [" ", "a\x00b", "a\x7fb", "a\x85b", "🧭"*801]:
            with self.assertRaises(Fault):
                self.service.board.add(invalid)
        for invalid in ["a\nb", "🧭"*161]:
            with self.assertRaises(Fault):
                self.service.board.add(text, tag=invalid)

    def test_review_is_idempotent(self):
        uri = self.ws.register(self.source)["uri"]
        item = self.service.board.flag(uri, "待确认")
        self.service.board.update(item["id"], "reviewed", note="已核对登记表")
        self.assertEqual(self.service.board.flag(uri, "复查")["status"], "reviewed")
        self.assertEqual(len(self.service.board.reviews()["data"]["items"]), 1)


class ToolInventory(Base):
    def test_complete_inventory_no_implicit_execution(self):
        calls = []

        def fake(argv, *, timeout):
            calls.append((argv, timeout))
            return 0, "Fixture tool 3.4.1\nusage..."

        reg = ToolRegistry(self.ws, runner=fake, which=lambda name: "/opt/fake/" + name)
        cursor, seen = 0, []
        while cursor is not None:
            data = reg.list(cursor=cursor)["data"]
            cursor = data["next"]
            seen.extend(item["id"] for item in data["items"])
        self.assertEqual(len(calls), 0)
        self.assertEqual(len(seen), 31)
        self.assertTrue({"ffprobe", "tesseract"} <= set(seen))
        self.assertIn("tsk-fls", seen)
        self.assertEqual(set(seen), set(BY_ID))
        self.assertEqual(len({x.category for x in CATALOG if x.tier == 1}), 6)
        for tool in CATALOG:
            self.assertEqual(reg.probe(tool.id)["data"]["version"], "3.4.1")
            self.assertEqual(calls[-1], (["/opt/fake/" + tool.names[0], tool.version], 3))
            self.assertEqual(self.service.tools.probe(tool.id)["data"]["status"], "missing")
            self.assertTrue(self.service.tools.probe(tool.id)["hints"])
        reg.adapter("capinfos").metadata(self.source)
        self.assertEqual(calls[-1], (["/opt/fake/capinfos", "-c", "-u", str(self.source)], 15))
        count = len(calls)
        self.assertFalse(reg.adapter("john").metadata(self.source)["data"]["available"])
        self.assertEqual(len(calls), count)

    def test_probe_path_and_timeout(self):
        def timeout(args, **kw):
            raise subprocess.TimeoutExpired(args, kw["timeout"])

        tool = self.base / "capinfos"
        tool.write_bytes(b"test stub")
        tool.chmod(0o700)
        reg = ToolRegistry(self.ws, runner=timeout, which=lambda _: None)
        self.assertEqual(reg.set_path("capinfos", str(tool))["data"]["status"], "detected")
        self.assertEqual(reg.probe("capinfos")["data"]["status"], "timeout")
        self.assertEqual(reg.set_path("capinfos", "")["data"]["status"], "missing")
        for path in ("/does/not/exist", "capinfos", str(self.source)):
            with self.assertRaises(Fault):
                reg.set_path("capinfos", path)
        self.ws.register(tool)
        with self.assertRaises(Fault):
            reg.set_path("capinfos", str(tool))


class Transport(Base):
    def test_dispatch(self):
        def send(obj):
            return dispatch(self.service, encode(obj), "abc")
        req = {"jsonrpc": "2.0", "id": 8, "method": "case.status"}
        self.assertEqual(decode(send(req))["error"]["code"], -32003)
        req.update(auth="abc")
        self.assertEqual(decode(send(req))["id"], 8)
        del req["id"]
        self.assertIsNone(send(req))
        self.assertEqual(decode(dispatch(self.service, b"{", "abc"))["error"]["code"], -32700)
        self.assertEqual(decode(send([]))["error"]["code"], -32600)

    def test_local_server(self):
        server = self.serve()
        self.assertEqual(server.mode, "pipe" if os.name == "nt" else "unix")
        if os.name == "posix":
            self.assertEqual((self.root / DESCRIPTOR).stat().st_mode & 0o077, 0)
            self.assertEqual(Path(server.address).stat().st_mode & 0o077, 0)
        self.assertEqual(call(self.root, "case.status")["data"]["name"], "case")
        with self.assertRaises(Fault):
            LocalServer(self.service).start()
        with self.assertRaises(Fault):
            call(self.root, "case.status", {"raw": "not allowed"})
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            waits = [pool.submit(call, self.root, "events.poll", {"timeout": 2}) for _ in range(2)]
            clue = call(self.root, "clue.add", {"text": "测试设备"})
            for wait in waits:
                event = wait.result(3)["data"]["items"][0]
                self.assertEqual(event["payload"], clue["data"])
            submitted = [pool.submit(call, self.root, "clue.add", {"text": f"编号 {i}"}) for i in range(25)]
            ids = {task.result(5)["data"]["id"] for task in submitted}
            self.assertEqual(len(ids), 25)
        self.assertEqual(call(self.root, "case.status")["data"]["seq"], 26)

    def test_debug_loopback(self):
        server = self.serve("loopback")
        self.assertEqual(server.listener.getsockname()[0], "127.0.0.1")
        self.assertEqual(call(self.root, "vfs.list")["data"]["items"], [])
        config = decode((self.root / DESCRIPTOR).read_bytes())
        config["auth"] = "wrong"
        with patch.object(Path, "read_bytes", return_value=encode(config)), self.assertRaises(Fault):
            call(self.root, "case.status")
