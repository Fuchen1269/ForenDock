"""Check the desktop WAV reader and FFT against exact, deterministic samples."""
import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from forendock.analyzers.ai_forensics import audio
from forendock.protocol import Fault
from forendock.service import Service
from scripts.fixture_audio import files


class AudioSpectrum(unittest.TestCase):
    def test_riff_bounds_and_trailing_bytes_are_distinct(self):
        body = files()["media/bands.wav"]
        extra = body+b"data"+bytes(8)
        parsed = audio(extra, len(extra))
        self.assertEqual((parsed["trailing"], len(parsed["chunks"])), (12, 3))
        self.assertTrue(audio(body[:4096], len(body))["partial"])
        for bad in (body[:-1], body[:16]+bytes([255])*4+body[20:], body[:4]+bytes(4)+body[8:]):
            with self.assertRaises(Fault):
                audio(bad, len(bad))

    def test_tones_reader_formats_bounds_and_cancellation(self):
        subprocess.run([
            "node", "--input-type=module", "--eval",
            'import {testWaveWindows} from "./scripts/ui_spectrum.mjs";'
            'import {readFileSync} from "node:fs"; await testWaveWindows(readFileSync(0))',
        ], cwd=Path(__file__).resolve().parents[1], shell=False, input=files()["media/bands.wav"],
            timeout=15, check=True)

    def test_wave_evidence_geometry(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bands.wav"
            data = files()["media/bands.wav"]
            path.write_bytes(data)
            service = Service(Path(folder)/"case")
            try:
                job = service.engine.submit(path, wait=True)
                self.assertEqual(job["data"]["warnings"], 0)
                item, = json.loads(Path(job["artifact_path"]).read_bytes())["items"]
                self.assertEqual(item["kind"], "wav")
                sound, = [e["data"] for e in item["entities"] if e["type"] == "audio"]
                self.assertEqual([sound[k] for k in ("bits", "channels", "sample_rate", "duration")],
                                 [16, 2, 8000, 4])
                self.assertEqual(sound["chunks"][-1], {"id": "data", "offset": 4142, "bytes": 128000})
                self.assertEqual(item["sha256"], hashlib.sha256(data).hexdigest())
                self.assertEqual(service.ws.resolve(item["uri"]).read_bytes(), data)
            finally:
                service.close()
