"""P3 integration checks, using only synthetic case-local files."""
import json
import random
import sqlite3
import struct
import tempfile
import unittest
from contextlib import closing
from decimal import Decimal, localcontext
from pathlib import Path
from types import SimpleNamespace

from forendock.mobile.benchmark import evaluate_five_way, ex14_dataset
from forendock.mobile.ledger import reconcile_ledger
from forendock.mobile.observations import observation
from forendock.mobile.reconcile import compare_sources, fused_view, trace_evidence
from forendock.mobile.service import MobileService
from forendock.mobile.store import MobileStore
from forendock.protocol import BUDGET, FIELDS, FRAME, Fault, encode
from forendock.questions import invalidate_stale_questions
from forendock.service import Service
from forendock.workspace import CaseWorkspace, digest, fingerprint
from scripts.gen_fixtures import OUTPUT
from tests.mobile_tl_cases import message, tl_string


class MobileReconciliation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.open()
        self.addCleanup(lambda: self.ws.close())

    def open(self):
        self.ws = CaseWorkspace(self.root / "case")
        self.service = MobileService(self.ws, SimpleNamespace(busy=True))
        self.store = self.service.store

    def publish(self, name, rows, role="raw_db", *, contents=None, context=None, **kwargs):
        path = self.root / name
        path.write_text(name if contents is None else contents)
        node = self.ws.register(path)
        scope = dict(device="phone1", user_space="primary", account_id="a", app_family="telegram",
                     platform="android", source_role=role)
        scope.update(context or {})
        self.store.publish_run(node, rows, context=scope, **kwargs)
        return node["uri"]

    @staticmethod
    def obs(prefix, mid, body="同文", **extra):
        row = observation(f"{prefix}{mid}", "telegram", {"table": prefix, "key": {"id": mid}},
                          {"token": body}, namespace="verified", chat_id="001", msg_id=mid,
                          sender_name="甲", sent_ts=1700000000, body_text=body)
        return {**row, **extra}

    def test_hundred_each_and_original_locator(self):
        left = self.publish("A", [self.obs("a", i) for i in range(100)])
        right = self.publish("B", [self.obs("b", i, "改" if i <= 3 else "同文")
                                   for i in range(1, 101)], "desktop_export")
        report = compare_sources(self.store)
        self.assertEqual(report["summary"], dict(total_keys=101, agreed=96, conflicts=3, only_left=1, only_right=1,
                                                 weak_candidates=0, out_of_scope=0, unparsed=0, version_diff=0))
        for row in report["items"]:
            if row["status"] in ("agreed", "conflict"):
                field = row["fields"]["body_text"]
                self.assertEqual(field["status"], row["status"])
                a, b = field["left"][0], field["right"][0]
                self.assertEqual((a["source_uri"], b["source_uri"]), (left, right))
                self.assertEqual((a["locator"]["table"], b["locator"]["table"]), ("a", "b"))
                self.assertEqual((a["value"], b["value"]), ("同文", "改" if row["msg_id"] <= 3 else "同文"))

    def test_scope_boundaries_versions_unknowns_and_extra_columns(self):
        rows = [self.obs("l", 1, sent_ts="1699999999.999999999"), self.obs("l", 2, sent_ts=1700000001),
                self.obs("l", 3, chat_id="other"), self.obs("l", 4, event_type="system_event"),
                self.obs("l", 5, fields={"secret": "token A", "hash": ""}), self.obs("l", 6),
                self.obs("l", 7, edit_ts=1700000001), self.obs("l", 8, version_tag="commit:1")]
        self.publish("A", rows)
        right = self.publish("B", [self.obs("r", 5, fields={"secret": "token B"}), self.obs("r", 6, None),
                                   self.obs("r", 7, "改稿", edit_ts="1700000001.000000001"), self.obs("r", 8)],
                             "vendor_report", unknowns=[dict(obs_id="r6", field="body_text", reason="unsupported")],
                             context=dict(export_scope=dict(since="1700000000", until="1700000001", chats=["001"],
                                                            categories=["user_message"])))
        result = compare_sources(self.store, include_history=True)
        items = {row["msg_id"]: row for row in result["items"]}
        for mid in (1, 3, 4):
            self.assertEqual(items[mid]["status"], "out_of_scope")
            self.assertEqual(items[mid]["fields"]["body_text"]["status"], "out_of_scope")
        self.assertEqual(result["summary"]["only_left"], 1)
        self.assertEqual(items[2]["status"], "only_left")
        self.assertEqual(items[5]["fields"]["secret"]["status"], "conflict")
        self.assertEqual(items[5]["fields"]["hash"]["missing_reason"], "missing_column")
        self.assertEqual(items[5]["fields"]["hash"]["left"][0]["value"], "")
        self.assertEqual(items[6]["fields"]["body_text"]["status"], "unparsed")
        self.assertEqual(items[7]["status"], "version_diff")
        self.assertEqual(items[8]["status"], "version_diff")
        trace = trace_evidence(self.store, obs_id="l6", field="body_text")
        self.assertEqual(trace["missing"], [dict(source_uri=right, reason="unparsed", field="body_text")])

    def test_no_cross_device_profile_account_or_weak_text_merge(self):
        rows = [self.obs("a", 1), self.obs("a", None)]
        left = self.publish("A", rows)
        for i, case in enumerate(({"user_space": "user/999"}, {"user_space": "clone"}, {"device": "phone2"},
                                  {"account_id": "b"}, {"namespace": "unconfirmed"})):
            name = f"b{i}"
            ns = case.pop("namespace", "verified")
            right = self.publish(name, [self.obs(name, 1, namespace=ns), self.obs(name, None, namespace=ns)],
                                 "vendor_report", context=case)
            diff = compare_sources(self.store, left_uris=[left], right_uris=[right])
            self.assertEqual(diff["summary"]["total_keys"], 0)
            self.assertEqual(len(diff["weak_candidates"]), 4)
        self.assertEqual(len(fused_view(self.store)), 12)
        merged = compare_sources(self.store, left_uris=[left], right_uris=[right],
                                 mappings={left: "ok", right: "ok"})
        self.assertEqual(merged["summary"]["agreed"], 1)
        self.assertEqual(len(merged["weak_candidates"]), 2)
        self.assertFalse(fused_view(self.store, chat_id="1"))

    def test_unmapped_peers_only_confirmed_aliases_and_precise_time_filters(self):
        a = self.publish("a", [self.obs("a", "01", sent_ns=1)])
        b = self.publish("b", [self.obs("b", "01", sent_ts="1700000000.000000001", chat_id="chat:1")],
                         "desktop_export")
        report = compare_sources(self.store)
        self.assertEqual([r["reason"] for r in report["weak_candidates"]], ["unmapped_chat"] * 2)
        for uri, alias in ((a, "pair"), (b, dict(canonical_namespace="pair", chat_id="001"))):
            self.service.decide(uri, "confirm_mapping", "人工核实两端会话", self.store.version(), value=alias)
        self.assertEqual(compare_sources(self.store)["summary"]["agreed"], 1)
        boundary = "1700000000.000000001"
        self.assertEqual(len(self.collect(self.service.messages, sender="甲", since=boundary, until=boundary)), 1)
        self.assertFalse(self.collect(self.service.messages, until="1700000000.000000000"))
        self.assertFalse(self.collect(self.service.messages, since="1700000000.000000002"))
        with self.assertRaises(Fault):
            self.service.messages(since=1.1)

    def test_common_upstream_and_all_missing_reasons(self):
        primary = self.publish("a", [self.obs("a", 1, fields={"code": "001"})])
        upstream = self.publish("parent", [self.obs("b", 1)], "vendor_report")
        expected = {upstream: "missing_column"}
        for name, scope in (("filtered", dict(filtered_fields=["code"])), ("not_collected", dict(not_collected=["code"])),
                            ("out_of_scope", dict(chats=["other"])), ("unparsed", {})):
            child = self.publish(name, [self.obs(name, 1)], "vendor_report",
                                 context={"parent_uri": upstream, "export_scope": scope},
                                 unknowns=[dict(field="code", obs_index=0)] if name == "unparsed" else [])
            expected[child] = name
        different = self.publish("another", [self.obs("d", 2, fields={"code": "002"})], "vendor_report")
        expected[different] = "not_present"
        result = trace_evidence(self.store, obs_id="a1", field="code")
        self.assertEqual(result["independent_source_count"], 2)
        self.assertEqual(result["occurrences"][0]["source_uri"], primary)
        self.assertEqual({r["source_uri"]: r["reason"] for r in result["missing"]}, expected)

    def test_copies_conflicts_adjudication_reopen_and_reject(self):
        self.publish("raw", [self.obs("a", 1)])
        b = self.publish("report", [self.obs("b", 1, "异文")], "vendor_report", contents="copy")
        self.publish("copy", [self.obs("c", 1, "异文")], "vendor_report", contents="copy")
        item, = compare_sources(self.store)["items"]
        field = item["fields"]["body_text"]
        self.assertEqual((item["status"], item["independent_source_count"], len(field["right"])), ("conflict", 2, 2))
        self.assertIsNone(fused_view(self.store)[0]["body_text"])
        version = self.store.version()
        target = field["target_id"]
        with self.assertRaises(Fault):
            self.service.decide(target, "accept", "未选择具体的值", version)
        self.check_frame(self.service.decide(target, "accept_value", "原单元格复核", version, b, "异文"))
        with self.assertRaises(Fault):
            self.service.decide(target, "revert", "已过期", version)
        self.ws.close()
        self.open()
        self.assertEqual(fused_view(self.store)[0]["body_text"], "异文")
        after = compare_sources(self.store)["items"][0]["fields"]["body_text"]
        self.assertEqual(after["adjudication"]["value"], "异文")
        self.assertEqual(after["left"], field["left"])
        self.assertEqual(after["right"], field["right"])
        self.service.decide(target, "revert", "需要复核", self.store.version())
        self.assertIsNone(fused_view(self.store)[0]["body_text"])
        self.service.decide(item["target_id"], "reject_merge", "拒绝关联", self.store.version())
        self.assertEqual(len(fused_view(self.store)), 3)
        self.assertEqual(compare_sources(self.store)["summary"]["weak_candidates"], 3)
        self.service.decide(item["target_id"], "revert", "重新核实", self.store.version())
        self.assertEqual(compare_sources(self.store)["summary"]["conflicts"], 1)

    def test_attachment_occurrences_and_reply_cycle(self):
        sha = "fe" * 32
        paths = ["files/first", "files/second", "files/first", "thumb", "retry"]
        self.publish("raw", [self.obs("a", i, parent_msg_id=(i + 1) % 3) for i in range(3)],
                     attachments=[dict(obs_index=i % 3, path=path, sha256=sha,
                                       role=("send" if i < 3 else path)) for i, path in enumerate(paths)])
        result = trace_evidence(self.store, attachment_sha256=sha)
        self.assertEqual((result["unique_content_count"], result["occurrence_count"]), (1, 5))
        self.assertEqual([a["path"] for a in result["attachments"]], paths)
        self.assertEqual(len(result["occurrences"]), 3)
        self.assertEqual(len(trace_evidence(self.store, obs_id="a1")["related"]), 2)
        self.assertEqual(len(self.service.messages(attachment_sha256=sha)["data"]["items"]), 3)
        with self.assertRaises(Fault):
            trace_evidence(self.store, attachment_sha256=sha[:8])

    def test_index_includes_separate_field_values_and_backfills_older_cases(self):
        uri = self.publish("raw", [self.obs("a", 1, sent_ts=None), self.obs("a", 2)],
                           field_values=[dict(obs_index=0, field="extra", value="题号"),
                                         dict(obs_index=0, field="sent_ts", value=123),
                                         dict(obs_index=1, field="reply_to_msg_id", value=1)],
                           attachments=[dict(obs_index=0, path="封面.jpg")])
        for migrate in (False, True):
            if migrate:
                # Recreate the pre-index layout in the temporary case, leaving its sources intact.
                with self.ws.transaction():
                    self.ws.db.execute("DROP TABLE mobile_lookup")
                    self.ws.db.execute("DROP TABLE mobile_pairs")
                    self.ws.delete("schema", "mobile_lookup")
                self.ws.close()
                self.open()
            for params in (dict(text="题号"), dict(text="封面"), dict(since="123", until="123")):
                row, = self.collect(self.service.messages, **params)
                self.assertEqual((row["msg_id"], row["source_uri"]), (1, uri))
            trace = self.collect(self.service.trace, obs_id="a1")
            self.assertEqual([r["value"]["msg_id"] for r in trace if r["section"] == "related"], [2])
            self.assertEqual(digest(self.root / "raw"), self.ws.node(uri)["sha256"])

    def test_card_and_unit_mismatches(self):
        url = "https://example.invalid"
        self.publish("raw", [self.obs("a", 1, url=url)],
                     field_values=[dict(obs_index=0, field="amount", value=300, unit="yuan")])
        self.publish("desk", [self.obs("b", 1, url=url)], "desktop_export",
                     field_values=[dict(obs_index=0, field="amount", value=300, unit="cents")])
        self.publish("card", [self.obs("c", 1, url=url, event_type="web_card", sent_ts=1700000001,
                                       card_title="异时卡片")], "vendor_report")
        item, = fused_view(self.store)
        self.assertNotIn("amount", item["fields"])
        self.assertIsNone(item["card_title"])
        self.assertEqual(item["url"], url)
        self.assertEqual(compare_sources(self.store)["items"][0]["fields"]["amount"]["status"], "unparsed")

    def check_frame(self, response):
        self.assertEqual(set(response), FIELDS)
        self.assertLessEqual(len(encode(response)), FRAME)
        self.assertLessEqual(len(encode(response["data"])), BUDGET)
        return response["data"]

    def collect(self, method, **kwargs):
        cursor = 0
        rows = []
        while True:
            data = self.check_frame(method(cursor=cursor, **kwargs))
            rows.extend(data["items"])
            if data["next"] is None:
                return rows
            self.assertGreater(data["next"], cursor)
            cursor = data["next"]

    def test_all_service_budgets_pagination_and_busy(self):
        body = '口令 "token" 🐟\n' * 600
        self.publish("raw", [self.obs("a", 1, body), self.obs("a", 2, body, version_tag="commit:1",
                                                              tier="committed_wal_history")])
        self.publish("desk", [self.obs("b", 1, body)], "desktop_export")
        for i in range(5):
            self.publish(f"other{i}", [])
        srv = self.service
        self.assertEqual(len(self.collect(srv.inventory)), 7)
        messages = self.collect(srv.messages, text="口令")
        self.assertEqual(json.loads("".join(r["json"] for r in messages))["body_text"], body)
        self.assertTrue(self.check_frame(srv.messages(text="没有命中"))["incomplete_index"])
        self.assertTrue(self.collect(srv.history, table="a", tier="committed_wal_history"))
        self.assertTrue(self.collect(srv.diff, status="agreed"))
        self.assertTrue(self.collect(srv.trace, obs_id="a1", field="body_text"))
        self.check_frame(srv.decide("a1", "accept", "复核", self.store.version(), note=body))
        items = [dict(kind="agreement", amount="1.00", memo=body)] * 2
        self.assertEqual(self.check_frame(srv.ledger(items))["proof"], self.ws.docs("mobile_ledger")[0]["digest"])
        self.assertTrue(self.collect(srv.ledger, entries=items))
        self.assertEqual(len(self.collect(srv.benchmark, dataset="EX-14")), 15)
        self.assertTrue(self.collect(srv.benchmark, truth={"k": body}, tool_a={}, tool_b={}, native_n={}, fused_f={}))
        with self.assertRaises(Fault):
            srv.inventory(cursor=-1)

    def test_templates_targeted_apply_rollback(self):
        path = self.root / "app.db"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE letters(id INTEGER PRIMARY KEY, peer TEXT, text TEXT, other TEXT)")
            db.executemany("INSERT INTO letters VALUES(?,?,?,?)", [(i, "G", "正文" * 100, "旧稿") for i in range(24)])
        uri = self.ws.register(path, kind="sqlite")["uri"]
        srv = self.service
        rule = dict(name="letters", version=1, table_pattern="letters",
                    columns=dict(msg_id="id", chat_id="peer", body_text="text"))
        self.assertEqual(self.collect(srv.template, action="discover", uri=uri)[0]["table"], "letters")
        self.assertEqual(len(self.collect(srv.template, action="preview", uri=uri, rule=rule)), 20)
        first = self.check_frame(srv.template("save", rule=rule, expected_version=0))
        self.check_frame(srv.template("apply", uri, "letters", expected_version=first["version"]))
        self.assertEqual(len(srv.store.observations()), 24)
        self.assertEqual(self.check_frame(srv.messages(chat_id="G"))["items"][0]["body_text"], "正文" * 100)
        with self.assertRaises(Fault):
            srv.template("apply", uri, "letters", expected_version=0)
        new = dict(rule, version=2, columns=dict(rule["columns"], body_text="other"))
        self.check_frame(srv.template("save", rule=new, expected_version=self.store.version()))
        self.check_frame(srv.template("apply", uri, "letters", expected_version=self.store.version()))
        self.assertEqual(srv.store.observations()[0]["body_text"], "旧稿")
        self.check_frame(srv.template("rollback", uri, "letters", {"version": first["version"]}, self.store.version()))
        self.assertEqual(srv.store.observations()[0]["body_text"], "正文" * 100)
        self.assertEqual(len(srv.store.runs(history=True)), 3)


