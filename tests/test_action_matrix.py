"""S7 / S11. Enumerate the live catalogues and demand a business response for each exposed action."""
from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
import threading
import unittest
import zipfile
from unittest.mock import patch

from forendock.case_search import FileSearch
from forendock.cli import parse
from forendock.commands import ACTIONS, MCP_EXCLUDE, fields
from forendock.mcp import SCHEMA, Session, response
from forendock.protocol import FRAME, METHODS, encode, validate
from scripts.gen_fixtures import OUTPUT
from tests.live_session import LiveSession
from tests.s15_cases import identity
from tests.test_handoff import MID, manifest, reports


class CommandMatrix(unittest.TestCase):
    def test_cli_round_trip_required_and_optional(self):
        values = dict(string="数据 07",literal='原文 "07"',integer=12,boolean=True,
                      object={"键":"字符"},strings=["一","二"],array=[1,"二"])
        checked = set()
        for group,actions in ACTIONS.items():
            for label,method in actions.items():
                with self.subTest(method=method):
                    args, expected = [group,label],{}
                    for name,kind in fields(method).items():
                        dest = name.rstrip("?")
                        value = expected[dest] = values[kind]
                        args.append("--"+dest)
                        if kind!="boolean":
                            args.append(value if kind in ("string","literal") else json.dumps(value))
                    self.assertEqual(parse(args.copy()),(method,expected))
                    for name,kind in fields(method).items():
                        if kind == "literal":
                            dest = name.rstrip("?")
                            index = args.index("--"+dest)
                            escaped = args.copy()
                            text = "前\0后\n" + values[kind]
                            escaped[index:index+2] = ["--"+dest+"-json", json.dumps(text)]
                            self.assertEqual(parse(escaped), (method, {**expected, dest:text}))
                    checked.add(method)
        self.assertEqual(checked,set(METHODS))


