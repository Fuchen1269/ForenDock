"""Delimited mobile exports retain original lexemes, quote rules and physical line ranges."""
from __future__ import annotations

import codecs
import csv
import hashlib
import io
import json
from types import SimpleNamespace
from unittest.mock import patch

from forendock.mobile import delimited
from forendock.protocol import Fault
from tests.device_cases import DeviceCase


def read(raw, **opts):
    batch = SimpleNamespace(check=lambda: None,summary={})
    with patch.object(delimited,"BLOCK",7,create=True):
        return list(delimited.rows(io.BytesIO(raw),batch,{"format":"csv",**opts})),batch.summary


class DelimitedCoordinates(DeviceCase):
    def test_quoted_newlines_bom_duplicates_multibyte_and_empty_cells(self):
        for codec,bom in (("utf-8",codecs.BOM_UTF8), ("utf-16-be",codecs.BOM_UTF16_BE),
                          ("utf-16-le",codecs.BOM_UTF16_LE), ("gb18030",b"")):
            head='"id","标,题",body,body,尾部'
            first='01,"中🧭文","一\r\n二""三","后",'
            last='02,"~",\r'
            raw=bom+(head+"\r\n"+first+"\n"+last).encode(codec)
            rows,summary=read(raw)
            self.assertEqual(summary["duplicate_headers"],["body"])
            self.assertEqual(len(rows),2)
            fields,loc,coords,extra=rows[0]
            self.assertEqual(loc,dict(logical_row=2,start_line=2,end_line=3))
            self.assertEqual(fields,{"id":"01","标,题":"中🧭文","body":'一\r\n二"三',"尾部":""})
            self.assertEqual(extra["extra_fields"],{"4":"后"})
            self.assertEqual(rows[1][0],{"id":"02","标,题":"~","body":""})
            self.assertEqual(rows[1][1],dict(logical_row=3,start_line=4,end_line=4))
            for key,lex in (("id","01"),("标,题",'"中🧭文"'),("body",'"一\r\n二""三"'),("尾部","")):
                point=coords[key]
                self.assertEqual(point["coordinates"],"delimited_value")
                self.assertEqual(point["encoding"],codec)
                self.assertEqual(raw[slice(*point["byte_range"])],lex.encode(codec))
                self.assertEqual(raw[slice(*point["key_range"])].decode(codec).strip('"'),key)
            self.assertEqual(coords["尾部"]["offset"],len(bom+(head+"\r\n"+first).encode(codec)))
            self.assertEqual(coords["尾部"]["line"],3)
            self.assertEqual(extra["extra_positions"]["4"]["column_index"],4)
            self.assertEqual(raw[slice(*extra["extra_positions"]["4"]["byte_range"])],'"后"'.encode(codec))

    def test_long_csv_quoted_delimiters_without_global_reader_changes(self):
        limit=csv.field_size_limit()
        body="甲,"*140001+"末"
        raw=('id,body,note\r\n1,"'+body+'",是\n2,OK,否').encode()
        with patch.object(delimited,"BLOCK",65536,create=True):
            rows=list(delimited.rows(io.BytesIO(raw),SimpleNamespace(summary={},check=lambda:None),{"format":"csv"}))
        self.assertEqual(csv.field_size_limit(),limit)
        self.assertEqual([r[0]["body"] for r in rows],[body,"OK"])
        self.assertEqual(rows[0][2]["note"]["offset"],raw.index("是".encode()))

    def test_bcp_literal_quotes_pipe_and_gb_trail_byte(self):
        text=next(bytes([i,124]).decode("gb18030") for i in range(129,253))
        raw=('0001|"'+text+'"|20\r002|二|\r\n').encode("gb18030")
        rows,summary=read(raw,format="bcp",encoding="gb18030",delimiter="|",columns=["id","body","value"])
        self.assertFalse(summary["header"])
        self.assertEqual(rows[0][0],{"id":"0001","body":'"'+text+'"',"value":"20"})
        self.assertEqual(rows[1][0]["value"],"")
        self.assertNotIn("key_range",rows[0][2]["id"])
        self.assertEqual(rows[0][2]["value"]["offset"],raw.index(b"20"))
        self.assertEqual(rows[1][1]["start_line"],2)

    def test_big_field_is_partial_with_next_row_and_original_extent(self):
        body=b'"'+b"a"*4200000+b'\nZ"'
        raw=b"chat_id,msg_id,body,note\r\n7,001,"+body+b",after\r\n7,002,last,ok"
        self.file("reports/log.csv",raw)
        self.submit()
        first,second=self.s.mobile.store.observations()
        self.assertEqual(first["record_status"],"partial")
        self.assertEqual(first["raw_fields"]["note"],"after")
        self.assertIsNone(first["body_text"])
        self.assertEqual(second["body_text"],"last")
        self.assertEqual(second["locator"]["start_line"],4)
        ref=first["raw_fields"]["body"]["delimited_ref"]
        self.assertEqual(raw[slice(*ref["byte_range"])],body)
        self.assertEqual(first["locator"]["deferred_fields"],["body"])
        gap,=self.s.mobile.store.unknowns()
        self.assertEqual(gap["error"],"deferred_delimited_field")
        self.assertEqual(gap["locator"]["byte_range"],ref["byte_range"])
        self.assertEqual(self.submit()["cached"],1)

    def test_answer_and_search_distinguish_header_duplicate_value_and_quoted_body(self):
        raw=codecs.BOM_UTF8+('chat_id,msg_id,"body",note,body\r\n7,01,"三,月","三,月",副本\n').encode()
        self.file("reports/log.csv",raw)
        self.submit()
        run,=self.s.mobile.store.runs()
        item,=self.s.mobile.store.observations()
        left=raw.index('"三'.encode())
        right=raw.index('",'.encode(),left)+1
        self.call("questions.import",text="Q1 [mobile] 正文\nQ2 [mobile] 引用原列")
        for path,qid in ((["body_text"],"Q1"),(["raw_fields","body"],"Q2")):
            args=dict(uri=run["source_uri"],qid=qid,value="三,月",command="分隔表复读",
                      evidence=dict(kind="mobile",run_id=run["run_id"],obs_id=item["obs_id"],path=path))
            with self.assertRaises(Fault):
                self.call("answer.submit",offset=raw.rindex('"三'.encode()),**args)
            answer=self.call("answer.submit",offset=left,**args)
            parts=[]
            pos=0
            while pos is not None:
                page=self.call("answer.evidence",id=answer["id"],cursor=pos)
                pos=page["next"]
                parts.append(page["text"])
            ref=json.loads("".join(parts))["source_lexeme"]
            self.assertEqual(ref["byte_range"],[left,right])
            self.assertEqual(ref["sha256"],hashlib.sha256(raw[left:right]).hexdigest())
        doc,=self.rows("mobile.messages",text="三,月")
        locs={tuple(h["path"]):h["locator"] for h in doc["hits"]}
        self.assertEqual(locs["raw_fields","body"]["offset"],left)
        self.assertEqual(locs["raw_fields","note"]["offset"],raw.rindex('"三'.encode()))
        for query,want,lexeme in (("body","body",b'"body"'),("三,月","body",raw[left:right]),("三,月","note",raw[left:right])):
            job=self.call("analysis.find",query=query,scope="messages",wait=True)
            rows=self.rows("analysis.found",id=job["id"])
            hit,=[r for r in rows if r["path"]==["raw_fields",want]]
            loc=hit["locator"]
            self.assertEqual(raw[slice(*loc["byte_range"])],lexeme)
            self.assertEqual(loc["coordinates"],"delimited_key" if query=="body" else "delimited_value")

    def test_seeded_agreement_with_standard_csv_and_tiny_blocks(self):
        import random
        rnd=random.Random(43029)
        for codec,prefix,delim in [("utf-8",b"",","),("utf-16-be",codecs.BOM_UTF16_BE,"\t"),
                                    ("gb18030",b"",";")]:
            stream=io.StringIO(newline="")
            writer=csv.writer(stream,delimiter=delim)
            writer.writerow(["a","b","c","d"])
            expected=[["".join(rnd.choices(['"',"a",delim,"🧭","甲"," ","\n","\r","\r\n","\0"],k=rnd.randrange(21)))
                       for j in range(4)] for i in range(320)]
            writer.writerows(expected)
            raw=prefix+stream.getvalue().encode(codec)
            rows,_=read(raw,delimiter=delim)
            self.assertEqual([row[3]["values"] for row in rows],expected)
            for (fields,loc,positions,extra),wanted in zip(rows,expected,strict=True):
                self.assertEqual(list(fields.values()),wanted)
                for cell,value in zip(positions.values(),wanted,strict=True):
                    source=raw[slice(*cell["byte_range"])].decode(codec)
                    self.assertEqual(source[1:-1].replace('""','"') if cell["quoted"] else source,value)

    def test_broken_encoding_quotes_and_overruns_are_individual_references(self):
        for data,codec,wrong in [
            (b'\xef\xbb\xbfa,b,c\r\n1,\xff,x\r\n2,new,y',"utf-8",b"\xff"),
            (b'a,b,c\n1,"bad"x,x\n2,new,y',"utf-8",b'"bad"x'),
            (b'\xff\xfe'+'a,b,c\n1,'.encode('utf-16-le')+b'\x00\xd8'+',x\n2,new,y'.encode('utf-16-le'),
             "utf-16-le",b"\x00\xd8")]:
            with self.subTest(codec=codec,raw=wrong):
                rows,summary=read(data)
                self.assertTrue(summary["partial"])
                first,second=rows
                ref=first[0]["b"]["delimited_ref"]
                self.assertEqual(data[slice(*ref["byte_range"])],wrong)
                self.assertEqual(first[0]["c"],"x")
                self.assertEqual(second[0],{"a":"2","b":"new","c":"y"})
        tail=b'a,b\n1,"bad\n2,still-open'
        rows,summary=read(tail)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0][0]["b"]["delimited_ref"]["byte_range"],[6,len(tail)])
        self.assertTrue(summary["partial"])

    def test_duplicate_extra_and_positional_value_have_separate_evidence(self):
        data=b'chat_id,msg_id,body,note,note\nr,1,alpha,echo,"echo",echo'
        self.file("reports/test.csv",data)
        self.submit()
        run,=self.s.mobile.store.runs()
        item,=self.s.mobile.store.observations()
        self.call("questions.import",text="Q1 [mobile] 副列\nQ2 [mobile] 追加列\nQ3 [mobile] 位置列")
        expected=[("Q1",["fields","extra_fields","5"],b'"echo"',5),
                  ("Q2",["fields","extra_fields","6"],b'echo',6),
                  ("Q3",["fields","values",4],b'"echo"',5)]
        result=self.call("analysis.find",query="echo",scope="messages",wait=True)
        bypath={tuple(h["path"]):h["locator"] for h in self.rows("analysis.found",id=result["id"])}
        for qid,path,lexeme,column in expected:
            loc=bypath[tuple(path)]
            self.assertEqual(loc["column_index"],column)
            self.assertEqual(loc["offset"],data.rindex(lexeme))
            self.assertEqual(data[slice(*loc["byte_range"])],lexeme)
            args=dict(uri=run["source_uri"],qid=qid,value="echo",command="副列复读",
                      evidence=dict(kind="mobile",run_id=run["run_id"],obs_id=item["obs_id"],path=path))
            with self.assertRaises(Fault):
                self.call("answer.submit",offset=data.index(b"echo"),**args)
            answer=self.call("answer.submit",offset=loc["offset"],**args)
            ref=json.loads(self.call("answer.evidence",id=answer["id"],cursor=0)["text"])["source_lexeme"]
            self.assertEqual(ref["column_index"],column)
