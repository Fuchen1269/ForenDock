import json
import tempfile
import unittest
from pathlib import Path

from forendock.analyzers.computer import gguf, link_data, safetensors
from forendock.protocol import Fault
from forendock.service import Service
from scripts.gen_fixtures import OUTPUT, png


class ComputerTests(unittest.TestCase):
    def test_host_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = Service(tmp)
            try:
                job = s.engine.submit(OUTPUT/"sample/computer", wait=True)
                self.assertEqual(job["data"]["state"], "SUCCEEDED")
                items = json.loads(Path(job["artifact_path"]).read_bytes())["items"]
                facts = [f for item in items for f in item["entities"] if f["track"] == "computer"]

                def values(kind):
                    return [f["data"] for f in facts if f["type"] == kind]

                self.assertEqual(values("warning"), [])
                self.assertEqual({d["family"] for d in values("os")}, {"UOS", "Kylin"})
                self.assertEqual(values("shortcut")[0]["relative_path"], r"..\Reports\ledger.xlsx")
                self.assertEqual(values("shortcut")[0]["created_utc"], "2024-01-01T00:00:00+00:00")
                exported, = (item for item in values("registry") if item["format"] == "reg")
                self.assertEqual(exported["properties"]["ProductName"], "Windows Sample")
                self.assertEqual({c["port"] for c in values("connection")}, {2201, 2202, 3306, 5432})
                labels = {c["port"]: c.get("username", c.get("user")) for c in values("connection")}
                self.assertEqual(labels, {2201: "lab", 2202: "reader", 3306: "dev", 5432: "demo"})
                self.assertIn("PublicKey", [c.get("authmethod") for c in values("connection")])
                self.assertEqual(values("pdf")[0]["properties"]["Author"], "Lin")
                office = values("office")[0]
                self.assertEqual(office["properties"]["creator"], "顾林")
                self.assertEqual(office["comments"][0]["text"], "核对 A17")
                self.assertEqual(s.ws.resolve(office["media"][0]["derived"]).read_bytes(), png())
                models = {m["format"]: m for m in values("model")}
                self.assertEqual(models["GGUF"]["metadata"]["llama.context_length"], 8192)
                self.assertEqual(models["Safetensors"]["parameters"], 1)
                self.assertEqual(values("ollama")[0]["base"], "westlake-mini")
                self.assertEqual(values("local_chat")[0]["rows"], 2)
                self.assertEqual(len(values("model_manifest")[0]["layers"]), 1)
                self.assertIn({"offset": len(png()), "kind": "zip"}, values("embedded_signature"))
            finally:
                s.close()

    def test_bad_bounds(self):
        from forendock.analyzers.computer import connections
        xsh = b"[CONNECTION]\nHost=192.0.2.9\nPort=22\n[CONNECTION:AUTHENTICATION]\nUserName=root\nPassword=ENC_BLOB_17\n"
        self.assertEqual(connections("prod.xsh", xsh)[0]["password"], "ENC_BLOB_17")
        for func, args in [(gguf, (b"GGUF",)), (link_data, (b"not a link",)),
                           (safetensors, (b"\xff"*8, 10))]:
            with self.assertRaises(Fault):
                func(*args)
