import json
import tempfile
import unittest
from pathlib import Path

from forendock.analyzers.binary_program import dex, elf, pe
from forendock.protocol import Fault
from forendock.service import Service
from scripts.fixture_tracks import dex_sample, elf_sample, pe_sample
from scripts.gen_fixtures import EPOCH, OUTPUT


class Programs(unittest.TestCase):
    def test_inert_pe(self):
        info = pe(pe_sample(EPOCH))
        self.assertEqual(info["entry_rva"], 0)
        self.assertEqual(info["architecture"], "x86")
        self.assertTrue(info["packing_candidate"])
        self.assertGreater(info["sections"][2]["entropy"], 7.5)
        self.assertFalse(any(s["execute"] for s in info["sections"]))
        self.assertEqual(info["api_groups"], {"network": 1, "remote_thread": 1, "process_memory": 1})
        self.assertEqual(info["resources"]["file_version"], "1.2.3.4")
        self.assertEqual(info["resources"]["CompanyName"], "ForenDock Lab")
        self.assertEqual(info["linker_utc"], "2024-01-01T00:00:00+00:00")
        with self.assertRaises(Fault):
            pe(pe_sample(EPOCH)[:600])

    def test_elf_dex(self):
        info = elf(elf_sample())
        self.assertEqual(info["symbols"], ["puts"])
        self.assertEqual(info["needed"], ["libc.so.6"])
        self.assertEqual(info["machine"], "x86_64")
        self.assertTrue(elf(elf_sample()[:100])["partial"])
        self.assertTrue(dex(dex_sample())["sha1_valid"])
        self.assertTrue(dex(dex_sample())["adler32_valid"])
        self.assertFalse(dex(dex_sample()[:-1]+b"!")["sha1_valid"])
        with self.assertRaises(Fault):
            dex(b"dex\n035\0")

    def test_directory_dispatch(self):
        with tempfile.TemporaryDirectory() as root:
            s = Service(root)
            try:
                job = s.engine.submit(OUTPUT/"sample/program", wait=True)
                self.assertEqual(job["data"]["warnings"], 0)
                items = json.loads(Path(job["artifact_path"]).read_bytes())["items"]
                kinds = {f["type"] for item in items for f in item["entities"] if f["track"] == "binary_program"}
                self.assertTrue({"pe", "elf", "dex", "network_literals", "imports", "section"} <= kinds)
            finally:
                s.close()
