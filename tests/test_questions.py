import csv
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from forendock.gate import difference
from forendock.protocol import BUDGET, Fault, encode
from forendock.questions import DEMO_QUESTIONS, constraints
from forendock.service import Service
from scripts.fixture_disks import TITLE, fat_image
from scripts.gen_fixtures import OUTPUT


class Competition(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s = Service(tmp.name)
        self.addCleanup(self.s.close)
        self.ws = self.s.ws
        self.s.questions.ingest(DEMO_QUESTIONS)
        self.images = self.ws.register(OUTPUT/"sample/label.jpg", kind="jpeg")
        self.pic = self.images["uri"]
        self.db = self.ws.register(OUTPUT/"sample/ledger.sqlite", kind="sqlite")["uri"]

    def test_import_conflict_rolls_back_and_filters(self):
        self.assertEqual(self.s.questions.ingest(DEMO_QUESTIONS)["data"]["added"], [])
        for bad in ["Q9 新题\nQ7 冲突", "Q9 [unknown] 新题", "Q9 MD5 前33位", "Q9 正则=[", ""]:
            with self.subTest(text=bad), self.assertRaises(Fault):
                self.s.questions.ingest(bad)
        self.assertFalse(self.ws.get("question", "Q9"))
        self.assertEqual(self.s.questions.ingest("9. [手机] 版本\nUOS 日志")["data"]["added"], ["Q9", "Q10"])
        rows = self.s.call("questions.list", {"track": "mobile"})["data"]["items"]
        self.assertEqual([q["qid"] for q in rows], ["Q2", "Q9"])
        self.assertEqual(constraints("SHA-1 后4位 大写")["start"], 36)
        self.assertEqual(constraints("CRC64 第 2 至 7 位")["length"], 6)
        self.assertEqual(constraints("保留两位小数")["precision"], 2)

    def test_current_submissions_do_not_disappear_behind_history(self):
        first = self.s.questions.submit("Q7", "A17", self.pic, "标签")["data"]
        for i in range(305):
            last = self.s.questions.submit("Q4", str(i), self.pic, "版本模拟")["data"]
        def submissions(**params):
            return self.s.call("answer.list", params)["data"]
        self.assertIsNotNone(submissions()["next"])
        self.assertEqual(submissions(current=True)["items"], [last, first])
        self.assertEqual(submissions(current=True, qid="Q7")["items"], [first])
        self.assertEqual(submissions(current=True, cursor=1), {"items": [first], "next": None})
        self.assertEqual(submissions(qid="Q4", cursor=304)["items"][0]["value"], "0")

    def test_matrix_proof_rechecked_even_if_decoded_values_are_equal(self):
        self.s.questions.ingest("Q9 [车联网] 碰撞前五秒车速")
        matrix = self.ws.imports/"lab.dbc"
        for name in ("lab.dbc", "drive.asc"):
            (self.ws.imports/name).write_bytes((OUTPUT/"sample/vehicle"/name).read_bytes())
        self.s.engine.submit(self.ws.imports, wait=True)
        point = self.s.engine.index.search(kind="edr")["data"]["items"][0]
        def register():
            return self.s.questions.submit("Q9", "65.00", point["uri"], "核对速度和单位",
                                           entity=point["id"])["data"]
        first = register()
        related, = first["related"]
        self.assertEqual(related["role"], "DBC 信号矩阵")
        self.assertEqual(self.ws.resolve(related["uri"]), matrix)
        exported = self.s.reports.export("md")
        report = Path(exported["artifact_path"]).read_text()
        self.assertIn(related["sha256"], report)
        self.assertNotIn("BLF 帧位置", report)
        matrix.write_bytes(matrix.read_bytes()+b"\n")
        with self.assertRaisesRegex(Fault, "关联文件"):
            self.s.reports.export("csv")
        with self.assertRaises(Fault):
            register()
        self.s.engine.submit(matrix, wait=True)
        with self.assertRaisesRegex(Fault, "关联文件"):
            self.s.reports.export("json")
        fresh = register()
        self.assertNotEqual(fresh["related"][0]["sha256"], related["sha256"])
        self.s.reports.export("md")
        self.assertEqual(self.ws.require("answer", first["id"])["related"], [related])

    def test_mapped_and_derived_object_snapshots(self):
        for i, (file, kind, role, field) in enumerate([
                ("mobile/ios", "ios_file", "iOS 映射文件", "mapped_uri"),
                ("settings.abx", "abx", "派生结果", "derived"),
                ("network/keepalive.pcap", "http_file", "派生结果", "derived")], 9):
            with self.subTest(kind=kind):
                qid = f"Q{i}"
                self.s.questions.ingest(qid+" 核对文件来源")
                self.s.engine.submit(OUTPUT/"sample"/file, wait=True)
                fact = self.s.engine.index.search(kind=kind)["data"]["items"][0]
                answer = self.s.questions.submit(qid, "A17", fact["uri"], "核对来源", entity=fact["id"])["data"]
                ref, = answer["related"]
                self.assertEqual(ref["role"], role)
                self.assertEqual(ref["uri"], fact["data"][field])
                self.assertEqual(ref["sha256"], self.ws.node(ref["uri"])["sha256"])
        self.s.reports.export("md")

    def test_disk_entry_reference_keeps_physical_offset_and_member_identity(self):
        self.s.questions.ingest("Q9 [computer] 镜像中的文件名\nQ10 [computer] 镜像中的目录名")
        image = self.ws.imports/"volume.raw"
        image.write_bytes(fat_image())
        self.assertEqual(self.s.engine.submit(image, wait=True)["data"]["warnings"], 0)
        entries = self.s.engine.index.search(kind="disk_entry")["data"]["items"]
        file = next(e for e in entries if e["data"]["path"].endswith(TITLE))
        directory = next(e for e in entries if e["data"]["directory"])
        answer = self.s.questions.submit("Q9", TITLE, file["uri"], "FAT 目录项", entity=file["id"])["data"]
        folder = self.s.questions.submit("Q10", "CASE", directory["uri"], "目录", entity=directory["id"])["data"]
        self.assertNotIn("related", folder)
        self.assertEqual(answer["location"], {"offset": file["offset"]})
        self.assertEqual(self.ws.resolve(answer["uri"]), image)
        self.assertEqual(answer["related"], [{"role": "派生结果", "uri": file["data"]["derived"],
                                              "sha256": file["data"]["sha256"]}])
        self.assertLessEqual(len(encode(answer)), BUDGET)
        report = Path(self.s.reports.export("md")["artifact_path"]).read_text()
        self.assertIn(file["data"]["derived"], report)
        self.assertIn(file["data"]["sha256"], report)
        self.assertIn(f'"offset":{file["offset"]}', report)
        # Extracted bytes and their location are distinct from the parent directory entry.
        with self.assertRaisesRegex(Fault, "定位与所选实体不符"):
            self.s.questions.submit("Q9", TITLE, file["uri"], "目录", entity=file["id"],
                                    offset=file["data"]["data_offset"])
        self.ws.resolve(file["data"]["derived"]).write_bytes(b"modified synthetic copy")
        with self.assertRaisesRegex(Fault, "关联文件"):
            self.s.reports.export("md")

    def test_locked_rules_gate_and_submission(self):
        for qid, rule in [("Q1", {"length": 2}), ("Q3", {"kind": "text"}),
                          ("Q7", {"pattern": ".*"}), ("Q8", {"input": "1704038400"})]:
            with self.assertRaises(Fault):
                self.s.questions.verify(qid, "x", rule)
        self.assertFalse(self.s.questions.verify("Q8", "2024-01-01 00:00:00")["data"]["accepted"])
        self.assertTrue(self.s.questions.verify("Q8", "2024-01-01 08:00:00")["data"]["accepted"])
        times = {"input": "1", "end": "3.755"}
        self.assertTrue(self.s.questions.verify("Q5", "2.76", times)["data"]["accepted"])
        self.assertFalse(self.s.questions.verify("Q5", "2.755", times)["data"]["accepted"])
        self.assertFalse(self.s.questions.submit("Q7", "a17", self.pic, "识图")["data"]["accepted"])
        self.assertFalse(self.ws.docs("answer"))
        with self.assertRaises(Fault):
            self.s.questions.submit("Q7", "A17", self.pic, "识图", line=0)
        sha = self.images["sha256"][:8]
        self.assertTrue(self.s.questions.verify("Q1", sha, {"uri": self.pic})["data"]["accepted"])
        self.s.questions.submit("Q1", sha, self.pic, "SHA256", offset=0)
        self.s.questions.submit("Q1", sha, self.pic, "复核", offset=0)
        self.assertEqual(len(self.s.questions.answers(qid="Q1")["data"]["items"]), 2)
        self.assertEqual(self.s.questions.list(state="SUBMITTED")["data"]["items"][0]["value"], sha)

    def test_review_wait_and_resolve_once(self):
        ask = self.s.collab.ask("图中文字是什么？", [self.pic], "Q7")["data"]
        ident = ask["id"]
        self.assertEqual(self.ws.status()["data"]["pending"], 1)
        self.assertEqual(self.s.engine.get(ident)["data"]["state"], "WAITING_HUMAN")
        with self.assertRaises(Fault):
            self.s.questions.submit("Q7", "A17", self.pic, "识图")
        with self.assertRaises(Fault):
            self.s.collab.ask("重复", [self.pic], "Q7")
        with ThreadPoolExecutor(max_workers=2) as pool:
            waiting = pool.submit(self.s.collab.get, ident, 2)
            self.s.collab.respond(ident, "A17")
            self.assertEqual(waiting.result(timeout=3)["data"]["text"], "A17")
        self.assertEqual(self.s.engine.get(ident)["data"]["state"], "SUCCEEDED")
        with self.assertRaises(Fault):
            self.s.collab.respond(ident, "A18")
        self.assertEqual(self.s.board.list()["data"]["items"][0]["text"], "A17")
        self.assertEqual(self.ws.status()["data"]["pending"], 0)
        self.s.questions.submit("Q7", "A17", self.pic, "人工识图")
        self.assertIn("人工协查 "+ident, self.s.reports.preview()["data"]["text"])
        new = self.s.collab.ask("复查", [self.pic], "Q7")["data"]
        self.s.call("human.cancel", {"id": new["id"]})
        self.assertEqual(self.ws.require("question", "Q7")["state"], "SUBMITTED")
        with self.assertRaises(Fault):
            self.s.engine.retry(ident)

    def test_focus(self):
        url = self.db.replace("vfs:", "db:")+"?table=chat&line=2"
        data = self.s.call("focus", {"uri": url})["data"]
        self.assertEqual((data["view"], data["uri"], data["line"]), ("sqlite", self.db, 2))
        self.assertEqual(self.ws.poll()["data"]["items"][-1]["kind"], "FOCUS_ARTIFACT")
        for url in (self.pic+"?offset=1&offset=2", self.pic+"?line=0", self.pic+"?offset=999999",
                    self.pic.replace("vfs:", "pcap:"), "vm://unknown"):
            with self.assertRaises(Fault):
                self.s.collab.focus(url)
        with self.assertRaises(Fault):
            self.s.collab.ask("图片", [self.db])

    def test_multiple_images_priority_and_export(self):
        secondary = self.ws.imports/"pair.jpg"
        secondary.write_bytes((OUTPUT/"sample/label.jpg").read_bytes())
        image = self.ws.register(secondary, kind="jpeg")
        choices = self.s.call("vfs.list", {"kinds": ["jpeg", "png", "bmp", "gif"]})["data"]["items"]
        self.assertEqual([x["uri"] for x in choices], [self.pic, image["uri"]])
        with self.assertRaises(Fault):
            self.s.collab.ask("重复", [self.pic, self.pic])
        request = self.s.collab.ask("对照识图", [self.pic, image["uri"]], "Q7")["data"]
        for i in range(64):
            other = self.s.collab.ask(str(i), [self.pic])["data"]
            self.s.collab.respond(other["id"])
        self.assertEqual(self.s.collab.list()["data"]["items"][0]["id"], request["id"])
        self.s.collab.respond(request["id"], "A17")
        self.s.questions.submit("Q7", "A17", self.pic, "协查原件比对")
        report = Path(self.s.reports.export("md")["artifact_path"]).read_text()
        self.assertIn("对照图 1 "+image["uri"], report)
        self.assertIn("SHA-256 "+image["sha256"], report)
        secondary.write_text("changed")
        with self.assertRaises(Fault):
            self.s.reports.export("md")

    def test_typed_links_preserve_question_and_row(self):
        self.s.engine.submit(OUTPUT/"sample/vehicle", wait=True)
        fact = self.s.engine.index.search(kind="edr", filter="drive.asc")["data"]["items"][0]
        link = {"qid": "Q6", "text": "检查制动时点", "uri": fact["uri"], "entity": fact["id"]}
        clue = self.s.call("clue.add", link)["data"]
        self.assertEqual(clue["location"], {k: fact[k] for k in ("line", "offset")})
        self.assertEqual(clue["sha256"], self.ws.node(fact["uri"])["sha256"])
        self.assertEqual(self.s.call("clue.list", {"qid": "Q6"})["data"]["items"], [clue])
        self.assertFalse(self.s.call("clue.list", {"qid": "Q2"})["data"]["items"])
        task = self.s.call("agent.task", dict(link, host="pi"))["data"]
        self.assertEqual(task["location"], clue["location"])
        self.assertEqual(self.s.call("agent.list", {"qid": "Q6", "host": "pi"})["data"]["items"], [task])
        for patch in [{"uri": self.pic}, {"offset": fact["offset"]+1}, {"line": 0}, {"qid": "Q909"},
                      {"uri": ""}, {"table": "transfers"}]:
            with self.subTest(patch=patch), self.assertRaises(Fault):
                self.s.call("clue.add", {**link, **patch})
        self.assertEqual(len(self.ws.docs("clue")), 1)

    def test_proof_must_retain_status_database_and_snapshot(self):
        other = self.ws.imports/"other.sqlite"
        other.write_bytes((OUTPUT/"sample/ledger.sqlite").read_bytes())
        uri = self.ws.register(other, kind="sqlite")["uri"]
        wrong = self.s.database.finance(uri, table="transfers", column="amount_cents")["data"]
        self.assertEqual(wrong["net"], "151.25")
        with self.assertRaisesRegex(Fault, "筛选"):
            self.s.questions.verify("Q3", "151.25", {"proof": wrong["proof"]})
        right = self.s.database.finance(uri, table="transfers", column="amount_cents", status="posted")["data"]
        rule = {"proof": right["proof"]}
        with self.assertRaisesRegex(Fault, "不一致"):
            self.s.questions.verify("Q3", "101.25", dict(rule, uri=self.db))
        self.s.questions.submit("Q3", "101.25", uri, "核算", rule=rule)
        Path(str(other)+"-wal").write_bytes(b"uncommitted")
        with self.assertRaisesRegex(Fault, "WAL"):
            self.s.questions.verify("Q3", "101.25", rule)
        with self.assertRaisesRegex(Fault, "WAL"):
            self.s.reports.export("json")

    def test_bound_packet_clock_and_address(self):
        self.assertFalse(self.s.questions.verify("Q2", "375.0.2.1")["data"]["accepted"])
        with self.assertRaisesRegex(Fault, "不一致"):
            self.s.questions.submit("Q2", "192.0.2.7", self.pic, "复核", rule={"uri": self.db})
        self.assertEqual(difference("2024-01-01T01:02:03.999999999Z", "2024-01-01T01:02:04Z"),
                         "0.000000001")
        self.s.engine.submit(OUTPUT/"sample/trace.pcap", wait=True)
        fact = self.s.engine.index.search(kind="capture")["data"]["items"][0]
        rule = {"uri": fact["uri"]}
        self.assertEqual(self.s.questions.verify("Q5", "", rule)["data"]["expected"], "2.75")
        with self.assertRaisesRegex(Fault, "时间不符"):
            self.s.questions.verify("Q5", "2.75", dict(rule, input="100", end="102.75"))
        with self.assertRaisesRegex(Fault, "PCAP"):
            self.s.questions.submit("Q8", "2024-01-01 08:00:00", self.pic, "错绑证据")
        done = self.s.questions.submit("Q5", "2.75", fact["uri"], "按捕获顺序相减")["data"]
        self.assertEqual(done["entity"], fact["id"])
        self.assertEqual(done["location"], {"offset": 24})
        self.assertEqual(done["rule"]["end"], "1704067202.75")
        with self.ws.transaction():
            self.ws.db.execute("DELETE FROM entities WHERE id=?", (fact["id"],))
        with self.assertRaisesRegex(Fault, "已更新"):
            self.s.reports.export("txt")

    def test_reports_proofs_and_pagination(self):
        proof = self.s.database.finance(self.db, table="transfers", column="amount_cents",
                                        status="posted")["data"]["proof"]
        with self.assertRaises(Fault):
            self.s.questions.submit("Q3", "101.25", self.pic, "test", rule={"proof": proof})
        finance = self.s.questions.submit("Q3", "101.25", self.db, "只读核算", rule={"proof": proof})
        self.assertEqual(finance["data"]["location"]["table"], "transfers")
        child = self.ws.derive(self.pic, "test.txt", lambda f: f.write(b"sample"), "text")
        self.s.questions.submit("Q7", "A17", child["uri"], "逐字复核", line=1)
        self.s.questions.submit("Q4", "=1+1", self.pic, "<script> demo *")
        csv_path = self.s.reports.export("csv")["artifact_path"]
        with open(csv_path, encoding="utf-8-sig") as f:
            self.assertEqual(dict(csv.reader(f))["Q4"], "'=1+1")
        json_path = self.s.reports.export("json")["artifact_path"]
        self.assertEqual(json.loads(Path(json_path).read_bytes())["Q4"], "=1+1")
        text_path = self.s.reports.export("txt")["artifact_path"]
        self.assertIn("Q7\tA17\n", Path(text_path).read_text())
        out = self.s.reports.export("md")
        md = Path(out["artifact_path"]).read_text()
        self.assertIn(self.images["sha256"], md)
        self.assertIn(child["sha256"], md)
        self.assertIn("SELECT ledger", md)
        self.assertIn("posted", md)
        cursor, text = 0, ""
        while cursor is not None:
            data = self.s.reports.preview(cursor)["data"]
            self.assertLessEqual(len(encode(data)), BUDGET)
            text += data["text"]
            cursor = data["next"]
        self.assertEqual(text, md)
        Path(child["path"]).write_bytes(b"changed")
        with self.assertRaises(Fault):
            self.s.reports.export("json")
