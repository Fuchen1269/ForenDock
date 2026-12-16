"""Dispatch 07. Physical log positions, immutable archive members and case-local topology."""
import hashlib
import io
import json
import tarfile
from contextlib import contextmanager
from unittest.mock import Mock, patch

from forendock.native import containers_weblogs as cw, manifest_yaml
from forendock.protocol import BUDGET, Fault, encode
from forendock.service import Service
from scripts.gen_fixtures import cluster_manifest, server_access_samples
from tests.test_host_server_p0 import CaseTests


def pod(name, ns="default", **labels):
    return {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": name, "namespace": ns, "labels": labels},
            "spec": {"containers": [{"image": "demo:1", "name": "server"}]}}


class WebTests(CaseTests):
    def test_real_line_limit_and_status_distribution(self):
        raw = server_access_samples()["var/log/apache2/access_log"].strip()+b"\n"
        self.write("access.log", raw*6001)
        self.ingest()
        summary, = self.values("web_log_summary")
        self.assertEqual((summary["lines_scanned"], summary["status_counts"], summary["bytes_scanned"],
                          summary["partial"], summary["reason"]), (6000, {"304": 6000}, 6000*len(raw), True, "line_budget"))
        self.assertEqual(len(self.facts("web_access_log")), 6000)

    def test_oversized_first_request_and_no_publish_on_bad_final_hash(self):
        raw = server_access_samples()["var/log/nginx/access.log"]
        self.write("access.log", raw.replace(b"/path", b"/"+b"a"*cw.LINE_BYTES))
        self.ingest()
        report, = self.values("web_log_summary")
        self.assertTrue(report["partial"])
        self.assertEqual((report["reason"], report["lines_scanned"], report["records"]), ("line_width", 0, 0))

        @contextmanager
        def changed(*_):
            yield io.BytesIO(raw)
            raise Fault("final digest")

        ctx = Mock(container_kind="common_combined", node={"size": len(raw)})
        with patch.object(cw, "verified_stream", changed), self.assertRaisesRegex(Fault, "final digest"):
            cw.analyze(ctx)
        ctx.add.assert_not_called()

    def test_w3c_dynamic_fields_date_bom_crlf_first_and_last(self):
        raw = server_access_samples()["inetpub/logs/u_ex.log"]
        self.write("IIS/no-extension", raw)
        self.ingest()
        first, last = self.facts("web_access_log")
        self.assertEqual((first["line"], last["line"]), (4, 8))
        self.assertEqual(raw[first["offset"]:first["offset"]+10], b"2024-01-01")
        self.assertEqual(last["offset"], raw.index(b"404 "))
        self.assertEqual(first["data"], dict(format="iis_w3c", line=4, client_ip="192.0.2.1", username="visitor",
            server_ip="192.0.2.2", server_port=443, method="GET", uri_stem="/hello", uri_query="a=b",
            status=200, substatus=0, win32_status=0, sc_bytes=456, cs_bytes=78, time_taken=9, user_agent="agent+1",
            referer=None, timestamp_utc="2024-01-01T00:00:01.123Z", timestamp_raw="2024-01-01 00:00:01.123",
            time_basis="iso", epoch="1704067201.123", timezone_explicit=True, date_from_header=False))
        self.assertEqual((last["data"]["status"], last["data"]["method"], last["data"]["timestamp_utc"]),
                         (404, "POST", "2024-01-02T13:10:20Z"))
        index, = self.values("web_log_summary")
        self.assertEqual((index["field_changes"], index["date_changes"], index["bytes_scanned"],
                          index["status_counts"], index["partial"]), (2, 2, len(raw), {"200": 1, "404": 1}, False))
        ticks = self.pages("analysis.timeline", track="server")
        self.assertEqual([e["line"] for e in ticks], [4, 8])
        self.assertEqual(ticks[0]["data"]["local"], "2024-01-01T08:00:01.123+08:00")

    def test_common_combined_signed_zone_and_legacy_routes(self):
        for path, raw in server_access_samples().items():
            if path.startswith("var/"):
                self.write(path, raw)
        self.write("etc/nginx/conf.d/server.conf",
                   "server {\n listen 8091;\n location /course { proxy_pass http://backend:80; }\n}\n")
        self.write("root/.zsh_history", ": 1704067200:0;echo raw\n")
        self.ingest()
        rows = {r["format"]: r for r in self.values("web_access_log")}
        self.assertEqual(set(rows), {"common", "combined"})
        common, both = rows["common"], rows["combined"]
        self.assertEqual((common["line"], common["client_ip"], common["response_bytes"],
                          common["timestamp_utc"]), (2, "::1", None, "2024-01-01T00:00:00Z"))
        self.assertEqual((both["request_target"], both["auth_user"], both["http_version"], both["response_bytes"],
                          both["referer"], both["user_agent"], both["epoch"]),
                         ("/path?a=b", "visitor", "HTTP/1.1", 42, "https://example.test/", "Sample Agent", "1704067201"))
        self.assertEqual(len(self.values("web_directive")) > 0, True)
        self.assertTrue(self.values("proxy") and self.values("history_entry"))
        self.assertEqual(sum(r["data"]["kind"] == "web_access_log" for r in self.pages("analysis.timeline")), 2)

    def test_no_zone_bad_request_bad_directive_and_utf8_page_replay(self):
        line = server_access_samples()["var/log/nginx/access.log"]
        agent = "浏览器"*2200
        self.write("logs/access", line.replace(b" +0800", b"").replace(b"Sample Agent", agent.encode())+b"bad\n")
        self.write("iis.log", "#Fields: date time sc-status\n2024-02-31 00:00:00 200\n"
                   "#Fields: time time\n08:10:11 07:08:00\n#Fields: date time sc-status\n2024-01-01 08:00:00 204\n")
        self.ingest()
        rows = self.pages("analysis.search", kind="web_access_log")
        self.assertEqual(len(rows), 3)
        row, = [r for r in rows if r["name"] == "access"]
        self.assertTrue(row["data"]["detail_paged"])
        full = self.detail(row["id"])["data"]
        self.assertGreater(len(encode(full)), BUDGET)
        self.assertEqual(full["user_agent"], agent)
        self.assertFalse(full["timezone_explicit"])
        tick, = self.pages("analysis.timeline")
        self.assertEqual(tick["line"], 6)
        self.assertTrue(all(index["partial"] for index in self.values("web_log_summary")))

    def test_budget_never_reports_a_half_line(self):
        raw = server_access_samples()["var/log/nginx/access.log"]
        self.write("access.log", raw*4)
        with patch.object(cw, "LOG_BYTES", len(raw)+7):
            self.ingest()
        summary, = self.values("web_log_summary")
        self.assertEqual((summary["records"], summary["status_counts"], summary["lines_scanned"],
                          summary["bytes_scanned"], summary["reason"]), (1, {"200": 1}, 1, len(raw), "byte_budget"))
        self.assertTrue(summary["partial"])
        self.write("less.log", raw*5)
        with patch.object(cw, "LOG_LINES", 2):
            self.ingest()
        capped, = [x for x in self.values("web_log_summary") if x["reason"] == "line_budget"]
        self.assertEqual((capped["first_line"], capped["last_line"], capped["records"]), (1, 2, 2))


