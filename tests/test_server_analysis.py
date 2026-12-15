import json
import tempfile
import unittest
from pathlib import Path

from forendock.analyzers.server import compose, db_config, service_env, service_links
from forendock.service import Service
from scripts.gen_fixtures import OUTPUT


class ServiceAnalysis(unittest.TestCase):
    def test_compose_dependencies_are_file_local(self):
        rows = compose("""services:
    api:
        image: sample/api:1
        networks:
            backend:
                aliases: [gateway]
        depends_on:
            model:
                condition: service_healthy
            db:
                condition: service_started
    model:
        networks: [backend]
        depends_on:
            - api
    worker:
        depends_on: [cache]
    cache:
        image: cache:one
    cache:
        image: cache:two
networks:
    outside:
""")
        deps = dict(service_links(rows))
        self.assertEqual(len(deps), 4)
        self.assertEqual(deps[8]["state"], "cycle")
        self.assertEqual(deps[8]["condition"], "service_healthy")
        self.assertEqual(deps[8]["dependency_line"], 12)
        self.assertEqual(deps[8]["shared_networks"], ["backend"])
        self.assertEqual(deps[10]["state"], "unresolved")
        self.assertEqual(deps[15]["state"], "cycle")
        self.assertEqual(deps[17]["state"], "ambiguous")
        self.assertNotIn("dependency_image", deps[17])
        self.assertEqual(list(service_links(compose("services:\n  db:\n    image: local/db\n"))), [])

    def test_topology(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = Service(tmp)
            try:
                job = s.engine.submit(OUTPUT/"sample/server", wait=True)
                self.assertEqual(job["data"]["warnings"], 0)
                items = json.loads(Path(job["artifact_path"]).read_bytes())["items"]
                def facts(kind):
                    return [f["data"] for item in items for f in item["entities"] if f["type"] == kind]
                self.assertEqual(facts("startup")[0]["executable"], "/srv/apps/run-model")
                self.assertEqual(facts("proxy")[0]["upstream"]["port"], 8001)
                self.assertEqual(facts("panel_site")[0]["domain"], "shop.example.test")
                self.assertEqual(len(facts("compose_service")), 3)
                self.assertEqual(facts("compose_service")[0]["depends_on"], ["vectors", "model"])
                links = facts("service_link")
                self.assertEqual([r["dependency"] for r in links], ["vectors", "model"])
                self.assertEqual([r["dependency_line"] for r in links], [11, 8])
                self.assertTrue(all(r["state"] == "declared" and r["service_line"] == 2 for r in links))
                hosts = {v for doc in facts("llm_service") for v in doc["services"]}
                mode = [e for doc in facts("llm_service") for e in doc["environment"] if e["key"] == "MODE"]
                self.assertEqual([r["value"] for r in mode], ['"test #1"', "offline"])
                self.assertEqual(facts("history")[0]["commands"][0],
                                 {"line": 1, "epoch": 1704067205, "duration_seconds": 2,
                                  "timestamp_line": 1, "timestamp_text": ": 1704067205:2;",
                                  "verb": "ls", "command": "ls -la /srv"})
                self.assertEqual(facts("history_entry")[1]["command"], "docker ps --all")
                events = s.call("analysis.timeline", {"track": "server", "filter": ".zsh_history"})["data"]
                self.assertTrue(any(row["data"]["field"] == "epoch" and row["line"] == 2
                                    for row in events["items"]))
                self.assertTrue({"ollama", "qdrant", "dify", "vllm", "fastgpt"} <= hosts)
                self.assertIn("设备编号", facts("prompt")[0]["text"])
                engines = {r["engine"]: r["properties"] for r in facts("rdbms")}
                self.assertEqual(engines["DM"]["port_num"], 5236)
                self.assertEqual(engines["KingbaseES"]["port"], 54321)
                self.assertEqual(engines["OceanBase"]["rpc_port"], 2882)
                self.assertEqual(engines["MySQL"]["port"], 3306)
                self.assertEqual(facts("sql_dump")[0]["tables"], ["orders"])
                self.assertEqual(facts("vector_index")[0]["dimensions"], 2)
                stores = {d["engine"]: d for d in facts("vector_store")}
                self.assertEqual(set(stores), {"ChromaDB", "FAISS", "QDRANT", "MILVUS"})
                texts = [entry["text"] for entry in facts("document")]
                self.assertEqual(len(texts), 5)
                self.assertIn("设备 A17", texts)
                path = s.ws.resolve(stores["ChromaDB"]["derived"])
                self.assertEqual(json.loads(path.read_text().splitlines()[0])["text"], "仓库 A17 在西侧。")
            finally:
                s.close()

    def test_prompt_and_document_fidelity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source = root/"demo"
            source.mkdir()
            value = "  compass: 西\n"+"地"*910+"\n   "
            (source/"prompt.txt").write_bytes(value.encode())
            (source/"docstore.json").write_text(json.dumps([{"id": "x"*160, "text": value}]))
            service = Service(root/"work")
            try:
                path = service.engine.submit(source, wait=True)["artifact_path"]
                facts = [f for i in json.loads(Path(path).read_bytes())["items"] for f in i["entities"]]
                prompt = next(f["data"] for f in facts if f["type"] == "prompt")
                self.assertEqual(prompt["text"], value)
                doc = next(f["data"] for f in facts if f["type"] == "document")
                self.assertEqual(json.loads(service.ws.resolve(doc["derived"]).read_bytes()),
                                 {"id": "x"*160, "text": value})
            finally:
                service.close()

    def test_deployment_and_site_line_numbers_with_partial_input(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            service = Service(tmp)
            self.addCleanup(service.close)
            sample = service.ws.imports/".env.production"
            raw = "  export\tAPP_NAME = '西区'  \nMODEL_PATH=${DATA_DIR}/west\nAPP_PORT=8100\n".encode()
            sample.write_bytes(raw+b"APP_PORT=9999")
            site = service.ws.imports/"nginx.conf"
            site.write_bytes(b"server {\n  listen 8100;\n  root /srv/west;\n}\n")
            with patch("forendock.analyzers.server.LIMIT", len(raw)+12):
                job = service.engine.submit(service.ws.imports, wait=True)["data"]
            self.assertEqual(job["warnings"], 0)
            def facts(kind):
                return service.engine.index.search(kind=kind)["data"]["items"]
            env, = facts("llm_service")
            self.assertTrue(env["data"]["partial"])
            self.assertEqual(env["data"]["endpoints"]["APP_PORT"], 8100)
            self.assertEqual([(f["line"], f["data"]["value"]) for f in facts("environment_entry")],
                             [(1, " '西区'  "), (2, "${DATA_DIR}/west"), (3, "8100")])
            self.assertEqual([(f["line"], f["data"]["key"]) for f in facts("web_directive")],
                             [(2, "listen"), (3, "root")])
            self.doCleanups()

    def test_no_credentials_in_environment(self):
        values = service_env("API_BASE_URL=http://a:x@demo.test:3322/view?ignored=yes\nPRIVATE=unused", "demo")
        self.assertEqual(values["endpoints"]["API_BASE_URL"], {"host": "demo.test", "port": 3322,
                                                               "scheme": "http"})
        self.assertEqual(values["unindexed"], 0)
        self.assertEqual(values["unindexed_lines"], [])
        self.assertEqual([e["key"] for e in values["environment"]], ["API_BASE_URL", "PRIVATE"])
        self.assertEqual(db_config("my.cnf", "port=3306\nOTHER=unused")["properties"], {"port": 3306})
