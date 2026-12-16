"""Synthetic NSKeyedArchiver graphs. All references are physical $objects slot numbers."""
import plistlib
import unittest

from forendock.mobile.formats import inspect_plist
from forendock.protocol import Fault, encode
from tests.device_cases import DeviceCase


UID = plistlib.UID


def archive(*slots, version=100000, top=None, fmt=plistlib.FMT_BINARY):
    document = {"$archiver": "NSKeyedArchiver", "$version": version,
                "$top": {"root": UID(1)} if top is None else top, "$objects": ["$null", *slots]}
    return plistlib.dumps(document, fmt=fmt, sort_keys=False)


def paths(result):
    return {tuple(node["key_path"]): node for node in result["nodes"]}


class KeyedArchiveTests(unittest.TestCase):
    def test_dictionary_slots_and_primitive_payloads(self):
        raw = archive(
            {"$class": UID(2), "NS.keys": [UID(3), UID(4)], "NS.objects": [UID(5), UID(6)]},
            {"$classname": "NSDictionary", "$classes": ["NSDictionary", "NSObject"]},
            "原始键", "日期", {"NS.bytes": b"\x00\xff", "NS.string": "文本"}, {"NS.time": 42.125},
        )
        parsed = inspect_plist(raw)
        self.assertEqual(parsed["document"], plistlib.loads(raw))
        graph, index = parsed["archive"], paths(parsed)
        self.assertTrue(graph["complete"])
        self.assertEqual((graph["version"], graph["object_count"]), (100000, 7))
        self.assertEqual(index["$top", "root"]["target_path"], ["$objects", 1])
        self.assertEqual(index["$objects", 1]["classname"], "NSDictionary")
        self.assertEqual(index["$objects", 1]["class_path"], ["$objects", 2])
        self.assertEqual(index["$objects", 1, "$class"]["target_path"], ["$objects", 2])
        self.assertEqual(index["$objects", 2, "$classname"]["value"], "NSDictionary")
        self.assertEqual(index["$objects", 1, "NS.keys", 0]["target_path"], ["$objects", 3])
        self.assertEqual(index["$objects", 1, "NS.objects", 1]["target_path"], ["$objects", 6])
        self.assertEqual(index["$objects", 5, "NS.bytes"]["value"], "00ff")
        self.assertEqual(index["$objects", 5, "NS.string"]["value"], "文本")
        self.assertEqual(index["$objects", 6, "NS.time"]["value"], 42.125)
        encode([graph, parsed["nodes"]])

    def test_cycle_dangling_reference_and_unreachable_slot(self):
        raw = archive({"next": UID(2), "after": UID(3)}, {"back": UID(1), "bad": UID(9)}, "邻项", UID(4))
        result = inspect_plist(raw)
        graph, index = result["archive"], paths(result)
        self.assertFalse(graph["complete"])
        self.assertEqual([(u["code"], u["key_path"]) for u in graph["unknowns"]], [
            ("cycle", ["$objects", 2, "back"]),
            ("uid_out_of_bounds", ["$objects", 2, "bad"]),
            ("cycle", ["$objects", 4]),
        ])
        self.assertEqual(index["$objects", 2, "back"]["target_path"], ["$objects", 1])
        self.assertNotIn("target_path", index["$objects", 2, "bad"])
        self.assertEqual(index["$objects", 2, "bad"]["value"], 9)
        self.assertEqual(index["$objects", 1, "after"]["target_path"], ["$objects", 3])

    def test_unknown_version_and_uninterpreted_class(self):
        result = inspect_plist(archive({"$class": UID(2), "NS.keys": [UID(3)], "NS.objects": []},
                                       {"$classname": "教学.自定义类"}, "保留", version=100001))
        self.assertEqual(result["archive"]["version"], 100001)
        self.assertEqual({u["code"] for u in result["archive"]["unknowns"]},
                         {"unknown_version", "unknown_class", "container_mismatch"})
        self.assertEqual(paths(result)["$objects", 1]["classname"], "教学.自定义类")
        self.assertEqual(paths(result)["$objects", 3]["value"], "保留")

    def test_shared_slot_is_not_a_cycle_or_recursive_copy(self):
        raw = archive(*([[UID(i+1), UID(i+1)] for i in range(1, 12)] + ["同一目标"]))
        result = inspect_plist(raw, max_archive_nodes=37)
        self.assertTrue(result["archive"]["complete"])
        self.assertEqual(result["archive"]["node_count"], 37)
        self.assertEqual(paths(result)["$objects", 11, 1]["target_path"], ["$objects", 12])

    def test_graph_limits_preserve_physical_paths_and_report_stop(self):
        raw = archive(UID(2), UID(3), UID(4), "末项")
        for limit, code in (("max_archive_depth", "depth_limit"), ("max_archive_nodes", "node_limit")):
            with self.subTest(limit=limit):
                result = inspect_plist(raw, **{limit: 2})
                issue, = result["archive"]["unknowns"]
                self.assertEqual(issue["code"], code)
                self.assertIn("预算", issue["reason"])
                self.assertEqual(issue["key_path"], ["$objects", 2 if code == "depth_limit" else 1])
                self.assertEqual(paths(result)["$objects", 4]["value"], "末项")
                with self.assertRaises(Fault):
                    inspect_plist(raw, **{limit: 0})

    def test_xml_reference_and_malformed_descriptor(self):
        raw = archive({"$class": {"CF$UID": 2}, "ref": {"CF$UID": -1}}, {"$classes": ["保留"]},
                      top={"root": {"CF$UID": 1}}, fmt=plistlib.FMT_XML)
        result = inspect_plist(raw)
        index = paths(result)
        self.assertEqual(index["$top", "root"]["target_path"], ["$objects", 1])
        self.assertEqual(index["$top", "root", "CF$UID"]["value"], 1)
        self.assertEqual({u["code"] for u in result["archive"]["unknowns"]}, {"invalid_class", "invalid_uid"})
        self.assertNotIn("target_path", index["$objects", 1, "ref"])
        ordinary = inspect_plist(archive({"CF$UID": 5}))
        self.assertNotIn("target_path", paths(ordinary)["$objects", 1])
        self.assertEqual(paths(ordinary)["$objects", 1, "CF$UID"]["value"], 5)

    def test_truncation_physical_node_limit_and_invalid_header(self):
        raw = archive("最小对象")
        self.assertTrue(inspect_plist(raw)["archive"]["complete"])
        for cut in (8, len(raw)-1):
            with self.subTest(cut=cut), self.assertRaises(Fault):
                inspect_plist(raw[:cut])
        with self.assertRaises(Fault):
            inspect_plist(raw, max_nodes=3)
        malformed = inspect_plist(plistlib.dumps({"$archiver": "NSKeyedArchiver", "$objects": {}}))
        self.assertEqual({u["code"] for u in malformed["archive"]["unknowns"]},
                         {"unknown_version", "invalid_top", "invalid_objects"})
        ordinary = inspect_plist(plistlib.dumps({"$top": {"root": 1}, "$objects": ["$null"]}))
        self.assertNotIn("archive", ordinary)

    def test_unknown_plist_versions_and_xml_truncation(self):
        for raw in (b"bplist01" + archive("原值")[8:], b'<plist version="2.0"><dict/></plist>'):
            with self.subTest(raw=raw[:8]), self.assertRaisesRegex(Fault, "未知.*plist 版本"):
                inspect_plist(raw)
        xml = plistlib.dumps({"$archiver": "NSKeyedArchiver", "$objects": ["$null"]})
        for raw in (xml[:-10], b"bplist0"):
            with self.subTest(raw=raw[:8]), self.assertRaises(Fault):
                inspect_plist(raw)


