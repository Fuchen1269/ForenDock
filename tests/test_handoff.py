"""S10 and X4. All exports use synthetic data and a fictitious producer."""
from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from forendock.commands import ACTIONS
from forendock.mobile.report_manifest import SCHEMA
from forendock.protocol import Fault, encode
from forendock.service import Service
from scripts.blind_collect import pages
from tests.mobile_formats_cases import workbook
from tests.s15_cases import identity

MID = "0012345678901234567890"
KEYS = ["会话编号", "信件索引", "发送者ID", "文字原值", "时间", "自定义/列", "附件"]
VALUES = ["0009", MID, "004", "相同", "1700000000", "原始值", "media/second/item.bin"]
FORMATS = ("csv", "tsv", "json", "jsonl", "html", "xlsx", "sqlite")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def manifest(entries, device="D1", root="origin-1"):
    return dict(schema=SCHEMA, handoff_id="mock-A", product=dict(name="合成报告 A", build="test.1"),
                upstream=dict(root_id=root, independence="shared", review_record="对过原始导出清单"),
                scope=dict(device_alias=device, user_space="primary", app_id="com.tencent.mm", account_alias="01",
                           filters=dict(chats=["0009"]), source_timezone="+08:00", include_deleted=False),
                mapping=dict(adapter_id="generic", version="1",
                             field_dictionary=dict(msg_id="信件索引", body_text="文字原值")),
                export=dict(relative_manifest=entries))


