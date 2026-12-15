"""All input artifacts here are constructed in memory."""
import datetime
import io
import plistlib
import struct
import unittest
import zipfile

from forendock.mobile.formats import (decode_protobuf_wire, inspect_plist, parse_delimited,
                                        parse_json_stream, parse_static_html, parse_xlsx, safe_xml)
from forendock.protocol import Fault, encode


class ShortStream(io.BytesIO):
    def read(self, size=-1):
        assert 0 < size <= 65536
        return super().read(min(7, size))


def workbook(target="worksheets/sheet1.xml", *, extra=None, prefix="", index="0"):
    members = {
        "xl/workbook.xml": prefix + """<workbook xmlns="urn:test" xmlns:r="urn:relationship">
            <sheets><sheet name="Sheet1" sheetId="20" r:id="rId3"/></sheets></workbook>""",
        "xl/_rels/workbook.xml.rels": f"""<Relationships xmlns="urn:rels">
            <Relationship Id="rId3" Type="urn:test/worksheet" Target="{target}"/>
            <Relationship Id="rId4" Type="urn:test/sharedStrings" Target="/xl/values.xml"/>
            <Relationship Id="rId5" TargetMode="External" Target="https://example.invalid"/>
            </Relationships>""",
        "xl/values.xml": """<sst xmlns="urn:test"><si><r><t>se</t></r><r><t>cret</t></r>
            <rPh><t>se-cret</t></rPh></si></sst>""",
        "xl/worksheets/sheet1.xml": f"""<worksheet xmlns="urn:test">
            <sheetData><row r="1"><c r="C1" t="s"><v>{index}</v></c></row>
            <row r="12">
              <c r="C12"><v>1.23456E+18</v></c>
              <c r="D12"><v>1234567890123456</v></c>
              <c r="E12" t="inlineStr"><is><t>001234567890123456</t></is></c>
              <c r="F12"><f>1+1</f><v>99</v></c>
              <c r="G12"><f>3+3</f></c>
              <c t="b"><v>1</v></c>
            </row></sheetData>
            <mergeCells><mergeCell ref="C1:F1"/></mergeCells></worksheet>""",
    }
    if extra:
        members.update(extra)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, body in members.items():
            archive.writestr(zipfile.ZipInfo(path, date_time=(2020, 1, 1, 0, 0, 0)), body,
                             compress_type=zipfile.ZIP_DEFLATED)
    return output.getvalue()