class KeyedArchiveActivityTests(DeviceCase):
    def test_graph_diagnostics_and_missing_header_fields_survive_dispatch(self):
        doc = {"$archiver": "NSKeyedArchiver", "$top": {"root": UID(1)},
               "$objects": ["$null", {"$class": UID(2), "loop": UID(1), "bad": UID(5)},
                            {"$classname": "课堂.自定义"}]}
        self.file("deviceD/ios/Library/Preferences/graph.plist", plistlib.dumps(doc, fmt=plistlib.FMT_BINARY))
        self.submit()
        events = {tuple(row["locator"]["key_path"]): row for row in self.events("preference")}
        summary = self.record(events[()])["fields"]["archive"]
        self.assertEqual((summary["archiver"], summary["unknown_count"]), ("NSKeyedArchiver", 4))
        self.assertFalse(summary["complete"])
        self.assertEqual(self.record(events["$objects", 1])["fields"]["classname"], "课堂.自定义")
        relation, = self.details(events["$top", "root"], "relations")
        self.assertEqual(relation["target"]["obs_id"], events["$objects", 1]["obs_id"])
        for key, code in (((), "unknown_version"), (("$objects", 1, "loop"), "cycle"),
                          (("$objects", 1, "bad"), "uid_out_of_bounds"),
                          (("$objects", 2, "$classname"), "unknown_class")):
            with self.subTest(key=key):
                self.assertEqual(events[key]["status"], "partial")
                issue, = self.details(events[key], "unknowns")
                self.assertEqual((issue["code"], issue["key_path"]), (code, list(key) or ["$version"]))
                self.assertTrue(issue["reason"])
        self.assertFalse(self.details(events["$objects", 1, "bad"], "relations"))
