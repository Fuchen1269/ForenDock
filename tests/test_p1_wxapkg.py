"""Synthetic plaintext and encrypted-envelope Mini Program inputs. No script execution."""
import hashlib
import io
import json
import struct
import zipfile
from pathlib import Path
from unittest.mock import patch

from forendock.native import wxapkg
from forendock.protocol import Fault, encode
from tests.test_host_server_p0 import CaseTests

APPID = "wx0123456789abcdef"
CONFIG = dict(pages=["pages/index", "pages/第二页"], entryPagePath="pages/index",
              subPackages=[dict(root="mall/", pages=["list", "detail"])],
              tabBar=dict(list=[dict(pagePath="pages/index", text="首页")]),
              permission={"scope.userLocation": {"desc": "离线定位示例"}}, networkTimeout={"request": 4000})


def package(items, edition=7, trailing=b""):
    """Return bytes plus independently counted directory offsets and data positions."""
    prepared = [(name.encode() if isinstance(name, str) else name, body) for name, body in items]
    index = struct.pack(">I", len(items))
    data, fields, offsets = b"", [], []
    base = 18+sum(12+len(name) for name, _ in prepared)
    for name, body in prepared:
        index += struct.pack(">I", len(name))+name
        fields.append(14+len(index))
        offsets.append(base+len(data))
        index += struct.pack(">II", offsets[-1], len(body))
        data += body
    return b"\xbe"+struct.pack(">III", edition, len(index), len(data))+b"\xed"+index+data+trailing, fields, offsets


def change(raw, at, value):
    return raw[:at]+struct.pack(">I", value)+raw[at+4:]


