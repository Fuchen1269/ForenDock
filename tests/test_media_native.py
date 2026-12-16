"""G30 · the real first-party helper. Only locally generated text and speech go into the case."""
from __future__ import annotations

import re
import subprocess
import sys
import time
import unittest
from pathlib import Path

from forendock.audiovisual.provider import NATIVE
from forendock.protocol import ROOT
from tests.device_cases import DeviceCase
from tests.s15_cases import identity

CARD = ROOT/"apps/desktop/src-tauri/target/debug/media-card"


@unittest.skipUnless(sys.platform=="darwin" and NATIVE.is_file(),"未构建本机媒体识别程序")
class NativeMedia(DeviceCase):
    def languages(self,engine):
        self.s.tools.which=lambda name:None
        status=next(r for r in self.rows("media.status") if r["engine"]==engine)
        if not status["languages"]:
            self.skipTest(status["reason"])
        return status["languages"]

    def recognize(self,file,engine,language):
        self.inputs[file]=identity(file)
        self.submit(warnings=None)
        uri=self.ws.db.execute("SELECT uri FROM nodes WHERE path=?",(str(file),)).fetchone()[0]
        job=self.call("media.process",uri=uri,engine=engine,language=language)
        end=time.monotonic()+200
        while job["state"] in ("QUEUED","RUNNING") and time.monotonic()<end:
            time.sleep(.08)
            job=self.call("job.get",id=job["id"])
        self.assertEqual(job["state"],"SUCCEEDED",job)
        self.assertEqual(job["warnings"],0,job)
        self.assertTrue({"profile","copy","verify","invoke","recheck","derive","locate","publish"}<=job["stages"].keys())
        records=self.rows("media.search",uri=uri,origin="MACHINE")
        self.assertEqual(len(records),job["captions"])
        self.assertGreater(len(records),0)
        order=self.call("tools.order",id=job["order"])
        self.assertEqual(order["order"]["state"],"MANAGED")
        row=records[0]
        self.call("media.review",id=row["id"],version=0,decision="CONFIRMED",operator="合成样本复核",
                  reason="字卡或已知朗读文本")
        self.call("questions.import",text="Q1 复核文字")
        proof=dict(kind="media",id=row["id"],version=1)
        args=dict(qid="Q1",value=row["text"],uri=uri,evidence=proof,offset=row["location"].get("offset",0))
        self.assertEqual(self.call("answer.verify",**args)["verification"],"REVIEW_MATCH")
        self.unchanged()
        return records

    def test_system_vision(self):
        if "en-US" not in self.languages("vision") or not CARD.is_file():
            self.skipTest("无本地 en-US 识别或未编译图片样本构造器")
        text="FD CASE 2468"
        image=self.root/"board.png"
        subprocess.run([CARD,image,text],shell=False,cwd=self.root,timeout=25,check=True)
        rows=self.recognize(image,"vision","en-US")
        self.assertIn(text," ".join(r["text"] for r in rows))
        left,top,right,bottom=rows[0]["location"]["pixels"]
        self.assertTrue(0<=left<right<=1280 and 0<=top<bottom<=280)

    def test_system_recording(self):
        if "zh_CN" not in self.languages("speech"):
            self.skipTest("本机未安装简体中文模型")
        voices=subprocess.run(["/usr/bin/say","-v","?"],shell=False,cwd=self.root,timeout=15,
                              check=True,capture_output=True).stdout.decode()
        if not re.search(r"^Tingting\b[^\r\n]*\szh_CN\b",voices,re.M):
            self.skipTest("本机没有中文合成语音")
        sample=self.root/"note.wav"
        subprocess.run(["/usr/bin/say","-v","Tingting","--file-format=WAVE","--data-format=LEI16@16000",
                        "-o",sample,"今天是星期三。北京欢迎你。现在是下午三点。"],
                       shell=False,cwd=self.root,timeout=30,check=True)
        rows=self.recognize(sample,"speech","zh_CN")
        self.assertIn("北京欢迎你","".join(r["text"] for r in rows))
        with sample.open("rb") as f:
            for row in rows:
                p=row["location"]
                self.assertEqual(p["bytes"],(p["end_frame"]-p["first_frame"])*2)
                f.seek(p["offset"])
                self.assertEqual(len(f.read(p["bytes"])),p["bytes"])
