"""Workbook-level ZIP identity, literal XML cells, shared text and streaming row boundaries."""
from __future__ import annotations

import hashlib
import io
import json
import zipfile

from forendock.protocol import Fault
from tests.device_cases import DeviceCase


def sheet(rows,tail="</sheetData></worksheet>",encoding="utf-8"):
    return ('<worksheet xmlns="urn:x"><sheetData>'+rows+tail).encode(encoding)


def row(i,cells):
    return f'<row r="{i}">{cells}</row>'


def text(ref,value):
    return f'<c r="{ref}" t="inlineStr"><is><t>{value}</t></is></c>'


def header():
    return row(1,text("A1","chat_id")+text("B1","msg_id")+text("C1","body")+text("E1","保留"))


def package(sheets, strings=None):
    parts = {}
    entries, rels = [], []
    for n,(label,raw) in enumerate(sheets,1):
        name=f"worksheets/data{n}.xml"
        parts["xl/"+name]=raw
        entries.append(f'<sheet name="{label}" r:id="s{n}"/>')
        rels.append(f'<Relationship Id="s{n}" Type="urn:rel/worksheet" Target="{name}"/>')
    if strings is not None:
        rels.append('<Relationship Id="sc" Type="urn:rel/sharedStrings" Target="texts.xml"/>')
        parts["xl/texts.xml"]=strings
    parts["xl/workbook.xml"]=('<workbook xmlns:r="urn:rel"><sheets>'+"".join(entries)+"</sheets></workbook>").encode()
    parts["xl/_rels/workbook.xml.rels"]=('<Relationships>'+"".join(rels)+'</Relationships>').encode()
    output=io.BytesIO()
    with zipfile.ZipFile(output,"w") as archive:
        for path,body in parts.items():
            archive.writestr(zipfile.ZipInfo(path,(2025,1,1,0,0,0)),body,compress_type=zipfile.ZIP_DEFLATED)
    return output.getvalue()


