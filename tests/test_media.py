import hashlib
import io
import struct
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

from forendock.native.headers import MAGIC, disk_summary, examine, identify, repair
from forendock.native.media import Abx, Tiff, android_utf, media_metadata, translate_abx
from forendock.protocol import Fault
from forendock.workspace import CaseWorkspace, digest
from scripts.gen_fixtures import OUTPUT, abx, apk, captures, disk, exif, jpeg, ledger, png


def translate(data):
    buf = io.BytesIO()
    info = Abx(io.BytesIO(data)).translate(buf)
    return info, ET.fromstring(buf.getvalue())


class FileTest(unittest.TestCase):
    def test_types_and_damaged_headers(self):
        for kind, prefixes in MAGIC.items():
            for prefix in prefixes:
                self.assertEqual(identify(prefix + bytes(100)).kind, kind)
        for name, data, n in [
            ("png", png(), 8), ("jpeg", jpeg(), 3), ("sqlite", ledger(), 4), ("zip", apk(), 2),
            ("pcap", captures()[0], 1), ("pcapng", captures()[1], 4),
            ("pdf", b"%PDF-1.7\nx%%EOF", 4), ("elf", b"\x7fELF\x02\x01\x01", 1),
            ("gif", b"GIF89a\x01\0\x01\0;", 2), ("rar", MAGIC["rar"][1], 1),
            ("ewf", MAGIC["ewf"][0] + b"\x01\x01\0", 1),
            ("pe", b"MZ"+bytes(58)+struct.pack("<I", 64)+b"PE\0\0", 2),
            ("7z", b"7z\xbc\xaf\x27\x1c\0\4"+struct.pack("<I", zlib.crc32(bytes(20)))+bytes(20), 2),
        ]:
            damaged = b"!" * n + data[n:]
            match = identify(damaged, damaged[-65557:])
            with self.subTest(name=name):
                self.assertEqual(match.kind, name)
                self.assertEqual(match.repair + damaged[len(match.repair):], data)
        self.assertFalse(identify(b"!"*8+png()[8:27]+bytes(9)).repair)
        self.assertFalse(identify(b"random", suffix=".jpg").repair)

    def test_derivatives(self):
        with tempfile.TemporaryDirectory() as folder:
            ws = CaseWorkspace(folder)
            try:
                path = OUTPUT / "sample/damaged.dat"
                sha = digest(path)
                item = ws.register(path)
                fixed = repair(ws, item["uri"], examine(path)[0])
                self.assertEqual(fixed["sha256"], hashlib.sha256(png()).hexdigest())
                self.assertEqual(digest(path), sha)
                xml = translate_abx(ws, ws.register(OUTPUT / "sample/settings.abx")["uri"])
                self.assertEqual(xml["elements"], 4)
                self.assertEqual(xml["addresses"], ["192.0.2.17"])
                self.assertEqual(ET.parse(ws.resolve(xml["derived"])).getroot()[1].get("value"), "17")
            finally:
                ws.close()

    def test_partitions(self):
        data = disk()
        info = disk_summary("raw", data[:65536], data[-512:], len(data))
        self.assertEqual(info["partitions"][0]["offset"], 1048576)
        head = bytearray(data[:65536])
        head[512:520] = b"EFI PART"
        head[1024] = 1
        struct.pack_into("<QQ", head, 1056, 2048, 3000)
        struct.pack_into("<QIII", head, 584, 2, 1, 128, zlib.crc32(head[1024:1152]))
        info = disk_summary("raw", head, b"", len(data))
        self.assertEqual(info["scheme"], "GPT")
        self.assertEqual(info["partitions"][0]["end"], 3000)
        head[1024] = 2
        self.assertIn("warning", disk_summary("raw", head, b"", len(data)))


class MediaTest(unittest.TestCase):
    def test_abx_escaping_mutf_and_types(self):
        info, root = translate(abx())
        self.assertEqual(info, {"elements": 4, "redactions": 0})
        self.assertEqual(root[0].text, "西湖 & 西溪")
        self.assertEqual(root.find("./string[@name='server_ip']").text, "192.0.2.17")
        self.assertEqual(android_utf(bytes.fromhex("eda0bdedb880")), "😀")
        for typ, data, expected in [
            (3, b"\0\0", "r"), (4, b"\0\1\xef", "ef"), (5, b"\0\1a", "YQ=="),
            (6, struct.pack(">i", -1), "-1"), (7, struct.pack(">I", 255), "ff"),
            (8, struct.pack(">q", 2**42), str(2**42)), (9, struct.pack(">Q", 15), "f"),
            (10, struct.pack(">f", 1.25), "1.25"), (11, struct.pack(">d", 2.5), "2.5"),
            (12, b"", "true"), (13, b"", "false"),
        ]:
            sample = (b"ABX\0\x10\x32\xff\xff\0\1r" + bytes([typ*16+15]) +
                      b"\xff\xff\0\1x" + data + b"\x33\0\0\x11")
            self.assertEqual(translate(sample)[1].get("x"), expected)
        info, root = translate(abx().replace(b"site", b"token").replace(b"\0\4token", b"\0\5token"))
        self.assertEqual(root[0].text, "西湖 & 西溪")
        self.assertEqual(info["redactions"], 0)

    def test_abx_metrics_preserve_newlines(self):
        data = abx().replace(b"\0\4site", b"\0\x0btoken_count").replace(b" & ", b"\r\n ")
        info, root = translate(data)
        self.assertEqual(root[0].attrib["name"], "token_count")
        self.assertEqual(root[0].text, "西湖\r\n 西溪")
        self.assertEqual(info["redactions"], 0)

    def test_abx_errors(self):
        for bad in (b"ABX\1", abx()[:-4], abx() + b"bad", b"ABX\0\x10\x32\0\5",
                    abx().replace(b"\x33\0\1", b"\x33\0\0")):
            with self.assertRaises(Fault):
                translate(bad)

    def test_tiff_endian_and_gps(self):
        info = media_metadata(io.BytesIO(jpeg()))
        self.assertEqual(info["gps"], [30.25, 120.15])
        self.assertEqual(info["model"], "FD-CAM")
        raw = bytearray(exif()[6:])
        gps = int.from_bytes(raw[42:46], "little")
        raw[gps+10], raw[gps+34] = ord("S"), ord("W")
        data = bytes(raw)
        self.assertEqual(Tiff(data).metadata()["gps"], [-30.25, -120.15])
        with self.assertRaises(Fault):
            Tiff(data[:-4] + bytes(4)).metadata()
        self.assertEqual(Tiff(b"MM\0*\0\0\0\x08\0\0").metadata(), {})
        for bad in [b"MM\0*\xff\xff\xff\xff", b"II", b"\xff\xd8\xff\xe1\0\0"]:
            with self.assertRaises(Fault):
                media_metadata(io.BytesIO(bad))
