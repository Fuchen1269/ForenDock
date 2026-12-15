"""Exact JSON pagination for accepted facts without putting an unbounded record on RPC."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from forendock.cli import parse
from forendock.project_hub import ProjectHub
from forendock.protocol import BUDGET, Fault, encode
from scripts.gen_fixtures import OUTPUT


class EntityDetails(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.hub = ProjectHub(self.root/"cases", watch=False)
        self.addCleanup(self.hub.close)
        self.service = self.hub.services[self.hub.active]

    def get(self, kind, term):
        page = self.hub.call("analysis.search", {"kind": kind, "filter": term})["data"]
        self.assertLessEqual(len(encode(page)), BUDGET)
        row, = page["items"]
        return row

    def complete(self, item):
        fragments = []
        cursor = 0
        while cursor is not None:
            page = self.hub.call("analysis.detail", {"id": item["id"], "cursor": cursor})["data"]
            self.assertLessEqual(len(encode(page)), BUDGET)
            self.assertEqual(page["id"], item["id"])
            fragments.append(page["text"])
            if page["next"] is not None:
                self.assertGreater(page["next"], cursor)
                self.assertEqual(page["next"], cursor+len(page["text"]))
            cursor = page["next"]
        full = "".join(fragments)
        self.assertEqual(len(full), page["total"])
        return json.loads(full), len(fragments)

    def test_paginated_unicode_search_document_and_prompt(self):
        directory = self.root/"imported"
        directory.mkdir()
        text = '  西区 "文档"\r\n'+"  🧭行\t测试\\\n"*900+"尾页匹配   "
        (directory/"docstore.json").write_bytes(encode([{"id": "x"*1100, "text": text}]))
        (directory/"prompt.txt").write_bytes(text.encode())
        job = self.service.engine.submit(directory, wait=True)
        self.assertEqual(job["data"]["warnings"], 0)
        for kind in ("document", "prompt"):
            item = self.get(kind, "尾页匹配")
            self.assertTrue(item["data"]["detail_paged"])
            self.assertNotIn("line", item)
            self.assertEqual(parse(["analyze", "detail", item["id"]]), ("analysis.detail", {"id": item["id"]}))
            fact, count = self.complete(item)
            self.assertGreater(count, 2)
            self.assertEqual(fact["data"]["text"], text)
            if kind == "document":
                self.assertEqual(fact["data"]["derived_line"], 1)
                self.assertEqual(fact["data"]["id"], "x"*1100)
                derived = self.service.ws.resolve(fact["data"]["derived"])
                self.assertEqual(json.loads(derived.read_bytes())["text"], text)
            self.assertNotIn("detail_paged", fact["data"])
            with self.assertRaises(Fault):
                self.hub.call("analysis.detail", {"id": item["id"], "cursor": 10**8})
        self.hub.create("隔离案件")
        with self.assertRaises(Fault):
            self.hub.call("analysis.detail", {"id": item["id"]})

    def test_fact_limit_preserves_earlier_results_and_reports_warning(self):
        source = OUTPUT/"sample/server/notes/prompt.md"
        with patch("forendock.entities.MAX_FACTS", 1):
            job = self.service.engine.submit(source, wait=True)["data"]
        self.assertEqual((job["state"], job["warnings"]), ("SUCCEEDED", 1))
        self.assertIn("超出限制", self.get("warning", "prompt.md")["data"]["message"])
        self.assertTrue(self.get("signature", "prompt.md"))
        retry = self.service.engine.submit(source, wait=True)["data"]
        self.assertEqual((retry["warnings"], retry["cached"]), (0, 0))
        self.assertTrue(self.get("prompt", "观测站尾号"))

    def test_short_record_and_revalidation_each_page(self):
        source = self.root/"prompt.md"
        source.write_bytes((OUTPUT/"sample/server/notes/prompt.md").read_bytes())
        self.service.engine.submit(source, wait=True)
        prompt = self.get("prompt", "观测站尾号")
        self.assertEqual(self.complete(prompt)[1], 2)
        signature = self.get("signature", "prompt.md")
        self.assertEqual(self.complete(signature)[1], 1)
        source.write_text("changed")
        with self.assertRaises(Fault):
            self.hub.call("analysis.detail", {"id": prompt["id"], "cursor": 30})