class FDM07Tests(unittest.TestCase):
    def _ingest(self, base, group, url, title):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        src = root / "sources" / f"device{base}"
        main = src / f"android/data/user/0/org.telegram.messenger/account12/inbox-{base}.db"
        export = src / "primary/desktop/telegram/account12/result.json"
        cards = src / f"primary/report/telegram/account12/rows-{base}.db"
        for path in (main, export, cards):
            path.parent.mkdir(parents=True)
        # TL webpage with URL and no title. Only the vendor report supplies the title.
        media = (struct.pack("<IIIIq", 0xddf10c3b, 0, 0xe89c45b2, 0, 123)
                 + tl_string(url) + tl_string("example.invalid") + struct.pack("<i", 0))
        sent = 1_760_000_000
        writer = root / "writer.db"
        with closing(sqlite3.connect(writer)) as db:
            db.execute("CREATE TABLE messages_v2(mid INTEGER PRIMARY KEY, uid, date, data BLOB)")
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
            db.execute("PRAGMA wal_autocheckpoint=0")
            with db:
                for i in (1, 2, 3, 4, 5, 7, 8):
                    data = message(base+i, peer_id=group, date=sent+i, text=f"消息{i}", sender=12,
                                   media=media if i == 8 else b"")
                    db.execute("INSERT INTO messages_v2 VALUES(?,?,?,?)", (base+i, -group, sent+i, data))
            with db:
                db.execute("DELETE FROM messages_v2 WHERE mid=?", (base+3,))
                # Keep sender, peer and date intact, truncate the replacement body.
                data = message(base+7, peer_id=group, date=sent+7, text="改稿", sender=12)
                db.execute("UPDATE messages_v2 SET data=? WHERE mid=?", (data[:-2], base+7))
            # Freeze the pair while the writer is open. The evidence is never opened by a writer.
            main.write_bytes(writer.read_bytes())
            main.with_suffix(".db-wal").write_bytes(writer.with_suffix(".db-wal").read_bytes())

        peer = f"chat:{group}"
        messages = [dict(id=base+i, date_unixtime=str(sent+i), from_id="user:12", text=f"消息{i}")
                    for i in (1, 2, 4, 5, 6, 8)]
        messages[-1].update(reply_to_message_id=base+6, text=[dict(type="text_link", text="消息8", href=url)])
        messages.append(dict(id=base+9, type="service", action="invite_members", text=""))
        export.write_text(json.dumps(dict(id=peer, type="private_group", messages=messages)), encoding="utf8")
        with closing(sqlite3.connect(cards)) as db, db:
            db.execute("CREATE TABLE data_1_4_ChatLog(chat_id, msg_id, payload)")
            for chat, link, label in ((peer, url, title), (f"chat:{group+1}", url, "跨群同链接"),
                                      (peer, url+"/other", "同号异链接")):
                payload = json.dumps({"card": {"url": link, "title": label}})
                db.execute("INSERT INTO data_1_4_ChatLog VALUES(?,?,?)", (chat, base+8, payload))

        def stamps():
            return {p: (fingerprint(p.stat()), digest(p)) for p in src.rglob("*") if p.is_file()}

        before = stamps()
        self.addCleanup(lambda: self.assertEqual(before, stamps()))
        service = Service(root / "case")
        self.addCleanup(service.close)
        job = service.engine.submit(src.parent, wait=True)["data"]
        self.assertEqual((job["state"], job["warnings"]), ("SUCCEEDED", 0), job)
        return MobileStore(service.ws)

    def test_fd_m07_wal_desktop_cards_and_report_withdrawal(self):
        rng = random.Random(507)
        for base, group in ((400, 23), (rng.randrange(1000, 9000), rng.randrange(100, 900))):
            with self.subTest(base=base, group=group):
                peer, url, title = f"chat:{group}", f"https://example.invalid/{base}", f"报告标题 {group}"
                store = self._ingest(base, group, url, title)
                observations = store.observations()
                wal = [o for o in observations if o["source_kind"] == "wal_history" and o["verified_commit"]]
                changes = {(o["event"], o["key"]["mid"]-base) for o in wal if o["event"] != "inserted"}
                self.assertEqual(changes, {("updated", 7), ("deleted_in_later_commit", 3)})
                self.assertTrue(next(o for o in wal if o["event"] == "deleted_in_later_commit")["missing_in_final"])
                sources = {o["source_kind"]: o for o in observations if o["msg_id"] == base+8
                           and o["chat_id"] == peer and o["fields"].get("url") == url}
                raw, desktop, card = (sources[k] for k in ("primary_table", "desktop_export", "vendor_report"))
                for obs in (raw, desktop, card):
                    store.decide(obs["namespace"], "confirm_mapping", "核对设备、账号和群", store.version(),
                                 value="same-account", source_uri=obs["source_uri"])

                def view(name="fused", history=False):
                    return [r for r in fused_view(store, view=name, include_history=history) if r["chat_id"] == peer]

                phone, reports, fused = view("raw_only"), view("report_only"), view()
                self.assertCountEqual([r["msg_id"]-base for r in phone], [1, 2, 4, 5, 7, 8])
                self.assertEqual({r["msg_id"]-base for r in reports}, {1, 2, 4, 5, 6, 8, 9})
                self.assertTrue(any(r.get("card_title") == title for r in reports))
                self.assertCountEqual([r["msg_id"]-base for r in fused], [1, 2, 4, 5, 6, 7, 8, 9])
                self.assertTrue(all(r.get("card_title") is None and r.get("reply_to_msg_id") is None for r in phone))
                linked, = [r for r in fused if r["msg_id"] == base+8]
                self.assertEqual((linked["url"], linked["card_title"], linked["reply_to_msg_id"]), (url, title, base+6))
                self.assertIsNone(next(r for r in fused if r["msg_id"] == base+7).get("body_text"))
                old = [r for r in view(history=True) if r["version_tag"] != "current"]
                self.assertCountEqual([(r["msg_id"]-base, r["body_text"]) for r in old], [(3, "消息3"), (7, "消息7")])

                for obs, field, provider, value in ((desktop, "card_title", card, title),
                                                     (raw, "reply_to_msg_id", desktop, base+6)):
                    trace = trace_evidence(store, obs_id=obs["obs_id"], field=field)
                    hit, = trace["occurrences"]
                    self.assertEqual((hit["source_uri"], hit["value"]), (provider["source_uri"], value))
                    if field == "card_title":
                        self.assertEqual(hit["locator"]["nested_path"], ["card", "title"])
                    else:
                        self.assertTrue(hit["locator"]["json_pointer"].endswith("/reply_to_message_id"))
                    missing = {m["source_uri"] for m in trace["missing"] if m["reason"]}
                    self.assertEqual(missing, {o["source_uri"] for o in (raw, desktop, card) if o != provider})
                    self.assertEqual([r["msg_id"] for r in trace["relations"] if r["relation"] == "reply_to"],
                                     [base+6])
                partial = next(o for o in observations if o["msg_id"] == base+7)
                trail = trace_evidence(store, obs_id=partial["obs_id"], field="body_text")
                self.assertEqual(trail["occurrences"][0]["value"], "消息7")
                self.assertEqual({r["source_uri"]: r["reason"] for r in trail["missing"]}[raw["source_uri"]],
                                 "unparsed")
                self.assertEqual({r["event"] for r in trail["history"]}, {"inserted", "updated"})
                inserted = next(o for o in wal if o["key"]["mid"] == base+8)
                by_wal = trace_evidence(store, obs_id=inserted["obs_id"], field="card_title")
                self.assertEqual([c["value"] for c in by_wal["occurrences"]], [title])
                self.assertEqual([c["value"] for c in by_wal["excluded"]], ["同号异链接"])

                with store.ws.transaction():
                    store.ws.retire(card["source_uri"])
                remaining, = [r for r in view() if r["msg_id"] == base+8]
                self.assertIsNone(remaining.get("card_title"))
                self.assertEqual((remaining["url"], remaining["reply_to_msg_id"]), (url, base+6))
                self.assertFalse(store.observations(obs_id=card["obs_id"]))
                self.assertTrue(store.observations(obs_id=card["obs_id"], history=True))


