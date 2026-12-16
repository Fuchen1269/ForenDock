"""Static report markup must remain readable at its physical byte locations."""
from __future__ import annotations

import hashlib
import json
from unittest.mock import patch

from forendock.protocol import Fault
from tests.device_cases import DeviceCase

HEADER="<tr><th>chat_id</th><th>msg_id</th><th>body</th><th>自定义列</th></tr>"


def table(*rows):
    return ("<table>"+HEADER+"\n"+"\n".join(rows)+"</table>")


def record(index,html,extra=""):
    return f"<tr><td>0001</td><td>{index}</td>{html}<td>{extra}</td></tr>"


class HTMLStream(DeviceCase):
    def positions(self,obs):
        return {tuple(item["path"]):item["locator"] for item in self.s.mobile.store.field_values(
            run_id=obs["run_id"],obs_id=obs["obs_id"])}

    def answer(self,item,raw,path,offset):
        self.call("questions.import",text="Q1 [mobile] 复读")
        args=dict(qid="Q1",uri=item["source_uri"],command="核对静态报告",value=raw,
                  evidence=dict(kind="mobile",run_id=item["run_id"],obs_id=item["obs_id"],path=path))
        with self.assertRaises(Fault):
            self.call("answer.submit",offset=offset+1,**args)
        result=self.call("answer.submit",offset=offset,**args)
        chunks=[]
        cursor=0
        while cursor is not None:
            data=self.call("answer.evidence",id=result["id"],cursor=cursor)
            cursor=data["next"]
            chunks.append(data["text"])
        return json.loads("".join(chunks))["source_lexeme"]

    def test_character_references_repeated_values_links_and_replay(self):
        tag='<a title="x&gt;y" href="https://example.invalid/a?b=1&amp;c=2">'
        body='<td class="wide">甲&amp;<b>乙</b><br>🧭'+tag+'正文</a></td>'
        text="甲&乙\n🧭正文"
        single=body.replace("<br>"," ")
        html=table(record("0003",body,'<img src="files/a.png">'),record("0004",body),record("0005",single))
        raw=b"\xef\xbb\xbf"+('<script>fake("<div class=message>")</script>\n'+html).encode()
        self.file("reports/list.html",raw)
        media=self.file("reports/files/a.png",b"static media")
        self.submit()
        one,two,third=self.s.mobile.store.observations()
        self.assertEqual((one["body_text"],two["body_text"]),(text,text))
        labels=self.positions(two)
        loc=labels["raw_fields","body"]
        self.assertEqual((loc["table_index"],loc["row_index"],loc["cell_index"]),(1,3,3))
        self.assertEqual(loc["coordinates"],"html_cell")
        self.assertEqual(loc["offset"],raw.rindex(body.encode()))
        self.assertEqual(raw[slice(*loc["byte_range"])],body.encode())
        self.assertEqual(raw[slice(*loc["key_range"])],b"<th>body</th>")
        self.assertEqual(raw[slice(*two["locator"]["byte_range"])],record("0004",body).encode())
        self.assertEqual(two["fields"]["url"],"https://example.invalid/a?b=1&c=2")
        href=labels["fields","url"]
        self.assertEqual(raw[slice(*href["byte_range"])],tag.encode())
        link,=self.s.mobile.store.attachments()
        self.assertEqual(self.ws.resolve(link["mapped_uri"]),media)
        from forendock.field_proof import _mobile
        spec=dict(kind="mobile",run_id=two["run_id"],obs_id=two["obs_id"],path=["body_text"])
        verified,proof=_mobile(self.ws,self.ws.node(two["source_uri"]),spec)
        self.assertEqual(verified,text)
        self.assertEqual(proof["source_lexeme"]["sha256"],hashlib.sha256(body.encode()).hexdigest())
        self.call("questions.import",text="Q2 [mobile] 多行正文")
        self.assertFalse(self.call("answer.submit",qid="Q2",value=text,command="复读多行原文",evidence=spec,
                                   uri=two["source_uri"],offset=loc["offset"])["accepted"])
        proof=self.answer(third,text.replace("\n"," "),["body_text"],raw.index(single.encode()))
        self.assertEqual(proof["sha256"],hashlib.sha256(single.encode()).hexdigest())
        hit=self.call("analysis.find",scope="messages",query="乙\n🧭",wait=True)
        found=[h for h in self.rows("analysis.found",id=hit["id"]) if h["path"]==["raw_fields","body"]]
        self.assertEqual([h["locator"]["offset"] for h in found],[raw.index(body.encode()),raw.rindex(body.encode())])

    def test_blocks_script_inert_nested_references_and_unowned_link(self):
        tag='<article data-chat-id="04" data-message-id="09" class="message">'
        inner='<div class="card"><a href="files/card.bin">卡片</a></div>'
        block=tag+'前文'+inner+'尾文</article>'
        script='<style>.message{display:none}</style><script>var t="<div class=message>干扰</div>";</script>'
        raw=(script+block+'<img src="files/out.bin">').encode()
        self.file("reports/blocks.htm",raw)
        self.submit()
        items=list(self.s.mobile.store.observations())
        parent=next(r for r in items if r["locator"].get("block_index")==1)
        child=next(r for r in items if r["locator"].get("block_index")==2)
        self.assertEqual(parent["body_text"],"前文卡片尾文")
        self.assertEqual(parent["msg_id"],"09")
        self.assertEqual(child["body_text"],"卡片")
        self.assertEqual(raw[slice(*child["locator"]["byte_range"])],inner.encode())
        self.assertEqual(raw[slice(*parent["locator"]["byte_range"])],block.encode())
        attribute=self.positions(parent)["raw_fields","message_id"]
        self.assertEqual(raw[slice(*attribute["byte_range"])],tag.encode())
        self.assertEqual(attribute["attribute"],"data-message-id")
        self.assertEqual(self.answer(parent,"09",["raw_fields","message_id"],attribute["offset"])["sha256"],
                         hashlib.sha256(tag.encode()).hexdigest())
        self.assertTrue(any(a["path"]=="files/out.bin" for a in self.s.mobile.store.attachments()))
        self.assertFalse(any("干扰" in str(r.get("body_text")) for r in items))

    def test_optional_tags_multibyte_boundary_and_gb18030(self):
        text='<table><thead><tr><td>msg_id<td>body</thead>\n<tr><td>01<td>首项<tr><td>02<td>次项&#x1F9ED;</table>'
        raw=text.encode("gb18030")
        self.file("reports/report.html",raw)
        with patch("forendock.mobile.report_html.BLOCK",7):
            self.submit()
        a,b=self.s.mobile.store.observations()
        self.assertEqual((a["body_text"],b["body_text"]),("首项","次项🧭"))
        for item,cell in [(a,"<td>首项"),(b,"<td>次项&#x1F9ED;")]:
            pos=self.positions(item)["raw_fields","body"]
            self.assertEqual(raw[slice(*pos["byte_range"])],cell.encode("gb18030"))
            self.assertEqual(raw[slice(*pos["key_range"])],b"<td>body")
            self.assertEqual(pos["encoding"],"gb18030")

    def test_late_damage_and_bad_token_preserve_good_cells_and_later_table(self):
        bad=table(record("A","<td>badbytes</td>","记录仍在"),record("B","<td>下一条</td>"))
        tail="<script>unclosed"
        raw=b"\xef\xbb\xbf"+(bad+table(record("C","<td>下一表</td>"))+tail).encode().replace(b"badbytes",b"\xff")
        self.file("reports/damaged.html",raw)
        self.submit()
        run,=self.s.mobile.store.runs()
        records=list(self.s.mobile.store.observations())
        accept=[r for r in records if r.get("msg_id")]
        self.assertEqual([r["body_text"] for r in accept],[None,"下一条","下一表"])
        self.assertEqual(accept[0]["raw_fields"]["自定义列"],"记录仍在")
        self.assertTrue(run["summary"]["partial"])
        self.assertIn("html_ref",accept[0]["raw_fields"]["body"])
        gap,=[r for r in records if r["event_type"]=="unparsed_region"]
        self.assertEqual(raw[slice(*gap["locator"]["byte_range"])],tail.encode())
        self.assertTrue({"deferred_html_field","invalid_html_region"}<={u["error"] for u in self.s.mobile.store.unknowns()})

    def test_more_than_ten_thousand_rows_and_cached_tail(self):
        count=10007
        body=table(*(record(i,f"<td>合成{i}</td>") for i in range(1,count+1)))
        self.file("reports/long.htm",body)
        self.submit()
        run,=self.s.mobile.store.runs()
        self.assertGreater(run["summary"]["segments"],1)
        self.assertEqual(run["summary"]["observation_count"],count)
        last,=self.s.mobile.store.observations(cursor=count-1,limit=1)
        self.assertEqual((last["msg_id"],last["body_text"]),(str(count),"合成10007"))
        self.assertEqual(self.submit()["cached"],1)

    def test_hidden_decoy_and_renamed_utf16_duplicate_empty_and_unmapped_fields(self):
        markup='<table><tr><th>msg_id<th>chat_id<th>body<th>body<th></tr><tr><td>0051<td>062<td>原文<td>同名<td>尾</tr></table>'
        raw=markup.encode("utf-16")
        self.file("data/unknown",raw)
        fake="<script>var page='"+markup+"';</script>"
        self.file("data/decoy",fake)
        self.submit()
        run,=self.s.mobile.store.runs()
        self.assertEqual(run["summary"]["format_hint"]["format"],"html")
        self.assertTrue(run["summary"]["partial"])
        rec,=self.s.mobile.store.observations()
        self.assertEqual(rec["body_text"],"原文")
        self.assertEqual(rec["raw_fields"][""],"尾")
        self.assertEqual(rec["fields"]["extra_fields"],{"4":"同名"})
        loc=rec["fields"]["extra_positions"]["4"]
        expected="<td>同名".encode("utf-16-le")
        self.assertEqual(raw[slice(*loc["byte_range"])],expected)
        reply=self.answer(rec,"同名",["fields","extra_fields","4"],loc["offset"])
        self.assertEqual(reply["sha256"],hashlib.sha256(expected).hexdigest())
        hits=self.rows("analysis.found",id=self.call("analysis.find",scope="messages",query="同名",wait=True)["id"])
        self.assertEqual([x["locator"]["offset"] for x in hits if x["path"]==["fields","values",3]],[loc["offset"]])

    def test_untrusted_attributes_nesting_and_invalid_header_do_not_forge_text(self):
        valid=table(record("7","<td>之前</td>"))
        tail='<div class="message" data-id="1" DATA-ID="2">歧义</div>'
        self.file("reports/ambiguous.htm",valid+tail)
        self.file("reports/depth.htm",valid+"<div>"*67+"深层")
        self.file("reports/empty.htm","<html><style>th,td{color:red}</style></html>")
        self.submit()
        runs=list(self.s.mobile.store.runs())
        self.assertEqual(len(runs),3)
        self.assertTrue(all(r["summary"]["partial"] for r in runs))
        unknowns=list(self.s.mobile.store.unknowns())
        self.assertEqual([u["error"] for u in unknowns].count("invalid_html_region"),2)
        self.assertIn("no_html_records",{u["error"] for u in unknowns})
        self.assertEqual([r["body_text"] for r in self.s.mobile.store.observations() if r["body_text"]],["之前","之前"])

    def test_quoted_attribute_at_block_boundary_range_and_hash(self):
        tag='<a title="a > b" href="https://example.invalid/?a=甲&amp;b=乙">'
        markup=table(record("A",'<td>'+tag+'单据</a></td>'))
        raw=markup.encode()
        self.file("reports/urls.html",raw)
        with patch("forendock.mobile.report_html.BLOCK",11):
            self.submit()
        item,=self.s.mobile.store.observations()
        point=self.positions(item)["fields","url"]
        self.assertEqual(point["offset"],raw.index(tag.encode()))
        proof=self.answer(item,"https://example.invalid/?a=甲&b=乙",["fields","url"],point["offset"])
        self.assertEqual(proof["sha256"],hashlib.sha256(tag.encode()).hexdigest())
