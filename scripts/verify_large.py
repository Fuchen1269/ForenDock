"""Optional large-image regression. No real files or paths are accepted as arguments."""
import argparse
import hashlib
import json
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"services/daemon"), str(ROOT)]

from forendock.ipc import call
from forendock.protocol import BUDGET, encode
from forendock.workspace import fingerprint
from scripts.gen_fixtures import disk
from tests.test_desktop_native import DesktopNative

MIB, GIB = 1024**2, 1024**3


def rss_mib():
    import resource
    high = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(high / (MIB if sys.platform == "darwin" else 1024), 1)


class SparseImage(DesktopNative):
    gib = 20

    def rpc(self, method, **params):
        data = call(self.hub.root, method, params, timeout=5, project=self.project)["data"]
        self.assertLessEqual(len(encode(data)), BUDGET)
        return data

    def complete(self, job_id):
        end = time.monotonic()+max(self.gib*12, 120)
        while time.monotonic() < end:
            row = self.rpc("job.get", id=job_id)
            if row["state"] not in ("RUNNING", "QUEUED"):
                self.assertEqual(row["state"], "SUCCEEDED", row)
                self.assertEqual(row["warnings"], 0)
                self.assertEqual(row["processed_bytes"], self.gib*GIB)
                self.assertEqual(row["progress"], 100)
                with self.ws.lock:
                    events = [json.loads(body) for body, in self.ws.db.execute(
                        "SELECT body FROM events WHERE kind='JOB_PROGRESS' AND json_extract(body,'$.id')=? "
                        "ORDER BY seq", (job_id,))]
                readings = [event.get("processed_bytes", 0) for event in events]
                self.assertEqual(readings, sorted(readings))
                self.assertTrue(any(0 < n < self.gib*GIB for n in readings))
                return {"elapsed_ms": row["elapsed_ms"], "events": len(events), "value": row.get("value")}
            time.sleep(0.1)
        self.fail("large image test timed out")

    def test_stream_and_window(self):
        path = self.tmp/"sparse.raw"
        total = self.gib*GIB
        head, end = disk()[:512], b"FD-TAIL-17"
        with path.open("xb") as f:
            f.write(head)
            f.seek(8*MIB)
            f.write(b"\0")
            f.flush()
            self.assertLess(path.stat().st_blocks*512, MIB, "temporary volume needs sparse file support")
            f.seek(total-len(end))
            f.write(end)
        path.chmod(0o400)
        stamp = fingerprint(path.stat())
        job = self.rpc("case.import", path=str(path))
        timing = self.complete(job["id"])
        [node] = self.rpc("vfs.list")["items"]
        self.assertEqual((node["size"], node["kind"]), (total, "raw"))
        req = {"project": self.project, "uri": node["uri"]}
        tail = self.request("/window", {**req, "offset": total-4096, "length": 4096})
        self.assertEqual(tail, bytes(4096-len(end))+end)
        self.assertEqual(self.request("/window", {**req, "offset": total//2, "length": 65536}), bytes(65536))
        self.assertEqual(self.request("/window", {**req, "offset": 0})[:512], head)
        digest = self.rpc("micro.run", op="crc64", uri=node["uri"])
        self.assertTrue(digest["queued"])
        crc = self.complete(digest["job"])
        self.assertEqual(self.rpc("gate.compute", kind="crc64", uri=node["uri"])["value"], crc["value"])
        # Compute an independent SHA-256 from the expected bytes, without rereading the fixture.
        h = hashlib.sha256(head)
        count, rest = divmod(total-len(head)-len(end), MIB)
        block = bytes(MIB)
        for _ in range(count):
            h.update(block)
        h.update(block[:rest]+end)
        self.assertEqual(h.hexdigest(), node["sha256"])
        self.assertEqual(fingerprint(path.stat()), stamp)
        peak = rss_mib()
        self.assertLess(peak, 384, "unexpected memory use in Python test driver plus daemon")
        print(json.dumps({"sparse_gib": self.gib, "registered": timing, "crc64": crc, "peak_python_mib": peak,
                          "sha256": node["sha256"], "allocated_bytes": path.stat().st_blocks*512}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gib", type=int, default=20)
    args = parser.parse_args()
    if not 1 <= args.gib <= 100 or sys.platform not in ("darwin", "linux"):
        parser.error("requires 1–100 GiB and a macOS or Linux sparse temporary volume")
    SparseImage.gib = args.gib
    suite = unittest.TestSuite([SparseImage("test_stream_and_window")])
    sys.exit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