class MobileLedgerTests(unittest.TestCase):
    agreement = dict(kind="agreement", project="合同", currency="CNY", amount="50", unit="wan", source="约定")
    paid = dict(kind="payment", project="合同", currency="CNY", amount="5", unit="wan", tx_id="001",
                channel="bank", account="1", status="posted", source="账单", counterparty="甲")

    def test_v02_vouchers_statuses_and_refund(self):
        second = dict(self.paid, amount="100000.00", unit="yuan", tx_id="002", status="completed")
        rows = [self.agreement, self.paid, second]
        result = reconcile_ledger(rows, display_unit="wan")
        self.assertEqual(result["totals"][0]["display_amount"], "35")
        rows.insert(0, dict(self.paid, kind="voucher", source="同笔截图"))
        rows.extend([dict(self.paid, source="通知", source_kind="notification"), dict(second, source="重复流水")])
        rows.extend(dict(self.paid, status=status, tx_id=status)
                    for status in ("failed", "cancelled", "pending", "unknown"))
        result = reconcile_ledger(rows, display_unit="wan")
        self.assertEqual(result["totals"][0]["outstanding_cents"], 35_000_000)
        self.assertEqual(result["included"][1]["voucher_indices"], [0, 4])
        self.assertEqual(result["included"][1]["raw"], self.paid)
        self.assertEqual([row["exclusion_reason"] for row in result["excluded"]],
                         ["duplicate_voucher", "duplicate_voucher", "duplicate_transaction"] + ["unconfirmed_status"] * 4)
        self.assertTrue(all(not row["included"] for row in result["excluded"]))
        rows.append(dict(self.paid, kind="refund", tx_id="003", amount=2_000_000, unit="cents", status="succeeded"))
        result = reconcile_ledger(rows, display_unit="wan")
        total, = result["totals"]
        self.assertEqual((total["confirmed_refund_cents"], total["outstanding_cents"], total["display_amount"]),
                         (2_000_000, 37_000_000, "37"))
        self.assertEqual(total["calculation"], "50000000 - 15000000 + 2000000 + 0 = 37000000")
        self.assertEqual(result["digest"], reconcile_ledger(rows, display_unit="wan")["digest"])
        rows[0]["source"] = "另一位置"
        changed = reconcile_ledger(rows, display_unit="wan")
        for name in ("input_digest", "digest"):
            self.assertRegex(result[name], "^[a-f0-9]{64}$")
            self.assertNotEqual(result[name], changed[name])

    def test_no_inference_without_statement_or_identity(self):
        rows = [self.agreement, dict(self.paid, kind="voucher"), dict(self.paid, status="pending")]
        rows.extend(dict(self.paid, **changes) for changes in
                    (dict(tx_id=None), dict(channel=""), dict(account=""), dict(tx_id_reliable=False)))
        result = reconcile_ledger(rows)
        self.assertEqual(result["status"], "pending_evidence")
        self.assertIsNone(result["totals"][0]["outstanding_cents"])
        self.assertIsNone(result["totals"][0]["display_amount"])
        self.assertEqual(len(result["pending_review"]), 5)
        self.assertTrue(all(not row["included"] and row["exclusion_reason"] for row in result["pending_review"]))
        self.assertEqual(reconcile_ledger([self.paid])["status"], "pending_evidence")
        for label in ("source", "source_kind"):
            for indirect in ("oral", "notice", "screenshot"):
                record = dict(self.paid, **{label: indirect})
                self.assertEqual(reconcile_ledger([self.agreement, record])["status"], "pending_evidence")
        conflict = reconcile_ledger([self.agreement, self.paid, dict(self.paid, amount="7")])
        self.assertEqual(len(conflict["pending_review"]), 2)
        self.assertIsNone(conflict["totals"][0]["outstanding_cents"])

    def test_scope_direction_and_reversal(self):
        reversal = dict(self.paid, kind="reversal", tx_id="002", amount="1", status="confirmed")
        rows = [self.agreement, self.paid, dict(self.paid, account="2"), dict(self.paid, channel="platform"),
                reversal, dict(reversal, tx_id="003", already_reflected_in_net=True),
                dict(self.paid, tx_id="004", direction="in"), dict(self.agreement, currency="USD"),
                dict(self.paid, currency="USD"), dict(self.agreement, project="乙"), dict(self.paid, project="乙")]
        result = reconcile_ledger(rows)
        self.assertEqual({(t["project"], t["currency"]): t["display_amount"] for t in result["totals"]},
                         {("合同", "CNY"): "360000.00", ("合同", "USD"): "450000.00", ("乙", "CNY"): "450000.00"})
        self.assertEqual(result["excluded"][0]["exclusion_reason"], "already_reflected_in_net")
        self.assertEqual(result["pending_review"][0]["exclusion_reason"], "direction_mismatch")
        self.assertEqual(len(reconcile_ledger(rows, project="乙")["totals"]), 1)

    def test_precision_and_invalid_money(self):
        with localcontext() as ctx:
            ctx.prec = 3
            rows = [dict(self.agreement, amount=Decimal("123456789.000001")), self.paid]
            total, = reconcile_ledger(rows, display_unit="wan")["totals"]
            self.assertEqual(total["outstanding_cents"], 123456784000001)
            self.assertEqual(total["display_amount"], "123456784.000001")
        for bad in (None, True, 2.0, float("nan"), Decimal("NaN"), Decimal("1e100000"), "Inf", "1.3.1",
                    "-100", "1e6", "0.0000001", "1_000", {}):
            with self.subTest(bad=bad), self.assertRaises(Fault):
                reconcile_ledger([dict(self.agreement, amount=bad)])
        for unit, value in (("cents", "0.1"), ("yuan", "0.001"), ("unknown", "1")):
            with self.assertRaises(Fault):
                reconcile_ledger([dict(self.paid, amount=value, unit=unit)])


