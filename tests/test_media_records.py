"""G30 · detached media records, byte-level replay, negatives and changing input versions."""
from __future__ import annotations

import io
import json
import struct
import threading
import wave
from pathlib import Path
from unittest.mock import patch

from forendock.audiovisual import captions,profile
from forendock.protocol import Fault
from forendock.workspace import digest
from scripts.gen_fixtures import jpeg,png
from tests.device_cases import DeviceCase


def recording(n=48000):
    out=io.BytesIO()
    with wave.open(out,"wb") as audio:
        audio.setparams((2,2,16000,n,"NONE",""))
        audio.writeframes(b"".join(struct.pack("<hh",i%20000,-(i%20000)) for i in range(n)))
    body=out.getvalue()
    extra=b"JUNK"+struct.pack("<I",3)+b"fd!\0"
    return b"RIFF"+struct.pack("<I",len(body)-8+len(extra))+body[8:36]+extra+body[36:]


def tsv(text):
    return (captions.TSV+b"\n1\t1\t0\t0\t0\t0\t0\t0\t96\t48\t-1\t\n"
        b"5\t1\t1\t1\t1\t1\t12\t12\t36\t12\t96.750\t"+text.encode()+b"\n")


class MediaCase(DeviceCase):
    def uri(self,path):
        return self.ws.db.execute("SELECT uri FROM nodes WHERE path=? AND is_current=1",(str(path),)).fetchone()[0]

    def attach(self,target,file,**params):
        job=self.call("media.attach",uri=self.uri(target),source=self.uri(file),wait=True,**params)
        self.assertEqual(job["state"],"SUCCEEDED",job)
        return job


