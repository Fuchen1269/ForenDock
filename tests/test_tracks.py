"""All seven operators sharing a real case and bounded, paged search."""
from collections import Counter
import json
import tempfile
import unittest
from pathlib import Path

from forendock.protocol import BUDGET, SPEC, encode
from forendock.service import Service
from forendock.workspace import digest, fingerprint
from scripts.gen_fixtures import OUTPUT


class AllTracks(unittest.TestCase):
    def test_combined_pipeline_provenance_paging_and_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            s = Service(folder)
            self.addCleanup(s.close)
            root = OUTPUT / "sample"
            expected = json.loads((OUTPUT/"expected.json").read_bytes())["sha256"]
            before = {name: fingerprint((root/name).stat()) for name in expected}
            job = s.call("case.import", {"path": str(root), "wait": True})
            self.assertEqual(job["data"]["state"], "SUCCEEDED")
            self.assertEqual(job["data"]["warnings"], 0)
            manifest = json.loads(Path(job["artifact_path"]).read_bytes())["items"]
            stats = s.call("analysis.stats")["data"]
            originals = [m for m in manifest if m["uri"].startswith("vfs://raw_evidence/")]
            self.assertEqual(len(originals), len(expected))
            parents = Counter(s.ws.node(s.ws.node(row["uri"])["source"])["name"] for row in manifest
                              if row["uri"].startswith("vfs://derived/"))
            self.assertEqual(parents, {"campus.raw": 2, "mobile.apk": 3, "memo.docx": 5, "entry.hap": 4,
                                       "server.tar": 10, "Manifest.db": 1})
            self.assertEqual(stats["files"]["raw_evidence"], len(expected))
            self.assertGreaterEqual(stats["files"]["derived"], 12)
            self.assertEqual(stats["total"], sum(len(m["entities"]) for m in manifest))
            self.assertEqual(set(stats["tracks"]), set(SPEC["tracks"]))
            seen = set()
            for track, count in stats["tracks"].items():
                self.assertGreater(count, 0)
                cursor = 0
                while cursor is not None:
                    chunk = s.call("analysis.search", {"track": track, "cursor": cursor})["data"]
                    self.assertLessEqual(len(encode(chunk)), BUDGET)
                    for entry in chunk["items"]:
                        self.assertEqual(entry["track"], track)
                        self.assertNotIn(entry["id"], seen)
                        seen.add(entry["id"])
                        self.assertEqual(s.ws.resolve(entry["uri"]).name, entry["name"])
                    cursor = chunk["next"]
            self.assertEqual(len(seen), stats["total"])
            cursor = 0
            while cursor is not None:
                page = s.call("vfs.list", {"area": "derived", "cursor": cursor})["data"]
                for row in page["items"]:
                    out = s.ws.resolve(row["uri"])
                    rec = json.loads(out.with_name(out.name+".provenance.json").read_bytes())
                    self.assertEqual(rec["source_sha256"], digest(s.ws.resolve(row["source"])))
                    self.assertEqual(rec["source"], row["source"])
                    self.assertEqual(rec["sha256"], digest(out))
                cursor = page["next"]
            again = s.call("case.import", {"path": str(root), "wait": True})
            self.assertEqual(again["data"]["cached"], len(expected))
            self.assertEqual(s.call("analysis.stats")["data"], stats)
            self.assertEqual(before, {n: fingerprint((root/n).stat()) for n in expected})
            self.assertEqual(expected, {n: digest(root/n) for n in expected})
            self.doCleanups()
