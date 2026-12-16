"""Source-level failures, object-level omissions, and recoverable value spans must remain distinct."""
import codecs
import io
from unittest.mock import patch

from forendock.mobile.stream_json import read_json
from forendock.protocol import Fault
from tests.device_cases import DeviceCase


class JSONContinuation(DeviceCase):
    def run_rows(self, name):
        run, = [r for r in self.s.mobile.store.runs() if r["context"]["relative"].endswith(name)]
        self.assertTrue(run["summary"]["partial"])
        return self.s.mobile.store.observations(run_id=run["run_id"]), run

    def test_huge_field_raw_ref_escaped_delimiters_and_continuation(self):
        # Quote, comma, braces, and a closing bracket in the source value do not split rows.
        value=b'"'+b'a'*(4*1024**2)+b'\\",]}\\\\"'
        middle=b'{"id":27, "text":'+value+b', "body_id":987, "nested":{"child":[1,2]}}'
        doc=b'{"messages":[{"id":1,"text":"begin"},\n'+middle+b',\n{"id":3,"text":"end"}],"id":8}'
        self.file("result.json",doc)
        self.submit()
        (first,second,last),run=self.run_rows("result.json")
        self.assertEqual((first["body_text"],last["body_text"],last["chat_id"]),("begin","end",8))
        self.assertEqual((second["msg_id"],second["record_status"],second["body_text"]),(27,"partial",None))
        self.assertEqual(second["raw_fields"]["nested"],{"child":[1,2]})
        self.assertEqual(second["raw_fields"]["body_id"],987)
        ref=second["raw_fields"]["text"]["json_ref"]
        self.assertEqual(doc[slice(*ref["byte_range"])],value)
        self.assertEqual(doc[slice(*second["locator"]["byte_range"])],middle)
        self.assertEqual((last["locator"]["line"],last["locator"]["json_pointer"]),(3,"/messages/2"))
        self.assertEqual(run["counts"]["unknowns"],1)
        fields=self.rows("analysis.coverage",uri=run["source_uri"],level="field")
        coords={r["column"]:r for r in fields if r.get("obs_id")==second["obs_id"]}
        self.assertEqual(coords["text"]["state"],"PARTIAL")
        self.assertEqual(coords["text"]["locator"]["byte_range"],ref["byte_range"])
        self.assertEqual(coords["body_id"]["state"],"PARSED")
        self.assertEqual(doc[slice(*coords["body_id"]["locator"]["byte_range"])],b"987")
        self.assertEqual(self.submit()["cached"],1)

    def test_bad_value_encoding_preserves_adjacent_keys_and_records(self):
        middle=b'{"msg_id":33,"body":"certain","odd":"\xff","chat_id":"008"}'
        for fmt in ("json","jsonl"):
            first=b'{"msg_id":31,"body":"start"}'
            last=b'{"msg_id":35,"body":"end"}'
            rows=[first,middle,last]
            doc=codecs.BOM_UTF8+(b"[\n"+b",\n".join(rows)+b"\n]" if fmt=="json" else b"\n".join(rows))
            self.file(f"report.{fmt}",doc)
        with patch("forendock.mobile.stream_json.BLOCK",7):
            self.submit()
        for suffix in ("json","jsonl"):
            (first,second,last),run=self.run_rows("report."+suffix)
            self.assertEqual((first["msg_id"],last["msg_id"]),(31,35))
            self.assertEqual((second["chat_id"],second["body_text"],second["record_status"]),("008","certain","partial"))
            span=second["raw_fields"]["odd"]["json_ref"]["byte_range"]
            self.assertEqual(self.ws.resolve(run["source_uri"]).read_bytes()[slice(*span)],b'"\xff"')
            self.assertEqual(run["counts"]["unknowns"],1)
            self.call("questions.import",text="Q1 [mobile] 可读正文")
            check=self.call("answer.verify",qid="Q1",uri=run["source_uri"],value="certain",
                            evidence=dict(kind="mobile",run_id=run["run_id"],obs_id=second["obs_id"],path=["body_text"]))
            self.assertTrue(check["accepted"])

    def test_complete_boundary_gap_never_becomes_a_message(self):
        bad=b'{"id":3,"text":"a],\\"x","id":4}'
        source=b'{"id":5,"messages":[{"id":1,"text":"before"},'+bad+b',false,{"id":6,"text":"after"}]}'
        self.file("result.json", source)
        self.submit()
        (first,hole,scalar,last),run=self.run_rows("result.json")
        self.assertEqual([r["event_type"] for r in (first,hole,scalar,last)],
                         ["user_message","unparsed_region","unparsed_region","user_message"])
        self.assertEqual(source[slice(*hole["locator"]["byte_range"])],bad)
        self.assertEqual(source[slice(*scalar["locator"]["byte_range"])],b"false")
        self.assertEqual((last["locator"]["json_pointer"],last["body_text"]),("/messages/3","after"))
        self.assertEqual(run["counts"]["unknowns"],2)

    def test_truncated_envelope_keeps_records_and_rejects_uncertain_boundaries(self):
        for index,tail in enumerate([b',"name":',b',"name":"unfinished',b',']):
            self.file(f"case{index}/result.json",b'{"id":5,"messages":[{"id":1,"text":"before"}]'+tail)
        self.submit()
        for i in range(3):
            (row,issue),run=self.run_rows(f"case{i}/result.json")
            self.assertEqual((row["body_text"],issue["record_status"]),("before","unparsed"))
            self.assertEqual(run["counts"]["unknowns"],1)
        malformed=b'{"messages":[{"id":1,"text":"unbalanced\\",{\\"id\\":2}]}'
        with self.assertRaises(Fault),read_json(io.BytesIO(malformed),lambda:None):
            pass