class RecordTests(MediaCase):
    def test_manual_region_changing_correction_and_typed_answer(self):
        path=self.file("dup.renamed",png())
        self.submit()
        uri=self.uri(path)
        self.call("questions.import",text="Q1 图中编号")
        point=dict(rect_ppm=[125000,250000,500000,750000])
        record=self.call("media.record",uri=uri,operator="甲",text=" 甲\n乙 ",location=point)
        row,=self.rows("media.search",id=record["id"])
        self.assertEqual(row["origin"],"MANUAL")
        self.assertEqual(row["text"]," 甲\n乙 ")
        self.assertEqual(row["location"]["pixels"],[12,12,48,36])
        args=dict(qid="Q1",value="B",uri=uri,evidence=dict(kind="media",id=row["id"],version=1))
        self.assertFalse(self.call("answer.verify",**args)["accepted"])
        with self.assertRaises(Fault):
            self.call("media.record",uri=uri,operator="甲",text="x",location=dict(rect_ppm=[1,2,3,10**6+1]))
        self.call("media.review",id=row["id"],version=0,operator="乙",decision="CORRECTED",
                  reason="对照原图左侧区域",correction="B")
        self.assertEqual(self.rows("media.search",uri=uri,filter="甲\n乙",state="CORRECTED")[0]["text"]," 甲\n乙 ")
        self.assertEqual(self.call("answer.verify",**args)["verification"],"REVIEW_MATCH")
        answer=self.call("answer.submit",**args,command="局部核对")
        self.assertEqual(answer["verification"]["media"],dict(id=row["id"],version=1))
        self.assertEqual(self.call("answer.evidence",id=answer["id"])["state"],"CURRENT")
        for change in ({"version":0,"decision":"CONFIRMED"},{"version":1,"decision":"CORRECTED"}):
            with self.assertRaises(Fault):
                self.call("media.review",id=row["id"],operator="丁",reason="复看",**change)
        self.call("media.review",id=row["id"],version=1,operator="丙",decision="DISMISSED",reason="方向有歧义")
        reviews=self.rows("media.inspect",uri=uri,section="reviews")
        self.assertEqual([r["decision"] for r in reviews],["CORRECTED","DISMISSED"])
        self.assertEqual(reviews[1]["previous"],reviews[0]["seal"])
        self.assertNotEqual(self.call("answer.evidence",id=answer["id"])["state"],"CURRENT")
        self.assertEqual(self.call("questions.list")["items"][0]["state"],"STALE")
        self.assertEqual(answer["related"][0]["uri"],record["output_uri"])

    def test_only_matching_media_ref_changes_and_every_review_link_is_checked(self):
        path=self.file("same",png())
        self.submit()
        uri=self.uri(path)
        self.call("questions.import",text="Q1 图中编号")
        def record(operator):
            row=self.call("media.record",uri=uri,operator=operator,text="W17",
                          location=dict(rect_ppm=[0,0,500000,500000]))
            return row["id"]
        def review(item,n):
            return self.call("media.review",id=item,version=n,operator="复核者",reason="确认笔画",decision="CONFIRMED")
        uid,sibling=record("A"),record("B")
        review(uid,0)
        review(uid,1)
        args=dict(qid="Q1",value="W17",uri=uri,evidence=dict(kind="media",id=uid,version=2))
        answer=self.call("answer.submit",**args,command="图上核对")
        review(sibling,0)
        self.assertEqual(self.call("questions.list")["items"][0]["state"],"SUBMITTED")
        self.assertEqual(self.call("answer.evidence",id=answer["id"])["state"],"CURRENT")
        with self.ws.transaction():
            self.ws.db.execute("UPDATE media_reviews SET body=json_set(body,'$.operator','第三人') WHERE id=? AND version=1",
                               (uid,))
        self.assertFalse(self.call("answer.verify",**args)["accepted"])
        self.assertEqual(self.call("answer.evidence",id=answer["id"])["state"],"STALE")
        with self.assertRaisesRegex(Fault,"复核链"):
            review(uid,2)
        self.unchanged()

    def test_case_search_inquiry_and_signature_follow_review_versions(self):
        path=self.file("not_a_photo.doc",png())
        self.submit()
        uri=self.uri(path)
        self.call("questions.import",text="Q1 [ai_forensics] 识读图片中的标签")
        args=dict(uri=uri,text="B??",operator="甲",location=dict(rect_ppm=[0,0,10**6,10**6]))
        uid=self.call("media.record",**args)["id"]
        def search(text,**options):
            job=self.call("analysis.find",scope="media",query=text,uri=uri,wait=True,**options)
            self.assertEqual(job["state"],"SUCCEEDED",job)
            return job
        def inquiry(**query):
            job=self.call("investigation.start",qid="Q1",uri=uri,wait=True,**query)
            self.assertEqual(job["state"],"SUCCEEDED",job)
            return job
        old=search("B??")
        self.assertEqual(self.rows("analysis.found",id=old["id"])[0]["state"],"UNREVIEWED")
        self.assertEqual(inquiry(query="B??",scope="media")["candidates"],0)
        self.call("media.review",id=uid,version=0,decision="CORRECTED",correction="B43",operator="乙",reason="逐字核对原图 B43")
        with self.assertRaises(Fault):
            self.call("analysis.found",id=old["id"])
        self.assertEqual(search("B??")["hits"],1)
        self.assertEqual(inquiry(query="B??",scope="media")["candidates"],0)
        # An unrestricted literal search must also keep coincidental matches in the
        # review ID, URI and digests. Derive the full expectation from its stored fields.
        saved=json.loads(self.ws.db.execute("SELECT body FROM media_reviews WHERE id=? AND version=1",(uid,)).fetchone()[0])
        matches=self.rows("analysis.found",id=search("B43")["id"])
        expected=[(["review",k],v) for k,v in saved.items() if "b43" in str(v).casefold()]
        self.assertCountEqual([(m["path"],m["value"]) for m in matches],expected)
        self.assertIn((["review","reason"],"逐字核对原图 B43"),expected)
        row,=self.rows("analysis.found",id=search("B43",field="correction")["id"])
        self.assertEqual((row["media_id"],row["version"],row["path"]),(uid,1,["review","correction"]))
        job=inquiry()
        self.assertEqual(job["candidates"],1,job)
        candidate,=self.rows("investigation.get",id=job["id"],section="candidates")
        self.assertEqual(candidate["value"],"B43")
        ref=dict(id=job["id"],candidate=0,digest=candidate["digest"])
        self.assertTrue(self.call("investigation.verify",**ref)["signable"])
        signed=self.call("investigation.sign",**ref,reviewer="复核员",reason="已核对区域")
        self.assertEqual(signed["verification"]["level"],"REVIEW_MATCH")
        self.assertTrue(self.s.reports.snapshot(True))
        self.call("media.review",id=uid,version=1,decision="DISMISSED",operator="丙",reason="重看后存在歧义")
        with self.assertRaises(Fault):
            self.s.reports.snapshot(True)
        self.assertEqual(inquiry()["candidates"],0)

    def test_caption_bytes_and_isolated_failures(self):
        long="文"*5000+"  00123456789123456789  "
        srt=(b"1\r\n00:00:00,001 --> 00:00:00,025\r\n"+long.encode()+b"\r\n\r\n"
             b"2\n00:00:00,200 --> 00:00:05,000\nout\n\n"
             b"3\n00:00:01,002 --> 00:00:01,003\n\xff\n\n"
             b"4\n00:00:01,333 --> 00:00:02,100\none\ntwo\n\n5\nmissing\n\n6\n00:00:02,110 --> 00:00:02,120\naccepted")
        wav=recording()
        file=self.file("b/c.all",srt)
        target=self.file("b/recording.bin",wav)
        self.submit(warnings=None)
        job=self.attach(target,file)
        self.assertEqual((job["captions"],job["warnings"],job["partial"]),(3,3,True))
        uri=self.uri(target)
        a,b,c=self.rows("media.search",uri=uri,origin="IMPORTED")
        self.assertEqual((a["text"],b["text"]),(long,"one\ntwo"))
        self.assertEqual((a["offset"],a["bytes"]),(0,srt.find(b"\r\n\r\n")+2))
        self.assertEqual((a["location"]["offset"],a["location"]["bytes"]),(56+4*16,24*16*4))
        self.assertEqual(struct.unpack_from("<hh",wav,b["location"]["offset"]),(1328,-1328))
        self.assertEqual(b["location"]["end_frame"],33600)
        self.assertEqual(self.rows("media.search",filter="00123456789123456789"),[a])
        issues=self.rows("media.inspect",uri=uri,section="issues")
        self.assertEqual(len(issues),3)
        self.assertIn(b"\xff",srt[issues[1]["offset"]:][:issues[1]["bytes"]])
        output=self.ws.resolve(job["output_uri"])
        proof=json.loads(output.with_name(output.name+".provenance.json").read_bytes())
        self.assertEqual(proof["details"]["input"]["sha256"],digest(file))
        self.assertEqual(proof["source_sha256"],digest(target))
        self.assertEqual(proof["sha256"],digest(output))
        self.call("media.review",id=b["id"],operator="丁",reason="已听取该句",decision="CONFIRMED",version=0)
        self.call("questions.import",text="Q1 对照")
        ref=dict(kind="media",id=b["id"],version=1)
        multiline=self.call("answer.verify",qid="Q1",uri=uri,evidence=ref,value=b["text"],offset=b["location"]["offset"])
        self.assertFalse(multiline["accepted"])
        self.assertIn("单行",multiline["issues"][0])
        self.call("media.review",id=c["id"],operator="丁",reason="听取完整区间",decision="CONFIRMED",version=0)
        ref=dict(kind="media",id=c["id"],version=1)
        self.assertFalse(self.call("answer.verify",qid="Q1",uri=uri,evidence=ref,value=c["text"],offset=0)["accepted"])
        self.assertTrue(self.call("answer.verify",qid="Q1",uri=uri,evidence=ref,value=c["text"],
                                  offset=c["location"]["offset"])["accepted"])
        self.unchanged()
        self.file("b/c.all","1\n00:00:01,001 --> 00:00:01,003\nnew")
        self.call("case.import",path=str(file),wait=True)
        self.assertEqual(self.rows("media.search",uri=uri,origin="IMPORTED"),[])
        with self.assertRaises(Fault):
            self.ws.resolve(job["output_uri"])

    def test_webvtt_header_comment_and_exact_oversize_recovery(self):
        target=self.file("a.bin",recording())
        other=self.file("notes.001",b"\xef\xbb\xbfWEBVTT\n\nNOTE x\n\n"
                        b"1\n00:00.100 --> 00:00.300\n"+b"!"*(1024*1024+100)+
                        b"\n\ncue-7\n00:00.501 --> 00:00.605 align:start\n <i> line </i> \n")
        self.submit(warnings=None)
        job=self.attach(target,other)
        self.assertEqual((job["captions"],job["warnings"]),(1,1))
        row,=self.rows("media.search",origin="IMPORTED")
        self.assertEqual((row["identifier"],row["settings"],row["text"]),("cue-7","align:start"," <i> line </i> "))
        self.assertEqual(row["location"]["first_frame"],8016)
        self.assertEqual(len(self.rows("media.inspect",uri=self.uri(target),section="details")),3)

    def test_imported_tsv_page_geometry_and_mismatched_target(self):
        image=self.file("picture.dat",png())
        other=self.file("foreign.jpeg",jpeg())
        text=self.file("unknown.bin",tsv("姓名\t编号  "))
        self.submit()
        self.assertFalse(self.attach(image,text)["partial"])
        bad=self.attach(other,text)
        self.assertTrue(bad["partial"])
        self.assertEqual(bad["captions"],0)
        row,=self.rows("media.search",origin="IMPORTED")
        self.assertEqual((row["text"],row["confidence_raw"]),("姓名\t编号  ","96.750"))
        self.assertEqual(row["location"]["pixels"],[12,12,48,24])
        self.assertEqual(row["location"]["rect_ppm"],[125000,250000,500000,500000])
        other_doc,=self.rows("media.search",uri=self.uri(other),origin="ORIGINAL",filter="FD-CAM")
        self.assertEqual(other_doc["type"],"exif")
        self.assertEqual(self.call("media.inspect",uri=self.uri(other))["items"][0]["display_width"],272)
        tags=self.rows("media.inspect",uri=self.uri(other),section="tags")
        model,=[r for r in tags if r.get("key")=="Model"]
        self.assertEqual(model["text"],"FD-CAM\0")
        self.assertEqual(other.read_bytes()[model["offset"]:][:model["bytes"]],b"FD-CAM\0")
        self.assertTrue(any(r.get("key")=="GPSLongitude" and r.get("rationals") for r in tags))

    def test_pause_cancel_restart_and_target_version(self):
        target=self.file("test.wav",recording())
        text=self.file("test.srt",b"1\n00:00:00,000 --> 00:00:01,010\nline")
        self.submit()
        entered,release=threading.Event(),threading.Event()
        actual=captions.timed
        def stop(*args):
            yield from actual(*args)
            entered.set()
            release.wait(5)
        with patch.object(captions,"timed",stop):
            job=self.call("media.attach",uri=self.uri(target),source=self.uri(text))
            self.assertTrue(entered.wait(5))
            self.assertFalse(self.rows("media.search",origin="IMPORTED"))
            self.call("job.pause",id=job["id"])
            release.set()
            self.s.engine.scheduler.submit(lambda:None).result(timeout=5)
        self.assertEqual(self.call("job.get",id=job["id"])["state"],"PAUSED")
        self.assertFalse(self.rows("media.search",origin="IMPORTED"))
        self.call("job.cancel",id=job["id"])
        self.s.close()
        self.open()
        out=self.call("job.resume",id=job["id"],wait=True)
        self.assertEqual((out["state"],out["captions"],out["attempts"]),("SUCCEEDED",1,2))
        self.unchanged()
        self.file("test.wav",recording(30000))
        self.call("case.import",path=str(target),wait=True)
        with self.assertRaises(Fault):
            self.call("job.retry",id=job["id"])
        self.assertEqual(self.rows("media.search",origin="IMPORTED"),[])

    def test_overlapping_tags_preserve_positions_and_wav_multiple_blocks(self):
        count=24
        start=8+2+12*count+4
        value=b"abc"*1000
        header=b"II*\0"+struct.pack("<IH",8,count)
        tag=struct.pack("<HHII",270,2,len(value),start)
        raw=header+tag*count+bytes(4)+value
        rows=[]
        info=profile.describe(io.BytesIO(raw),len(raw),rows.append)
        fields=[r for r in rows if "tag" in r]
        self.assertEqual(len(fields),count)
        self.assertTrue(info["issues"])
        self.assertTrue(any(r.get("raw_reference") for r in fields))
        self.assertLessEqual(sum(len(r.get("text","")) for r in fields),4*len(raw))
        for r in fields:
            self.assertEqual(raw[r["offset"]:r["offset"]+r["bytes"]],value)
        overlap=header+tag*count+struct.pack("<I",10)+value
        rows=[]
        profile.describe(io.BytesIO(overlap),len(overlap),rows.append)
        self.assertTrue(any("范围重叠" in r.get("issue","") for r in rows))
        wave=recording(27)
        info=profile.describe(io.BytesIO(wave),len(wave))
        self.assertEqual(info["duration_ms"],2)
        pos=profile.location(info,dict(time=[1,1000,27,16000]))
        self.assertEqual((pos["first_frame"],pos["end_frame"]),(16,27))
        self.assertEqual(pos["offset"]+pos["bytes"],len(wave))
        wav=wave+b"data"+struct.pack("<I",4)+bytes(4)
        wav=wav[:4]+struct.pack("<I",len(wav)-8)+wav[8:]
        rows=[]
        info=profile.describe(io.BytesIO(wav),len(wav),rows.append)
        self.assertIn("error",info)
        self.assertEqual([r["bytes"] for r in rows if r.get("key")=="data"],[27*4,4])
        with self.assertRaises(Fault):
            profile.location(info,dict(start_ms=0,end_ms=1))

    def test_broken_container_fields_and_rational_frames(self):
        title="录音标题"
        data=b"\x03"+title.encode()
        frame=b"TIT2"+bytes((0,0,0,len(data)))+b"\0\0"+data
        raw=b"ID3\4\0\0"+bytes((0,0,0,len(frame)))+frame
        tags=[]
        header=profile.describe(io.BytesIO(raw),len(raw),tags.append)
        self.assertEqual(header["id3"],[4,0])
        self.assertEqual(tags[0]["text"],title)
        for damaged in (raw[:9],raw[:-1],b"RIFF\0\0\0\0WAVE",png()[:31],jpeg()[:20]):
            self.assertTrue(profile.describe(io.BytesIO(damaged),len(damaged)).get("error"))
        info=profile.describe(io.BytesIO(recording()),len(recording()))
        pos=profile.location(info,dict(time=[1,3,2,3]))
        self.assertEqual((pos["first_frame"],pos["end_frame"]),(5333,10667))
        for value in ([1,0,4,1],[5,3,2,3],[0,1,100,1],[-1,3,1,3]):
            with self.assertRaises(Fault):
                profile.location(info,dict(time=value))
