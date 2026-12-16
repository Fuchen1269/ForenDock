"""S16 wire layout controls with no dependencies on the TL decoder or project sample builders."""
from __future__ import annotations

import sqlite3
import struct
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from forendock.mobile.store import MobileStore
from forendock.service import Service
from scripts.blind_collect import pages
from tests.s15_cases import identity

CLOCK = 1740000000
MSG = 0x7600b9d3
VECTOR = 0x1cb5c415
SOURCE = "原列中保留的句子"
BODY = "对象正文"
LONG = "春夏秋冬风与云共舞"*118


def word(*numbers):
    return struct.pack("<"+"I"*len(numbers), *numbers)


def string(text):
    data = text.encode()
    n = len(data)
    data = (bytes([n]) if n < 254 else b"\xfe"+n.to_bytes(3, "little"))+data
    return data+b"\0"*(-len(data) % 4)


def packet(mid, body=BODY, flags=0, prefix=b"", suffix=b""):
    return b"".join((word(MSG, flags | 256, 0, mid), word(0x59511722, 26, 0),
                     word(0x36c6019a, 77, 0), prefix, word(CLOCK), string(body), suffix))


def rows():
    def span(mid, offset):
        return packet(mid, "🚆火车", 128, suffix=word(VECTOR, 1, 0xbd610bc9, offset, 2))

    def record(mid, data, body=None, uid=-77, time=CLOCK, sender=26):
        return mid, uid, time, sender, data, body

    forward = word(0x4e4df4bb, 1, 0x59511722, 8, 0, CLOCK-60)
    reply = word(0xddb5ab75, 16, 1)
    group = word(0x7a800e0a, 256, 12, 0x59511722, 26, 0, 0x36c6019a, 77, 0, CLOCK,
                 0x15cefd00, VECTOR, 2, 41, 0, 42, 0)
    unknown = word(0xe108bb01, 41, 42)
    return [record(1, span(1, 2)), record(2, span(2, 1)), record(3, packet(3, flags=64, suffix=word(15))),
            record(4, packet(4, "尾部")+word(7)), record(5, packet(5, flags=32768, suffix=word(CLOCK-5))),
            record(6, unknown, "备用列"), record(7, unknown), record(8, packet(8)[:-7], "截断备用"),
            record(9, packet(90)), record(10, packet(10), uid=-78),
            record(11, packet(11), SOURCE, time=CLOCK+5, sender=29),
            record(12, group), record(13, packet(13, flags=12, prefix=forward+reply)), record(14, packet(14, LONG)),
            record(15, None, "明文消息"), record(16, None)]


def create(root, samples):
    path = root/"phone01/data/user/10/org.telegram.messenger/files/account2/cache4.db"
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE messages_v2(mid INTEGER PRIMARY KEY,uid,date,sender_id,data BLOB,body)")
        db.executemany("INSERT INTO messages_v2 VALUES (?,?,?,?,?,?)", samples)
    return path


