import json
import tempfile
import unittest
import zlib
from pathlib import Path

from forendock.analyzers.ai_forensics import audio, generation, png_parts, png_text, xmp
from forendock.native.provenance import CborReader, jumbf
from forendock.native.raster import bmp_grid, inflate
from forendock.protocol import Fault
from forendock.service import Service
from scripts.fixture_tracks import c2pa_sample
from scripts.gen_fixtures import OUTPUT, png


class MediaAnalysis(unittest.TestCase):
    def test_xmp_full_description(self):
        value = "  compass: 北 " + "度"*510 + "   "
        self.assertEqual(xmp(f"<root><description>{value}</description></root>".encode())["description"], value)
        self.assertIn("Stable Diffusion", generation("metadata", "compass: 13, Stable Diffusion")["markers"])

    def test_c2pa_structure_not_trust(self):
        doc = jumbf(c2pa_sample())
        self.assertEqual(doc["actions"], ["c2pa.created", "c2pa.edited"])
        self.assertEqual(doc["boxes"][1]["parent"], 0)
        self.assertEqual(doc["signature"], "not_verified")
        self.assertIn({"field": "claim_generator", "value": "ForenDock Fixture"}, doc["claims"])
        with self.assertRaises(Fault):
            jumbf(c2pa_sample()[:-1])
        with self.assertRaises(Fault):
            CborReader(b"\x81"*27).read()

    def test_text_and_bounds(self):
        self.assertEqual(png_text(b"zTXt", b"key\0\0"+zlib.compress(b"value")), ("key", "value"))
        self.assertIn("Midjourney", generation("CreatorTool", "Midjourney")["markers"])
        with self.assertRaises(Fault):
            inflate(zlib.compress(bytes(1000)), 999)
        with self.assertRaises(Fault):
            list(png_parts(png()[:-1]+b"!"))
        with self.assertRaises(Fault):
            bmp_grid(b"BM")
        self.assertEqual(audio(b"ID3\4"+bytes(6), 10)["id3_version"], 4)

    def test_structured_findings(self):
        with tempfile.TemporaryDirectory() as folder:
            s = Service(folder)
            try:
                job = s.engine.submit(OUTPUT/"sample/media", wait=True)
                self.assertEqual(job["data"]["warnings"], 0)
                items = json.loads(Path(job["artifact_path"]).read_bytes())["items"]
                byname = {item["name"]: {f["type"]: f["data"] for f in item["entities"]} for item in items}
                png_doc = byname["declared-photo.jpg"]
                self.assertEqual(png_doc["extension_mismatch"]["actual"], "png")
                self.assertEqual(png_doc["xmp"]["AIGC"], "synthetic")
                self.assertEqual(png_doc["exif"]["gps"], [30.25, 120.15])
                self.assertIn("local_time", png_doc["media_times"]["later_than_file"])
                self.assertIn("c2pa.edited", png_doc["c2pa"]["actions"])
                self.assertIn(28, png_doc["block_grid"]["review_cells"])
                self.assertFalse(png_doc["block_grid"]["conclusive"])
                self.assertEqual(byname["iptc.jpg"]["iptc"]["byline"], ["FDLab"])
                self.assertEqual(byname["iptc.jpg"]["block_grid"]["method"], "jpeg_ac_magnitude")
                self.assertEqual(byname["voice.wav"]["audio"]["duration"], 1.0)
                self.assertEqual(byname["voice.wav"]["audio"]["trailing"], 4)
                self.assertTrue(byname["voice.wav"]["audio"]["rms"])
                signals = [f["data"] for item in items for f in item["entities"] if f["type"] == "generation"]
                self.assertIn("17", {v["parameters"].get("Seed") for v in signals})
                self.assertTrue({"Stable Diffusion", "ComfyUI", "AIGC"} <=
                                {m for v in signals for m in v["markers"]})
            finally:
                s.close()
