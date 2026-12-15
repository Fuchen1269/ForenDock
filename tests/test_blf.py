"""Bounded binary log traversal and the same DBC/EDR evidence links as text logs."""
import io
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from forendock.analyzers import iov_can
from forendock.entities import AnalysisContext
from forendock.native import blf
from forendock.native.members import Member, publish
from forendock.protocol import BUDGET, Fault, encode
from forendock.service import Service
from forendock.workspace import digest, fingerprint
from scripts.fixture_blf import MATRIX, TRIGGER, container, record, recording, sample


def parse(data, check=lambda: None):
    parser = blf.Parser(io.BytesIO(data), len(data), check)
    return list(parser), parser.stats


def changed(data, offset, value, code="I"):
    raw = bytearray(data)
    struct.pack_into("<" + code, raw, offset, value)
    return bytes(raw)


class BinaryLogTests(unittest.TestCase):
    def test_mixed_containers_and_physical_addresses(self):
        raw = sample()
        records, stats = parse(raw)
        self.assertEqual(len(records), 13)
        self.assertEqual((stats["containers"], stats["zlib_containers"], stats["split_objects"]), (2, 1, 1))
        self.assertEqual(stats["objects"], stats["declared_objects"])
        self.assertEqual(stats["start_systemtime"], [2024, 1, 1, 1, 8, 0, 0, 0])
        self.assertEqual(records[0].offset, 144 + 32)
        self.assertEqual(records[4].fields["end_container_offset"], records[6].offset)
        self.assertEqual(records[4].fields["uncompressed_offset"], 4 * 48)
        self.assertEqual(records[6].fields["object_type"], 86)
        self.assertEqual(records[6].timestamp_ns, TRIGGER)
        self.assertEqual(records[6].fields["timestamp_ns"], str(TRIGGER))
        self.assertEqual(records[6].payload.hex(), "f401010000010000")
        for entry in records:
            self.assertEqual(raw[entry.offset:entry.offset + 4], b"LOBJ")
            if entry.fields["compressed"]:
                self.assertEqual(entry.offset, entry.fields["container_offset"])
            else:
                self.assertEqual(entry.offset, entry.fields["container_offset"] + 32 +
                                 entry.fields["uncompressed_offset"])

    def test_standalone_objects_and_exact_timestamp_units(self):
        ticks = (1 << 61) + 7
        body = (record(ticks, b"\xff\xee", ident=0x801abcde, unit=1, flags=1, dlc=2)
                + record(8, flags=0x80) + record(9, kind=65)
                + record(10, unit=2, version=2, kind=86))
        rows, stats = parse(recording(body, 4))
        self.assertEqual((len(rows), stats["remote_frames"], stats["unsupported_objects"]), (2, 1, 1))
        self.assertEqual((rows[0].offset, rows[0].timestamp_ns), (144, ticks * 10_000))
        self.assertEqual((rows[0].identifier, rows[0].channel, rows[0].payload), (0x1abcde, 2, b"\xff\xee"))
        self.assertEqual((rows[0].fields["extended"], rows[0].fields["direction"]), (True, "Tx"))
        self.assertEqual(rows[1].timestamp_ns, 10)

    def test_fragmented_across_every_header_and_payload_byte(self):
        raw = record(123, version=2, kind=86)
        packets = b"".join(container(bytes([byte]), 0 if i % 2 else 2) for i, byte in enumerate(raw))
        rows, stats = parse(recording(packets))
        self.assertEqual((len(rows), rows[0].timestamp_ns, rows[0].offset, stats["split_objects"]),
                         (1, 123, 144, 1))
        self.assertGreater(rows[0].fields["end_container_offset"], rows[0].offset)
        # The second object follows an odd-length object with zero padding, across a container boundary.
        unknown = struct.pack("<4sHHII", b"LOBJ", 16, 1, 17, 70) + b"a"
        rows, stats = parse(recording(container(unknown+b"\0") + container(b"\0\0"+raw, 2), 2))
        self.assertEqual((len(rows), stats["unsupported_objects"], rows[0].fields["uncompressed_offset"]),
                         (1, 1, 2))

    def test_invalid_headers_lengths_and_payloads_are_rejected(self):
        raw = recording(record(1))
        malformed = {
            "short": b"LOGG", "signature": b"BAD!" + raw[4:], "head": changed(raw, 4, 65537),
            "file_bytes": changed(raw, 16, len(raw)-1, "Q"), "padding": recording(bytes(5)),
            "object_magic": recording(b"BAD!" + record(1)[4:]), "header": changed(raw, 148, 100, "H"),
            "version": changed(raw, 150, 5, "H"), "size": changed(raw, 152, 2**31),
            "past_end": recording(record(1)[:-1]), "short_can": recording(changed(record(1)[:-4], 8, 44)),
            "units": recording(record(1, unit=3)), "dlc": recording(record(1, dlc=9)),
            "id": recording(record(1, ident=0x800)), "extended": recording(record(1, ident=0xa0000000)),
            "nested": recording(container(container(record(1)), 2)),
            "partial_header": recording(container(record(1)[:3])),
            "partial_payload": recording(container(record(1)[:-1], 2)),
            "unknown_compression": recording(container(record(1), 3)),
            "uncompressed_length": recording(changed(container(record(1)), 24, 49)),
            "oversized": recording(changed(container(record(1), 2), 24, blf.MAX_CONTAINER + 1)),
        }
        for case, data in malformed.items():
            with self.subTest(case=case), self.assertRaisesRegex(Fault, "BLF"):
                parse(data)
        with self.assertRaises(Fault):
            blf.Parser(io.BytesIO(), blf.MAX_FILE + 1, lambda: None)

    def test_zlib_truncation_trailing_stream_expansion_and_aggregate_limits(self):
        compressed = container(record(1), 2)
        length = struct.unpack_from("<I", compressed, 8)[0]
        for data in (changed(compressed, 24, 4), changed(compressed, 24, 49),
                     changed(compressed, 32, 0), changed(compressed[:length-2], 8, length-2),
                     changed(compressed[:length]+compressed[32:length], 8, 2*length-32)):
            with self.subTest(length=len(data)), self.assertRaisesRegex(Fault, "BLF"):
                parse(recording(data))
        with self.assertRaisesRegex(Fault, "膨胀比"):
            parse(recording(container(bytes(128 * 1024), 2)))
        for field, value in (("MAX_CONTAINERS", 1), ("MAX_EXPANDED", 639), ("MAX_OBJECTS", 12)):
            with patch.object(blf, field, value), self.assertRaisesRegex(Fault, "BLF"):
                parse(sample())

    def test_cancel_inside_one_long_container(self):
        calls = 0

        def check():
            nonlocal calls
            calls += 1
            if calls == 3:
                raise InterruptedError
        with self.assertRaises(InterruptedError):
            parse(recording(container(record(1) * 1000)), check)


