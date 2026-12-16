"""G05. A generated classroom dataset exercises the collection and scoring boundary."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from forendock.service import Service
from forendock.workspace import digest, fingerprint
from scripts.blind_collect import collect
from scripts.blind_format import load, save
from scripts.blind_score import score


class BlindTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.device = self.root/"student"
        self.device.mkdir()
        self.db = self.device/"改名"
        db = sqlite3.connect(self.db)
        self.long = "春天的图书室，"*1700
        with db:
            db.execute("CREATE TABLE messages_v2(mid INTEGER PRIMARY KEY,uid INTEGER,date,body)")
            db.executemany("INSERT INTO messages_v2 VALUES(?,3,1700000000,?)", [(1, self.long), (2, "阅读")])
        db.close()
        sample = dict(corpus="lesson", version="3", split="synthetic", platform="Android",
                      app_build="classroom-2", device="01", root_alias="student", producer="creator")

        def probe(key, msg=None, field="body_text"):
            params = {"view": "raw_only"}
            if msg is not None:
                params["msg_id"] = str(msg)
            return dict(id=key, method="mobile.messages", params=params, path=[field])

        self.plan = dict(sample=sample, files={self.db.name: digest(self.db)}, probes=[
            probe("long", 1), probe("missing", 3), probe("conflict"), probe("unknown", 1),
            probe("extra", 2), probe("type", 1, "msg_id"), probe("no_column", 2, "xyz"), probe("absent", 4)])
        self.labels = {"long": {"value": self.long}, "missing": {"value": "阅读"},
                       "conflict": {"value": "阅读"}, "unknown": {"unknown": True},
                       "extra": {"absent": True}, "type": {"value": True},
                       "no_column": {"value": 1}, "absent": {"absent": True}}
        self.public, self.receipt, self.key = (self.root/n for n in ("public", "receipt", "key"))

    def run_once(self):
        public = save(self.public, self.plan)
        truth = save(self.key, dict(public_sha256=public, reviewer="independent", labels=self.labels))
        before = fingerprint(self.db.stat()), digest(self.db)
        observed = collect(self.public, self.device, self.receipt)
        self.assertEqual(before, (fingerprint(self.db.stat()), digest(self.db)))
        self.assertEqual(observed, digest(self.receipt))
        return self.receipt, observed, self.key, truth

    def test_public_only_typed_scoring_and_frozen_inputs(self):
        args = self.run_once()
        result = score(*args)
        self.assertEqual(result["known"], 7)
        self.assertEqual(result["spurious"], 3)
        self.assertEqual(result["missed"], 3)
        self.assertFalse(result["ranking_eligible"])
        self.assertIn("合成样本", result["blocking_reasons"])
        self.assertEqual([d["state"] for d in result["details"]],
                         ["correct", "missing", "conflict_with_truth", "unknown", "false_positive",
                          "incorrect", "missing_field", "absent_match"])
        self.assertEqual(result["details"][0]["candidates"][0]["origin"]["locator"]["line"], 1)
        self.assertNotIn("labels", self.receipt.read_text())
        with self.assertRaises(FileExistsError):
            collect(self.public, self.device, self.receipt)
        with self.receipt.open("a") as output:
            output.write("\n")
        with self.assertRaisesRegex(ValueError, "摘要"):
            score(*args)

    def test_parse_gap_cannot_establish_absence_or_ignore_probe_error(self):
        malformed = self.device/"other"
        malformed.write_bytes(bytes(range(256)))
        self.plan["files"][malformed.name] = digest(malformed)
        self.plan["probes"][0]["params"]["unknown_parameter"] = 1
        result = score(*self.run_once())
        self.assertEqual(result["details"][0]["state"], "query_failed")
        self.assertEqual(result["details"][-1]["state"], "absence_unverified")
        self.assertIn("UNPARSED", result["coverage"])

    def test_no_writes_unlisted_files_or_hidden_truth(self):
        for field, value in (("method", "job.cancel"), ("id", "missing"), ("path", [])):
            with self.subTest(field=field):
                path = self.root/field
                bad = json.loads(json.dumps(self.plan))
                bad["probes"][0][field] = value
                save(path, bad)
                with self.assertRaises(ValueError):
                    collect(path, self.device, self.receipt)
        save(self.public, self.plan)
        save(self.device/"answers", self.labels)
        with self.assertRaisesRegex(ValueError, "清单外"):
            collect(self.public, self.device, self.receipt)
        self.assertFalse(self.receipt.exists())

    def test_scoring_rejects_inconsistent_or_duplicate_questions(self):
        args = self.run_once()
        key = load(self.key)[0]
        for n, changed in enumerate([dict(key, public_sha256="other"), dict(key, labels={})]):
            path = self.root/str(n)
            with self.assertRaises(ValueError):
                score(*args[:2], path, save(path, changed))
        broken = self.root/"broken"
        broken.write_text('{"a":1,"a":2}')
        with self.assertRaisesRegex(ValueError, "重复"):
            load(broken)

    def test_demo_is_not_ranked(self):
        svc = Service(self.root/"case")
        self.addCleanup(svc.close)
        data = svc.call("mobile.benchmark", {})["data"]
        self.assertEqual(data["dataset_class"], "DEMONSTRATION")
        self.assertFalse(data["ranking_eligible"])