class DockerTests(CaseTests):
    def test_late_rootfs_and_repository_projection_limit(self):
        history = [{"created_by": "X"*71000}]
        self.write("long.json", encode(dict(history=history, rootfs=dict(diff_ids=["sha256:bb"]))))
        self.write("repositories.json", encode({"Repositories": {"example": {"example:v1": "sha256:aa"}}}))
        with patch.object(cw, "MAX_PROJECTION", 8):
            self.ingest()
        image, = self.pages("analysis.search", kind="docker_image")
        self.assertEqual(self.detail(image["id"])["data"]["history"], history)
        issue, = self.values("docker_diagnostic")
        self.assertTrue(issue["partial"])

    def test_repository_and_image_preserve_order_and_explicit_nanoseconds(self):
        doc = dict(created="2024-01-01T08:00:01.123456789+08:00", architecture="arm64", os="linux",
                   rootfs=dict(diff_ids=["sha256:01", "sha256:02"]),
                   config=dict(Env=["X=a", "X=b"], Cmd=["arg"], Entrypoint=["app"], ExposedPorts={"80/tcp": {}}),
                   history=[{"created_by": "stage", "empty_layer": True}])
        raw = encode(doc)
        digest = hashlib.sha256(raw).hexdigest()
        self.write("docker/image/overlay2/imagedb/content/sha256/"+digest, raw)
        self.write("docker/image/overlay2/repositories.json", encode({"Repositories": {
            "demo:5000/ui": {"demo:5000/ui:v3": "sha256:"+digest, "demo:5000/ui@sha256:a": "sha256:"+digest}}}))
        self.write("local.json", encode(dict(doc, created="2024-01-01 08:00:00")))
        self.ingest()
        refs = self.values("docker_repository")
        self.assertEqual([(r["repository"], r["tag"], r["digest"]) for r in refs],
                         [("demo:5000/ui", "v3", None), ("demo:5000/ui", None, "sha256:a")])
        image, = [e for e in self.values("docker_image") if e["timezone_explicit"]]
        self.assertEqual(image["image_id"], refs[0]["image_id"])
        self.assertEqual((image["env"], image["cmd"], image["entrypoint"], image["exposed_ports"],
                          image["history"], image["diff_ids"]),
                         (["X=a", "X=b"], ["arg"], ["app"], {"80/tcp": {}}, doc["history"], doc["rootfs"]["diff_ids"]))
        event, = self.pages("analysis.timeline")
        self.assertEqual(event["data"]["epoch"], "1704067201.123456789")

    def test_whiteouts_in_expanded_tar_filter_links_and_preserve_paths(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as archive:
            for name in ("layer/diff/etc/.wh.hosts", "layer/diff/dir/.wh..wh..opq", "layer/.wh.bad"):
                item = tarfile.TarInfo(name)
                if name.endswith(".bad"):
                    item.type = tarfile.SYMTYPE
                    item.linkname = "../outside"
                archive.addfile(item)
        self.write("layers.tar", buf.getvalue())
        self.write("data/overlay2/abc/diff/home/.wh.旧件", b"")
        self.write("data/.wh.", b"")
        self.ingest()
        markers = {e["target_path"]: e for e in self.values("container_layer_whiteout")}
        self.assertEqual(set(markers), {"layer/diff/etc/hosts", "layer/diff/dir", "data/overlay2/abc/diff/home/旧件"})
        self.assertTrue(markers["layer/diff/dir"]["opaque"])
        overlay = markers["data/overlay2/abc/diff/home/旧件"]
        self.assertEqual((overlay["layer_id"], overlay["layer_relative_path"]), ("abc", "home/.wh.旧件"))
        self.assertEqual(markers["layer/diff/etc/hosts"]["whiteout_type"], "delete")
        rows = self.pages("analysis.search", kind="container_layer_whiteout")
        self.assertEqual(sum(r["uri"].startswith("vfs://derived/") for r in rows), 2)


class TopologyTests(CaseTests):
    def test_target_sample_count_and_independent_case_boundary(self):
        self.write("svc.yaml", cluster_manifest().split(b"---")[0])
        items = [pod(f"p{i}", app="demo", tier="web") for i in range(1100)]
        self.write("pods.json", encode({"kind": "List", "items": items}))
        self.ingest()
        match, = self.pages("analysis.search", kind="k8s_service_target")
        full = self.detail(match["id"])["data"]
        self.assertEqual((full["match_count"], len(full["targets"]), full["partial"]), (1100, 1024, True))
        other = Service(self.source.parent/"separate")
        self.addCleanup(other.close)
        result = other.call("case.import", dict(path=str(self.source/"svc.yaml"), wait=True))
        self.assertEqual(result["data"]["state"], "SUCCEEDED")
        row, = other.call("analysis.search", dict(kind="k8s_service_target"))["data"]["items"]
        self.assertEqual(row["data"]["match_count"], 0)
        self.assertEqual(self.detail(match["id"])["data"], full)

    def test_config_discriminator_between_prefix_and_tail(self):
        api = dict(clusters=[dict(name="school", cluster={"certificate-authority-data": "x"*72000,
                                                           "server": "https://example.test:6443"})],
                   kind="Config", users=[dict(name="client", user={"client-key-data": "local-marker"+"a"*72000})])
        self.write("long.json", encode(api))
        self.ingest()
        row, = self.values("k8s_kubeconfig")
        self.assertTrue(row["clusters"][0]["certificate_authority_present"])
        self.assertFalse(self.pages("analysis.search", kind="source_text"))
        self.assertNotIn("local-marker", str(self.items))

    def test_malformed_list_item_does_not_consume_its_siblings(self):
        broken = pod("bad")
        broken["spec"]["volumes"] = [{"name": "v", "hostPath": {"path": "/var/log"}}]
        broken["spec"]["containers"][0]["volumeMounts"] = [{"name": "v"}]*5
        self.write("many.json", encode({"kind": "List", "items": [broken, pod("survivor")]}))
        with patch.object(cw, "MAX_PROJECTION", 15):
            self.ingest()
        item, = self.values("k8s_resource")
        self.assertEqual(item["name"], "survivor")
        issue, = self.values("k8s_diagnostic")
        self.assertEqual((issue["document"], issue["item"]), (1, 0))
        self.assertTrue(self.pages("analysis.search", kind="source_text"))

    def test_bom_and_mixed_configuration_never_index_private_material(self):
        self.write("mix.yaml", b"\xef\xbb\xbfkind: Pod\nmetadata: {name: sample}\n---\nkind: Config\n"
                   b"clusters: []\nusers:\n- name: demo\n  user: {client-key-data: local-marker}\n")
        self.ingest()
        self.assertEqual(len(self.values("k8s_resource")), 1)
        self.assertTrue(self.values("k8s_kubeconfig")[0]["users"][0]["credential_fields"]["client-key-data"])
        self.assertNotIn("local-marker", json.dumps(self.items))
        self.assertFalse(self.pages("analysis.search", kind="source_text"))

    def test_yaml_document_template_labels_mounts_and_ingress(self):
        self.write("multi.yaml", cluster_manifest())
        self.ingest()
        self.assertFalse(self.values("k8s_diagnostic"))
        service, deployment, ingress = self.values("k8s_resource")
        self.assertEqual([r["document"] for r in (service, deployment, ingress)], [1, 2, 3])
        self.assertTrue(service["namespace_defaulted"])
        self.assertEqual((service["namespace"], service["service_type"], service["ports"][0]["target_port"]),
                         ("default", "NodePort", "http"))
        self.assertEqual((deployment["node_name"], deployment["images"], deployment["host_paths"],
                          deployment["privileged"]), ("node-a", ["repo.example.test/demo:1"], ["/srv/site"], True))
        mount, = deployment["containers"][0]["volume_mounts"]
        self.assertEqual((mount["hostPath"], mount["mount_path"], mount["read_only"]), ("/srv/site", "/srv", True))
        route, = ingress["routes"]
        self.assertEqual((route["host"], route["service_name"], route["service_port"]), ("web.example.test", "public", 80))
        match, = self.values("k8s_service_target")
        self.assertEqual((match["match_status"], match["target_name"]), ("unique", "example"))
        target, = match["targets"]
        self.assertEqual(self.detail(target["id"])["data"], deployment)
        self.assertEqual(self.ingest()["cached"], 1)
        self.assertEqual(self.values("k8s_service_target"), [match])

    def test_late_import_and_replacement_no_cross_namespace_or_partial_subset(self):
        self.write("service.yaml", cluster_manifest().split(b"---")[0])
        self.write("other.json", encode(pod("isolate", "other", tier="web", app="demo")))
        self.write("wrong.json", encode(pod("missing", app="demo")))
        self.ingest()
        edge, = self.values("k8s_service_target")
        self.assertEqual((edge["match_count"], edge["match_status"]), (0, "no_match"))
        for name in ("first", "second"):
            self.write(name+".json", encode(pod(name, app="demo", tier="web", extra="1")))
            self.call("case.import", path=str(self.source/(name+".json")), wait=True)
        both, = self.pages("analysis.search", kind="k8s_service_target")
        self.assertEqual(both["data"]["match_status"], "multiple")
        self.assertEqual({t["name"] for t in both["data"]["targets"]}, {"first", "second"})
        self.write("first.json", "{}")
        self.call("case.import", path=str(self.source/"first.json"), wait=True)
        one, = self.pages("analysis.search", kind="k8s_service_target")
        self.assertEqual((one["data"]["match_count"], one["data"]["target_name"]), (1, "second"))
        with self.assertRaises(Fault):
            self.detail(both["id"])

    def test_list_cronjob_other_workloads_and_empty_selectors(self):
        template = pod("ignored", app="api")
        docs = []
        for kind in ("StatefulSet", "DaemonSet", "Job", "CronJob"):
            spec = {"template": template}
            if kind == "CronJob":
                spec = {"jobTemplate": {"spec": spec}}
            docs.append(dict(kind=kind, metadata=dict(name=kind.lower()), spec=spec))
        for name, selector in (("empty", {}), ("valid", {"app": "api"}), ("invalid", {"app": 1})):
            docs.append(dict(kind="Service", metadata=dict(name=name), spec=dict(selector=selector)))
        self.write("list.json", encode(dict(kind="List", items=docs)))
        self.ingest()
        matches = {r["service_name"]: r for r in self.values("k8s_service_target")}
        self.assertEqual(matches["invalid"]["match_status"], "invalid_selector")
        self.assertEqual((matches["empty"]["match_count"], matches["empty"]["match_status"]), (0, "no_selector"))
        self.assertEqual({r["kind"] for r in matches["valid"]["targets"]},
                         {"StatefulSet", "DaemonSet", "Job", "CronJob"})

    def test_kubeconfig_only_exposes_topology(self):
        self.write(".kube/config", """apiVersion: v1
kind: Config
current-context: alpha
clusters:
- cluster:
    server: "https://user:nonexport@cluster.example.test:6443/base?test=nonexport"
    certificate-authority-data: nonexport
  name: school
contexts:
- name: alpha
  context: {cluster: school, user: assistant, namespace: lesson}
users:
- name: assistant
  user:
    username: student
    client-key-data: nonexport
    token: nonexport
    exec:
      command: nonexport
""")
        self.ingest()
        config, = self.values("k8s_kubeconfig")
        self.assertEqual(config["current_context"], "alpha")
        self.assertEqual(config["clusters"][0]["server"], "https://cluster.example.test:6443/base")
        self.assertEqual(config["contexts"][0], dict(name="alpha", cluster="school", user="assistant",
                                                    namespace="lesson", namespace_defaulted=False))
        self.assertEqual(config["users"][0]["username"], "student")
        self.assertEqual(set(config["users"][0]["credential_fields"]), {"client-key-data", "token", "exec"})
        self.assertNotIn("nonexport", json.dumps(self.items))

    def test_rejected_tags_aliases_duplicate_keys_and_recovery_per_document(self):
        self.write("data.yml", """kind: Config
clusters: !Invalid []
---
kind: Pod
metadata: &common {name: invalid}
---
kind: Service
spec: {selector: *common}
---
kind: Service
metadata: {name: a, name: b}
---
kind: Pod
metadata: {name: recovered}
spec: {containers: [{name: a, image: 'demo:1'}]}
""")
        self.ingest()
        self.assertEqual([d["document"] for d in self.values("k8s_diagnostic")], [1, 2, 3, 4])
        record, = self.values("k8s_resource")
        self.assertEqual((record["name"], record["images"]), ("recovered", ["demo:1"]))
        for text in ('{"a":1,"a":2}', "name: "+"["*34+"]"*34, "a:\n\tb: c", "a: {<<: value}"):
            with self.assertRaises(Fault):
                manifest_yaml.load(text)

    def test_large_target_set_has_complete_paged_detail_and_no_false_match(self):
        self.write("service.yaml", cluster_manifest().split(b"---")[0])
        children = [pod("node-"+str(i), tier="web", app="demo") for i in range(100)]
        self.write("pods.json", encode(dict(kind="List", items=children)))
        self.ingest()
        item, = self.pages("analysis.search", kind="k8s_service_target")
        self.assertTrue(item["data"]["detail_paged"])
        detail = self.detail(item["id"])["data"]
        self.assertEqual((detail["match_count"], len(detail["targets"])), (100, 100))
        self.assertEqual(len({t["id"] for t in detail["targets"]}), 100)