class MobileBenchmarkTests(unittest.TestCase):
    def test_ex14_every_cell_and_attributed_deltas(self):
        dataset = ex14_dataset()
        result = evaluate_five_way(**dataset)
        expected = {"A": (8, 3, 3, 0, 0, 1), "B": (6, 4, 4, 0, 0, 1), "U": (6, 3, 1, 3, 1, 1),
                    "N": (9, 5, 0, 0, 0, 1), "F": (9, 3, 1, 1, 0, 1)}
        self.assertEqual(result["truth_count"], 14)
        fields = ("unique_correct", "missing", "unique_wrong", "conflict_with_truth", "conflict_without_truth",
                  "extra_keys")
        for name, row in expected.items():
            score = result["scores"][name]
            self.assertEqual(tuple(score[k] for k in fields), row)
            self.assertEqual(score["unique_accuracy"], row[0] / 14)
        self.assertEqual(result["vs_union"], dict(added_correct=2, resolved_conflicts=2, regressions=1, net_delta=3,
                         added_by_source=dict(native_decode=0, wal_history=1, report_deep_read=1, other=0)))
        self.assertEqual((result["best_tool"], result["vs_best"]["net_delta"]), ("A", 1))
        self.assertEqual(result["native_vs_fused"], dict(common_correct=8, n_only_correct=1, f_only_correct=1))
        self.assertTrue(result["needs_fix"])
        lost, = [row for row in result["details"] if row.get("vs_union") == "regressions"]
        self.assertEqual(lost["native_vs_fused"], "n_only_correct")
        dataset["fused_f"][lost["key"]] = lost["truth"]
        self.assertFalse(evaluate_five_way(**dataset)["needs_fix"])

    def test_candidates_disputes_recovery_and_gaps(self):
        truth = {"a": False, "b": None, "c": "", "d": 3, "e": 5, "disputed": "?"}
        a, b = {"a": [False, 0], "b": [], "c": {"", "x"}, "disputed": "answer"}, {"b": None, "c": ""}
        gaps = dict(parsed=10, partial=2, rejected=1, unknown=3, not_provided=4)
        counts = dict(correct_full_rows=6, claimed_full_rows=8, recoverable_rows=10, known_deleted_rows=20)
        result = evaluate_five_way(truth, a, b, {}, truth, disputed_keys=["disputed"], recovery=counts,
                                   provenance={"d": "native_decode"}, gap_counts=gaps)
        self.assertEqual((result["truth_count"], result["disputed_count"]), (5, 1))
        self.assertEqual(result["scores"]["A"]["conflict_with_truth"], 2)
        self.assertEqual(result["scores"]["B"]["unique_correct"], 2)
        self.assertEqual(result["scores"]["F"]["extra_keys"], 0)
        self.assertEqual(result["best_tool"], "B")
        self.assertEqual(result["vs_union"]["added_by_source"],
                         dict(native_decode=1, wal_history=0, report_deep_read=0, other=1))
        self.assertEqual(result["vs_union"]["resolved_conflicts"], 2)
        self.assertEqual(result["gap_counts"], gaps)
        self.assertEqual(result["recovery"], dict(counts, full_row_precision=0.75, full_row_recall=0.6,
                                                  recoverable_ratio=0.5))
        self.assertTrue(encode(result))

    def test_zero_denominators_and_fix_conditions(self):
        result = evaluate_five_way({}, {}, {}, {}, {})
        self.assertTrue(all(s["unique_accuracy"] is None for s in result["scores"].values()))
        for field in ("full_row_precision", "full_row_recall", "recoverable_ratio"):
            self.assertIsNone(result["recovery"][field])
        self.assertFalse(result["needs_fix"])
        truth = {"field": 5}
        self.assertTrue(evaluate_five_way(truth, {}, {}, truth, {})["needs_fix"])
        self.assertTrue(evaluate_five_way(truth, truth, {}, {}, {})["needs_fix"])
        with self.assertRaises(Fault):
            evaluate_five_way(truth, {}, {}, {}, {}, recovery={"correct_full_rows": 1})
        with self.assertRaises(Fault):
            evaluate_five_way(truth, {}, {}, {}, {}, gap_counts={"unknown": -1})


