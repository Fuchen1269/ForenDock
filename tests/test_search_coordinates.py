"""Control-plane hit coordinates must replay in the unmodified source."""
import codecs

from tests.device_cases import DeviceCase


class SearchCoordinates(DeviceCase):
    def find(self, query, scope="messages", **params):
        job=self.call("analysis.find", query=query, scope=scope, wait=True, **params)
        self.assertEqual(job["state"],"SUCCEEDED",job)
        rows=self.rows("analysis.found",id=job["id"])
        self.assertEqual(len(rows),job["hits"])
        return rows

    def test_json_key_lexeme_value_and_nested_occurrences(self):
        raw=codecs.BOM_UTF8+('{"id":"room","messages": [\n'
            ' { "id": 901, "text": "目标",\n "a/b~": {"签名": [ "目\\u6807", "目标" ]} } ]}').encode()
        self.file("result.json", raw)
        self.submit()
        hits={tuple(r["path"]):r["locator"] for r in self.find("目标")}
        expected=[(("raw_fields","text"),"/messages/0/text",raw.index('"目标"'.encode()),'"目标"'),
                  (("body_text",),"/messages/0/text",raw.index('"目标"'.encode()),'"目标"'),
                  (("raw_fields","a/b~","签名",0),"/messages/0/a~1b~0/签名/0",raw.index('"目\\u'.encode()),'"目\\u6807"'),
                  (("raw_fields","a/b~","签名",1),"/messages/0/a~1b~0/签名/1",raw.rindex('"目标"'.encode()),'"目标"')]
        for path,pointer,offset,lexeme in expected:
            loc=hits[path]
            self.assertEqual((loc["json_pointer"],loc["offset"]),(pointer,offset))
            self.assertEqual(raw[slice(*loc["byte_range"])],lexeme.encode())
        for label in ("a/b~","签名"):
            match,=[r for r in self.find(label) if r["match"]=="key" and r["path"][0]=="raw_fields"]
            loc=match["locator"]
            self.assertEqual((loc["line"],loc["coordinates"]),(3,"json_key"))
            self.assertEqual(raw[slice(*loc["byte_range"])],('"'+label+'"').encode())

    def test_cross_block_casefold_and_actual_text_offsets(self):
        cases=[("utf-8",codecs.BOM_UTF8),("utf-16-be",codecs.BOM_UTF16_BE),("utf-32-le",codecs.BOM_UTF32_LE)]
        by_name={}
        for i,(codec,bom) in enumerate(cases):
            size=len("z".encode(codec))
            start=bom+"前\r\n行1\r行2\n".encode(codec)
            raw=start+"z".encode(codec)*((65536-len(start))//size-3)+"Straße尾\n独立文本".encode(codec)
            by_name[f"item-{i}.txt"]=(codec,raw)
            self.file(f"item-{i}.txt",raw)
        self.submit()
        for q,want,ln in [("strasse尾","Straße尾",4),("独立","独立",5)]:
            rows=self.find(q,"text")
            self.assertEqual(len(rows),3)
            for row in rows:
                codec,raw=by_name[row["relative"]]
                self.assertEqual(row["match_line"],ln)
                self.assertEqual(raw[slice(*row["match_byte_range"])],want.encode(codec))

    def test_physical_location_from_committed_table_includes_current_snapshot(self):
        from tests.test_large_sources import history_source
        from tests.s15_cases import identity
        path,wal=history_source(self.root,4)
        self.inputs.update({p:identity(p) for p in (path,wal,self.root/"builder")})
        self.submit()
        rows=[r for r in self.find("版次4") if r["path"]==["raw_fields","body"]]
        self.assertEqual({r["relative"] for r in rows},{"builder","input/rename"})
        hit,=[r for r in rows if r["relative"]=="input/rename"]
        self.assertEqual((hit["commit"],hit["table"],hit["locator"]["column"]),(4,"messages_v2","body"))

    def test_dense_nested_hits_walk_raw_field_once(self):
        import json
        from contextlib import contextmanager
        from unittest.mock import Mock, patch
        from forendock import case_search

        entries=[{"目标":"目标"+str(i),"位置":[i, "目标"]} for i in range(257)]
        parent=json.dumps(entries,ensure_ascii=False,indent=1).encode("gb18030")
        raw=b'{"messages":[{"id":1,"text":"A","nested":'+parent+b'}]}'
        self.file("result.json",raw)
        self.submit()
        original=case_search.verified_stream
        reads=[]

        @contextmanager
        def measured(*a, **kw):
            with original(*a,**kw) as stream:
                proxy=Mock(wraps=stream)
                yield proxy
                reads.extend(proxy.read.call_args_list)

        with patch.object(case_search,"verified_stream",measured):
            hits=self.find("目标")
        self.assertEqual(len(hits),3*len(entries))
        self.assertEqual(len(reads),1)
        self.assertEqual(reads[0].args,(len(parent),))
        for n,row in enumerate(hits):
            i,k=divmod(n,3)
            loc=row["locator"]
            self.assertEqual(row["path"],["raw_fields","nested",i]+(["位置",1] if k==2 else ["目标"]))
            left,right=loc["byte_range"]
            self.assertEqual(raw[:left].count(b"\n")+1,loc["line"])
            self.assertEqual(json.loads(raw[left:right].decode("gb18030")),row["value"])
            self.assertEqual(loc["coordinates"],"json_key" if k==0 else "json_value")

    def test_control_code_in_search_data_is_separate_from_file_arguments(self):
        from forendock.cli import parse
        from forendock.mcp import catalogue
        from forendock.protocol import Fault, validate
        self.file("reports/record.json",b'[{"chat_id":5,"msg_id":3,"body":"first\\u0000last"}]')
        self.submit()
        for group,action,field in (("mobile","messages","text"),("mobile","threads","text"),("analyze","find","query")):
            method,params=parse([group,action,"--"+field+"-json",r'"first\u0000last"'])
            self.assertEqual(params,{field:"first\x00last"})
            validate(method,params)
            with self.assertRaises(Fault):
                parse([group,action,"--"+field,"A","--"+field+"-json",r'"B"'])
            with self.assertRaises(Fault):
                parse([group,action,"--"+field+"-json","null"])
        self.assertTrue(catalogue(True))
        with self.assertRaises(Fault):
            validate("case.import",{"path":"first\x00last"})
        with self.assertRaises(Fault):
            validate("mobile.messages",{"text":"\x00"*680})
        doc,=self.rows("mobile.messages",text="first\x00last")
        self.assertEqual(doc["body_text"],"first\x00last")
        room,=self.rows("mobile.threads")
        item,=self.rows("mobile.threads",section="messages",thread_id=room["thread_id"],text="first\0last")
        self.assertEqual(item["obs_id"],doc["obs_id"])
        results=self.find("first\x00last")
        self.assertTrue(any(r["path"]==["raw_fields","body"] for r in results))
