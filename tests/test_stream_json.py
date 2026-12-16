"""Incremental real import for large arrays, cross-block strings, JSONL holes and late metadata."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from forendock.mobile.stream_json import read_json
from forendock.protocol import Fault, encode
from forendock.service import Service
from tests.s15_cases import identity


class StreamJSON(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.svc = Service(self.root/"case")
        self.addCleanup(self.svc.close)

    def feed(self,data,name="result.json"):
        path = self.root/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(data)
        before = identity(path)
        job = self.svc.engine.submit(path,wait=True)["data"]
        self.assertEqual((job["state"],job["warnings"]),("SUCCEEDED",0),job)
        self.assertEqual(identity(path),before)
        uri = next(n["uri"] for n in self.svc.ws.nodes()["data"]["items"] if n["name"]==path.name)
        return self.svc.mobile.store.observations(source_uri=uri),self.svc.mobile.store.runs(source_uri=uri)[0]

    def test_nested_chats_metadata_after_messages_and_boundary(self):
        value = "中文\n引号\"\\🌙"+("甲"*271)
        doc = {"chats":{"list":[{"messages":[{"id":i+2**60,"text":value} for i in range(1030)],"id":9,"name":"乙"},
                              {"id":7,"messages":[{"id":25,"text":"另一条"}]}]}}
        with patch("forendock.mobile.stream_json.BLOCK", 211):
            obs,run = self.feed(b"\xef\xbb\xbf"+encode(doc))
        self.assertEqual(len(obs),1031)
        self.assertEqual(run["summary"]["segments"],3)
        self.assertEqual(run["summary"]["encoding"],"utf-8-sig")
        self.assertEqual((obs[1029]["msg_id"],obs[1029]["chat_name"],obs[1029]["body_text"]),
                         (str(2**60+1029),"乙",value))
        self.assertEqual(obs[1029]["locator"]["json_pointer"],"/chats/list/0/messages/1029")
        self.assertEqual((obs[-1]["chat_id"],obs[-1]["body_text"]),(7,"另一条"))

    def test_jsonl_preserves_invalid_line_and_continues(self):
        parts = [b'{"msg_id":17,"body":"one"}\r\n',b'{"msg_id":,}\r\n',b'{"msg_id":"018","body":"end"}\n']
        rows,run = self.feed(b"".join(parts),"report.jsonl")
        self.assertEqual((len(rows),rows[2]["msg_id"],rows[2]["locator"]["line"]),(3,"018",3))
        self.assertEqual(rows[1]["locator"]["byte_range"], [len(parts[0]),len(parts[0])+len(parts[1])])
        self.assertEqual(rows[1]["record_status"],"unparsed")
        self.assertTrue(run["summary"]["partial"])
        self.assertEqual(run["counts"]["unknowns"],1)

    def test_damaged_array_keeps_separate_prefix(self):
        body = b'{"id":7,"messages":['+b",".join(encode(dict(id=i,text=str(i))) for i in range(550))+b',{"bad":'
        obs,run = self.feed(body)
        self.assertTrue(run["summary"]["partial"])
        self.assertEqual(len(obs),551)
        self.assertEqual(obs[-2]["body_text"],"549")
        self.assertEqual(obs[-1]["event_type"],"unparsed_region")
        self.assertEqual(obs[-1]["locator"]["json_pointer"],"/messages/550")
        self.assertEqual(run["counts"]["unknowns"],1)

    def test_array_exact_numbers_and_gb18030(self):
        data = '[{"msg_id":"0001","body":"原文","n":1.23e-11},{"msg_id":17,"body":"尾"}]'.encode("gb18030")
        with patch("forendock.mobile.stream_json.BLOCK",3):
            obs,run = self.feed(data,"report.json")
        self.assertEqual(run["summary"]["encoding"],"gb18030")
        self.assertEqual(obs[0]["raw_fields"]["n"],"1.23e-11")
        self.assertEqual(obs[0]["msg_id"],"0001")
        self.assertEqual(obs[1]["locator"]["json_pointer"],"/1")

    def test_reject_duplicate_keys_and_invalid_containers(self):
        for raw in (b'{"messages":[],"messages":[]}',b'{"chats":{"list":[false]}}',b'{"messages":[bad',b'{}{}',
                    b'{"nested":'+b'['*72+b'0'+b']'*72+b'}'):
            with self.assertRaises(Fault), read_json(io.BytesIO(raw), lambda:None):
                pass
