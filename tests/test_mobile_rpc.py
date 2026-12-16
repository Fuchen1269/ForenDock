"""Mobile operations through the case router, desktop terminal, CLI and stdio MCP."""
import json
import shlex
import sqlite3
import tempfile
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from forendock.cli import parse
from forendock.commands import ACTIONS, execute
from forendock.mcp import Session, catalogue, response, serve
from forendock.project_hub import ProjectHub
from forendock.protocol import BUDGET, FIELDS, FRAME, METHODS, Fault, encode


MAPPING = dict(canonical_namespace="account12", chat_id="user:12")
ENTRIES = [dict(kind="agreement", amount="50", unit="wan", source="约定"),
           dict(kind="payment", amount="5", unit="wan", source="账单", status="posted",
                channel="bank", tx_id="001", account="01")]


class MobileRPC(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp).resolve() / "workspace"
        self.hub = ProjectHub(self.root, watch=False)
        self.addCleanup(self.hub.close)
        self.service = self.hub.services[self.hub.active]

    def check_reply(self, reply):
        self.assertEqual(set(reply), FIELDS)
        self.assertLessEqual(len(encode(reply["data"])), BUDGET)
        self.assertLessEqual(len(encode({"jsonrpc": "2.0", "id": 1, "result": reply})), FRAME)
        return reply

    def transport(self, root, method, params, *, timeout, project):
        """Run the dispatchers in-process without a listening socket."""
        self.assertEqual(root, self.root)
        return self.hub.call(method, params, project=project)

    def rpc(self, method, **params):
        return self.check_reply(self.service.call("mobile." + method, params))["data"]

    def rows(self, method, **params):
        items = []
        for _ in range(100):
            page = self.rpc(method, cursor=len(items), **params)
            items.extend(page["items"])
            if page["next"] is None:
                return items
            self.assertTrue(page["items"])
            self.assertEqual(page["next"], len(items))
        self.fail(f"mobile.{method} did not finish paging the miniature fixture")

    def seed(self, text="导出正文"):
        source = self.root.parent / "sources" / "device1"
        phone = source / "android/data/user/0/org.telegram.messenger/account12/chat.db"
        export = source / "primary/desktop/telegram/account12/result.json"
        for path in (phone, export):
            path.parent.mkdir(parents=True)
        export.write_bytes(encode(dict(id="user:12", type="personal_chat", messages=[dict(id=17, text=text)])))
        writer = self.root.parent / "writer.db"
        with closing(sqlite3.connect(writer)) as db:
            db.execute("PRAGMA page_size=4096")
            db.execute("CREATE TABLE messages_v2(mid INTEGER PRIMARY KEY, uid, date, body TEXT, token TEXT)")
            db.execute("PRAGMA journal_mode=WAL")
            with db:
                db.execute("INSERT INTO messages_v2 VALUES (17,12,1700000000,'初稿','编号 007')")
            with db:
                db.execute("UPDATE messages_v2 SET body='正文' WHERE mid=17")
            phone.write_bytes(writer.read_bytes())
            phone.with_suffix(".db-wal").write_bytes(writer.with_suffix(".db-wal").read_bytes())
        job = self.service.call("case.import", dict(path=str(source.parent), wait=True))["data"]
        self.assertEqual((job["state"], job["warnings"]), ("SUCCEEDED", 0), job)
        sources = self.rows("inventory", app_family="telegram", user_space="primary")
        self.assertCountEqual([s["source_role"] for s in sources], ["raw_db", "desktop_export"])
        by_role = {s["source_role"]: s["source_uri"] for s in sources}
        return by_role["raw_db"], by_role["desktop_export"]

    def write(self, method, **params):
        version = self.rpc("inventory")["state_version"]
        for invalid in ({}, {"expected_version": version - 1}):
            with self.subTest(action=params["action"], invalid=invalid), self.assertRaises(Fault):
                self.service.call("mobile." + method, {**params, **invalid})
        self.assertEqual(self.rpc("inventory")["state_version"], version)
        data = self.rpc(method, **params, expected_version=version)
        self.assertGreater(data["version"], version)
        self.assertEqual(self.rpc("inventory")["state_version"], data["version"])
        return data

    def test_history_diff_trace_and_versioned_decisions(self):
        phone, export = self.seed()
        history = self.rows("history", uri=phone, table="messages_v2", tier="committed_wal_history")
        self.assertEqual([row["event"] for row in history], ["inserted", "updated"])
        self.assertEqual(history[-1]["diff"]["body"], {"before": "初稿", "after": "正文"})
        self.assertTrue(history[-1]["verified_commit"])
        self.assertTrue(history[-1]["locator"]["wal_uri"].endswith("chat.db-wal"))
        for event in history:
            self.assertEqual(event["locator"]["offset"], 32 + (event["commit_frame"] - 1) * (24 + 4096) + 24)
            self.assertEqual(event["commit_byte_range"], [event["offset"], event["offset"] + 4096])
            self.assertGreater(event["commit_page"], 0)
        raw, = self.rows("messages", view="raw_only", chat_id="user:12")
        self.assertEqual((raw["source_uri"], raw["locator"]["key"], raw["locator"]["line"]), (phone, {"mid": 17}, 1))
        self.assertEqual(raw["wal_snapshot"]["offset"], history[-1]["offset"])
        self.assertEqual(raw["wal_snapshot"]["wal_uri"], history[-1]["locator"]["wal_uri"])
        trace = self.rows("trace", obs_id=raw["obs_id"], field="token")
        current, = [r["value"] for r in trace if r["section"] == "occurrences"
                    and r["value"]["version_tag"] == "current"]
        self.assertEqual((current["source_uri"], current["locator"]["column"], current["value"]),
                         (phone, "token", "编号 007"))
        for uri in (phone, export):
            self.write("decide", target_id=uri, action="confirm_mapping", reason="核对两端账号", mapping=MAPPING)
        diff = self.rows("diff", left_uri=phone, right_uri=export, status="conflict")
        self.assertEqual(self.service.mobile.diff(left_uri=[phone], right_uri=[export]),
                         self.service.mobile.diff(left_uri=phone, right_uri=export))
        self.assertTrue(diff[0]["paged_fields"])
        body, = [r["detail"] for r in diff if r.get("field") == "body_text"]
        self.assertEqual([body[side][0]["value"] for side in ("left", "right")], ["正文", "导出正文"])
        self.write("decide", target_id=body["target_id"], action="accept_value", reason="核对原行",
                   source_uri=phone, value="正文")
        fused, = self.rows("messages")
        self.assertEqual((fused["body_text"], fused["independent_source_count"]), ("正文", 2))
        self.write("decide", target_id=fused["target_id"], action="reject_merge", reason="撤销合并")
        weak = self.rows("diff", status="weak_candidate")
        self.assertEqual([(r["reason"], r["target_id"]) for r in weak], [("reject_merge", fused["target_id"])] * 2)
        self.write("decide", target_id=weak[0]["target_id"], action="revert", reason="重新核对")
        restored, = self.rows("messages")
        self.assertEqual(restored["body_text"], "正文")
        self.write("decide", target_id=body["target_id"], action="accept", reason="核对导出记录", source_uri=export)
        selected, = self.rows("messages")
        origin = selected.get("body_source", selected)
        self.assertEqual((selected["body_text"], origin["source_uri"], origin["obs_id"]),
                         ("导出正文", export, body["right"][0]["obs_id"]))

    def test_utf8_chunks_round_trip(self):
        text = ('原文 "位置" 🐟\n' + "\\" * 1500 + '"' * 600) * 3
        _, export = self.seed(text)
        chunks = self.rows("messages", view="report_only", text="位置")
        self.assertGreater(len(chunks), 1)
        for index, part in enumerate(chunks):
            self.assertEqual((part["row_index"], part["part"], part["last"]), (0, index, index == len(chunks)-1))
        row = json.loads("".join(part["json"] for part in chunks))
        self.assertEqual((row["source_uri"], row["body_text"]), (export, text))
        # MCP includes both the structured result and its escaped JSON string.
        self.enterContext(patch("forendock.commands.call", self.transport))
        session = Session(self.root)
        session.control("initialize", {"protocolVersion": "2025-11-25"})
        cursor, received = 0, []
        while cursor is not None:
            args = dict(action="messages", view="report_only", text="位置", cursor=cursor)
            method, params = session.control("tools/call", dict(name="fdock_mobile", arguments=args))
            result = session.tool(method, params, None)
            self.assertFalse(result["isError"])
            self.assertLessEqual(len(encode(response("x" * 126, result))) + 1, FRAME)
            reply = self.check_reply(result["structuredContent"])
            self.assertEqual(json.loads(result["content"][0]["text"]), reply)
            self.assertTrue(reply["data"]["items"])
            received.extend(reply["data"]["items"])
            cursor = reply["data"]["next"]
            if cursor is not None:
                self.assertEqual(cursor, len(received))
                self.assertLess(cursor, len(chunks))
        self.assertEqual(received, chunks)
        with self.assertRaises(Fault):
            self.rpc("messages", cursor=-1)

    def test_template_preview_apply_and_explicit_rollback(self):
        phone, _ = self.seed()
        rule = dict(name="letters", version=1, table_pattern="messages_v2", columns=dict(msg_id="mid", body_text="body"))
        preview, = self.rows("template", action="preview", uri=phone, rule=rule)
        self.assertEqual(preview["body_text"], "正文")
        first = self.write("template", action="save", rule=rule)
        for revision, field in ((2, "date"), (3, "token")):
            changed = dict(rule, version=revision, columns=dict(rule["columns"], body_text=field))
            self.write("template", action="save", rule=changed)
        self.write("template", action="apply", name="letters", uri=phone)
        mapped, = self.rows("messages", app_family="letters")
        self.assertEqual(mapped["body_text"], "编号 007")
        self.assertTrue(mapped["wal_snapshot"]["wal_uri"].endswith("chat.db-wal"))
        self.write("template", action="rollback", name="letters", uri=phone, rollback_version=first["version"])
        self.assertEqual(self.rows("messages", app_family="letters")[0]["body_text"], "正文")
        self.write("template", action="rollback", name="letters", uri=phone, rule={"version": first["version"]})
        self.assertEqual(self.rows("messages", app_family="letters")[0]["body_text"], "正文")

    def test_mcp_write_guard(self):
        self.enterContext(patch("forendock.commands.call", self.transport))
        phone, _ = self.seed()
        session = Session(self.root)
        session.control("initialize", {"protocolVersion": "2025-11-25"})
        version = self.rpc("inventory")["state_version"]
        rule = dict(name="letters", version=1, table_pattern="messages_v2", columns=dict(body_text="body"))
        writes = [dict(action="decide", operation="confirm_mapping", target_id=phone, mapping=MAPPING, reason="核对"),
                  dict(action="template", operation="save", rule=rule),
                  dict(action="template", operation="apply", name="letters", uri=phone),
                  dict(action="template", operation="rollback", name="letters", rollback_version=1)]
        for request in writes:
            for invalid in ({}, {"expected_version": version-1}):
                with self.subTest(request=request, invalid=invalid):
                    args = dict(name="fdock_mobile", arguments={**request, **invalid})
                    method, params = session.control("tools/call", args)
                    reply = session.tool(method, params, None)
                    self.assertTrue(reply["isError"])
                    failure = self.check_reply(reply["structuredContent"])
                    self.assertRegex(failure["summary"], "expected_version|版本已更新")
                    self.assertEqual(self.rpc("inventory")["state_version"], version)

    def test_ledger_and_benchmark(self):
        data = self.rpc("ledger", entries=ENTRIES, unit="wan")
        self.assertEqual(data["totals"][0]["outstanding_cents"], 45_000_000)
        self.assertEqual(data["proof"], self.service.ws.docs("mobile_ledger")[0]["digest"])
        report = self.rpc("benchmark", dataset="ex14")
        self.assertEqual((report["truth_count"], report["scores"]["F"]["unique_correct"]), (14, 9))
        self.assertIsNotNone(report["next"])
        self.assertEqual(len(self.rows("benchmark", dataset="ex14")), 15)

    def test_nested_input_errors_leave_case_unchanged(self):
        phone, _ = self.seed()
        version = self.rpc("inventory")["state_version"]
        cases = [
            ("decide", dict(target_id=phone, action="confirm_mapping", reason="核对", expected_version=version,
                            mapping=dict(canonical_namespace="account12", chat_id=[]))),
            ("template", dict(action="save", expected_version=version,
                              rule=dict(name="bad", version=1, table_pattern="messages_v2", columns={"msg_id": {}}))),
            ("ledger", dict(entries=[dict(ENTRIES[0], source_uri={})])),
            ("ledger", dict(entries=[dict(ENTRIES[0], amount=1.25)])),
            ("benchmark", dict(disputed_keys=[{}])),
        ]
        for name, params in cases:
            with self.subTest(method=name, params=params), self.assertRaises(Fault):
                self.rpc(name, **params)
        self.assertEqual(self.rpc("inventory")["state_version"], version)
        self.assertFalse(self.service.ws.docs("mobile_ledger"))

    def test_cli_desktop_and_mcp_bind_the_same_operations(self):
        self.enterContext(patch("forendock.commands.call", self.transport))
        phone, export = self.seed()
        raw, = self.rows("messages", view="raw_only")
        version = self.rpc("inventory")["state_version"]
        examples = {
            "inventory": (["--platform", "android"], dict(platform="android")),
            "threads": (["--section", "rooms"], dict(section="rooms")),
            "messages": (["--chat_id", "user:12", "--include_history"], dict(chat_id="user:12", include_history=True)),
            "history": (["--uri", phone], dict(uri=phone)),
            "links": (["--kind", "identity"], dict(kind="identity")),
            "diff": (["--left_uri", phone, "--right_uri", export], dict(left_uri=phone, right_uri=export)),
            "trace": (["--obs_id", raw["obs_id"], "--field", "body_text"], dict(obs_id=raw["obs_id"], field="body_text")),
            "template": (["discover", "--uri", phone], dict(action="discover", uri=phone)),
            "ledger": (["--entries", encode(ENTRIES).decode()], dict(entries=ENTRIES)),
            "benchmark": (["--dataset", "ex14"], dict(dataset="ex14")),
            "decide": ([phone, "confirm_mapping", "核对账号", "--expected_version", str(version),
                        "--mapping", encode(MAPPING).decode()],
                       dict(target_id=phone, action="confirm_mapping", reason="核对账号",
                            expected_version=version, mapping=MAPPING)),
        }
        methods = {name: "mobile." + name for name in examples}
        self.assertEqual(ACTIONS["mobile"], methods)
        expected = set(methods.values())
        for registry in (METHODS, self.service.handlers):
            self.assertEqual({m for m in registry if m.startswith("mobile.")}, expected)
        for scoped in (False, True):
            entry, actions = catalogue(scoped)["fdock_mobile"]
            self.assertEqual(actions, methods)
            props = entry["inputSchema"]["properties"]
            self.assertCountEqual(props["action"]["enum"], examples)
            for key, kind in (("operation", "string"), ("mapping", "object"), ("rollback_version", "integer"),
                              ("entries", "array"), ("dataset", "string")):
                self.assertEqual(props[key]["type"], kind)
        command = self.service.agents.command
        self.assertCountEqual(command("help mobile")["data"], examples)
        expected_replies = {}
        for name, (args, params) in examples.items():
            argv = ["mobile", name, *args]
            parsed = parse(argv.copy())
            self.assertEqual(parsed, (methods[name], params))
            self.assertEqual(command(shlex.join(["./fdock", *argv]))["data"], dict(method=methods[name], params=params))
            if name != "decide":
                reply = self.check_reply(execute(self.root, *parsed))
                self.assertTrue(reply["data"]["items"])
                expected_replies[name] = json.loads(encode(reply))
        rollback = ["mobile", "template", "rollback", "--name", "letters", "--rollback_version", "2",
                    "--expected_version", "8"]
        params = dict(action="rollback", name="letters", rollback_version=2, expected_version=8)
        self.assertEqual(parse(rollback.copy()), ("mobile.template", params))
        self.assertEqual(command(shlex.join(rollback))["data"]["params"], params)
        self.assertEqual(command("mobile history --uri @current", phone)["data"]["params"], {"uri": phone})
        for side in ("left_uri", "right_uri"):
            self.assertEqual(command(f"mobile diff --{side} @current", phone)["data"]["params"], {side: phone})
        parsed = command(f"mobile decide {raw['obs_id']} accept @current {version} --source_uri @current", phone)
        self.assertEqual(parsed["data"]["params"]["source_uri"], phone)
        self.assertEqual(parsed["data"]["params"]["reason"], "@current")
        self.assertEqual(self.rpc("inventory")["state_version"], version)
        self.check_mcp(examples, expected_replies)

    def check_mcp(self, examples, expected_replies):
        requests = []
        for name, (_, params) in examples.items():
            arguments = params.copy()
            if "action" in arguments:
                arguments["operation"] = arguments.pop("action")
            requests.append(dict(jsonrpc="2.0", id=len(requests)+2, method="tools/call",
                                 params=dict(name="fdock_mobile", arguments=dict(action=name, **arguments))))
        init = dict(jsonrpc="2.0", id=1, method="initialize", params=dict(protocolVersion="2025-11-25"))
        stdin = BytesIO(b"".join(encode(packet) + b"\n" for packet in [init, *requests]))
        stdout = BytesIO()
        self.assertEqual(serve(self.root, stdin=stdin, stdout=stdout), 0)
        responses = stdout.getvalue().splitlines()[1:]
        for name, packet in zip(examples, responses, strict=True):
            with self.subTest(action=name):
                self.assertLessEqual(len(packet) + 1, FRAME)
                result = json.loads(packet)["result"]
                reply = self.check_reply(result["structuredContent"])
                self.assertFalse(result["isError"], reply)
                self.assertEqual(json.loads(result["content"][0]["text"]), reply)
                if name == "decide":
                    self.assertEqual(reply["data"]["value"], MAPPING)
                else:
                    self.assertEqual(reply, expected_replies[name])

    def test_case_switch_rejects_foreign_pointers_observations_and_decisions(self):
        phone, export = self.seed()
        raw, = self.rows("messages", view="raw_only")
        original = self.hub.active
        version = self.rpc("inventory")["state_version"]
        self.hub.call("project.create", {"name": "案件 B"})
        other = self.hub.services[self.hub.active]
        state = other.call("mobile.inventory")["data"]
        self.assertFalse(state["items"])
        self.assertFalse(other.call("mobile.messages")["data"]["items"])
        for method, params in (("history", dict(uri=phone)), ("template", dict(action="discover", uri=phone)),
                               ("diff", dict(left_uri=phone)), ("diff", dict(right_uri=export)),
                               ("ledger", dict(entries=[dict(ENTRIES[0], source_uri=phone)])),
                               ("trace", dict(obs_id=raw["obs_id"]))):
            with self.subTest(method=method, params=params), self.assertRaises(Fault):
                other.call("mobile." + method, params)
        # An explicit, valid source in B must not legitimize a foreign observation.
        local = self.root.parent / "other" / "result.json"
        local.parent.mkdir()
        local.write_bytes(encode(dict(id="user:13", type="personal_chat", messages=[dict(id=2, text="本案记录")])))
        other.call("case.import", dict(path=str(local), wait=True))
        state = other.call("mobile.inventory")["data"]
        own, = state["items"]
        for target in (phone, raw["obs_id"], raw["target_id"], raw["namespace"]):
            for action in ("accept", "revert"):
                current = other.call("mobile.inventory")["data"]["state_version"]
                with self.subTest(target=target, action=action), self.assertRaises(Fault):
                    other.call("mobile.decide", dict(target_id=target, action=action, reason="跨案引用",
                                                     expected_version=current))
        with self.assertRaises(Fault):
            other.call("mobile.decide", dict(target_id=raw["obs_id"], source_uri=own["source_uri"],
                                             action="accept", reason="来源错配", expected_version=state["state_version"]))
        self.assertEqual(other.call("mobile.inventory")["data"], state)
        with self.assertRaises(Fault) as error:
            self.hub.call("mobile.decide", dict(target_id=phone, action="accept", reason="切案前提交",
                                               expected_version=version), project=original)
        self.assertEqual(error.exception.code, -32005)