class TelegramFields(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.samples = rows()
        path = create(root/"src", self.samples)
        before = identity(path)
        self.svc = Service(root/"case")
        self.addCleanup(self.svc.close)
        job = self.svc.engine.submit(root/"src", wait=True)["data"]
        self.assertEqual((job["state"], job["warnings"]), ("SUCCEEDED", 0))
        self.assertEqual(identity(path), before)
        self.store = MobileStore(self.svc.ws)

    def query(self, **params):
        return list(pages(self.svc, "mobile.messages", params))

    def test_s16_binary_prefixes_and_coverage(self):
        obs = {o["msg_id"]: o for o in self.store.observations()}
        self.assertEqual(len(obs), 16)
        for mid, uid, time, sender, data, body in self.samples:
            row = obs[mid]
            self.assertEqual(row["raw_fields"]["body"], body)
            self.assertEqual((row["account_id"], row["user_space"]), ("2", "user/10"))
            if data is not None:
                self.assertEqual(bytes.fromhex(row["raw_fields"]["data"]["hex"]), data)
                tl = row["fields"]["tl"]
                self.assertEqual(tl["consumed"] + tl["unread"], len(data))
                self.assertEqual(tl["unread_range"], [tl["consumed"], len(data)])
        self.assertEqual(obs[1]["fields"]["entities"][0]["text"], "火车")
        self.assertEqual(obs[2]["fields"]["tl"]["unknowns"][0]["error"], "entity_range")
        for mid, offset in [(2, 64), (3, 60), (4, 52)]:
            self.assertEqual(obs[mid]["fields"]["tl"]["unknowns"][0]["offset"], offset)
        self.assertEqual(obs[5]["fields"]["tl"]["unknowns"][0]["queue"], "clock_anomaly")
        self.assertEqual(obs[6]["body_text"], "备用列")
        self.assertEqual(obs[7]["event_type"], "unparsed_message")
        self.assertEqual(obs[8]["body_text"], "截断备用")
        self.assertEqual(obs[8]["fields"]["tl"]["unknowns"][0]["error"], "truncated")
        self.assertEqual(obs[12]["fields"]["action"]["users"], [41, 42])
        self.assertEqual(obs[13]["fields"]["fwd_from"]["from_id"], "user:8")
        self.assertEqual(obs[13]["parent_msg_id"], 1)
        self.assertEqual(obs[14]["body_text"], LONG)
        self.assertEqual(obs[15]["record_status"], "present")
        self.assertEqual(obs[16]["event_type"], "unparsed_message")
        run, = self.store.runs()
        details = run["summary"]["telegram"]
        self.assertEqual((details["objects"], details["without_blob"]), (14, 2))
        self.assertEqual(sum(sum(stat.values()) for stat in details["constructors"].values()), 14)
        self.assertEqual(details["constructors"]["0xe108bb01"]["unknown"], 2)
        self.assertEqual(details["input_form"], "android_sqlite")
        self.assertTrue(run["summary"]["semantic_partial"])
        self.assertEqual(details["conflicting_rows"], 3)
        for mid in (1, 2, 6, 8, 9, 11, 13, 14):
            trace = list(pages(self.svc, "mobile.trace", {"obs_id": obs[mid]["obs_id"]}))
            original = next(i["value"] for i in trace if i["section"] == "occurrences"
                            and i["value"]["obs_id"] == obs[mid]["obs_id"])
            self.assertEqual(original["raw_fields"], obs[mid]["raw_fields"])
        self.assertEqual(len(self.query()), 16)

    def test_actual_matching_column_and_disagreement(self):
        for query, path, value in [("原列", ["raw_fields", "body"], SOURCE),
                                   (SOURCE, ["raw_fields", "body"], SOURCE),
                                   (BODY, ["fields", "tl", "text"], BODY)]:
            result, = self.query(text=query, msg_id="11")
            self.assertEqual(result["body_text"], BODY)
            self.assertEqual(result["record_status"], "conflict")
            self.assertEqual(set(result["conflicts"]), {"body_text", "sender_id", "sent_ts"})
            fields = result["row_conflicts"]
            self.assertEqual({r["field"] for r in fields}, set(result["conflicts"]))
            pair = next(f for f in fields if f["field"] == "body_text")
            self.assertEqual([c["value"] for c in pair["candidates"]], [SOURCE, BODY])
            self.assertEqual([c["column"] for c in pair["candidates"]], ["body", "data"])
            hit = next(h for h in result["hits"] if h["path"] == path)
            self.assertEqual(hit["value"], value)
            self.assertEqual(hit["locator"]["column"], "body" if value == SOURCE else "data")
            self.assertEqual(hit["obs_id"], result["obs_id"])
        self.assertEqual(self.query(text="原列")[0]["msg_id"], 11)
        self.assertEqual(self.query(text="春夏秋冬")[0]["body_text"], LONG)
        self.assertEqual(self.query(sender="29")[0]["msg_id"], 11)
        self.assertEqual(self.query(text="截断备用")[0]["record_status"], "partial")
        self.assertFalse(self.query(text="不存在的关键词"))
        messages = {o["msg_id"]: o for o in self.query()}
        self.assertIn("msg_id", messages[9]["conflicts"])
        self.assertIn("chat_id", messages[10]["conflicts"])
        self.assertNotIn("sender_id", messages[1]["conflicts"])
        self.assertIn("0x7600b9d3", messages[11]["tl_status"]["constructor"])
        self.assertEqual(messages[11]["tl_status"]["layer"], 237)
        self.assertEqual(messages[6]["tl_status"]["status"], "unknown")
        self.assertEqual(messages[8]["tl_status"]["status"], "partial")