class MobileAnswerVersions(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.service = Service(self.root / "case")
        self.addCleanup(self.service.close)
        self.ws = self.service.ws
        self.store = MobileStore(self.ws)
        self.service.questions.ingest("Q1 [mobile] 甲\nQ2 [mobile] 乙\nQ3 [computer] 原文\nQ4 [mobile] 附件")
        self.a, self.b = self.register("a.txt"), self.register("b.txt")

    def register(self, name, body=b"same contents"):
        path = self.ws.imports / name
        path.write_bytes(body)
        return self.ws.register(path)

    def submit(self, qid, node, **kwargs):
        return self.service.questions.submit(qid, "001", node["uri"], "核对原文", **kwargs)["data"]

    def question(self, qid):
        return self.ws.require("question", qid)

    def test_timeline_same_instant_across_tracks(self):
        self.service.engine.submit(OUTPUT / "sample", wait=True)
        for filters in ({}, {"track": "mobile"}):
            first = self.service.call("analysis.timeline", filters)["data"]["items"][0]
            self.assertEqual(first["data"]["raw"], "1704067200000")

    def test_publish_stale_scope_transaction_audit_and_recovery(self):
        first = self.store.publish_run(self.a)
        self.store.publish_run(self.b)
        old = self.submit("Q1", self.a)
        unaffected = self.submit("Q2", self.b)
        self.assertEqual(old["mobile_snapshot"], {"state_version": 2, "runs": {self.a["uri"]: first["run_id"]},
                                                 "decisions_version": 0})
        self.store.publish_run(self.a)
        self.assertEqual(self.store.version(), 2)
        with self.assertRaises(InterruptedError), self.ws.transaction():
            self.store.publish_run(self.a, parser_version="2")
            self.assertEqual(self.question("Q1")["state"], "STALE")
            raise InterruptedError
        self.assertEqual(self.question("Q1")["state"], "SUBMITTED")
        self.service.reports.snapshot(strict=True)
        seq = self.ws.status()["data"]["seq"]
        updated = self.store.publish_run(self.a, parser_version="2")
        event, = self.ws.poll(after=seq)["data"]["items"]
        self.assertEqual((event["kind"], event["payload"]["qid"]), ("QUESTIONS_CHANGED", "Q1"))
        q = self.question("Q1")
        self.assertTrue(q["stale_reason"])
        self.assertEqual((q["state"], q["answer_id"], q["value"]), ("STALE", old["id"], old["value"]))
        self.assertEqual(self.question("Q2")["state"], "SUBMITTED")
        self.assertEqual(self.ws.require("answer", unaffected["id"]), unaffected)
        self.assertIn("STALE", self.service.reports.preview()["data"]["text"])
        with self.assertRaisesRegex(Fault, "Q1.*STALE.*复核"):
            self.service.reports.export("json")
        fresh = self.submit("Q1", self.a)
        self.assertNotEqual(old["id"], fresh["id"])
        self.assertEqual(fresh["mobile_snapshot"]["runs"], {self.a["uri"]: updated["run_id"]})
        self.assertNotIn("stale_reason", self.question("Q1"))
        self.assertEqual(self.ws.require("answer", old["id"]), old)
        self.service.reports.export("json")

    def test_decision_and_revert_use_only_participating_sources(self):
        for node in (self.a, self.b):
            self.store.publish_run(node)
        self.submit("Q1", self.a)
        self.submit("Q2", self.b)
        third = self.register("comparison.txt")
        self.store.decide("unrelated", "reject", "另案内来源", self.store.version(), source_uri=third["uri"])
        self.service.reports.snapshot(strict=True)
        saved = self.question("Q1")
        decision = self.store.decide("pair", "accept", "已复核", self.store.version(),
                                     source_uris=[third["uri"], self.a["uri"]])
        self.assertEqual(self.question("Q1")["state"], "STALE")
        self.assertEqual(self.question("Q2")["state"], "SUBMITTED")
        self.ws.put("question", "Q1", saved)  # Simulate a missed state notification.
        with self.assertRaisesRegex(Fault, "Q1.*裁决"):
            self.service.reports.snapshot(strict=True)
        refreshed = self.submit("Q1", self.a)
        self.assertEqual(refreshed["mobile_snapshot"]["decisions_version"], decision["version"])
        self.store.decide("pair", "revert", "撤回", self.store.version())
        self.assertEqual(self.question("Q1")["state"], "STALE")
        self.assertEqual(self.question("Q2")["state"], "SUBMITTED")
        self.submit("Q1", self.a)
        self.service.reports.export("md")

    def test_lineage_initially_untracked_and_human_review(self):
        intermediate = self.ws.derive(self.a["uri"], "mid.txt", lambda stream: stream.write(b"mid"), "text")
        leaf = self.ws.derive(intermediate["uri"], "end.txt", lambda stream: stream.write(b"end"), "text")
        self.assertEqual(self.submit("Q1", self.b)["mobile_snapshot"]["runs"], {})
        self.assertNotIn("mobile_snapshot", self.submit("Q3", leaf))
        run = self.store.publish_run(intermediate)
        self.assertEqual(self.question("Q3")["state"], "STALE")
        snapshot = self.submit("Q3", leaf)["mobile_snapshot"]
        self.assertEqual(snapshot["runs"], {intermediate["uri"]: run["run_id"]})
        image = self.ws.register(OUTPUT / "sample/label.jpg", kind="jpeg")
        task = self.service.collab.ask("比对图中文字", [image["uri"]], "Q3")["data"]
        self.store.decide(intermediate["uri"], "accept", "核对", self.store.version())
        self.assertEqual(self.question("Q3")["state"], "WAITING_HUMAN")
        self.service.collab.respond(task["id"])
        self.assertEqual(self.question("Q3")["state"], "STALE")
        self.assertEqual(self.question("Q1")["state"], "SUBMITTED")

    def test_related_source_and_template_without_new_run(self):
        self.service.engine.submit(OUTPUT / "sample/mobile/ios", wait=True)
        fact = self.service.engine.index.search(kind="ios_file")["data"]["items"][0]
        mapped = self.ws.node(fact["data"]["mapped_uri"])
        self.store.publish_run(mapped)
        answer = self.submit("Q3", fact, entity=fact["id"])
        self.assertIn(mapped["uri"], answer["mobile_snapshot"]["runs"])
        saved = self.question("Q3")
        self.store.save_template("demo", {}, self.store.version(), active=False)
        self.assertEqual(invalidate_stale_questions(self.ws, changed_uris=[mapped["uri"]]), ["Q3"])
        self.ws.put("question", "Q3", saved)
        with self.assertRaisesRegex(Fault, "模板"):
            self.service.reports.snapshot(strict=True)
        self.assertEqual(invalidate_stale_questions(self.ws), ["Q3"])

    def test_late_wal_and_strict_recheck_without_state_flag(self):
        work = self.root / "writer.sqlite"
        main = self.ws.imports / "chat.sqlite"
        wal = self.ws.imports / "chat.sqlite-wal"
        with closing(sqlite3.connect(work)) as db:
            db.execute("CREATE TABLE messages(mid INTEGER PRIMARY KEY, body TEXT)")
            db.execute("PRAGMA journal_mode=WAL")
            with db:
                db.execute("INSERT INTO messages VALUES(1,'原文')")
            main.write_bytes(work.read_bytes())
            body = work.with_name("writer.sqlite-wal").read_bytes()
        self.assertEqual(self.service.engine.submit(main, wait=True)["data"]["warnings"], 0)
        node = self.ws.register(main, kind="sqlite")
        self.submit("Q1", node)
        saved = self.question("Q1")
        wal.write_bytes(body)
        job = self.service.engine.submit(wal, wait=True)["data"]
        self.assertEqual((job["warnings"], job["related"]), (0, 1))
        self.assertEqual(self.question("Q1")["state"], "STALE")
        self.ws.put("question", "Q1", saved)
        with self.assertRaisesRegex(Fault, "Q1.*解析运行"):
            self.service.reports.export("csv")
        self.submit("Q1", node)
        self.service.reports.export("csv")
        run, = self.store.runs()
        wal_ref = next(ref for ref in run["inputs"] if ref["role"] == "wal")
        cited = self.submit("Q4", wal_ref)
        self.assertEqual(cited["mobile_snapshot"]["runs"], {node["uri"]: run["run_id"]})
        wal.write_bytes(body + b"changed")
        with self.assertRaisesRegex(Fault, "伴随文件"):
            self.service.reports.snapshot(strict=True)
        replacement = self.ws.register(wal)
        self.store.publish_run(node, files=[replacement], parser_version="2")
        self.assertEqual([self.question(qid)["state"] for qid in ("Q1", "Q4")], ["STALE", "STALE"])

    def test_observation_only_decision_and_ambiguous_id(self):
        self.store.publish_run(self.a, [{"obs_id": "item"}])
        self.store.publish_run(self.b)
        self.submit("Q1", self.a)
        self.submit("Q2", self.b)
        decision = self.store.decide("item", "accept", "核对", self.store.version())
        self.assertEqual(decision["source_uri"], self.a["uri"])
        self.assertEqual(self.question("Q1")["state"], "STALE")
        self.assertEqual(self.question("Q2")["state"], "SUBMITTED")
        self.submit("Q1", self.a)
        self.store.publish_run(self.b, [{"obs_id": "item"}], parser_version="2")
        self.submit("Q2", self.b)
        with self.assertRaisesRegex(Fault, "多个来源"):
            self.store.decide("item", "reject", "编号不唯一", self.store.version())
        self.service.reports.snapshot(strict=True)

    def test_replaced_source_uses_old_identity(self):
        self.store.publish_run(self.a)
        self.submit("Q1", self.a)
        self.submit("Q2", self.b)
        replacement = self.register("a.txt", b"changed")
        self.store.publish_run(replacement)
        self.assertEqual(self.question("Q1")["state"], "STALE")
        self.assertEqual(self.question("Q2")["state"], "SUBMITTED")
        self.submit("Q1", replacement)
        self.service.reports.snapshot(strict=True)

    def test_retired_source_without_a_replacement_mobile_run(self):
        self.store.publish_run(self.a)
        self.submit("Q1", self.a)
        self.submit("Q2", self.b)
        source = Path(self.a["path"])
        source.write_text("替换为普通文件")
        job = self.service.engine.submit(source, wait=True)["data"]
        self.assertEqual(job["state"], "SUCCEEDED")
        self.assertEqual(self.question("Q1")["state"], "STALE")
        self.assertEqual(self.question("Q2")["state"], "SUBMITTED")

    def test_service_decision_template_apply_and_rollback_scope(self):
        mobile = MobileService(self.ws)
        path = self.root / "map.db"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE M(id INTEGER PRIMARY KEY, value, version)")
            db.execute("INSERT INTO M VALUES(1,'正文','初稿')")
        node = self.ws.register(path, kind="sqlite")
        self.store.publish_run(self.b)
        self.submit("Q2", self.b)
        self.submit("Q1", node)
        for version, column in enumerate(("value", "version"), 1):
            rule = dict(name="local", version=version, table_pattern="M", columns=dict(msg_id="id", body_text=column))
            mobile.template("save", rule=rule, expected_version=self.store.version())
            self.assertEqual(self.question("Q1")["state"], "SUBMITTED")
            mobile.template("apply", node["uri"], "local", expected_version=self.store.version())
            self.assertEqual(self.question("Q1")["state"], "STALE")
            self.submit("Q1", node)
        mobile.template("rollback", name="local", expected_version=self.store.version())
        self.assertEqual(self.store.observations()[0]["body_text"], "正文")
        self.assertEqual(self.question("Q1")["state"], "STALE")
        old = self.submit("Q1", node)
        mobile.decide("note", "accept", "已核实", self.store.version(), node["uri"], "正文")
        self.assertEqual(self.question("Q1")["state"], "STALE")
        self.assertEqual(self.question("Q1")["answer_id"], old["id"])
        self.assertEqual(self.question("Q2")["state"], "SUBMITTED")
        with self.assertRaisesRegex(Fault, "STALE"):
            self.service.reports.export("md")
        self.submit("Q1", node)
        self.service.reports.export("md")
