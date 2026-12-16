"""Recognition is based on structured evidence, including extensionless exports and later attachments."""
import io
import json
import zipfile
from pathlib import PurePosixPath

from tests.device_cases import DeviceCase
from tests.test_sheet_stream import header, package, row, sheet, text


def workbook():
    xml=sheet(header()+row(8,text("B8","0008")+text("C8","工作表改名")))
    return package([("账目",xml)])


def conversation(path="media/linked.jpg"):
    return json.dumps(dict(type="personal_chat",id="1009",messages=[
        dict(id=73,type="message",text="设备导出",photo=path)]),ensure_ascii=False)


class Detection(DeviceCase):
    def test_disguised_book_and_utf16_table_content_win_over_suffix(self):
        self.file("sample/Data",workbook())
        self.file("sample/table.csv",workbook())
        self.file("sample/name.xlsx",("群号\t消息ID\t正文\r\n甲\t0004\t导出页\r\n").encode("utf-16"))
        self.file("sample/name",("chat_id,msg_id,body\r\n组,3,\"一行\r\n两行\"\r\n").encode("gb18030"))
        self.submit()
        runs=list(self.s.mobile.store.runs())
        by_name={self.ws.node(r["source_uri"])["name"]:r for r in runs}
        self.assertEqual(set(by_name),{"Data","table.csv","name.xlsx","name"})
        for name,fmt in [("Data","xlsx"),("table.csv","xlsx"),("name.xlsx","tsv"),("name","csv")]:
            entry=by_name[name]
            self.assertEqual(entry["summary"]["format_hint"]["format"],fmt)
            self.assertTrue(entry["summary"]["format_hint"]["basis"])
            item,=self.s.mobile.store.observations(run_id=entry["run_id"])
            self.assertEqual(item["body_text"],{"tsv":"导出页","csv":"一行\r\n两行"}.get(fmt,"工作表改名"))
        self.assertEqual(self.submit()["cached"],4)

    def test_headerless_interference_and_unrelated_documents_are_not_invented_reports(self):
        self.file("sample/readme","chat_id msg_id body\n文字列名\n")
        self.file("sample/sample.bin","0001\t071\t正文值\n")
        self.file("sample/config",json.dumps(dict(id=20,text="label",comments="messages")))
        self.file("sample/config2",json.dumps(dict(messages="only text",id=1,type="generic")))
        self.file("sample/note",json.dumps(dict(body='{"chat_id":1,"msg_id":1,"text":true}')))
        self.file("sample/att",json.dumps(dict(media="name",name="text")))
        out=io.BytesIO()
        with zipfile.ZipFile(out,"w") as book:
            book.writestr("comment.txt","xl/_rels/workbook.xml.rels xl/workbook.xml")
        self.file("sample/other",out.getvalue())
        self.submit()
        self.assertFalse([r for r in self.s.mobile.store.observations()
                          if r["source_kind"] in ("desktop_export","vendor_report")])

    def test_telegram_structured_json_line_and_late_attachment_after_reopen(self):
        rows=[dict(msg_id="77",chat_id="组",body="首条"),dict(msg_id="78",chat_id="组",body="末行")]
        self.file("D/tool/part",conversation())
        self.file("D/tool/multi.data","\n".join(json.dumps(s,ensure_ascii=False) for s in rows))
        self.file("D/tool/wrapped",json.dumps(dict(rows=rows)))
        self.submit()
        runs={self.ws.node(r["source_uri"])["name"]:r for r in self.s.mobile.store.runs()}
        self.assertEqual(set(runs),{"part","multi.data","wrapped"})
        for name in ("multi.data","wrapped"):
            items=self.s.mobile.store.observations(run_id=runs[name]["run_id"])
            self.assertEqual([r["body_text"] for r in items],["首条","末行"])
        record,=self.s.mobile.store.observations(run_id=runs["part"]["run_id"])
        self.assertEqual(record["app_family"],"telegram")
        self.assertIsNone(self.s.mobile.store.attachments()[0]["mapped_uri"])
        self.s.close()
        self.open()
        path=self.file("D/tool/media/linked.jpg",b"linked fixture")
        job=self.call("case.import",path=str(path),wait=True)
        self.assertEqual(job["state"],"SUCCEEDED")
        self.assertEqual(job["related"],1)
        attachment,=self.s.mobile.store.attachments()
        self.assertEqual(self.ws.resolve(attachment["mapped_uri"]),path)
        self.assertNotEqual(attachment["run_id"],runs["part"]["run_id"])
        self.assertEqual(self.s.mobile.store.observations(run_id=attachment["run_id"])[0]["body_text"],"设备导出")

    def test_renamed_inside_archive_with_isolated_media(self):
        out=io.BytesIO()
        with zipfile.ZipFile(out,"w") as book:
            book.writestr("source/logs/data",conversation())
            book.writestr("source/logs/media/linked.jpg",b"inside")
            book.writestr("source/other/media/linked.jpg",b"other")
            book.writestr("source/logs/detail",workbook())
        self.file("group",out.getvalue())
        self.submit()
        items=list(self.s.mobile.store.observations())
        self.assertEqual({r["body_text"] for r in items if r["body_text"]},{"工作表改名","设备导出"})
        attachment,=self.s.mobile.store.attachments()
        media=self.ws.node(attachment["mapped_uri"])
        self.assertEqual(PurePosixPath(media["relative"]).as_posix(),"source/logs/media/linked.jpg")
        self.assertEqual(self.ws.resolve(media["uri"]).read_bytes(),b"inside")