class BinaryLogPipeline(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.s = Service(folder.name)
        self.addCleanup(self.s.close)
        self.log = self.s.ws.imports / "Trace.BLF"
        self.dbc = self.s.ws.imports / "trace.dbc"

    def submit(self, path):
        result = self.s.engine.submit(path, wait=True)
        self.assertEqual(result["data"]["state"], "SUCCEEDED", result)
        return result["data"]

    def facts(self, kind):
        cursor, rows = 0, []
        while cursor is not None:
            page = self.s.call("analysis.search", {"kind": kind, "cursor": cursor})["data"]
            self.assertLessEqual(len(encode(page)), BUDGET)
            rows.extend(page["items"])
            cursor = page["next"]
        return rows

    def test_late_matrix_edr_lineage_exact_window_and_cache(self):
        self.log.write_bytes(sample())
        self.dbc.write_bytes(MATRIX)
        stamps = {p: (digest(p), fingerprint(p.stat())) for p in (self.log, self.dbc)}
        # A file merely present in the evidence folder is not a registered companion.
        self.assertEqual(self.submit(self.log)["warnings"], 0)
        self.assertEqual(self.facts("can_pending")[0]["data"]["frames"], 13)
        raw = self.facts("blf_frame")
        self.assertEqual(len(raw), 13)
        self.assertEqual(raw[6]["data"]["payload_hex"], "f401010000010000")
        job = self.submit(self.dbc)
        self.assertEqual((job["warnings"], job["dependencies"], job["related"]), (0, 1, 1))
        self.assertFalse(self.facts("can_pending") or self.facts("blf_frame"))
        summary = self.facts("can_summary")[0]
        info = summary["data"]
        self.assertEqual((info["frames"], info["window_frames"], info["trigger"]), (13, 11, "6.123456789"))
        self.assertEqual((info["start"], info["end"]), ("0.000000000", "11.123456790"))
        rows = self.facts("edr")
        self.assertTrue(all("line" not in row and "line" not in row["data"] for row in rows))
        self.assertEqual([r["data"]["frame"] for r in rows], list(range(2, 13)))
        self.assertEqual([r["data"]["relative_seconds"] for r in rows],
                         [f"{i}.000000000" for i in range(-5, 6)])
        self.assertEqual(rows[0]["data"]["signals"], {"Speed": "72.00", "Brake": "0",
                                                     "Steering": "-7.5", "Impact": "0"})
        self.assertEqual(rows[5]["data"]["signals"]["Impact"], "1")
        self.assertEqual(rows[5]["data"]["units"]["Speed"], "km/h")
        clue = self.s.call("clue.add", {"uri": summary["uri"], "entity": rows[5]["id"],
                                        "text": "碰撞时刻"})["data"]
        self.assertEqual(clue["location"], {"offset": rows[5]["offset"]})
        output = self.s.ws.resolve(info["derived"])
        proof = json.loads(Path(str(output)+".provenance.json").read_bytes())
        self.assertEqual(proof["source"], summary["uri"])
        self.assertEqual(proof["source_sha256"], stamps[self.log][0])
        self.assertEqual(proof["sha256"], digest(output))
        self.assertEqual(proof["details"], {"matrix": info["matrix"], "matrix_sha256": stamps[self.dbc][0],
                                            "format": "BLF", "clock": "relative_ns"})
        trace = [json.loads(line) for line in output.read_bytes().splitlines()]
        self.assertEqual(len(trace), 13)
        self.assertEqual(trace[6]["timestamp_ns"], str(TRIGGER))
        self.assertEqual(trace[-1]["time"], "11.123456790")
        self.assertEqual(self.submit(self.log)["cached"], 1)
        self.assertEqual(stamps, {p: (digest(p), fingerprint(p.stat())) for p in stamps})
        self.dbc.write_bytes(MATRIX.replace(b"(0.01,0)", b"(0.02,0)"))
        self.assertEqual(self.submit(self.dbc)["related"], 1)
        self.assertEqual(self.facts("edr")[0]["data"]["signals"]["Speed"], "144.00")
        with self.assertRaises(Fault):
            self.s.ws.resolve(info["derived"])

    def test_dense_zlib_window_uses_frame_number_not_container_address(self):
        frames = b"".join(record(i * 50_000_000, bytes(5) + bytes([int(i == 100)])) for i in range(201))
        self.log.write_bytes(recording(container(frames, 2), 201))
        self.dbc.write_bytes(MATRIX)
        self.assertEqual(self.submit(self.s.ws.imports)["warnings"], 0)
        rows = self.facts("edr")
        self.assertEqual({r["offset"] for r in rows}, {144})
        self.assertEqual(rows[0]["data"]["window_frames"], 201)
        self.assertEqual([rows[0]["data"]["frame"], rows[-1]["data"]["frame"]], [1, 201])
        self.assertIn(101, {r["data"]["frame"] for r in rows})
        self.assertTrue(100 <= len(rows) <= 120)

    def test_markdown_resolves_exact_bound_frame_even_when_offsets_match(self):
        self.log.write_bytes(sample())
        self.dbc.write_bytes(MATRIX)
        self.assertEqual(self.submit(self.s.ws.imports)["warnings"], 0)
        self.s.questions.ingest("Q1 [车联网] 碰撞时帧号\nQ2 [车联网] 碰撞后一秒帧号\nQ3 [车联网] 分段帧号")
        rows = self.facts("edr")
        first, second, split = rows[5], rows[6], rows[3]
        self.assertEqual(first["offset"], second["offset"])
        self.assertNotEqual(first["data"]["uncompressed_offset"], second["data"]["uncompressed_offset"])
        for i, row in enumerate((first, second, split), 1):
            answer = self.s.call("answer.submit", {"qid": f"Q{i}", "uri": row["uri"], "command": "复核帧号",
                                                   "value": str(row["data"]["frame"]), "entity": row["id"]})["data"]
            self.assertLessEqual(len(encode(answer)), BUDGET)
            self.assertEqual(answer["location"], {"offset": row["offset"]})
            self.assertEqual(answer["entity"], row["id"])
        report = Path(self.s.reports.export("md")["artifact_path"]).read_text()
        self.assertEqual(report.count("BLF 帧位置"), 3)
        cursor, parts = 0, []
        while cursor is not None:
            page = self.s.call("report.preview", {"cursor": cursor})["data"]
            self.assertLessEqual(len(encode(page)), BUDGET)
            parts.append(page["text"])
            cursor = page["next"]
        self.assertEqual("".join(parts), report)
        for row in (first, second, split):
            data = row["data"]
            line, = (s for s in report.splitlines() if f"帧号 {data['frame']} ·" in s)
            self.assertIn(f"相对时间 {data['timestamp_ns']} ns", line)
            self.assertIn(f"文件偏移 {row['offset']} B", line)
            self.assertIn(f"容器起点 {data['container_offset']} B", line)
            self.assertIn(f"容器内展开偏移 {data['uncompressed_offset']} B", line)
            if data["compressed"]:
                self.assertIn("zlib", line)
            else:
                self.assertIn(f"末段容器起点 {data['end_container_offset']} B", line)
        answers = Path(self.s.reports.export("json")["artifact_path"]).read_bytes()
        self.assertEqual(json.loads(answers), {"Q1": "7", "Q2": "8", "Q3": "5"})

    def test_raw_standalone_frame_without_matrix_needs_no_container_location(self):
        self.log.write_bytes(recording(record(3, unit=1)))
        self.submit(self.log)
        self.s.questions.ingest("Q1 [车联网] 记录相对时刻")
        row, = self.facts("blf_frame")
        answer = self.s.questions.submit("Q1", "30000", row["uri"], "复核时刻", entity=row["id"])["data"]
        self.assertNotIn("related", answer)
        report = Path(self.s.reports.export("md")["artifact_path"]).read_text()
        self.assertIn("帧号 1 · 相对时间 30000 ns · 文件偏移 144 B", report)
        self.assertNotIn("容器起点", report)

    def test_derived_members_choose_only_matrix_in_same_logical_directory(self):
        ws = self.s.ws
        evidence = ws.imports / "container.raw"
        evidence.write_bytes(sample() + MATRIX)
        source = ws.register(evidence)
        items = [Member("group/trace.blf", sample(), {}), Member("group/trace.dbc", MATRIX, {}),
                 Member("other/trace.dbc", MATRIX.replace(b"0.01", b"0.02"), {})]
        children = publish(ws, source, "fixture", items, lambda: None)
        self.assertNotEqual(ws.resolve(children[0]["uri"]).parent, ws.resolve(children[1]["uri"]).parent)
        results = list(self.s.engine._parse_members(children, lambda: None))
        self.assertEqual(results, [(False, False)] * len(items))
        summary = self.facts("can_summary")[0]
        self.assertEqual(summary["uri"], children[0]["uri"])
        self.assertEqual(summary["data"]["matrix"], children[1]["uri"])
        self.assertEqual(self.facts("edr")[0]["data"]["signals"]["Speed"], "72.00")
        self.assertEqual(ws.node(summary["data"]["derived"])["source"], children[0]["uri"])

    def test_short_frames_remain_in_timeline_and_remote_padding_is_not_a_trigger(self):
        packets = record(10, dlc=1) + record(11, bytes(5) + b"\x01", flags=0x80) + record(12)
        self.log.write_bytes(recording(container(packets), 3))
        self.dbc.write_bytes(MATRIX)
        self.assertEqual(self.submit(self.s.ws.imports)["warnings"], 0)
        info = self.facts("can_summary")[0]["data"]
        self.assertEqual((info["frames"], info["remote_frames"], info["invalid"]), (2, 1, 1))
        self.assertIsNone(info["trigger"])
        self.assertEqual(self.facts("can_frame")[0]["data"]["frame"], 3)
        trace = self.s.ws.resolve(info["derived"]).read_text().splitlines()
        self.assertEqual(json.loads(trace[0])["review"], ["short_payload"])

    def test_invalid_input_cannot_publish_partial_trace(self):
        self.log.write_bytes(recording(container(record(1) + record(2)[:-1], 2), 2))
        self.dbc.write_bytes(MATRIX)
        self.assertEqual(self.submit(self.s.ws.imports)["warnings"], 1)
        self.assertIn("BLF", self.facts("warning")[0]["data"]["message"])
        self.assertFalse(self.facts("can_summary"))
        self.assertFalse(self.s.ws.nodes(area="derived")["data"]["items"])
        self.assertFalse(any(p.is_file() for p in self.s.ws.derived.rglob("*")))

    def test_matrix_and_log_hash_must_match_before_publish(self):
        self.log.write_bytes(sample())
        self.dbc.write_bytes(MATRIX)
        ws = self.s.ws
        log, dbc = ws.register(self.log), ws.register(self.dbc)
        for target in ("log", "dbc"):
            source = dict(log, sha256="0" * 64) if target == "log" else log
            matrix = dict(dbc, sha256="0" * 64) if target == "dbc" else dbc
            ctx = AnalysisContext(ws, source, [matrix], lambda: None)
            with self.subTest(target=target), self.assertRaisesRegex(Fault, "SHA-256"):
                iov_can.decode_log(ctx, binary=True)
        self.assertFalse(ws.nodes(area="derived")["data"]["items"])
