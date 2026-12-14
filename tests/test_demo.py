"""A real competition round, from demo selection through the submitted case index."""
import csv
import json
import shutil
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from forendock.ipc import call
from forendock.protocol import SPEC
from forendock.workspace import digest
from scripts.gen_fixtures import OUTPUT
from tests.live_session import LiveSession


class CompetitionRound(LiveSession):
    watch = True

    def wait_for(self, check, timeout=12):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if row := check():
                return row
            time.sleep(0.05)
        self.fail("本案任务超时")

    def complete(self, job):
        doc = call(self.root, "job.get", {"id": job["id"]})["data"]
        if doc["state"] in ("QUEUED", "RUNNING"):
            return None
        self.assertEqual(doc["state"], "SUCCEEDED", doc)
        self.assertEqual(doc["warnings"], 0)
        self.assertEqual(doc["progress"], 100)
        return doc

    def mcp_tools(self, *actions):
        requests = [{"jsonrpc": "2.0", "id": n, "method": "tools/call",
                     "params": {"name": "fdock_" + name, "arguments": args}}
                    for n, (name, args) in enumerate(actions, 2)]
        replies = self.mcp(requests)
        results = []
        for req, reply in zip(requests, replies, strict=True):
            self.assertEqual(reply["id"], req["id"])
            self.assertNotIn("error", reply)
            data = reply["result"]
            self.assertFalse(data["isError"], data)
            self.assertEqual(json.loads(data["content"][0]["text"]), data["structuredContent"])
            results.append(self.check_reply(data["structuredContent"])["data"])
        return results

    def test_all_eight_answers_from_live_evidence(self):
        original = self.hub.active
        demo = self.cli("project", "demo")["data"]
        done = self.wait_for(lambda: self.complete(demo["job"]))
        expected = json.loads((OUTPUT/"expected.json").read_bytes())
        self.assertEqual(done["files"], len(expected["sha256"]))
        self.assertNotEqual(demo["project"], original)
        here = self.hub.services[demo["project"]].ws
        self.assertNotEqual(here.root, self.case)

        stats, questions, reviews = self.mcp_tools(("analyze", {"action": "stats"}),
                                                   ("questions", {"action": "list"}),
                                                   ("review", {"action": "list"}))
        self.assertEqual(set(stats["tracks"]), set(SPEC["tracks"]))
        self.assertTrue(all(stats["tracks"].values()))
        self.assertEqual([row["qid"] for row in questions["items"]], [f"Q{i+1}" for i in range(8)])
        sealed = next(r for r in reviews["items"] if r["uri"].endswith("/sealed.zip"))
        self.assertEqual(sealed["status"], "pending")
        self.cli("clue", "密封目录与独立材料分别登记", "--uri", sealed["uri"])
        self.cli("review", "update", sealed["id"], "deferred", "--note", "已保留目录摘要")
        self.assertEqual(here.resolve(sealed["uri"]).name, "sealed.zip")
        self.assertEqual(self.cli("vfs", "list", "--filter", "ledger.csv")["data"]["items"], [])

        # The drop is an independent source, never a claim that the sealed entry was recovered.
        drop = here.imports / "manual-return.abx"
        staging = drop.with_suffix(".part")
        shutil.copyfile(OUTPUT/"sample/settings.abx", staging)
        staging.rename(drop)

        def uri(name):
            items = self.cli("vfs", "list", "--filter", name)["data"]["items"]
            return next(row["uri"] for row in items if row["name"] == name)

        def lookup(kind, source):
            items = self.cli("analyze", "search", "--kind", kind, "--uri", source)["data"]["items"]
            return next(row for row in items if row["uri"] == source and row["type"] == kind)

        disk, abx, ledger = uri("disk.raw"), uri("settings.abx"), uri("ledger.sqlite")
        binary, capture, vehicle, picture = uri("sample.exe"), uri("trace.pcap"), uri("tbox.json"), uri("label.jpg")
        header, radio, program, packets, car = (lookup(kind, source) for kind, source in
            (("disk", disk), ("abx", abx), ("pe", binary), ("capture", capture), ("tbox", vehicle)))
        first, last = (packets["data"][k] for k in ("start_epoch", "end_epoch"))
        xml = radio["data"]["derived"]
        address = ET.parse(here.resolve(xml)).find("./string[@name='server_ip']").text
        self.assertEqual(radio["data"]["addresses"], [address])
        self.assertEqual(here.node(xml)["source"], abx)
        self.assertTrue(car["data"]["valid"])
        hashed, receipt, duration, beijing, vision = self.mcp_tools(
            ("gate", {"kind": "sha256", "uri": disk, "start": 0, "length": 8}),
            ("sql", {"action": "finance", "uri": ledger, "table": "transfers",
                     "column": "amount_cents", "status": "posted"}),
            ("gate", {"kind": "duration", "value": first, "end": last}),
            ("gate", {"kind": "beijing", "value": first}),
            ("ask_human", {"qid": "Q7", "question": "识读标签", "uris": [picture], "wait": False}))
        self.assertEqual(vision["state"], "WAITING_HUMAN")
        self.assertEqual(receipt["count"], 3)
        self.assertEqual(receipt["net_cents"], "10125")
        self.assertEqual(self.cli("case", "status")["data"]["pending"], 1)
        self.cli("human", "respond", vision["id"], expected["label"])
        resolved = self.cli("human", "get", vision["id"])["data"]
        self.assertEqual(resolved["state"], "RESOLVED")
        answers = [
            (disk, hashed["value"], "原始磁盘 SHA-256", {}, {"entity": header["id"]}),
            (xml, address, "ABX 转译 · server_ip", {}, {"line": 2}),
            (ledger, receipt["net"], "整数分合计", {"proof": receipt["proof"]}, {"table": "transfers"}),
            (binary, program["data"]["architecture"], "PE 机器类型", {}, {"entity": program["id"]}),
            (capture, duration["value"], "首末时间差", {"input": first, "end": last}, {"entity": packets["id"]}),
            (vehicle, car["data"]["vin"], "校验位复核", {}, {"entity": car["id"]}),
            (picture, resolved["text"], "人工协查 " + vision["id"], {}, {}),
            (capture, beijing["value"], "首包北京时间", {}, {"entity": packets["id"]}),
        ]
        truth = [expected["sha256"]["disk.raw"][:8], expected["server_ip"], expected["posted"], "x86",
                 expected["duration"], "LFDTESTA0RA000017", expected["label"], expected["beijing"]]
        self.assertEqual([value for _, value, *_ in answers], truth)
        wanted = {f"Q{i}": value for i, value in enumerate(truth, 1)}
        invalid = self.cli("answer", "verify", "Q7", "a17", code=1)
        self.assertFalse(invalid["data"]["accepted"])
        submissions = []
        for i, (source, value, method, rule, location) in enumerate(answers, 1):
            base = {"qid": f"Q{i}", "value": value}
            submissions.append(("answer", {**base, "action": "verify", "rule": {**rule, "uri": source}}))
            submissions.append(("answer", {**base, "action": "submit", "rule": rule, "uri": source,
                                           "command": method, **location}))
        results = self.mcp_tools(*submissions)
        self.assertTrue(all(item["accepted"] for item in results))
        for n, item in enumerate(results[1::2], 1):
            self.assertEqual(item["qid"], f"Q{n}")
            self.assertEqual(item["value"], wanted[item["qid"]])
            self.assertEqual(item["sha256"], digest(here.resolve(item["uri"])))
            self.assertEqual(item["source_sha256"], digest(here.resolve(item["source"])))
        self.assertEqual(results[3]["source"], abx)

        def returned():
            jobs = call(self.root, "job.list")["data"]["items"]
            match = next((j for j in jobs if j["name"] == drop.name), None)
            return match and self.complete(match)

        self.assertEqual(self.wait_for(returned)["origin"], "imports")
        recovered = uri(drop.name)
        self.assertNotEqual(recovered, abx)
        self.assertEqual(here.node(recovered)["sha256"], here.node(abx)["sha256"])
        self.assertIsNone(here.node(recovered)["source"])
        self.assertEqual(here.node(lookup("abx", recovered)["data"]["derived"])["source"], recovered)
        self.assertEqual(self.cli("case", "scan")["data"]["queued"], [])

        for fmt in ("md", "json", "txt", "csv"):
            report = self.cli("report", "export", fmt)
            self.assertEqual(report["data"]["pending"], 0)
            self.assertEqual(Path(report["artifact_path"]).parent, here.root)
        with (here.root/"answers.csv").open(encoding="utf-8-sig", newline="") as f:
            self.assertEqual({r["qid"]: r["answer"] for r in csv.DictReader(f)}, wanted)
        self.assertEqual(json.loads((here.root/"answers.json").read_bytes()), wanted)
        self.assertEqual(dict(row.split("\t") for row in (here.root/"answers.txt").read_text().splitlines()), wanted)
        writeup = (here.root/"writeup.md").read_text()
        self.assertIn("已提交 8 / 8", writeup)
        for marker in [vision["id"], "posted", abx, xml, *wanted.values()]:
            self.assertIn(marker, writeup)
        preview = self.cli("report", "preview")["data"]
        self.assertIsNotNone(preview["next"])
        parts = [preview["text"]]
        while preview["next"] is not None:
            preview = self.cli("report", "preview", "--cursor", str(preview["next"]))["data"]
            parts.append(preview["text"])
        self.assertEqual("".join(parts), writeup)
        exported = self.cli("project", "export", demo["project"])
        with zipfile.ZipFile(exported["artifact_path"]) as package:
            self.assertIsNone(package.testzip())
            self.assertEqual(json.loads(package.read("answers.json")), wanted)
            self.assertEqual(package.read("writeup.md").decode(), writeup)
            self.assertNotIn(".control.json", package.namelist())
            self.assertNotIn("disk.raw", package.namelist())
            self.assertEqual(len(json.loads(package.read("answer.json"))), 8)
        self.cli("project", "open", original)
        self.assertEqual(self.cli("answer", "list")["data"]["items"], [])
        self.cli("vfs", "resolve", disk, code=2)
        self.cli("project", "open", demo["project"])
        self.assertEqual(len(self.cli("questions", "list", "--state", "SUBMITTED")["data"]["items"]), 8)
        self.assertEqual({key: digest(OUTPUT/"sample"/key) for key in expected["sha256"]}, expected["sha256"])