def reports(root, kinds=FORMATS, values=VALUES):
    entries = []
    for fmt in kinds:
        path = root / "目录" / fmt / "改过名的文件.dat"
        path.parent.mkdir(parents=True, exist_ok=True)
        spec = dict(format=fmt, path=path.relative_to(root).as_posix(), declared_row_count=1)
        if fmt in {"csv", "tsv", "bcp"}:
            sep = "," if fmt == "csv" else "\t"
            if fmt == "bcp":
                spec.update(columns=KEYS, encoding="utf-16")
            rows = [values] if fmt == "bcp" else [KEYS, values]
            path.write_bytes("\r\n".join(sep.join(row) for row in rows).encode(
                {"csv": "gb18030", "tsv": "utf-8-sig", "bcp": "utf-16"}[fmt]))
        elif fmt in {"json", "jsonl"}:
            raw = dict(zip(KEYS, values))
            path.write_bytes(encode({"records": [raw]} if fmt == "json" else raw))
        elif fmt == "html":
            spec["header"] = True
            content = "".join("<tr>"+"".join(f"<td>{v}</td>" for v in row)+"</tr>" for row in [KEYS, values])
            path.write_text("<table>"+content+"</table>")
        elif fmt == "xlsx":
            lines = []
            for i, row in enumerate((KEYS, values), 1):
                cells = "".join(f'<c r="{chr(65+j)}{i}" t="inlineStr"><is><t>{v}</t></is></c>'
                                for j, v in enumerate(row))
                lines.append(f'<row r="{i}">{cells}</row>')
            sheet = '<worksheet xmlns="urn:test"><sheetData>'+"".join(lines)+'</sheetData></worksheet>'
            path.write_bytes(workbook(extra={"xl/worksheets/sheet1.xml": sheet}))
        elif fmt == "sqlite":
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE MatchItems(" + ",".join(f'"{k}" TEXT' for k in KEYS) + ")")
                db.execute("INSERT INTO MatchItems VALUES(?,?,?,?,?,?,?)", values)
                db.execute("CREATE TABLE Decoy(id,content)")
                db.execute("INSERT INTO Decoy VALUES(100,'干扰项')")
            spec["table"] = "MatchItems"
        spec["sha256"] = sha(path.read_bytes())
        entries.append(spec)
    photo = root / VALUES[-1]
    photo.parent.mkdir(parents=True, exist_ok=True)
    photo.write_bytes(b"synthetic image")
    entries.append(dict(path=VALUES[-1], role="media", sha256=sha(photo.read_bytes())))
    return entries


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.base/"input"
        self.svc = Service(self.base/"case")
        self.addCleanup(self.svc.close)
        self.ws, self.store = self.svc.ws, self.svc.mobile.store

    def register(self, doc, root=None, name="交接.fd"):
        root = root or self.root
        root.mkdir(parents=True, exist_ok=True)
        (root/name).write_bytes(encode(doc))
        for spec in doc["export"]["relative_manifest"]:
            path = root / spec["path"]
            if path.exists() and path.resolve().is_relative_to(root):
                self.ws.register(path, kind="sqlite" if spec.get("format")=="sqlite" else "unknown",
                                 relative=path.relative_to(root).as_posix())
        return self.ws.register(root/name)["uri"]

    def apply(self, uri, align=True):
        return self.svc.call("handoff.apply", dict(uri=uri, align=align, expected_version=self.store.version(),
                                                  reason="复核测试来源"))["data"]

    def rows(self, method, **params):
        return list(pages(self.svc, method, params))

    def test_s10_seven_positions_one_root_and_reversible(self):
        doc = manifest(reports(self.root))
        doc["export"]["declared_row_count"] = 7
        uri = self.register(doc)
        original = {p: identity(p) for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(set(ACTIONS["handoff"]), {"apply", "inspect", "list", "revert", "contribution"})
        meta = self.svc.call("handoff.inspect", {"uri": uri})["data"]
        self.assertEqual((meta["ready"], meta["can_align"], meta["media"], meta["reports"]), (True, True, 1, 7))
        self.assertEqual(len([x for x in self.rows("handoff.inspect", uri=uri) if x["section"]=="member"]), 8)
        receipt = self.apply(uri)
        self.assertFalse(receipt["partial"], receipt)
        self.assertEqual((receipt["rows_seen"], receipt["rows_mapped"], receipt["rows_rejected"]), (7, 7, 0))
        with self.assertRaises(Fault):
            self.apply(uri)
        self.assertFalse(self.rows("mobile.messages", view="raw_only"))
        row, = self.rows("mobile.messages", msg_id=MID, view="report_only")
        self.assertEqual([row[k] for k in ("chat_id", "msg_id", "sender_id", "body_text", "sent_ts")], VALUES[:5])
        self.assertEqual((row["independent_source_count"], row["confirmed_independent_count"], row["conflicts"]), (1, 0, []))
        refs = [r["value"] for r in self.rows("mobile.trace", msg_id=MID, field="body_text") if r["section"]=="occurrences"]
        self.assertEqual(len({r["obs_id"] for r in refs}), 7)
        coords = {r["locator"]["format"]: r["locator"] for r in refs}
        self.assertEqual(coords["csv"]["start_line"], 2)
        self.assertEqual(coords["tsv"]["column_index"], 4)
        self.assertEqual(coords["json"]["json_pointer"], "/records/0/文字原值")
        self.assertEqual(coords["jsonl"]["line"], 1)
        self.assertEqual(coords["xlsx"]["coordinate"], "Sheet1!D2")
        self.assertEqual(coords["html"]["cell_index"], 4)
        self.assertEqual(coords["sqlite"]["column"], "文字原值")
        self.assertTrue(all(r["raw_fields"]["自定义/列"] == "原始值" for r in self.store.observations()))
        self.assertEqual(len(self.store.attachments()), 7)
        self.assertTrue(all(a["mapped_uri"] for a in self.store.attachments()))
        self.assertEqual(original, {p: identity(p) for p in original})
        self.assertEqual(self.rows("handoff.list")[0]["status"], "ACTIVE")
        self.svc.call("handoff.revert", dict(id=receipt["id"], expected_version=self.store.version(), reason="核对输入"))
        self.assertEqual(self.rows("handoff.list")[0]["status"], "REVERTED")
        self.assertFalse(self.store.observations())
        self.assertEqual(len(self.store.observations(history=True)), 7)
        self.assertEqual(self.apply(uri)["rows_mapped"], 7)

    def test_bcp_missing_and_utf16_renamed(self):
        entries = reports(self.root, ("bcp",), VALUES[:3])
        entries[-1]["path"] = "media/missing.bin"
        entries[0]["declared_row_count"] = 2
        uri = self.register(manifest(entries))
        receipt = self.apply(uri)
        self.assertTrue(receipt["partial"])
        self.assertEqual((receipt["rows_seen"], receipt["rows_rejected"]), (1, 1))
        row, = self.store.observations()
        self.assertEqual(row["msg_id"], MID)
        self.assertEqual(row["locator"]["logical_row"], 1)
        self.assertEqual(self.store.unknowns()[0]["missing"], ["body_text"])
        summary = self.store.runs()[0]["summary"]
        self.assertTrue(summary["count_mismatch"])
        self.assertEqual(summary["encoding"], "utf-16")
        self.assertEqual(summary["width_errors"], 1)
        self.assertEqual(self.rows("handoff.list", id=receipt["id"])[1]["value"]["mapping"]["adapter_id"], "generic")

    def test_invalid_declarations_rollback_and_no_pending_leaks(self):
        entries = reports(self.root, ("json", "bcp"))
        for patch in (dict(path="../other"), dict(path="/outside"), dict(path="a/./a"), dict(sha256="f"*64),
                      dict(format="xls"), dict(format="bcp"), dict(path="unregistered")):
            with self.subTest(patch=patch), self.assertRaises(Fault):
                self.apply(self.register(manifest([{**entries[0], **patch}])))
        entries[1]["columns"] = ["bad", "bad"]
        with self.assertRaises(Fault):
            self.apply(self.register(manifest(entries)))
        self.assertEqual(self.store.version(), 0)
        self.assertFalse(self.rows("handoff.list"))
        self.assertFalse(self.store.observations(history=True))

    def test_replacement_stops_restore_and_rejects_cross_case_or_blind_merge(self):
        entries = reports(self.root, ("bcp",))
        doc = manifest(entries)
        doc["upstream"] = {"independence":"unknown"}
        uri = self.register(doc)
        with self.assertRaises(Fault):
            self.apply(uri)
        receipt = self.apply(uri, False)
        other = Service(self.base/"case2")
        self.addCleanup(other.close)
        with self.assertRaises(Fault):
            other.call("handoff.inspect", {"uri": uri})
        self.assertEqual(self.rows("mobile.messages")[0]["unknown_source_count"], 1)
        photo = self.root / VALUES[-1]
        photo.write_bytes(b"replacement")
        self.ws.register(photo)
        self.assertEqual(self.rows("handoff.list")[0]["status"], "STALE")
        self.assertFalse(self.store.observations())
        with self.assertRaises(Fault):
            self.svc.call("handoff.revert", dict(id=receipt["id"], expected_version=self.store.version(), reason="不覆盖"))

    def decide(self, target, action, **params):
        return self.svc.call("mobile.decide", dict(target_id=target, action=action,
                             reason="逐项核对坐标", expected_version=self.store.version(), **params))

    def test_x4_mapping_reversal_and_same_text_on_different_device(self):
        self.apply(self.register(manifest(reports(self.root))), align=False)
        sources = self.store.sources()
        other = self.base/"phone2"
        second = manifest(reports(other, ("csv",)), device="D2", root="origin-2")
        second.update(handoff_id="mock-B")
        second["upstream"].update(independence="independent")
        self.apply(self.register(second, other))
        self.assertEqual(len(self.rows("mobile.messages", msg_id=MID)), 8)
        for source in sources:
            self.decide(source["source_uri"], "confirm_mapping", mapping=dict(canonical_namespace="D1-user"))
        found = self.rows("mobile.messages", msg_id=MID, text="相同")
        self.assertCountEqual([r["device"] for r in found], ["D1", "D2"])
        self.assertEqual([r["source_group_count"] for r in found], [1, 1])
        self.assertEqual([r["confirmed_independent_count"] for r in found], [0, 1])
        self.assertEqual(len(self.rows("mobile.links", kind="attachment", status="MATCHED")), 8)
        for source in reversed(sources):
            self.decide(source["source_uri"], "revert")
        self.assertEqual(len(self.rows("mobile.messages", msg_id=MID, text="相同")), 8)
        self.assertEqual(len(self.store.decisions()), 14)
        self.assertEqual(len({s["upstream"]["root_id"] for s in self.store.sources()}), 2)

    def test_field_decision_different_origins_and_reversal(self):
        a = manifest(reports(self.root, ("json",)))
        self.apply(self.register(a))
        second = self.base/"more"
        b = manifest(reports(second, ("bcp",), [*VALUES[:2], "005", "不同", *VALUES[4:]]))
        b["product"].update(name="示例 B")
        self.apply(self.register(b, second))
        msg, = self.rows("mobile.messages", msg_id=MID)
        self.assertEqual(msg["source_group_count"], 1)
        self.assertTrue({"body_text", "sender_id"} <= set(msg["conflicts"]))
        left, right = self.store.sources()
        for field, source in [("body_text", left), ("sender_id", right)]:
            self.decide(msg["target_id"]+":"+field, "accept", source_uri=source["source_uri"])
        current, = self.rows("mobile.messages", msg_id=MID)
        self.assertEqual((current["body_text"], current["sender_id"]), ("相同", "005"))
        parts = self.rows("handoff.contribution", msg_id=MID)
        chosen = {r["field"]: r for r in parts if r.get("supports_display")}
        self.assertEqual(chosen["body_text"]["candidate"]["locator"]["json_pointer"], "/records/0/文字原值")
        self.assertEqual(chosen["sender_id"]["candidate"]["locator"]["column_index"], 3)
        self.assertEqual(chosen["sender_id"]["tool"], "示例 B")
        self.decide(msg["target_id"]+":sender_id", "revert")
        current, = self.rows("mobile.messages", msg_id=MID)
        self.assertNotIn("sender_id", current)
        self.assertEqual(current["body_text"], "相同")

    def test_restore_previous_projection_and_out_of_scope(self):
        entries = reports(self.root, ("csv",))
        uri = self.register(manifest(entries))
        path = self.root/entries[0]["path"]
        node = self.ws.register(path)
        before = self.store.publish_run(node, [dict(obs_id="former", locator={"line":1}, body_text="旧投影")])
        receipt = self.apply(uri)
        self.assertEqual(self.store.observations()[0]["msg_id"], MID)
        self.svc.call("handoff.revert", dict(id=receipt["id"], expected_version=self.store.version(), reason="回退"))
        self.assertEqual(self.store.observations()[0]["run_id"], before["run_id"])
        doc = manifest(entries)
        doc["scope"]["filters"]["chats"] = ["elsewhere"]
        self.apply(self.register(doc, name="other.fd"))
        body = [r for r in self.rows("handoff.contribution", msg_id=MID) if r.get("field")=="body_text"]
        self.assertEqual(body[0]["candidate"]["excluded_reason"], "out_of_scope")
        self.assertFalse(body[0]["supports_display"])

    def test_raw_and_export_compare_unknown_origin_and_wrong_value_attribution(self):
        self.apply(self.register(manifest(reports(self.root, ("csv",)))))
        source = self.store.sources()[0]
        raw = self.base/"phone"/"device1"/"data"/"user"/"0"/"com.tencent.mm"/"raw.sqlite"
        raw.parent.mkdir(parents=True)
        with closing(sqlite3.connect(raw)) as db, db:
            db.execute("CREATE TABLE message(msgId INTEGER PRIMARY KEY,msgSvrId TEXT,talker TEXT,content TEXT,type INTEGER)")
            db.execute("INSERT INTO message VALUES(123,?,?,?,1)",(MID,"0009","原库内容"))
        stamp = identity(raw)
        self.svc.engine.submit(self.base/"phone", wait=True)
        original, = self.rows("mobile.messages", view="raw_only")
        self.assertEqual(original["body_text"], "原库内容")
        for uri in (source["source_uri"], original["source_uri"]):
            binding = dict(canonical_namespace="verified-pair")
            if uri == original["source_uri"]:
                binding.update(identity_field="server_msg_id")
            self.decide(uri, "confirm_mapping", mapping=binding)
        current, = self.rows("mobile.messages", msg_id=MID)
        self.assertIn("body_text", current["conflicts"])
        self.assertEqual(current["unknown_source_count"], 1)
        target = current["target_id"]+":body_text"
        with self.assertRaisesRegex(Fault, "原始候选"):
            self.decide(target, "accept_value", source_uri=source["source_uri"], value="原库内容")
        self.decide(target, "accept_value", source_uri=original["source_uri"], value="原库内容")
        self.assertEqual(self.rows("mobile.messages", msg_id=MID)[0]["body_text"], "原库内容")
        parts = self.rows("handoff.contribution", msg_id=MID)
        refs = [r["candidate"] for r in parts if r.get("field")=="msg_id"]
        self.assertTrue(any(r["locator"].get("column_index")==2 and r["value"]==MID for r in refs))
        self.assertEqual(len(refs), 2)
        self.assertTrue(any(r["locator"].get("column")=="msgSvrId" for r in refs))
        self.decide(original["source_uri"], "revert")
        self.assertEqual(self.rows("mobile.messages", msg_id="123")[0]["body_text"], "原库内容")
        self.assertEqual(stamp, identity(raw))
