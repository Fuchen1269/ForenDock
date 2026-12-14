"""Bounded streaming, coalescing, cancellation and gate reuse of verified file digests."""
import hashlib
import json
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from forendock import microtools
from forendock.engine import TERMINAL
from forendock.protocol import Fault
from forendock.service import Service
from forendock.workspace import fingerprint


class DigestJobs(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.s = Service(root.name)
        self.addCleanup(self.s.close)
        self.src = self.s.ws.imports/"image.raw"
        self.block = bytes(range(256))*4096
        with self.src.open("wb") as f:
            for _ in range(8):
                f.write(self.block)
        self.stamp = fingerprint(self.src.stat())
        self.uri = self.s.ws.register(self.src)["uri"]

    def call(self, method, **kw):
        return self.s.call(method, kw)["data"]

    def wait(self, task):
        until = time.monotonic()+10
        while time.monotonic() < until:
            row = self.call("job.get", id=task)
            if row["state"] in TERMINAL:
                return row
            time.sleep(.005)
        self.fail("digest job did not finish")

    def events(self, task):
        with self.s.ws.lock:
            rows = self.s.ws.db.execute(
                "SELECT body FROM events WHERE kind='JOB_PROGRESS' AND json_extract(body,'$.id')=? ORDER BY seq",
                (task,)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def test_byte_progress_cache_and_gate(self):
        job = self.call("case.import", path=str(self.src), wait=True)
        self.assertEqual(job["state"], "SUCCEEDED")
        self.assertEqual(job["processed_bytes"], self.src.stat().st_size)
        self.assertTrue(any(e["stage"] == "fingerprint" and 0 < e["processed_bytes"] < e["bytes"]
                            for e in self.events(job["id"])))
        with patch("forendock.engine.ASYNC_HASH_SIZE", 1024):
            reply = self.call("gate.compute", kind="sha512", uri=self.uri, start=4, length=10)
            self.assertTrue(reply["queued"])
            result = self.wait(reply["job"])
            self.assertEqual(result["state"], "SUCCEEDED")
            expected = hashlib.sha512(self.block*8).hexdigest()
            self.assertEqual(result["value"], expected)
            self.assertEqual(result["processed_bytes"], result["bytes"])
            self.assertTrue(any(0 < e["progress"] < 100 for e in self.events(reply["job"])))
            with patch("forendock.engine.checksum", side_effect=AssertionError("unexpected reread")):
                data = self.call("micro.run", op="sha512", uri=self.uri)
                self.assertTrue(data["cached"])
                self.assertEqual(data["value"], expected)
                hashed = self.call("gate.compute", kind="sha512", uri=self.uri, start=4, length=10, uppercase=True)
                self.assertEqual(hashed["value"], expected[4:14].upper())
            self.assertEqual(fingerprint(self.src.stat()), self.stamp)
            self.src.write_bytes(b"new data")
            with self.assertRaises(Fault):
                self.call("micro.run", op="sha512", uri=self.uri)
            new_uri = self.s.ws.register(self.src)["uri"]
            self.assertNotEqual(new_uri, self.uri)
            data = self.call("micro.run", op="sha512", uri=new_uri)
            self.assertFalse(data["cached"])
            self.assertEqual(data["value"], hashlib.sha512(b"new data").hexdigest())

    def test_cancel_coalesced_gate_and_retry(self):
        started = threading.Event()
        ready = threading.Event()

        def paused(*args):
            started.set()
            self.assertTrue(ready.wait(4))
            return microtools.checksum(*args)

        with patch("forendock.engine.checksum", side_effect=paused):
            try:
                first = self.call("micro.run", op="md5", uri=self.uri, background=True)
                self.assertTrue(started.wait(2))
                second = self.call("micro.run", op="md5", uri=self.uri, background=True)
                self.assertEqual(first, second)
                gate = self.s.gate.check("0"*32, {"kind": "md5"}, self.uri)
                self.assertFalse(gate["accepted"])
                self.assertEqual(gate["job"], first["job"])
                self.assertIsNone(gate["expected"])
                self.call("job.cancel", id=first["job"])
            finally:
                ready.set()
            self.assertEqual(self.wait(first["job"])["state"], "CANCELLED")
        self.assertFalse(self.s.ws.docs("digest"))
        retry = self.call("job.retry", id=first["job"])
        self.assertNotEqual(retry["id"], first["job"])
        last = self.wait(retry["id"])
        self.assertEqual(last["state"], "SUCCEEDED")
        self.assertEqual(last["retry_of"], first["job"])
        self.assertEqual(last["value"], hashlib.md5(self.block*8, usedforsecurity=False).hexdigest())
        self.assertTrue(self.s.gate.check(last["value"], {"kind": "md5"}, self.uri)["accepted"])
        with self.assertRaises(Fault):
            self.call("micro.run", op="time", value="0", background=True)

    def test_inflight_change_cannot_publish_digest(self):
        def replace(op, stream, progress):
            self.src.write_bytes(b"replaced")
            return microtools.checksum(op, stream, progress)
        with patch("forendock.engine.checksum", side_effect=replace):
            row = self.call("micro.run", op="sha256", uri=self.uri, background=True)
            info = self.wait(row["job"])
        self.assertEqual(info["state"], "FAILED")
        self.assertNotIn("value", info)
        self.assertFalse(self.s.ws.docs("digest"))

    def test_native_and_fallback_crc(self):
        data = self.block[:12529]+b"\0"
        first = microtools.crc64(data)
        with patch.object(microtools, "_NATIVE_CRC", None):
            self.assertEqual(first, microtools.crc64(data))
        self.assertEqual(first, microtools.crc64(data[333:], microtools.crc64(data[:333])))
        self.assertEqual(microtools.crc64(b"\0"*9), 0)