class PackageTests(CaseTests):
    def test_member_manifest_routes_endpoints_and_provenance(self):
        script = ("""/* 'https://comment.invalid/no' */
            const 标题 = "中文偏移"; wx.cloud.init({env: "cloud-lab"});
            wx.request({url:"https://api.example.invalid/v1/订单"});
            const appId = "wx0123456789abcdef";
            const API_KEY = "example-only";
            const opts = {"accessToken":"fixture-marker"};
            // wx.request({url:"https://ignored.invalid/no"})
            throw new Error('inert sample');
            """).encode()
        items = [("/app-config.json", encode(CONFIG)), ("/app-service.js", script),
                 ("page-frame.html", b'<script src="https://cdn.invalid/page.js"></script>'),
                 ("workers/socket.js", b'const endpoint="wss://push.invalid:8443/v1";'),
                 ("project.config.json", encode({"appid": APPID, "projectname": "课程"})),
                 ("assets/icon.bin", b"\0\xfe\xed\x01"), ("empty", b"")]
        raw, _, offsets = package(items, trailing=b"tail")
        self.write("demo.wxapkg", raw)
        self.ingest()
        summary, = self.values("wxapkg")
        self.assertFalse(summary["partial"])
        self.assertEqual((summary["member_count"], summary["edition"], summary["trailing_bytes"]), (7, 7, 4))
        self.assertEqual(summary["member_bytes"], sum(len(body) for _, body in items))
        self.assertEqual(summary["derived_configs"], 2)
        members = self.facts("wxapkg_member")
        self.assertEqual(len(members), len(items))
        for fact, (name, content), at in zip(members, items, offsets, strict=True):
            record = fact["data"]
            self.assertEqual((fact["offset"], record["offset"], record["name"]), (at, at, name))
            self.assertEqual(record["length"], len(content))
            self.assertEqual(record["sha256"], hashlib.sha256(raw[at:at+len(content)]).hexdigest())
        config, project = self.values("wxapkg_config")
        for key, value in CONFIG.items():
            self.assertEqual(config[key], value)
        self.assertEqual(config["routes"], [*CONFIG["pages"], "mall/list", "mall/detail"])
        self.assertEqual(project["appid"], APPID)
        ws = self.service.ws
        derived = config["derived"]
        self.assertTrue(derived.startswith("vfs://derived/"))
        path = ws.resolve(derived)
        self.assertEqual(path.read_bytes(), items[0][1])
        proof = json.loads(path.with_name(path.name+".provenance.json").read_bytes())
        self.assertEqual(proof["source"], ws.node(derived)["source"])
        self.assertEqual(proof["source_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(proof["sha256"], config["sha256"])
        self.assertEqual(proof["details"]["member"], "app-config.json")
        self.assertEqual(proof["details"]["offset"], offsets[0])
        self.assertEqual(proof["details"]["length"], len(items[0][1]))
        self.assertEqual(members[0]["data"]["derived"], derived)
        text, = self.pages("analysis.search", kind="source_text", uri=derived, filter="离线定位示例")
        self.assertEqual(json.loads(self.detail(text["id"])["data"]["text"]), CONFIG)
        endpoints = self.facts("wxapkg_endpoint")
        self.assertEqual([row["data"]["domain"] for row in endpoints],
                         ["api.example.invalid", "cdn.invalid", "push.invalid"])
        self.assertEqual(endpoints[-1]["data"]["url"], "wss://push.invalid:8443/v1")
        for row in endpoints:
            pos = row["offset"]
            data = row["data"]
            self.assertEqual(raw[pos:pos+data["literal_length"]].decode(), data["url"])
            member, = (m for m in members if m["data"]["path"] == data["member"])
            self.assertEqual(member["offset"]+data["member_offset"], pos)
        self.assertEqual(self.values("wxapkg_cloud_env")[0]["env"], "cloud-lab")
        self.assertEqual(self.values("wxapkg_appid")[0]["appid"], APPID)
        assignments = self.facts("wxapkg_assignment")
        self.assertEqual([r["data"]["variable"] for r in assignments], ["API_KEY", "accessToken"])
        for row in assignments:
            self.assertTrue(raw[row["offset"]:].startswith(row["data"]["variable"].encode()))
        self.assertNotIn("fixture-marker", json.dumps(assignments))
        self.assertEqual(len(ws.outputs(proof["source"])), 2)
        self.assertEqual(self.ingest()["cached"], 1)
        self.assertEqual(self.values("wxapkg_config")[0]["derived"], derived)

    def test_answer_gate_replays_parent_route_and_derived_text_independently(self):
        route = "pages/首页"
        body = encode(dict(entryPagePath=route, pages=[route]))
        raw, _, offsets = package([("/app-config.json", body)])
        self.write("proof.wxapkg", raw)
        self.ingest()
        self.call("questions.import", text="Q1 [binary_program] 小程序入口页面\nQ2 [binary_program] 配置原文")
        config, = self.pages("analysis.search", kind="wxapkg_config")
        uri = config["data"]["derived"]
        text, = self.pages("analysis.search", kind="source_text", uri=uri)

        def submit(qid, record, field, value):
            return self.call("answer.submit", qid=qid, uri=record["uri"], entity=record["id"],
                             command="核对登记实体原值", value=value, evidence={"kind": "entity", "path": [field]})

        with self.assertRaisesRegex(Fault, "来源字段"):
            submit("Q1", config, "entryPagePath", "pages/other")
        parent = submit("Q1", config, "entryPagePath", route)
        child = submit("Q2", text, "text", body.decode())
        self.assertEqual(parent["location"], {"offset": offsets[0]})
        self.assertEqual(child["uri"], uri)
        self.assertEqual(child["sha256"], hashlib.sha256(body).hexdigest())
        for answer in (parent, child):
            self.assertEqual(answer["source"], config["uri"])
            self.assertEqual(answer["source_sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(answer["verification"]["level"], "SOURCE_MATCH")
            self.assertEqual(self.call("answer.evidence", id=answer["id"])["state"], "CURRENT")
        report = Path(self.service.reports.export("md")["artifact_path"]).read_text()
        self.assertIn(uri, report)
        self.assertIn(child["sha256"], report)
        # Change only the derived copy in this disposable synthetic workspace.
        self.service.ws.resolve(uri).write_bytes(b'{"pages":["altered"]}')
        self.assertEqual(self.call("answer.evidence", id=child["id"])["state"], "STALE")
        with self.assertRaises(Fault):
            self.service.reports.export("md")

    def test_header_only_dispatch_escaped_slashes_and_original_offsets(self):
        script = r'const url = "https:\/\/example.invalid\/page"; const x = "wss://example.invalid/ws";'
        raw, _, offsets = package([("workers/start.js", script.encode()), ("app.json", b'{"pages":["one"]}')])
        self.write("renamed.data", raw)
        self.ingest()
        first, second = self.facts("wxapkg_endpoint")
        self.assertEqual(first["data"]["url"], "https://example.invalid/page")
        self.assertEqual(first["offset"], offsets[0]+script.index("https"))
        self.assertEqual(second["offset"], offsets[0]+script.index("wss"))
        self.assertEqual(self.values("wxapkg_config")[0]["routes"], ["one"])
        self.assertEqual(len(self.values("wxapkg")), 1)

    def test_assignment_does_not_shadow_public_references(self):
        url = f"https://courses.invalid/课程/{APPID}"
        script = f'const 标题 = "示例"; const pageToken = "{url}"; const env = "lab-01";'.encode()
        raw, _, offsets = package([("app-service.js", script)])
        self.write("references.wxapkg", raw)
        self.ingest()
        for kind, field, expected in (("assignment", "variable", "pageToken"), ("endpoint", "url", url),
                                      ("appid", "appid", APPID), ("cloud_env", "env", "lab-01")):
            hit, = self.pages("analysis.search", kind="wxapkg_"+kind)
            fact = self.detail(hit["id"])
            self.assertEqual(fact["data"][field], expected)
            pos = script.index(expected.encode())
            self.assertEqual(fact["data"]["member_offset"], pos)
            self.assertEqual(fact["offset"], offsets[0]+pos)

    def test_encrypted_header_does_not_consume_plaintext_decoy(self):
        fake, _, _ = package([("app.json", encode(CONFIG))])
        raw = b"V1MMWX"+fake
        self.write(f"cache/{APPID}/main.data", raw)
        self.write("no-id.wxapkg", b"V1MMWX")
        self.ingest()
        data = sorted(self.values("wxapkg_encrypted"), key=lambda r: r["size"])
        self.assertEqual(len(data), 2)
        self.assertNotIn("appid", data[0])
        self.assertEqual(data[1]["appid"], APPID)
        for row in data:
            self.assertEqual((row["header"], row["version"], row["header_length"]), ("V1MMWX", "V1", 6))
            self.assertIsNone(row["declared_length"])
            self.assertTrue(row["requires_decrypted_derivative"])
        self.assertFalse(self.values("wxapkg_member"))
        self.assertFalse(self.values("wxapkg_config"))
        self.assertFalse(self.pages("vfs.list", area="derived"))

    def test_distinct_configuration_namespaces_reuse_and_tamper(self):
        raw, _, _ = package([("first/app.json", encode(CONFIG)), ("second/app.json", encode(CONFIG))])
        self.write("sub.wxapkg", raw)
        self.ingest()
        ws = self.service.ws
        a, b = [v["derived"] for v in self.values("wxapkg_config")]
        self.assertNotEqual(a, b)
        self.assertNotEqual(ws.resolve(a).parent, ws.resolve(b).parent)
        original = self.source/"sub.wxapkg"
        original.write_bytes(raw+b"\0")
        with self.assertRaises(Fault):
            ws.resolve(a)
        self.ingest()
        self.assertNotIn(a, [v["derived"] for v in self.values("wxapkg_config")])

    def test_valid_inventory_survives_invalid_json_and_script_budget(self):
        raw, _, _ = package([("app-config.json", b'{"a":0,"a":1}'), ("app.json", b"{}"),
                             ("workers/job.js", b"/* filler */"*100+b'"https://unread.invalid/"')])
        self.write("bounded.wxapkg", raw)
        with patch.object(wxapkg, "MAX_SCRIPT", 80):
            self.ingest()
        info, = self.values("wxapkg")
        self.assertTrue(info["partial"])
        self.assertEqual((info["derived_configs"], info["script_bytes"]), (1, 80))
        self.assertEqual(len(self.values("wxapkg_member")), 3)
        self.assertEqual(self.values("wxapkg_config")[0]["member"], "app.json")
        self.assertFalse(self.facts("wxapkg_endpoint"))

    def test_outer_archive_uses_only_registered_children(self):
        raw, _, _ = package([("app.json", encode(CONFIG))])
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("package/inner.wxapkg", raw)
        self.write("sample.zip", stream.getvalue())
        self.ingest()
        info, = self.values("wxapkg_config")
        ws = self.service.ws
        child = ws.node(info["derived"])
        archive = ws.node(child["source"])
        self.assertEqual(archive["relative"], "package/inner.wxapkg")
        self.assertEqual(ws.node(archive["source"])["name"], "sample.zip")


class InvalidPackageTests(CaseTests):
    def test_single_byte_variants_cannot_escape_the_declared_region(self):
        raw, _, _ = package([("/app.json", encode({"pages": ["x"]})),
                             ("/app-service.js", b'let s="https://example.invalid/";')])
        for pos in range(len(raw)):
            for byte in (0, 1, 127, 128, 254, 255):
                changed = raw[:pos]+bytes([byte])+raw[pos+1:]
                encode(list(wxapkg.literals(changed, lambda: None)))
                try:
                    summary, members = wxapkg.directory(io.BytesIO(changed), len(changed), lambda: None)
                except wxapkg.Invalid:
                    continue
                lower = summary["data_offset"]
                upper = lower+summary["data_length"]
                self.assertLessEqual(upper, len(changed))
                for member in members:
                    self.assertLessEqual(lower, member["offset"])
                    self.assertLessEqual(member["offset"]+member["length"], upper)

    def assert_rejected(self, inputs):
        for i, raw in enumerate(inputs):
            self.write(f"broken/{i}.wxapkg", raw)
        self.ingest()
        self.assertEqual(len(self.values("wxapkg_invalid")), len(inputs))
        self.assertFalse(self.values("wxapkg"))
        self.assertFalse(self.values("wxapkg_member"))
        self.assertFalse(self.values("wxapkg_config"))
        self.assertFalse(self.pages("vfs.list", area="derived"))

    def test_unsafe_paths_and_duplicates_reject_before_first_derive(self):
        bad = ["../bad", "/../bad", "ok/../../bad", r"C:\bad", "//bad", "a//b", r"a\..\b", "a/./b",
               "a\0b", "a:b", "/app.json", "", ".", "a/", b"\xff", "x"*1025]
        inputs = [package([("app.json", b"{}"), (name, b"never")])[0] for name in bad]
        with patch.object(self.service.ws, "derive", side_effect=AssertionError("premature derive")):
            self.assert_rejected(inputs)

    def test_offsets_overlap_data_length_and_directory_overflow(self):
        raw, fields, offsets = package([("app.json", b"{}"), ("a.js", b"1234")], trailing=b"01234567")
        inputs = [change(raw, fields[1], offsets[0]+1), change(raw, fields[0], offsets[0]-1),
                  change(raw, fields[1], len(raw)-5), change(raw, fields[1], 0xffffffff),
                  change(raw, fields[1]+4, 0xffffffff), change(raw, 14, 4097), change(raw, 14, 1),
                  change(raw, 5, 0xffffffff), change(raw, 9, 0xffffffff), change(raw, 18, 0xffffffff),
                  raw[:13]+b"Z"+raw[14:], b"z"+raw[1:]]
        self.assert_rejected(inputs)
        self.assertIn("重叠", "".join(item["reason"] for item in self.values("wxapkg_invalid")))

    def test_each_truncation_and_size_budget(self):
        raw, _, _ = package([("/app.json", b'{"pages":[]}'), ("b.js", b"abc")])
        for size in range(len(raw)):
            with self.subTest(size=size), self.assertRaises(wxapkg.Invalid):
                wxapkg.directory(io.BytesIO(raw[:size]), size, lambda: None)
        with patch.object(wxapkg, "MAX_DATA", 8):
            self.assert_rejected([raw, raw[:-1], raw[:10]])

    def test_false_header_and_malformed_js_make_no_static_findings(self):
        self.write("nothing.dat", b"\xbe"+bytes(12)+b"\x00"+bytes(20))
        body = b"""// 'https://comment.invalid'
        /* var token='text'; */
        const url = 'https://broken.invalid
        """
        raw, _, _ = package([("app-service.js", body), ("static.txt", b'"https://example.invalid/"')])
        self.write("valid.wxapkg", raw)
        self.ingest()
        self.assertEqual(len(self.values("wxapkg")), 1)
        self.assertFalse(self.values("wxapkg_invalid"))
        self.assertFalse(self.values("wxapkg_assignment"))
        self.assertFalse(self.values("wxapkg_endpoint"))

    def test_incomplete_dynamic_url_never_becomes_a_static_endpoint(self):
        script = (b'const dynamic = `https://demo.invalid/v1/${path}`;\r'
                  b'const escaped = "https://demo.invalid/\\u0061pi";\r'
                  b'// "https://comment.invalid/"\r'
                  b'const stable = `wss://push.invalid/feed`;')
        raw, _, loc = package([("app-service.js", script)])
        self.write("literal.wxapkg", raw)
        self.ingest()
        endpoints = self.facts("wxapkg_endpoint")
        self.assertEqual([r["data"]["url"] for r in endpoints], ["wss://push.invalid/feed"])
        self.assertEqual(endpoints[0]["offset"], loc[0]+script.index(b"wss://"))

    def test_bounded_hits_keep_later_member_digest(self):
        script = b"const u = 'https://example.invalid/api';"*10
        items = [("app-service.js", script), ("tail.bin", bytes(range(256)))]
        self.write("limited.wxapkg", package(items)[0])
        with patch.object(wxapkg, "MAX_HITS", 3):
            self.ingest()
        self.assertTrue(self.values("wxapkg")[0]["partial"])
        self.assertEqual(len(self.values("wxapkg_endpoint")), 3)
        self.assertEqual(self.values("wxapkg_member")[-1]["sha256"], hashlib.sha256(items[-1][1]).hexdigest())
