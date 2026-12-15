import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from forendock.analyzers.iov_can import frame, load_dbc, vin_info
from forendock.protocol import Fault
from forendock.service import Service
from scripts.gen_fixtures import OUTPUT


class VehicleTests(unittest.TestCase):
    def test_validation(self):
        self.assertTrue(vin_info("1M8GDM9AXKP042788")["valid"])
        self.assertFalse(vin_info("1M8GDM9A0KP042788")["valid"])
        self.assertFalse(vin_info("I"*17)["valid"])
        self.assertFalse(vin_info("LFD")["valid"])
        with self.assertRaises(Fault):
            load_dbc(b'BO_ 256 Demo: 1 Lab\n SG_ Oops : 8|8@1+ (1,0) [0|5] "n" Lab')
        with self.assertRaises(ValueError):
            frame("0.001 1 100 Rx d 8 00 00")

    def test_mux_and_signed(self):
        matrix = load_dbc(b"""BO_ 1 Example: 3 Lab
 SG_ Mode M : 0|4@1+ (1,0) [0|15] "" Lab
 SG_ A m1 : 8|16@1- (0.5,0) [-5|5] "" Lab
 SG_ B m2 : 15|16@0- (2,1) [-10|10] "" Lab
""")
        self.assertEqual(matrix[1].decode(bytes.fromhex("01feff"))[0],
                         {"Mode": Decimal(1), "A": Decimal(-1)})
        self.assertEqual(matrix[1].decode(bytes.fromhex("02fffe"))[0],
                         {"Mode": Decimal(2), "B": Decimal(-3)})
        self.assertEqual(matrix[1].decode(bytes.fromhex("027fff"))[1], ["B"])

    def test_three_log_encodings(self):
        with tempfile.TemporaryDirectory() as folder:
            service = Service(folder)
            try:
                job = service.engine.submit(OUTPUT/"sample/vehicle", wait=True)
                self.assertEqual(job["data"]["warnings"], 0)
                items = json.loads(Path(job["artifact_path"]).read_bytes())["items"]
                summaries = []
                for item in items:
                    facts = item["entities"]
                    if item["name"] == "tbox.json":
                        vin = next(f["data"] for f in facts if f["type"] == "tbox")
                        self.assertTrue(vin["valid"])
                        self.assertEqual(vin["tsp"]["port"], 8443)
                    if not item["name"].startswith("drive."):
                        continue
                    summary = next(f["data"] for f in facts if f["type"] == "can_summary")
                    summaries.append(summary)
                    self.assertEqual(summary["frames"], 10)
                    self.assertEqual(summary["review"]["unknown_id"], 1)
                    self.assertEqual(summary["review"]["rate_change"], 1)
                    self.assertGreaterEqual(summary["review"]["jump"], 1)
                    edr = [f["data"] for f in facts if f["type"] == "edr"]
                    self.assertEqual(Decimal(edr[0]["relative_seconds"]), -5)
                    self.assertEqual(Decimal(edr[-1]["relative_seconds"]), 2)
                    self.assertEqual(edr[0]["signals"]["Speed"], "65.00")
                    self.assertEqual(edr[0]["units"]["Speed"], "km/h")
                    self.assertTrue(any("rate_change" in row["review"] for row in edr))
                    self.assertEqual(edr[0]["signals"]["Steering"], "-7.5")
                    self.assertEqual(edr[2]["signals"]["Brake"], "1")
                    artifact = service.ws.resolve(summary["derived"])
                    self.assertEqual(len(artifact.read_text().splitlines()), 10)
                    provenance = json.loads(Path(str(artifact)+".provenance.json").read_bytes())
                    self.assertEqual(provenance["details"]["matrix"], summary["matrix"])
                self.assertEqual(len(summaries), 3)
            finally:
                service.close()

    def test_dense_recording_samples_entire_event_window(self):
        with tempfile.TemporaryDirectory() as temp:
            s = Service(temp)
            try:
                directory = s.ws.imports
                (directory/"lab.dbc").write_bytes((OUTPUT/"sample/vehicle/lab.dbc").read_bytes())
                with (directory/"dense.asc").open("w") as f:
                    for tick in range(12001):
                        flag = "01" if tick == 6000 else "00"
                        f.write(f"{tick//1000}.{tick%1000:03} 1 100 Rx d 8 64 19 00 FF B5 {flag} 00 00\n")
                job = s.engine.submit(directory, wait=True)
                self.assertEqual(job["data"]["warnings"], 0)
                doc = json.loads(Path(job["artifact_path"]).read_bytes())["items"]
                rows = [x for item in doc for x in item["entities"] if x["type"] == "edr"]
                self.assertLessEqual(len(rows), 120)
                self.assertEqual(rows[0]["data"]["window_frames"], 10001)
                self.assertEqual(rows[0]["data"]["relative_seconds"], "-5.000")
                self.assertEqual(rows[-1]["data"]["relative_seconds"], "5.000")
                self.assertEqual(rows[0]["line"], 1001)
                self.assertEqual(rows[-1]["line"], 11001)
                self.assertEqual([row["line"] for row in rows if row["data"]["signals"]["Impact"] == "1"], [6001])
                (directory/"vehicle.json").write_text(json.dumps({
                    "vin": "1M8GDM9AXKP042788", "broker": "mqtts://veh01:sec17@tsp.example.test:8883",
                    "proxy": "socks5://198.51.100.10:1080", "iccid": "8986000017", "token": "TBOX_TOK_17",
                }))
                s.engine.submit(directory/"vehicle.json", wait=True)
                tbox = [f["data"] for f in s.engine.index.search(kind="tbox")["data"]["items"]][0]
                self.assertEqual((tbox["broker"]["scheme"], tbox["broker"]["port"]), ("mqtts", 8883))
                self.assertEqual(tbox["proxy"]["scheme"], "socks5")
                self.assertEqual((tbox["iccid"], tbox["token"]), ("8986000017", "TBOX_TOK_17"))
                self.assertIn("veh01:sec17@", tbox["broker_url"])
            finally:
                s.close()
