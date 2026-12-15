import io
import json
import struct
import unittest
from unittest.mock import patch

from forendock.native.pcap import Capture, Flow, MAX_BLOCK, analyze, text
from forendock.protocol import Fault
from scripts.gen_fixtures import captures, tcp_frame


class CommentTest(unittest.TestCase):
    def test_full_unicode_options(self):
        value = "  compass: 北\r\n"+"记"*512
        self.assertEqual(text(value.encode()), value)


def section(order, ts):
    def pack(fmt, *vals):
        return struct.pack(order + fmt, *vals)

    def block(kind, data):
        n = len(data) + 12
        return pack("II", kind, n) + data + pack("I", n)

    packet = tcp_frame(b"PING \r\n", 1)
    frame = packet + bytes(-len(packet) % 4)
    return (block(0x0a0d0d0a, pack("IHHq", 0x1a2b3c4d, 1, 0, -1))
            + block(1, pack("HHI", 1, 0, 0) + pack("HHB3x", 9, 1, 0x81)
                    + pack("HHq", 14, 8, -1) + bytes(4))
            + block(6, pack("IIIII", 0, 0, ts, len(packet), len(packet)) + frame)
            + block(3, pack("I", len(packet)) + frame))


class CaptureTests(unittest.TestCase):
    def test_segmented_http(self):
        for sample in captures():
            info = analyze(io.BytesIO(sample))
            self.assertEqual(info["packets"], 3)
            self.assertEqual(info["duration"], "2.75")
            self.assertEqual(info["http_messages"], 2)
            self.assertEqual(info["tcp_flows"][0]["http"][0],
                             {"method": "GET", "route": "/ledger", "host": "shop.example.test"})
            self.assertEqual(info["tcp_flows"][1]["http"], [{"status": 200}])
            self.assertEqual(info["end_utc"], "2024-01-01T00:00:02.750000000Z")
        self.assertEqual(info["os"], ["Fixture OS Build 24"])
        self.assertEqual(info["comments"], ["offline sample", "  镜像端口 17  ", "  二次核对\r\n西区  "])
        for entry in info["annotations"]:
            start = entry["offset"]
            self.assertEqual(sample[start:start+entry["bytes"]], entry["text"].encode())
        self.assertEqual((entry["section"], entry["interface"], entry["packet"]), (1, 0, 2))

    def test_repeated_comments_keep_original_offsets_and_budget(self):
        _, data = captures()
        info = analyze(io.BytesIO(data*5))
        self.assertEqual(len(info["comments"]), 15)
        self.assertEqual(info["annotations"][-1]["section"], 5)
        self.assertEqual(info["annotations"][-1]["packet"], 14)
        self.assertEqual(info["annotations"][-1]["offset"]-info["annotations"][3]["offset"], 4*len(data))
        with patch("forendock.native.pcap.MAX_ANNOTATIONS", 2):
            summary = analyze(io.BytesIO(data))
        self.assertEqual((summary["packets"], summary["omitted_annotations"]), (3, 2))
        self.assertEqual(summary["comments"], ["offline sample"])

    def test_multi_section_mixed_endian_and_binary_clock(self):
        info = analyze(io.BytesIO(section(">", 11) + section("<", 5)))
        self.assertEqual(info["duration"], "3")
        self.assertEqual(info["start_epoch"], "1.5")
        self.assertEqual(info["untimed"], 2)
        self.assertIsNone(info["last_epoch"])
        self.assertEqual(info["first_epoch"], "4.5")
        self.assertEqual(info["tcp_flows"][0]["plaintext_verb"], "PING")

    def test_big_endian_nano(self):
        header = struct.pack(">IHHIIII", 0xa1b23c4d, 2, 4, 0, 0, 65535, 1)
        for frac in (9, 3, 5):
            header += struct.pack(">IIII", 100, frac, 0, 0)
        info = analyze(io.BytesIO(header))
        self.assertEqual(info["duration"], "0.000000006")
        self.assertEqual((info["first_epoch"], info["last_epoch"]), ("100.000000009", "100.000000005"))
        self.assertEqual((info["first_offset"], info["last_offset"]), (24, 56))
        self.assertEqual(info["malformed"], 3)

    def test_out_of_order_duplicate_wrap_and_redaction(self):
        flow = Flow(3, 100)
        request = b"GET /item/12345?q=PRIVATE HTTP/1.1\r\nHost: test.local\r\nCookie: PRIVATE\r\n\r\n"
        flow.add(3, request[7:])
        flow.add(3, request[7:])
        flow.add(2**32-4, request[:7])
        info = flow.summarize(("a", 1, "b", 2))
        self.assertEqual(info["duplicate_sequences"], 1)
        self.assertEqual(info["http"][0]["route"], "/item/{…}")
        self.assertNotIn("PRIVATE", json.dumps(info))
        flow.add(1000, b"trailing")
        self.assertTrue(flow.summarize(("a", 1, "b", 2))["incomplete"])

    def test_bounds(self):
        classic, ng = captures()
        for bad in (b"bad", classic[:20], classic[:-1], ng[:-1], ng[:4] + bytes(4) + ng[8:],
                    ng[:-4]+bytes(4), ng[:4]+struct.pack("<I", MAX_BLOCK+4)+ng[8:]):
            with self.assertRaises(Fault):
                analyze(io.BytesIO(bad))
        cap = Capture()
        frame = bytearray(tcp_frame(b"DEMO", 1))
        frame[23] = 17
        cap.packet(1, frame[:12]+b"\x81\x00\0\0"+frame[12:], 0, 0)
        self.assertEqual(cap.counters["UDP"], 1)

    def test_partial_overlap_verification(self):
        flow = Flow(2, 100)
        flow.add(5, b"efghi", 2, 100)
        flow.add(1, b"abcdef", 3, 170)
        self.assertEqual(flow.contiguous(), (b"abcdefghi", False))
        self.assertEqual(flow.source_at(0), (3, 170))
        self.assertEqual(flow.source_at(6), (2, 100))
        flow.add(3, b"ded", 4, 290)
        self.assertTrue(flow.contiguous()[1])
        self.assertTrue(flow.conflict)
