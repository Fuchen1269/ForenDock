import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from forendock.microtools import B64, checksum, clock, codec, crc64, scan
from forendock.native.vectors import vector
from forendock.protocol import Fault
from forendock.service import Service
from scripts.gen_fixtures import png


class MicroTests(unittest.TestCase):
    def test_hash_vectors(self):
        data = b"123456789"
        self.assertEqual(checksum("crc64", io.BytesIO(data)), "6c40df5f0b497347")
        self.assertEqual(crc64(data[4:], crc64(data[:4])), crc64(data))
        self.assertEqual(checksum("crc32", io.BytesIO(data)), "cbf43926")
        for op in ("md5", "sha1", "sha256", "sha512"):
            self.assertEqual(checksum(op, io.BytesIO(data)), hashlib.new(op, data).hexdigest())

    def test_roundtrip(self):
        for name in ("hex", "base16", "base32", "base58", "base64", "base85", "url", "unicode", "rot13"):
            for text in ("", "\0\0中文", "ForenDock 123", "🌦"):
                self.assertEqual(codec(name, codec(name, text), True), text)
        alternative = B64[::-1]
        self.assertEqual(codec("base64", codec("base64", "test", alphabet=alternative),
                               True, alternative), "test")
        with self.assertRaises(Fault):
            codec("base64", "abc", alphabet="invalid")

    def test_times(self):
        for fmt, value in [("filetime", "116444736000000000"), ("webkit", "11644473600000000"),
                           ("cocoa", "-978307200"), ("unix", "0"), ("unix_ms", "0")]:
            self.assertEqual(clock(value, fmt), "1970-01-01T08:00:00+08:00")
            self.assertEqual(clock("1970-01-01T00:00:00Z", "iso", fmt), value)
        self.assertEqual(clock("123456789", "unix_ns", "iso", "UTC-05:00"),
                         "1969-12-31T19:00:00.123456789-05:00")

    def test_known_vectors(self):
        for bits, cipher in [(128, "69c4e0d86a7b0430d8cdb78070b4c55a"),
                             (192, "dda97ca4864cdfe06eaf70a0ec0d7191"),
                             (256, "8ea2b7ca516745bfeafc49904b496089")]:
            self.assertEqual(vector("aes-ecb", cipher, key_hex=bytes(range(bits//8)).hex()).hex(),
                             "00112233445566778899aabbccddeeff")
        self.assertEqual(vector("aes-cbc", "7649abac8119b246cee98e9b12e9197d"
                                "5086cb9b507219ee95db113a917678b2",
                                key_hex="2b7e151628aed2a6abf7158809cf4f3c",
                                iv_hex="000102030405060708090a0b0c0d0e0f").hex(),
                         "6bc1bee22e409f96e93d7e117393172aae2d8a571e03ac9c9eb76fac45af8e51")
        self.assertEqual(vector("des-ecb", "85e813540f0ab405", key_hex="133457799bbcdff1").hex(),
                         "0123456789abcdef")
        self.assertEqual(vector("rc4", "00"*16, key_hex="0102030405").hex(),
                         "b2396305f03dc027ccc3524a0a1118a8")
        self.assertEqual(vector("xor", "ff00", key_hex="aa").hex(), "55aa")
        with self.assertRaises(Fault):
            vector("aes-cbc", "ff"*16, key_hex="01"*16)

    def test_carve_and_provenance(self):
        offset = 1024**2 - 3
        source = bytes(offset) + png()
        self.assertEqual(scan(io.BytesIO(source)), [{"offset": offset, "kind": "png"}])
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/"sample.bin"
            path.write_bytes(source)
            s = Service(Path(temp)/"case")
            try:
                uri = s.ws.register(path)["uri"]
                res = s.call("micro.run", {"op": "carve", "uri": uri,
                                           "options": {"offset": offset, "length": len(png())}})
                artifact = Path(res["artifact_path"])
                self.assertEqual(artifact.read_bytes(), png())
                record = json.loads(Path(str(artifact)+".provenance.json").read_bytes())
                self.assertEqual(record["details"]["offset"], offset)
                self.assertEqual(record["source_sha256"], hashlib.sha256(source).hexdigest())
                with self.assertRaises(Fault):
                    s.micro.run("carve", uri=uri, options={"offset": 0, "length": len(source)+1})
                self.assertEqual(s.gate.compute("crc64", uri=uri)["data"]["value"],
                                 checksum("crc64", io.BytesIO(source)))
                with self.assertRaises(Fault):
                    s.micro.run("aes-ecb", uri=uri)
                plain_cipher = bytes(b ^ 0x5A for b in b"FLAG{tbox-key-17}").hex()
                dec = s.micro.run("xor", plain_cipher, options={"key_hex": "5a"})["data"]
                self.assertEqual(dec["text"], "FLAG{tbox-key-17}")
                self.assertEqual(path.read_bytes(), source)
            finally:
                s.close()