class MobileFormatsTests(unittest.TestCase):
    def test_delimited_encodings_multiline_duplicate_and_extra_columns(self):
        for delimiter, encoding in ((";", "utf-8-sig"), (",", "gb18030"), ("\t", "utf-8")):
            with self.subTest(encoding=encoding):
                lines = [['"id,;"', "token", "token", "密码"],
                         ["00012345678901234567890", '" x""a\r\n密码 "', "0007", "原值", "更多"],
                         ["002", "单行"]]
                data = "\r\n".join(delimiter.join(line) for line in lines)
                result = parse_delimited(ShortStream(data.encode(encoding)))
                self.assertEqual(result["encoding"], encoding)
                self.assertEqual(result["delimiter"], delimiter)
                self.assertEqual(result["duplicate_headers"], ["token"])
                first, second = result["rows"]
                self.assertEqual(first["fields"], {"id,;": "00012345678901234567890",
                                                    "token": ' x"a\r\n密码 ', "密码": "原值"})
                self.assertEqual(first["extra_fields"], {"3": "0007", "5": "更多"})
                self.assertEqual([first["logical_row"], first["start_line"], first["end_line"]], [2, 2, 3])
                self.assertEqual([second["logical_row"], second["start_line"], second["end_line"]], [3, 4, 4])
                self.assertEqual(second["values"], ["002", "单行"])

    def test_delimited_refuses_partial_and_malformed_records(self):
        for data, kwargs in ((b'a,b\n1,"truncated', {}), (b"a,b\n1,2\n3,4", {"max_rows": 1}),
                             (b"a,b", {"max_bytes": 2}), (b"a|b", {"delimiter": "|"}),
                             (b"a\n\xff", {}), (b"", {})):
            with self.subTest(data=data), self.assertRaises(Fault):
                parse_delimited(ShortStream(data), **kwargs)

    def test_json_and_json_lines(self):
        source = b'[\n{"id":1234567890123456789,"a/b":{"~key":[1.2300, true]}},\n{}]'
        parsed = parse_json_stream(ShortStream(source))
        self.assertEqual(parsed["document"][0]["id"], "1234567890123456789")
        self.assertEqual(parsed["document"][0]["a/b"]["~key"], ["1.2300", True])
        self.assertEqual([r["json_pointer"] for r in parsed["records"]], ["/0", "/1"])
        self.assertIn("/0/a~1b/~0key/0", parsed["records"][0]["pointers"])
        lines = b'\xef\xbb\xbf\r\n{"auth":"secret"}\r\n\r\n{"token":"00008"}\n'
        parsed = parse_json_stream(ShortStream(lines))
        self.assertEqual(parsed["format"], "jsonl")
        self.assertEqual([r["line"] for r in parsed["records"]], [2, 4])
        self.assertEqual(parsed["document"], [{"auth": "secret"}, {"token": "00008"}])
        self.assertEqual(parsed["records"][1]["json_pointer"], "")

    def test_json_limits_and_invalid_numbers(self):
        for data, kwargs in ((b'{"token":1,"token":2}', {}), (b"NaN", {}), (b'{"a":1}\n{', {}),
                             (b"["*65 + b"]"*65, {}), (b"{}\n{}", {"max_records": 1}),
                             (b"[1,2]", {"max_records": 1}), (b"[]", {"max_bytes": 1}),
                             (b'"\\ud800"', {})):
            with self.subTest(data=data), self.assertRaises(Fault):
                parse_json_stream(ShortStream(data), **kwargs)

    def test_xlsx_sparse_references_never_evaluate_or_reconstruct(self):
        sheet, = parse_xlsx(ShortStream(workbook()))["sheets"]
        self.assertEqual(sheet["name"], "Sheet1")
        self.assertEqual(sheet["merged_cells"], ["C1:F1"])
        top, sparse = sheet["rows"]
        self.assertEqual(top["cells"][0]["raw"], "0")
        self.assertEqual(top["cells"][0]["display"], "secret")
        self.assertEqual(sparse["row"], 12)
        c, d, e, f, g, h = sparse["cells"]
        self.assertEqual(c["coordinate"], "Sheet1!C12")
        self.assertEqual(c["display"], "1.23456E+18")
        self.assertTrue(c["precision_loss"])
        self.assertTrue(d["precision_loss"])
        self.assertFalse(e["precision_loss"])
        self.assertEqual(e["display"], "001234567890123456")
        self.assertEqual((f["formula"], f["cached"], f["display"]), ("1+1", "99", "99"))
        self.assertIsNone(g["cached"])
        self.assertEqual((h["column"], h["raw"], h["display"]), ("H", "1", "TRUE"))

    def test_xlsx_preflight_and_xml_bounds(self):
        encrypted = bytearray(workbook())
        encrypted[6] |= 1
        local_only = bytes(encrypted)
        encrypted[encrypted.index(b"PK\x01\x02")+8] |= 1
        for data in (b"not zip", workbook()[:-8], local_only, bytes(encrypted), workbook("../bad"),
                     workbook("https://example.invalid/test"), workbook(extra={"../bad.xml": "a"}),
                     workbook(extra={"xl/media/photo": b"a"*100000}), workbook(index="-1"),
                     workbook(prefix='<!DOCTYPE x [<!ENTITY y "x">]>')):
            with self.subTest(length=len(data)), self.assertRaises(Fault):
                parse_xlsx(io.BytesIO(data))
        with self.assertRaises(Fault):
            parse_xlsx(workbook(), max_rows=1)
        with self.assertRaises(Fault):
            parse_xlsx(workbook(), max_bytes=100)

    def test_xml_depth_and_doctype_fail_before_entity_expansion(self):
        self.assertEqual(safe_xml(b'<root name="token">ok</root>').get("name"), "token")
        for data in (b"<x>"*65 + b"</x>"*65, b"<x>", b"<!DOCTYPE x><x/>",
                     '<!DOCTYPE r [<!ENTITY x "no">]><r>&x;</r>'.encode("utf-16")):
            with self.assertRaises(Fault):
                safe_xml(data)

    def test_html_static_text_rows_and_block_attachments(self):
        body = """<style>.message{display: none}</style>
        <script>bad();document.write('<table></table>')</script>
        <table><tr><th>token</th><th>text</th></tr>
        <tr><td>009</td><td><a href="files/t.txt"> A &amp; B </a></td></tr></table>
        <article class="message default" data-id="005"><span>正文</span><br>
        <div class="card"><img src="images/1.jpg"><a href="https://example.invalid">Title</a></div>
        </article><a href="//example.invalid"></a><img src="data:ignored">"""
        parsed = parse_static_html(ShortStream(body.encode()))
        self.assertNotIn(b"bad()", encode(parsed))
        table, = parsed["tables"]
        row, = table["rows"]
        self.assertEqual([table["table_index"], row["row_index"]], [1, 2])
        self.assertEqual(row["fields"], {"token": "009", "text": " A & B "})
        self.assertEqual(row["relative_links"], ["files/t.txt"])
        message, card = parsed["blocks"]
        self.assertEqual((message["kind"], message["attrs"]["data-id"]), ("message", "005"))
        self.assertEqual((card["kind"], card["text"], card["block_index"]), ("card", "Title", 2))
        self.assertEqual(parsed["relative_links"], ["files/t.txt", "images/1.jpg"])
        self.assertEqual(card["relative_links"], ["images/1.jpg"])

    def test_html_bounds(self):
        for data, kwargs in ((b"<div>"*65, {}), (b'<div class="card"></div>'*2, {"max_records": 1}),
                             (b"<div>", {"max_bytes": 4}), (b"<div><script>hidden", {}),
                             (b'<div class="card" id="1" id="2">', {})):
            with self.assertRaises(Fault):
                parse_static_html(data, **kwargs)

    def test_html_optional_table_end_tags(self):
        body = (b'<table><thead><tr><td>id<td>session</thead>'
                b'<tr><td class="message">001<td class="message">A</table>')
        parsed = parse_static_html(body)
        self.assertEqual([b["text"] for b in parsed["blocks"]], ["001", "A"])
        self.assertEqual(parsed["tables"][0]["rows"][0]["fields"], {"id": "001", "session": "A"})
        nested = parse_static_html(b'<div class="message">x<div class="card">y')
        self.assertEqual([b["text"] for b in nested["blocks"]], ["xy", "y"])

    def test_wire_types_and_absolute_nested_ranges(self):
        data = (b"\x08\x96\x01\x11" + struct.pack("<Q", 2**60+1)
                + b"\x1a\x05hello\x22\x02\x08\x03\x2d" + struct.pack("<I", 0xAABBCCDD))
        result = decode_protobuf_wire(data)
        self.assertEqual(result["field_count"], 6)
        a, b, c, d, e = result["fields"]
        self.assertEqual([a["field_number"], a["wire_type"], a["value"], a["byte_range"]], [1, 0, 150, [0, 3]])
        self.assertEqual(b["value"], 2**60+1)
        self.assertEqual(c["text_preview"], "hello")
        self.assertEqual(c["value"], b"hello".hex())
        self.assertEqual(d["nested"][0]["byte_range"], [21, 23])
        self.assertEqual(e["value"], 0xAABBCCDD)
        self.assertTrue(all("name" not in field for field in result["fields"]))
        self.assertEqual(decode_protobuf_wire(b"\x0a\x05hello", max_fields=1)["field_count"], 1)

    def test_wire_bounds(self):
        for data in (b"\x00", b"\x0b", b"\x80", b"\x08", b"\x08"+b"\xff"*9+b"\x02",
                     b"\x09\x01", b"\x12\xff\x01z", b"\x15ab"):
            with self.subTest(data=data), self.assertRaises(Fault):
                decode_protobuf_wire(data)
        for kwargs in ({"max_fields": 1}, {"max_depth": 1}):
            with self.assertRaises(Fault):
                decode_protobuf_wire(b"\x12\x02\x08\x01", **kwargs)

    def test_plist_typed_nodes_and_dictionary_paths(self):
        doc = {"token": [True, 1, "true", False], "date": datetime.datetime(2024, 1, 2), "data": b"\x00"}
        for fmt in (plistlib.FMT_XML, plistlib.FMT_BINARY):
            result = inspect_plist(plistlib.dumps(doc, fmt=fmt))
            self.assertEqual(result["document"], doc)
            self.assertEqual(result["counts"]["bool"], 2)
            self.assertEqual(result["counts"]["int"], 1)
            self.assertEqual(result["counts"]["str"], 1)
            values = {tuple(n["key_path"]): n for n in result["nodes"]}
            self.assertEqual([values[("token", i)]["type"] for i in range(4)], ["bool", "int", "str", "bool"])
            self.assertEqual(values[("data",)]["value"], "00")
            encode(result["nodes"])
        uid = inspect_plist(plistlib.dumps({"file": plistlib.UID(7)}, fmt=plistlib.FMT_BINARY))
        self.assertEqual(uid["nodes"][-1], {"type": "uid", "value": 7, "key_path": ["file"]})

    def test_plist_invalid_structure_and_node_limits(self):
        for fmt in (plistlib.FMT_XML, plistlib.FMT_BINARY):
            raw = plistlib.dumps([True, 1, "true"], fmt=fmt)
            with self.assertRaises(Fault):
                inspect_plist(raw, max_nodes=3)
        bad = bytearray(plistlib.dumps(["x"], fmt=plistlib.FMT_BINARY))
        bad[-24:-16] = b"\xff"*8
        for data in (bytes(bad), b"bplist00", b"not a plist", b"<!DOCTYPE plist><plist><dict/></plist>",
                     b"<plist><data>???</data></plist>", b"<plist><date>bad</date></plist>",
                     b"<plist><dict><key></key></dict></plist>",
                     b"<plist><dict><key>x</key><true/><key>x</key><false/></dict></plist>"):
            with self.assertRaises(Fault):
                inspect_plist(data)