class PositiveMatrix(LiveSession):
    def connect(self,scoped):
        self.session = Session(self.case if scoped else self.root)
        self.session.control("initialize",{"protocolVersion":"2025-11-25"})
        cursor = "0"
        self.entries = {}
        self.done = set()
        while cursor is not None:
            listing = self.session.control("tools/list",dict(cursor=cursor))
            self.assertLess(len(encode(response(1,listing))),FRAME)
            for entry in listing["tools"]:
                name = entry["name"]
                for action,method in self.session.tools[name][1].items():
                    self.assertNotIn(method,self.entries)
                    self.entries[method] = name,action,entry["inputSchema"]
            cursor = listing.get("nextCursor")
        self.assertEqual(set(self.entries),{m for m in METHODS if m not in MCP_EXCLUDE
                                           and not (scoped and m.startswith("project."))})

    def rpc(self,method,**values):
        name,action,schema = self.entries[method]
        payload = values.copy()
        if "action" in payload:
            payload["operation"] = payload.pop("action")
        if "action" in schema["properties"]:
            payload["action"] = action
        self.assertTrue(set(schema["required"])<=payload.keys()<=schema["properties"].keys())
        if "oneOf" in schema:
            branch, = [b for b in schema["oneOf"] if b["properties"]["action"]["const"]==action]
            self.assertTrue(set(branch["required"])<=payload.keys()<=set(branch["propertyNames"]["enum"]))
        for k,t in fields(method).items():
            alias = "operation" if k=="action" else k.rstrip("?")
            self.assertEqual(schema["properties"][alias],SCHEMA[t],(method,k))
        request = dict(name=name,arguments=payload)
        self.assertLess(len(encode(request)),FRAME)
        actual,params = self.session.control("tools/call",request)
        self.assertEqual((actual,params),(method,values))
        validate(method,{k:v for k,v in values.items() if k in {x.rstrip("?") for x in METHODS[method]}})
        result = self.session.tool(actual,params,threading.Event())
        obj = self.check_reply(result["structuredContent"])
        self.assertFalse(result["isError"],(method,obj))
        self.assertEqual(obj,json.loads(result["content"][0]["text"]))
        self.assertLess(len(encode(response(1,result))),FRAME-1)
        self.done.add(method)
        return obj["data"]

    def finish(self,ident,ws=None):
        ws = ws or self.service.ws
        with ws.changed:
            self.assertTrue(ws.changed.wait_for(lambda:ws.require("job",ident)["state"] not in ("QUEUED","RUNNING"),12))
        return ws.require("job",ident)

    def demo(self):
        original = self.hub.active
        self.rpc("project.list")
        project = self.rpc("project.create",name="合成范围")
        self.rpc("project.edit",id=project["id"],name="合成范围二")
        example = self.rpc("project.demo")
        demo = self.hub.services[example["project"]]
        job = self.finish(example["job"]["id"],demo.ws)
        self.assertEqual(job["state"],"SUCCEEDED")
        self.assertEqual(job["warnings"],0)
        self.assertTrue(all(self.rpc("analysis.stats")["tracks"].values()))
        entries = list(self.collect("tools.native"))
        track = [entry for entry in entries if entry["view"]=="analysis"]
        self.assertGreaterEqual(len(track),16)
        for entry in track:
            selected = dict(track=entry["track"])
            if entry["kind"]:
                selected["kind"] = entry["kind"]
            found = list(self.collect("analysis.search",**selected))
            self.assertTrue(found,entry)
            self.assertTrue(all(row["track"]==entry["track"] for row in found))
        package = self.hub.call("project.export",dict(id=example["project"]))["data"]["package"]
        self.assertEqual(self.rpc("project.packages",id=example["project"])["items"][0]["package"],package)
        self.assertTrue(self.rpc("project.verify",id=example["project"],package=package)["verified"])
        self.rpc("project.open",id=original)

    def collect(self,method,**args):
        cursor = 0
        while cursor is not None:
            data = self.rpc(method,**args,cursor=cursor)
            yield from data["items"]
            cursor = data["next"]

    def control(self,uri):
        waiting,release = threading.Event(),threading.Event()
        original = FileSearch.rows

        def held(search):
            waiting.set()
            release.wait(8)
            yield from original(search)

        with patch.object(FileSearch,"rows",held):
            job = self.rpc("analysis.find",uri=uri,query="posted",scope="database",force=True)
            ident = job["id"]
            self.assertTrue(waiting.wait(4))
            try:
                self.rpc("job.pause",id=ident)
            finally:
                release.set()
            self.assertEqual(self.finish(ident)["state"],"PAUSED")
            self.rpc("job.cancel",id=ident)
            self.assertEqual(self.rpc("job.get",id=ident)["state"],"CANCELLED")
            resumed = self.rpc("job.resume",id=ident,wait=True)
            self.assertEqual(resumed["state"],"SUCCEEDED")
        self.assertGreater(self.rpc("analysis.found",id=ident)["hits"],0)
        self.rpc("job.list")
        retry = self.rpc("job.retry",id=ident)
        self.assertNotEqual(retry["id"],ident)
        self.assertEqual(retry["retry_of"],ident)
        self.assertEqual(self.finish(retry["id"])["state"],"SUCCEEDED")
        self.assertEqual(self.rpc("analysis.found",id=ident)["items"],
                         self.rpc("analysis.found",id=retry["id"])["items"])

    def actions(self):
        ws = self.service.ws
        folder = ws.imports/"会话"
        folder.mkdir()
        for name in ("label.jpg","disk.raw","ledger.sqlite","computer/volumes/campus.raw"):
            shutil.copyfile(OUTPUT/"sample"/name,folder/name.split("/")[-1])
        with zipfile.ZipFile(folder/"可读.zip","w") as archive:
            archive.writestr("data.txt","合成课件")
        with closing(sqlite3.connect(folder/"records.sqlite")) as db,db:
            db.executescript("""CREATE TABLE mr_chat(msgid,frienduin,senderuin,msg);
                             INSERT INTO mr_chat VALUES(12,'room','user','课堂');""")
        from tests.test_media_records import recording
        (folder/"lecture.bin").write_bytes(recording())
        (folder/"lecture.txt").write_text("WEBVTT\n\n00:00.050 --> 00:00.100\n手工配对")
        (folder/"object.dat").write_bytes(bytes.fromhex("089601"))
        (folder/"build.prop").write_text("ro.product.model=测试终端\n")
        (folder/"contract.json").write_bytes(encode([dict(kind="agreement",amount=13,currency="CNY",unit="yuan")]))
        (folder/"交接.fd").write_bytes(encode(manifest(reports(folder,("json",)))))
        raw = {p:identity(p) for p in folder.rglob("*") if p.is_file()}
        job = self.rpc("case.import",path=str(folder),wait=True)
        self.assertEqual(job["state"],"SUCCEEDED")
        self.rpc("case.status")
        self.rpc("manifest.get")
        self.rpc("events.poll",timeout=0)
        self.rpc("settings.get")
        nodes = {n["name"]:n["uri"] for n in self.collect("vfs.list")}
        uri = nodes["ledger.sqlite"]
        self.rpc("vfs.resolve",uri=uri)
        self.rpc("focus",uri=uri,table="transfers",line=1)
        self.rpc("tools.list")
        order = self.service.call("tools.launch",dict(id="fqlite",uri=uri,prepare=True))["data"]["order"]
        self.assertEqual(self.rpc("tools.orders",tool="fqlite")["items"][0]["id"],order)
        self.assertEqual(self.rpc("tools.order",id=order)["order"]["state"],"PREPARED")
        self.rpc("tools.native")
        self.rpc("analysis.stats")
        obj = self.rpc("analysis.structure",uri=nodes["object.dat"],codec="protobuf")
        self.assertEqual(obj["items"][1]["value"],150)
        self.rpc("activity.groups",platform="android")
        event = self.rpc("activity.events",event="android_property")["items"][0]
        self.rpc("activity.get",run_id=event["run_id"],obs_id=event["obs_id"])
        message = self.rpc("activity.events",event="qq_user_message")["items"][0]
        roster = self.rpc("activity.roster",run_id=message["run_id"],obs_id=message["obs_id"])
        self.assertEqual(roster["summary"]["posters"],1)
        self.rpc("analysis.progress",uri=uri)
        self.rpc("analysis.coverage")
        self.rpc("analysis.timeline")
        self.assertTrue(self.rpc("analysis.timeline",scope="all")["items"])
        photo=nodes["label.jpg"]
        self.assertIn("vision",[r["engine"] for r in self.collect("media.status")])
        self.assertEqual(self.rpc("media.inspect",uri=photo)["items"][0]["format"],"jpeg")
        self.assertTrue(self.rpc("media.similar",uri=photo)["items"][0]["reference"])
        self.assertEqual(self.rpc("media.places",uri=photo)["items"][0]["latitude"],"30.25")
        attached=self.rpc("media.attach",uri=nodes["lecture.bin"],source=nodes["lecture.txt"],wait=True)
        self.assertEqual(attached["captions"],1)
        self.assertEqual(self.rpc("media.search",origin="IMPORTED")["items"][0]["text"],"手工配对")
        facts = self.rpc("analysis.search",kind="disk_entry",uri=nodes["campus.raw"])["items"]
        self.rpc("analysis.detail",id=facts[1]["id"])
        self.rpc("disk.extract",uri=nodes["campus.raw"],offset=facts[1]["offset"],wait=True)
        plan = self.rpc("disk.plan",uri=nodes["campus.raw"])
        self.assertEqual(plan["segments"],1)
        scan = self.rpc("disk.scan",uri=nodes["campus.raw"],wait=True)
        contents = self.rpc("disk.contents",id=scan["id"],state="FILE")
        selected = contents["items"][0]
        extracted = self.rpc("disk.materialize",id=scan["id"],entry=selected["entry"],wait=True)
        self.assertEqual(extracted["value"],selected["sha256"])
        self.rpc("archive.extract",uri=nodes["可读.zip"],entry=1,wait=True)
        self.rpc("micro.run",op="sha256",value="复算")
        self.rpc("gate.compute",kind="sha256",uri=uri,start=0,length=4)
        first = self.rpc("skills.list")["items"][0]
        self.rpc("skills.get",id=first["id"])
        clue = self.rpc("clue.add",text="金额",uri=uri,table="transfers",line=1)
        self.rpc("clue.list")
        self.rpc("clue.delete",id=clue["id"])
        flag = self.service.board.flag(uri,"请复核原始行")
        self.rpc("review.list")
        self.rpc("review.update",id=flag["id"],status="reviewed",note="复核完毕")
        self.rpc("sql.commits",uri=uri)
        self.rpc("sql.snapshot",uri=uri)
        self.rpc("sql.integrity",uri=uri)
        scan = self.rpc("sql.recover",uri=uri,wait=True)
        self.rpc("sql.recovered",id=scan["id"])
        self.rpc("sql.schema",uri=uri)
        self.rpc("sql.extract",uri=uri,table="transfers",line=1,column="reference")
        self.rpc("sql.locate",uri=uri,table="transfers",line=1)
        self.rpc("sql.query",uri=uri,sql="SELECT count(*) FROM transfers")
        self.rpc("sql.finance",uri=uri,table="transfers",column="amount_cents")
        self.control(uri)
        proof = self.rpc("ledger.certify",uris=[nodes["contract.json"]],field="agreed",currency="CNY",unit="yuan",reason="原账")
        self.assertEqual(proof["amount"],"13.00")
        self.rpc("ledger.inspect",proof=proof["proof"])
        self.rpc("questions.import",text="Q1 ledger.sqlite 的 SHA256 前 8 位\nQ2 核对金额")
        self.rpc("questions.list")
        gate = dict(uri=uri,value=ws.node(uri)["sha256"][:8],qid="Q1")
        self.rpc("answer.verify",**gate)
        answer = self.rpc("answer.submit",**gate,command="摘要核算")
        self.rpc("answer.evidence",id=answer["id"])
        self.rpc("answer.list")
        self.rpc("report.preview")
        self.rpc("report.export",format="json")
        picture = self.rpc("human.ask",question="看图",uris=[nodes["label.jpg"]],wait=False)
        self.rpc("human.get",id=picture["id"])
        self.rpc("human.review",question="确认语义",wait=False)
        self.rpc("human.list")
        task = self.rpc("agent.task",host="codex",text="核对",qid="Q2")
        self.rpc("agent.list")
        self.rpc("agent.update",id=task["id"],state="RUNNING")
        work = self.rpc("investigation.start",qid="Q2",uri=uri,task_id=task["id"],scope="database",query="A17",wait=True)
        self.assertEqual(work["state"],"SUCCEEDED")
        self.rpc("investigation.list",qid="Q2")
        candidate = self.rpc("investigation.get",id=work["id"])["items"][0]
        self.assertTrue(self.rpc("investigation.verify",id=work["id"],candidate=candidate["index"],
                                 digest=candidate["digest"])["signable"])
        self.rpc("investigation.review",id=work["id"])
        self.rpc("vm.plan",node="lab",uri=nodes["disk.raw"])
        self.rpc("vm.list")
        self.rpc("vm.detail",node="lab")
        controlled = self.rpc("vm.control",node="lab",action="start",actor="agent")
        self.assertEqual((controlled["mode"],controlled["state"]),("dry-run","preview"))
        manifest_uri = nodes["交接.fd"]
        self.rpc("handoff.inspect",uri=manifest_uri)
        version = self.rpc("mobile.inventory")["state_version"]
        receipt = self.rpc("handoff.apply",uri=manifest_uri,reason="来源确认",expected_version=version)
        self.rpc("handoff.list")
        self.rpc("handoff.contribution",msg_id=MID)
        self.rpc("mobile.threads",section="rooms")
        self.rpc("mobile.messages",msg_id=MID)
        self.rpc("mobile.trace",msg_id=MID)
        self.rpc("mobile.history",uri=uri)
        self.rpc("mobile.diff")
        self.rpc("mobile.links")
        self.rpc("mobile.benchmark",dataset="ex14")
        self.rpc("mobile.template",action="discover",uri=uri)
        self.rpc("mobile.ledger",entries=[dict(kind="agreement",amount="1.00")])
        report = nodes["改过名的文件.dat"]
        self.rpc("mobile.decide",target_id=report,action="confirm_mapping",reason="映射",
                 expected_version=self.service.mobile.store.version(),mapping=dict(canonical_namespace="fixture"))
        self.rpc("mobile.decide",target_id=report,action="revert",reason="撤销",
                 expected_version=self.service.mobile.store.version())
        self.rpc("handoff.revert",id=receipt["id"],expected_version=self.service.mobile.store.version(),reason="复核")
        self.rpc("imports.scan")
        self.assertEqual(raw,{p:identity(p) for p in raw})
        self.assertEqual(self.done,set(self.entries))

    def test_workspace_action_matrix_and_s11(self):
        self.connect(False)
        self.demo()
        self.actions()

    def test_case_action_matrix(self):
        self.connect(True)
        self.actions()

    def test_cancelled_wait_preserves_review_and_scoped_cannot_sign(self):
        from forendock import commands
        from forendock.protocol import Fault
        for scoped in (False,True):
            self.connect(scoped)
            self.assertNotIn("investigation.sign",self.entries)
            signal = threading.Event()
            signal.set()
            request = dict(question="核对线索",wait=True)
            value = self.session.tool("human.review",request,signal)
            self.assertEqual(value["structuredContent"]["data"]["error"],-32800)
            signal.clear()
            received = []
            call = commands.call

            def observe(root,method,*args,**opts):
                reply = call(root,method,*args,**opts)
                if method=="human.review":
                    received.append(reply["data"]["id"])
                    signal.set()
                return reply

            with patch.object(commands,"call",observe):
                value = self.session.tool("human.review",request,signal)
            self.assertEqual(value["structuredContent"]["data"]["error"],-32800)
            ident, = received
            self.assertEqual(self.rpc("human.get",id=ident)["state"],"WAITING_HUMAN")
            self.hub.call("human.respond",dict(id=ident,text="已复核"))
            self.assertEqual(self.rpc("human.get",id=ident)["state"],"RESOLVED")
            with self.assertRaisesRegex(Fault,"授权"):
                self.hub.call("investigation.sign",dict(id=ident,candidate=0,digest="a"*64,reviewer="甲",reason="确认"),
                              capability=self.hub.tokens[self.hub.active])
