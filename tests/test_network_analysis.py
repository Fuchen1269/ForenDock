import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from forendock.analyzers.network_pcap import dechunk, dns_question, http_body, recoverable, tls_name
from forendock.service import Service
from scripts.gen_fixtures import OUTPUT, png


class NetworkAnalysis(unittest.TestCase):
    def test_application_layer(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = Service(tmp)
            try:
                job = s.engine.submit(OUTPUT/"sample/network", wait=True)
                self.assertEqual(job["data"]["warnings"], 0)
                data = json.loads(Path(job["artifact_path"]).read_bytes())["items"][0]
                facts = {f["type"]: f["data"] for f in data["entities"]}
                self.assertEqual(facts["dns"]["name"], "archive.example.test")
                self.assertEqual(facts["tls_sni"]["name"], "archive.example.test")
                item = facts["http_file"]
                self.assertEqual(item["sha256"], hashlib.sha256(png()).hexdigest())
                path = s.ws.resolve(item["derived"])
                self.assertEqual(path.read_bytes(), png())
                self.assertTrue(path.is_relative_to(s.ws.derived))
                record = json.loads(Path(str(path)+".provenance.json").read_bytes())
                self.assertEqual(record["source_sha256"], data["sha256"])
                self.assertEqual(record["details"]["packet"], 3)
                self.assertEqual(record["details"]["offset"], item["offset"])
                signals = facts["traffic_review"]["signals"]
                self.assertFalse(facts["traffic_review"]["conclusive"])
                self.assertEqual(signals["repeated_http_errors"], 4)
                self.assertGreaterEqual(signals["multi_port_fanout"], 8)
                self.assertEqual(signals["interactive_output_candidate"], 1)
                self.assertEqual(signals["opaque_post_candidate"], 1)
            finally:
                s.close()

    def test_only_complete_http(self):
        header = b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n"
        self.assertIsNone(http_body(header + b"\r\nab"))
        self.assertIsNone(http_body(header+b"Content-Length: 2\r\n\r\nabc"))
        self.assertEqual(http_body(header+b"\r\nabc")[1], b"abc")
        self.assertEqual(dechunk(b"2\r\nxy\r\n1\r\nz\r\n0\r\n\r\n"), b"xyz")
        self.assertIsNone(dechunk(b"2\r\nxx"))
        self.assertIsNone(recoverable(b"token=HIDDEN", "text/plain"))
        self.assertIsNone(recoverable(b"MZ"+bytes(512), "application/octet-stream"))
        self.assertIsNone(tls_name(b"\x16\3\1"))
        self.assertIsNone(dns_question(bytes(4)+b"\0\1"+bytes(6)+b"\xc0\x0c"+bytes(4)))
