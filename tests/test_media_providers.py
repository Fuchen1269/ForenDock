"""Controlled external providers. These tests deliberately run no external forensic binary."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from forendock.audiovisual import captions
from forendock.protocol import Fault
from scripts.gen_fixtures import png
from tests.test_media_records import MediaCase,recording,tsv


class Capture:
    def __init__(self):
        self.calls=[]
        self.code=0
        self.corrupt=False

    def media(self,args,*,timeout,out,errors,cwd,check):
        self.calls.append((list(args),timeout,cwd))
        check()
        if Path(args[0]).name=="tesseract":
            target=Path(args[1])
            out.write(tsv("课堂数据"))
        else:
            target=Path(args[-1])
            out.write(json.dumps({"format":{"tags":{"Note":"原样保留 "*1024,"Version":"00099999999999999999"}},
                                  "streams":[{"time_base":"1/16000","duration_ts":48000}]}).encode())
        assert target.resolve()==target and target.parent==cwd
        if self.corrupt:
            target.write_bytes(b"external change")
        errors.write(b"auxiliary diagnostics\n")
        return self.code


class ProviderTests(MediaCase):
    def setUp(self):
        super().setUp()
        self.runner=Capture()
        self.s.tools.runner=self.runner
        self.s.tools.which=lambda _:None
        self.picture=self.file("case/x.raw",png())
        self.wav=self.file("case/y.txt",recording())
        self.submit()
        for tool in ["tesseract","ffprobe"]:
            entry=self.base/tool
            entry.write_text("mock runner only")
            entry.chmod(0o700)
            self.call("tools.set_path",id=tool,path=str(entry))

    def run_ocr(self,**changes):
        return self.call("media.process",**{"uri":self.uri(self.picture),"language":"chi_sim+eng",
                         "engine":"tesseract","wait":True,**changes})

    def test_ocr_copy_order_review_and_attachment(self):
        with patch("forendock.audiovisual.provider.NATIVE",self.base/"absent"):
            status=self.rows("media.status")
        self.assertEqual([row["state"] for row in status],["MISSING"]*2+["DETECTED"]*2)
        self.assertEqual(self.runner.calls,[])
        job=self.run_ocr()
        self.assertEqual(job["state"],"SUCCEEDED",job)
        argv,timeout,cwd=self.runner.calls[0]
        self.assertEqual(argv[2:],["stdout","-l","chi_sim+eng","tsv"])
        self.assertNotIn(str(self.picture),argv)
        self.assertGreater(timeout,0)
        self.assertFalse(cwd.exists())
        row,=self.rows("media.search",origin="MACHINE",filter="课堂数据")
        self.assertEqual(row["location"]["pixels"],[12,12,48,24])
        self.assertEqual(self.ws.resolve(row["source"]).read_bytes(),tsv("课堂数据"))
        self.assertEqual(row["state"],"UNREVIEWED")
        order=self.ws.require("tool_order",job["order"])
        self.assertEqual(order["copy"]["sha256"],row["sha256"])
        self.assertEqual([r["role"] for r in order["outputs"]],["raw","diagnostic","locations"])
        self.assertEqual(self.ws.resolve(order["outputs"][1]["uri"]).read_bytes(),b"auxiliary diagnostics\n")
        self.assertEqual(order["state"],"MANAGED")

    def test_metadata_only_controlled_demuxer_and_long_tag(self):
        job=self.call("media.process",engine="ffprobe",uri=self.uri(self.wav),wait=True)
        self.assertEqual(job["state"],"SUCCEEDED",job)
        argv=self.runner.calls[0][0]
        self.assertEqual(argv[argv.index("-f")+1],"wav")
        self.assertEqual(argv[argv.index("-protocol_whitelist")+1],"file")
        rows=self.rows("media.inspect",uri=self.uri(self.wav),section="details")
        doc,=[r for r in rows if r["field"]=="format"]
        self.assertEqual(doc["value"]["tags"]["Note"],"原样保留 "*1024)
        self.assertEqual(doc["value"]["tags"]["Version"],"00099999999999999999")
        self.assertEqual(self.rows("media.search",origin="MACHINE"),[])

    def test_copy_mutation_nonzero_exit_and_wrong_kind_not_published(self):
        bad=self.run_ocr(uri=self.uri(self.wav))
        self.assertEqual(bad["state"],"FAILED")
        self.assertEqual(self.run_ocr(language="../en")["state"],"FAILED")
        self.assertEqual(self.runner.calls,[])
        self.runner.corrupt=True
        bad=self.run_ocr()
        self.assertEqual(bad["state"],"FAILED")
        self.assertIn("输入副本",bad["error"])
        self.runner.corrupt=False
        self.runner.code=4
        self.assertEqual(self.run_ocr()["state"],"FAILED")
        self.assertEqual(self.rows("media.search",origin="MACHINE"),[])
        orders=self.call("tools.orders",tool="tesseract")["items"]
        self.assertEqual([r["state"] for r in orders],["REJECTED","REJECTED"])
        self.assertEqual([r["outputs"] for r in orders],[2,0])

    def test_malformed_machine_geometry_and_end_marker(self):
        import io
        info=dict(category="image",display_width=96,display_height=48)
        first=b'{"type":"header","language":"en-US","engine":"vision","width":96,"height":48,"orientation":"display","frame":0}\n'
        valid=b'{"type":"caption","text":"correct","rect_ppm":[0,0,40,5000]}\n'
        end=b'{"type":"complete"}\n'
        for data in [first,first+valid,first+valid.replace(b"40",b"-1")+end,first+valid+end+valid,first.replace(b"96",b"92")+end]:
            with self.assertRaises(Fault):
                list(captions.apple(io.BytesIO(data),"vision","en-US",info,lambda:None))