class SheetStream(DeviceCase):
    def lookup(self, run, row):
        return {r["path"][1]:r["locator"] for r in self.s.mobile.store.field_values(
            run_id=run["run_id"],obs_id=row["obs_id"]) if r["path"][0]=="raw_fields"}

    def test_lexemes_shared_string_sparse_formula_and_answer(self):
        shared='<si><r><t>清</t></r><r><t>泉&amp;🧭</t></r><rPh><t>标音</t></rPh></si>'
        strings=('<sst><si><t>版本</t></si>'+shared+'</sst>').encode()
        cell='<c r="C7" t="s" s="03"><v>1</v></c>'
        value='<c r="E7"><f t="shared" si="2">1+1</f><v>0099</v></c>'
        document=sheet(header()+'\n'+row(7,text("A7","组01")+text("B7","000007")+cell+value))
        origin=self.file("reports/test.xlsx",package([("数据",document)],strings))
        self.submit()
        run,=self.s.mobile.store.runs()
        obs,=self.s.mobile.store.observations()
        self.assertEqual(self.ws.resolve(run["source_uri"]),origin)
        self.assertEqual((obs["msg_id"],obs["body_text"]),("000007","清泉&🧭"))
        self.assertEqual(obs["raw_fields"]["保留"],"0099")
        locs=self.lookup(run,obs)
        direct=locs["body"]
        self.assertEqual(direct["coordinate"],"数据!C7")
        self.assertEqual(direct["coordinates"],"xlsx_cell")
        for pos,raw,lex in [(direct,document,cell),(direct["shared"],strings,shared),(locs["保留"],document,value)]:
            member=self.ws.resolve(pos["member_uri"])
            self.assertEqual(member.read_bytes(),raw)
            self.assertEqual(pos["member_sha256"],hashlib.sha256(raw).hexdigest())
            proof=json.loads(member.with_name(member.name+".provenance.json").read_text())
            self.assertEqual((proof["source"],proof["sha256"]),(run["source_uri"],pos["member_sha256"]))
            self.assertEqual(raw[slice(*pos["member_range"])],lex.encode())
            self.assertNotIn("offset",pos)
        self.assertEqual(direct["shared"]["index"],1)
        self.assertEqual(obs["fields"]["cells"][2]["attributes"]["s"],"03")
        self.assertEqual(obs["fields"]["cells"][3]["formula_attributes"],{"t":"shared","si":"2"})
        self.call("questions.import",text="Q1 [mobile] 译文")
        args=dict(qid="Q1",uri=run["source_uri"],command="工作表单元格审阅",value="清泉&🧭",
                  evidence=dict(kind="mobile",run_id=run["run_id"],obs_id=obs["obs_id"],path=["body_text"]))
        with self.assertRaises(Fault):
            self.call("answer.submit",offset=direct["member_range"][0],**args)
        answer=self.call("answer.submit",**args)
        chunks=[]
        cursor=0
        while cursor is not None:
            page=self.call("answer.evidence",id=answer["id"],cursor=cursor)
            chunks.append(page["text"])
            cursor=page["next"]
        ref=json.loads("".join(chunks))["source_lexeme"]
        self.assertEqual(ref["sha256"],hashlib.sha256(cell.encode()).hexdigest())
        self.assertEqual(ref["shared"]["sha256"],hashlib.sha256(shared.encode()).hexdigest())
        self.assertEqual(ref["member_range"],direct["member_range"])
        job=self.call("analysis.find",scope="messages",query="清泉",wait=True)
        hits=self.rows("analysis.found",id=job["id"])
        self.assertEqual(next(r["locator"]["coordinate"] for r in hits if r["path"]==["raw_fields","body"]),"数据!C7")

    def test_damaged_cell_and_sheet_tail_preserve_good_records_and_later_sheets(self):
        bad='<c r="C2" t="s"><v>8</v></c>'
        one=sheet(header()+row(2,text("B2","1")+bad+text("E2","保留值"))+row(3,text("B3","2")+text("C3","第二")),
                  '<row r="4"><c>')
        good=sheet(header()+row(2,text("B2","3")+text("C2","第三")))
        self.file("reports/mixed.xlsx",package([("甲",one),("乙",good)],b"<sst/>"))
        self.submit()
        run,=self.s.mobile.store.runs()
        self.assertTrue(run["summary"]["partial"])
        items=list(self.s.mobile.store.observations())
        rows=[r for r in items if r.get("msg_id")]
        self.assertEqual([r["msg_id"] for r in rows],["1","2","3"])
        self.assertEqual([r["body_text"] for r in rows],[None,"第二","第三"])
        self.assertEqual(rows[0]["record_status"],"partial")
        self.assertEqual(rows[0]["raw_fields"]["保留"],"保留值")
        self.assertEqual(rows[0]["raw_fields"]["body"]["xlsx_ref"]["raw"],"8")
        errors={r["error"] for r in self.s.mobile.store.unknowns()}
        self.assertTrue({"invalid_xlsx_region","deferred_xlsx_field"}<=errors)
        self.assertEqual(run["summary"]["sheets"][0]["status"],"PARTIAL")
        self.assertEqual(run["summary"]["sheets"][1]["status"],"PARSED")

    def test_utf16_prefixes_empty_cells_implicit_columns_and_merge_metadata(self):
        cell='<p:c t="inlineStr"><p:is><p:t>界🧭</p:t></p:is></p:c>'
        xml=('<p:worksheet xmlns:p="urn:test"><p:sheetData>'+header()+
             '<p:row><p:c/><p:c><p:v>1234567890123456789</p:v></p:c>'+cell+'</p:row>'+
             '</p:sheetData><p:mergeCells><p:mergeCell ref="C2:D2"/></p:mergeCells></p:worksheet>').encode("utf-16")
        self.file("reports/来源.xlsx",package([("甲",xml)]))
        self.submit()
        run,=self.s.mobile.store.runs()
        rec,=self.s.mobile.store.observations()
        self.assertEqual((rec["msg_id"],rec["body_text"]),("1234567890123456789","界🧭"))
        self.assertTrue(rec["fields"]["precision_loss"])
        positions=self.lookup(run,rec)
        self.assertEqual(xml[slice(*positions["chat_id"]["member_range"])],"<p:c/>".encode("utf-16-le"))
        self.assertEqual(xml[slice(*positions["body"]["member_range"])],cell.encode("utf-16-le"))
        self.assertEqual(run["summary"]["sheets"][0]["merged_cells"],["C2:D2"])

    def test_late_segment_and_shared_string_across_old_row_boundary(self):
        n=20001
        xml=sheet(header()+"".join(row(i,f'<c r="B{i}"><v>{i-1}</v></c><c t="s"><v>{i-2}</v></c>') for i in range(2,n+2)))
        strings=("<sst>"+"".join(f'<si><t>单元格{i:06d}</t></si>' for i in range(1,n+1))+"</sst>").encode()
        self.file("reports/long.xlsx",package([("分录",xml)],strings))
        self.submit()
        run,=self.s.mobile.store.runs()
        self.assertEqual(run["summary"]["observation_count"],n)
        self.assertGreater(run["summary"]["segments"],1)
        self.assertFalse(run["summary"].get("partial"))
        rec,=self.s.mobile.store.observations(cursor=n-1,limit=1)
        self.assertEqual((rec["msg_id"],rec["body_text"]),(str(n),f"单元格{n:06d}"))
        point=self.lookup(run,rec)["body"]
        self.assertEqual(point["coordinate"],f"分录!C{n+1}")
        self.assertEqual(point["shared"]["index"],n-1)
        self.assertEqual(self.submit()["cached"],1)

    def test_unclosed_shared_tail_keeps_earlier_reference_replayable(self):
        from forendock.mobile.sheets import verify

        shared=b'<sst><si><t>OK</t></si><si><t>bad'
        document=sheet(header()+row(2,text("B2","44")+'<c r="C2" t="s"><v>0</v></c>'),'<row r="3"><c>')
        self.file("reports/truncated.xlsx",package([("前缀",document)],shared))
        self.submit()
        run,=self.s.mobile.store.runs()
        items=list(self.s.mobile.store.observations())
        rec=next(r for r in items if r["event_type"]=="user_message")
        self.assertEqual(rec["body_text"],"OK")
        gaps=[r["locator"] for r in items if r["event_type"]=="unparsed_region"]
        self.assertEqual([g.get("member_range") for g in gaps],[
            [shared.rindex(b"<si>"),len(shared)], [document.rindex(b"<row "),len(document)]])
        self.assertEqual([g["member"] for g in gaps],["xl/texts.xml","xl/worksheets/data1.xml"])
        proof=verify(self.ws,self.ws.node(run["source_uri"]),rec["locator"],self.lookup(run,rec)["body"],"OK","body")
        self.assertEqual(proof["shared"]["index"],0)

    def test_duplicate_header_incomplete_extra_and_dtd_separate_sheets(self):
        bad=b'<!DOCTYPE worksheet [<!ENTITY mark "value">]><worksheet><sheetData/></worksheet>'
        good=sheet(row(1,text("B1","msg_id")+text("C1","body")+text("D1","body"))+
                   row(2,text("B2","7")+text("C2","原文")+'<c r="D2" t="s"><v>17</v></c>'))
        self.file("reports/ambiguous.xlsx",package([("禁用",bad),("列",good),("空",sheet(""))]))
        self.submit()
        run,=self.s.mobile.store.runs()
        rec,=[r for r in self.s.mobile.store.observations() if r["event_type"]=="user_message"]
        self.assertEqual([s["status"] for s in run["summary"]["sheets"]],["PARTIAL","PARTIAL","PARSED"])
        self.assertEqual(rec["fields"]["extra_fields"]["D"]["xlsx_ref"]["raw"],"17")
        self.assertEqual(rec["record_status"],"partial")
        self.assertEqual(rec["body_text"],"原文")
        reasons=list(self.s.mobile.store.unknowns())
        self.assertTrue(any("DTD" in r.get("reason","") for r in reasons))
        self.assertTrue(any(r["error"]=="ambiguous_xlsx_header" for r in reasons))
        self.assertEqual([r["locator"]["coordinate"] for r in reasons if r["error"]=="deferred_xlsx_field"],["列!D2"])

    def test_projection_budgets_keep_offsets_and_later_values(self):
        from unittest.mock import patch

        value="abcdef"*1000
        shared=("<sst><si><t>"+value+"</t></si></sst>").encode()
        cells=text("B2","99")+'<c r="C2" t="s"><v>0</v></c><c r="E2" t="s"><v>0</v></c>'
        xml=sheet(header()+row(2,cells)+row(3,text("B3","100")+text("C3","续行")),
                  '</sheetData><mergeCells><mergeCell ref="A1:A2"/></mergeCells></worksheet>')
        self.file("reports/project.xlsx",package([("限制",xml)],shared))
        with patch("forendock.mobile.sheets.MAX_ITEM",8192),patch("forendock.mobile.sheets.SUMMARY_BYTES",2):
            self.submit()
        run,=self.s.mobile.store.runs()
        info=run["summary"]["sheets"][0]
        self.assertEqual(info["headers_ref"]["member_range"][0],xml.index(b"<row "))
        self.assertEqual(info["merged_count"],1)
        self.assertTrue(info["summary_deferred"])
        rows=[r for r in self.s.mobile.store.observations() if r.get("msg_id")]
        self.assertEqual([r["body_text"] for r in rows],[value,"续行"])
        point=self.lookup(run,rows[0])["保留"]
        self.assertEqual(point["shared"]["index"],0)
        self.assertNotIn("deferred_fields",point)
        self.assertIn("预算",point["deferred"])
        self.assertTrue(any(r["error"]=="deferred_xlsx_metadata" for r in self.s.mobile.store.unknowns()))
