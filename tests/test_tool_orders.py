"""S6. Only deterministic mock executors run. Copies, reports and case indexing use production code."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from forendock.protocol import Fault, encode
from forendock.service import Service
from forendock.workspace import digest
from scripts.blind_collect import pages
from tests.s15_cases import identity
from tests.test_handoff import manifest, reports
from tests.test_tool_hub import FakeRunner


class Capture(FakeRunner):
    code = 0
    raw = b"\xff"+b"sample=\tvalue\n"*8000+"末尾".encode()

    def capture(self,args,*,timeout,cwd,out):
        self.calls.append((args,timeout))
        if cwd!=Path(args[-1]).parent:
            raise AssertionError("wrong work directory")
        out.write(self.raw)
        return self.code


class OrderTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.runner = Capture()
        self.s = Service(self.base/"case",runner=self.runner,which=lambda _:None)
        self.addCleanup(lambda:self.s.close())
        self.ws = self.s.ws
        self.src = self.base/"renamed.odd"
        self.src.write_bytes(bytes(range(256))*10)
        self.inputs = {self.src:identity(self.src)}
        self.addCleanup(lambda:self.assertEqual(self.inputs,{p:identity(p) for p in self.inputs}))
        self.node = self.ws.register(self.src,kind="raw")
        self.uri = self.node["uri"]

    def call(self,method,**params):
        data = self.s.call(method,params)["data"]
        self.assertLessEqual(len(encode(data)),4000)
        return data

    def state(self,order):
        return self.call("tools.order",id=order)["order"]["state"]

    def bind(self,tool,name):
        entry = self.base/name
        entry.write_bytes(b"not an executable")
        entry.chmod(0o700)
        self.call("tools.set_path",id=tool,path=str(entry))
        return entry

    def prepare(self):
        return self.call("tools.launch",id="winhex",uri=self.uri,prepare=True)["order"]

    def finish(self,order,**opts):
        args = dict(id=order,product="合成报告 A",build="test.1",reviewer="复核甲",reason="离线核对输出")
        return self.call("tools.finish",**{**args,**opts})

    def manifest(self,sha=None):
        folder = self.base/"包"
        doc = manifest(reports(folder,("json","csv")))
        doc["upstream"]["source_group_sha256"] = sha or self.node["sha256"]
        path = folder/"清单.fd"
        path.write_bytes(encode(doc))
        for f in folder.rglob("*"):
            if f.is_file():
                self.inputs[f] = identity(f)
                if f!=path:
                    self.ws.register(f,kind="unknown")
        return self.ws.register(path,kind="unknown")["uri"]

    def test_prepare_end_manage_compare_reopen_revert(self):
        preview = self.call("tools.launch",id="winhex",uri=self.uri)
        self.assertFalse(preview["executed"])
        self.assertEqual(self.call("tools.orders")["items"],[])
        order = self.prepare()
        self.assertEqual(self.state(order),"PREPARED")
        manifest_uri = self.manifest()
        version = self.s.mobile.store.version()
        request = dict(uri=manifest_uri,order=order,expected_version=version,reason="比对原始编号",align=True)
        with self.assertRaisesRegex(Fault,"结束"):
            self.call("handoff.apply",**request)
        with self.assertRaisesRegex(Fault,"构建"):
            self.finish(order,manifest=manifest_uri,build="other")
        self.assertEqual(self.finish(order,manifest=manifest_uri)["state"],"MANAGED")
        applied = self.call("handoff.apply",**request)
        self.assertEqual(applied["order"],order)
        self.assertEqual(applied["rows_mapped"],2)
        self.assertEqual(self.state(order),"COMPARABLE")
        self.assertEqual(self.runner.calls,[])
        self.s.close()
        self.s = Service(self.base/"case",runner=self.runner,which=lambda _:None)
        self.ws = self.s.ws
        rows = list(pages(self.s,"tools.order",dict(id=order)))
        self.assertEqual([r["value"]["state"] for r in rows if r["section"]=="history"],
                         ["PREPARING","PREPARED","ENDED","MANAGED","COMPARABLE"])
        self.assertEqual(len([r for r in rows if r["section"]=="outputs"]),4)
        self.assertEqual(len([r for r in rows if r["section"]=="reports"]),2)
        self.call("handoff.revert",id=applied["id"],reason="变更",expected_version=applied["state_version"])
        self.assertEqual(self.state(order),"REVERTED")
        with self.assertRaises(Fault):
            self.finish(order)

    def test_changed_input_identity_or_copy_or_handoff_before_return(self):
        order = self.prepare()
        with self.assertRaisesRegex(Fault,"上游"):
            self.finish(order,manifest=self.manifest("a"*64))
        with self.assertRaisesRegex(Fault,"原件"):
            self.finish(order,outputs=[self.uri])
        for i in range(3):
            ident = self.prepare()
            ref = self.ws.require("tool_order",ident)["copies"][i]
            path = self.ws.derived/ref["relative"]
            path.write_bytes(path.read_bytes())
            with self.assertRaisesRegex(Fault,"副本"):
                self.finish(ident)
            self.assertEqual(self.state(ident),"STALE")
        self.assertEqual(self.runner.calls,[])

    def test_no_output_operator_and_launcher_are_different(self):
        self.bind("winhex","WinHex")
        started = self.call("tools.launch",id="winhex",uri=self.uri,execute=True)
        ident = started["order"]
        self.assertEqual(self.state(ident),"STARTED")
        with self.assertRaisesRegex(Fault,"产品"):
            self.finish(ident)
        self.assertEqual(self.finish(ident,product="WinHex")["state"],"ENDED")
        doc = self.ws.require("tool_order",ident)
        self.assertFalse(doc["attestation"]["external"])
        self.assertTrue(doc["issues"])
        self.assertEqual(len(self.runner.calls),1)

    def test_s6_streamed_capture_full_output_including_invalid_bytes_and_provenance(self):
        exe = self.bind("tsk","mmls")
        self.call("tools.probe",id="tsk")
        reply = self.call("tools.run",id="tsk",uri=self.uri)
        self.assertTrue(reply["partial"])
        doc = self.ws.require("tool_order",reply["order"])
        self.assertEqual(doc["product"]["entry_sha256"],digest(exe))
        self.assertEqual(doc["product"]["build"],"2.4.0")
        self.assertEqual(doc["state"],"MANAGED")
        self.assertNotIn("reports",doc)
        self.assertEqual(doc["returncodes"],[0])
        raw,summary = doc["outputs"]
        self.assertEqual(self.ws.resolve(raw["uri"]).read_bytes(),Capture.raw)
        self.assertEqual(json.loads(self.ws.resolve(summary["uri"]).read_bytes())["output"],raw)
        for item in doc["outputs"]:
            path = self.ws.resolve(item["uri"])
            self.assertEqual(item["sha256"],digest(path))
            self.assertIn("revision",self.ws.require("analysis",item["uri"]))
            proof = json.loads(Path(str(path)+".provenance.json").read_bytes())
            self.assertEqual((proof["source"],proof["details"]["order"]),(self.uri,doc["id"]))
        self.runner.code = 7
        bad = self.call("tools.run",id="tsk",uri=self.uri)
        self.assertFalse(bad["available"])
        other = self.ws.require("tool_order",bad["order"])
        self.assertEqual(other["state"],"REJECTED")
        self.assertEqual(other["outputs"][0]["role"],"diagnostic")
        self.assertEqual(other["returncodes"],[7])
        self.assertEqual(len(self.call("tools.orders",tool="tsk")["items"]),2)

    def test_late_copy_change_blocks_publication(self):
        order = self.prepare()
        marker = self.manifest()
        self.finish(order,manifest=marker)
        path = self.ws.derived/self.ws.require("tool_order",order)["copies"][0]["relative"]
        path.write_bytes(b"external replacement")
        with self.assertRaisesRegex(Fault,"副本"):
            self.call("handoff.apply",uri=marker,order=order,expected_version=self.s.mobile.store.version(),
                      align=True,reason="复核")
        self.assertEqual(self.call("handoff.list")["items"],[])

    def test_s6_each_registered_metadata_template_and_gui_prepare_only(self):
        from forendock.tools import CLI_FORMATS, METADATA_BINARY
        from scripts.fixture_disks import fat_image
        from scripts.gen_fixtures import OUTPUT
        import zipfile
        files = {"raw":(self.base/"磁盘",fat_image()),"ewf":(self.base/"不完整",b"EVF\x09\r\n\xff\x00"),
                 "jpeg":(self.base/"照片",(OUTPUT/"sample/label.jpg").read_bytes()),
                 "pcap":(self.base/"数据",(OUTPUT/"sample/trace.pcap").read_bytes()),
                 "sqlite":(self.base/"应用",(OUTPUT/"sample/ledger.sqlite").read_bytes())}
        catalog = {}
        for kind,(path,raw) in files.items():
            path.write_bytes(raw)
            self.inputs[path] = identity(path)
            catalog[kind] = self.ws.register(path,kind=kind)
        bundle = self.base/"课件"
        with zipfile.ZipFile(bundle,"w") as archive:
            archive.writestr("docs/例子.txt",b"synthetic")
        self.inputs[bundle] = identity(bundle)
        catalog["zip"] = self.ws.register(bundle,kind="zip")
        templates = {"tsk":"raw","tsk-fls":"raw","ewfmount":"ewf","qemu-img":"raw","7zz":"zip",
                     "exiftool":"jpeg","capinfos":"pcap","tshark":"pcap"}
        self.assertEqual(set(templates),set(CLI_FORMATS))
        self.runner.raw = b"synthetic=17"
        for tool,kind in templates.items():
            with self.subTest(tool=tool):
                program = self.bind(tool,METADATA_BINARY.get(tool,tool))
                self.runner.code = int(kind=="ewf")
                source = catalog[kind]
                out = self.call("tools.run",id=tool,uri=source["uri"])
                doc = self.ws.require("tool_order",out["order"])
                self.assertEqual(doc["state"],"REJECTED" if kind=="ewf" else "MANAGED")
                self.assertEqual(doc["source"]["sha256"],source["sha256"])
                self.assertEqual(out["available"],kind!="ewf")
                self.assertNotIn("handoff",doc)
                argv,timeout = self.runner.calls[-1]
                self.assertEqual(argv[0],str(program))
                self.assertTrue(Path(argv[-1]).is_relative_to(self.ws.derived))
                self.assertFalse(Path(argv[-1]).exists())
                self.assertEqual(timeout,15)
                for ref in doc["outputs"]:
                    raw = self.ws.resolve(ref["uri"])
                    self.assertEqual(ref["sha256"],digest(raw))
                    self.assertEqual(json.loads(Path(str(raw)+".provenance.json").read_bytes())["source"],source["uri"])
        self.assertEqual(len(self.runner.calls),8)
        for tool,kind in (("dbeaver","sqlite"),("fqlite","sqlite"),("wireshark-gui","pcap")):
            output = self.call("tools.launch",id=tool,uri=catalog[kind]["uri"],prepare=True)
            self.assertFalse(output["executed"])
            self.assertEqual(self.state(output["order"]),"PREPARED")
        self.assertEqual(len(self.runner.calls),8)
