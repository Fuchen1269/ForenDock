"""Run every SOP example against the actual scoped fdock command without a shell."""
import json
import os
import re
import shlex
import subprocess
from pathlib import Path

from forendock.agents import local_skills
from forendock.protocol import SPEC
from scripts.gen_fixtures import OUTPUT
from tests.live_session import LiveSession


IDS = {"case-bootstrap", "computer-domestic-ai", "mobile-tri-os", "server-llm-vectordb",
       "binary-reverse-crypto", "network-pcap-ir", "iov-can-edr", "ai-forgery-c2pa",
       "multimodal-answer-gate"}


class SkillWorkflows(LiveSession):
    def test_real_examples_and_skill_reader(self):
        s = self.service
        job = self.cli("case", "import", str(OUTPUT/"sample"), "--wait")["data"]
        self.assertEqual(job["state"], "SUCCEEDED")
        self.cli("questions", "import", "Q7 [鉴伪] 识读标签，正则=[A-Z][0-9]{2}")
        setup = self.cli("agent", "setup", "codex")["data"]
        cwd = Path(setup["cwd"])
        self.assertEqual(set(setup["skills"]), IDS)
        self.assertEqual({m["id"] for m in self.cli("skills", "list")["data"]["items"]}, IDS)
        files = {name: uri for name, uri in s.ws.db.execute("SELECT name,uri FROM nodes")}
        fact = s.call("analysis.search", {"kind": "edr", "uri": files["drive.asc"]})["data"]["items"][0]
        times = s.call("analysis.search", {"kind": "capture", "uri": files["trace.pcap"]})["data"]["items"][0]
        variables = {"$DISK_URI": files["disk.raw"], "$XML_URI": files["decoded.xml"],
                     "$CHAT_URI": files["chat.sqlite"], "$LEDGER_URI": files["ledger.sqlite"],
                     "$CAN_URI": fact["uri"], "$CAN_LINE": str(fact["line"]),
                     "$CAPTURE_URI": times["uri"], "$FIRST_EPOCH": times["data"]["first_epoch"],
                     "$LAST_EPOCH": times["data"]["last_epoch"], "$VISION_QID": "Q7",
                     "$IMAGE_URI": files["label.jpg"]}
        examples, tracks, totals = 0, set(), []
        for meta, path, body in local_skills():
            name = meta["id"]
            self.assertTrue(body.startswith(f"---\nname: {name}\ndescription: {meta['description']}\n---\n"))
            self.assertEqual(path.parent.name, name)
            parts, after = [], 0
            while after is not None:
                row = self.cli("skills", "get", name, "--cursor", str(after))["data"]
                parts.append(row["text"])
                after = row["next"]
            self.assertEqual("".join(parts), body)
            blocks = re.findall(r"```sh\n(.*?)```", body, re.S)
            self.assertTrue(blocks)
            for line in "\n".join(blocks).splitlines():
                if not line:
                    continue
                with self.subTest(skill=name, command=line):
                    argv = [variables.get(arg, arg) for arg in shlex.split(line)]
                    self.assertEqual(argv[0], "./fdock")
                    self.assertFalse(any(arg.startswith("$") for arg in argv))
                    if os.name == "posix":
                        proc = subprocess.run(argv, cwd=cwd, shell=False, timeout=8, capture_output=True)
                        self.assertEqual(proc.returncode, 0, (proc.stdout[:300], proc.stderr))
                        data = self.check_reply(json.loads(proc.stdout))["data"]
                    else:
                        data = self.cli(*argv[1:])["data"]
                    examples += 1
                    if argv[1:3] == ["analyze", "timeline"]:
                        self.assertEqual(data["items"][0]["data"]["raw"], "1704067200000")
                    if argv[1:3] == ["analyze", "search"]:
                        self.assertTrue(data["items"])
                        for entity in data["items"]:
                            self.assertEqual(entity["track"], argv[argv.index("--track")+1])
                            self.assertEqual(entity["type"], argv[argv.index("--kind")+1])
                            tracks.add(entity["track"])
                            self.assertTrue(s.ws.resolve(entity["uri"]).is_file())
                    if argv[1] == "ask-human":
                        self.assertEqual(data["state"], "WAITING_HUMAN")
                        self.cli("human", "respond", data["id"], "A17")
                    if argv[1:3] == ["micro", "crc64"]:
                        self.assertEqual(data["value"], "6c40df5f0b497347")
                    if argv[1:3] == ["micro", "base64"]:
                        self.assertEqual(data["value"], "ForenDock" if "--options" in argv else "Rm9yZW5Eb2Nr")
                    if argv[1:3] == ["gate", "duration"]:
                        self.assertEqual(data["value"], "2.75")
                    if argv[1:3] == ["sql", "finance"]:
                        totals.append(data["net"])
                    if argv[1:3] == ["sql", "query"]:
                        totals.append(data["rows"][0][1])
        self.assertEqual(tracks, set(SPEC["tracks"]))
        self.assertGreaterEqual(examples, 50)
        self.assertEqual(totals, ["101.25", "101.25"])
        self.assertEqual(self.cli("case", "status")["data"]["pending"], 0)
