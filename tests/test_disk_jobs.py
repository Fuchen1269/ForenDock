"""G28 · controlled case registration, logical file extraction, explicit recovery evidence and resume."""
from __future__ import annotations

import sqlite3
import struct
import threading
import zlib
from contextlib import closing
from unittest.mock import patch

from forendock.disk import volumes
from forendock.protocol import Fault
from scripts.fixture_disks import REPORT,TITLE,extended_image,fat12_image,fat_image
from tests.image_cases import ImageCase,classic,extended,fat_files,sha


class ImageTests(ImageCase):
    def test_both_generations_gpt_file_chain_and_sector_range(self):
        raw = fat_image(gpt=True)
        anchors = []
        for name,builder in (("course.E",classic),("practice.Ex",extended)):
            for i,data in enumerate(builder(raw,sectors=64),1):
                path = self.file(name+f"{i:02d}",data)
            anchors.append(path)
        self.submit()
        for anchor in anchors:
            uri = self.uri(anchor)
            preview = self.call("disk.plan",uri=uri)
            self.assertFalse(preview["verified"])
            self.assertEqual([r["index"] for r in preview["items"]],[1,2])
            scan = self.scan(anchor)
            self.assertEqual(scan["value"],sha(raw))
            self.assertEqual(set(scan["stages"]),{"verify","logical_hash","directory","recheck","complete"})
            self.assertTrue(all(t>=0 for t in scan["stages"].values()))
            self.assertEqual(scan["id"],self.scan(anchor)["id"])
            self.assertEqual(self.items(scan,"partitions")[0]["name"],"LAB")
            self.assertEqual(self.items(scan,"volumes")[0]["format"],"FAT16")
            row, = self.items(scan,path=TITLE)
            folder, = self.items(scan,parent="p1")
            self.assertEqual(folder["path"],"p1/CASE")
            self.assertEqual(self.items(scan,parent=folder["path"],path=TITLE),[row])
            self.assertEqual(self.items(scan,parent="p1",state="FILE"),[])
            self.assertEqual(self.items(scan,parent="p1/CASE",state="DELETED_ENTRY")[0]["short_name"],"?ONE.TXT")
            self.assertTrue(row["locator"]["segment"] in (1,2))
            self.assertEqual((row["bytes"],row["sha256"]),(len(REPORT),sha(REPORT)))
            runs = self.items(scan,"extents",entry=row["entry"])
            self.assertEqual([r["file_offset"] for r in runs],[0,512])
            self.assertEqual(b"".join(raw[r["logical"]:r["logical"]+r["length"]] for r in runs),REPORT)
            out,path,proof = self.output(scan,entry=row["entry"],expected_sha256=sha(REPORT))
            self.assertEqual(set(out["stages"]),{"verify","read","derive","analyze","complete"})
            self.assertEqual(path.read_bytes(),REPORT)
            self.assertEqual(proof["physical_mapping"]["head"],[{k:v for k,v in r.items() if k!="entry"} for r in runs])
            self.assertEqual([r["uri"] for r in proof["segments"]],[r["uri"] for r in preview["items"]])
            fact, = self.call("analysis.search",kind="ledger",uri=out["output_uri"])["items"]
            self.assertEqual(fact["data"]["net"],"30.00")
            selected,path,_ = self.output(scan,offset=500,length=300)
            self.assertEqual(selected["evidence_state"],"LOGICAL_RANGE")
            self.assertEqual(path.read_bytes(),raw[500:800])
            _,partial,_ = self.output(scan,entry=row["entry"],offset=510,length=23)
            self.assertEqual(partial.read_bytes(),REPORT[510:533])
            self.assertEqual(len(self.items(scan,"outputs")),3)
            self.assertEqual(self.items(scan,state="DELETED_ENTRY")[0]["short_name"],"?ONE.TXT")
        self.s.close()
        self.open()
        self.assertEqual(self.items(scan,path=TITLE)[0]["sha256"],sha(REPORT))

    def test_recovery_evidence_candidate_fragment_reuse_and_duplicate_content(self):
        full = b"sample candidate"*64
        cut = b"A"*512+b"B"*300
        docs = [("a.txt",b"same"),("b.txt",b"same"),("c.txt",b"new")]
        raw = fat_files(docs,[(b"ONE    TXT",full,[]),(b"CUT    BIN",cut,[1]),(b"OLD    TXT",b"old",[0])])
        path = self.file("split.001",raw[:10131])
        self.file("split.002",raw[10131:10500])
        self.file("split.003",raw[10500:])
        self.submit()
        scan = self.scan(path,expected_bytes=len(raw))
        self.assertFalse(scan["partial"])
        summary = self.call("disk.contents",id=scan["id"],section="summary")["statistics"]
        self.assertEqual((summary["states"]["FILE"],summary["distinct_file_hashes"]),(3,2))
        candidate, = self.items(scan,state="CANDIDATE")
        fragment, = self.items(scan,state="FRAGMENT")
        consumed, = self.items(scan,state="DELETED_ENTRY")
        self.assertEqual(candidate["assumption"],"contiguous_free_clusters")
        self.assertEqual((fragment["available_bytes"],fragment["bytes"]),(512,len(cut)))
        self.assertNotIn("sha256",consumed)
        for args in (dict(entry=consumed["entry"],accept_candidate=True),dict(entry=candidate["entry"]),
                     dict(offset=len(raw)-10,length=30),dict(entry=10**8),dict(offset=5),dict(entry=0)):
            with self.assertRaises(Fault):
                self.call("disk.materialize",id=scan["id"],**args)
        bad = self.call("disk.materialize",id=scan["id"],entry=candidate["entry"],expected_sha256="a"*64,
                        accept_candidate=True,wait=True)
        self.assertEqual(bad["state"],"FAILED")
        self.assertEqual(self.items(scan,"outputs"),[])
        doc,partial,_ = self.output(scan,entry=fragment["entry"],accept_candidate=True)
        self.assertEqual((doc["evidence_state"],partial.read_bytes()),("UNVERIFIED_CONTENT",cut[:512]))
        doc,recovered,proof = self.output(scan,entry=candidate["entry"],accept_candidate=True,expected_sha256=sha(full))
        self.assertEqual((doc["evidence_state"],recovered.read_bytes()),("VERIFIED_BYTES",full))
        self.assertEqual(proof["selection"]["item"]["state"],"CANDIDATE")
        self.assertNotIn("ledger",[v["type"] for v in self.call("analysis.search",uri=doc["output_uri"])["items"]])

    def test_raw_set_late_arrival_withdraws_derived_and_strict_answers(self):
        raw = fat12_image()
        anchor = self.file("device1/media.001",raw[:500000])
        self.file("device1/media.002",raw[500000:])
        self.file("device9/media.003",b"distractor")
        self.submit()
        doc = self.scan(anchor)
        self.assertTrue(doc["partial"])
        self.assertEqual(len(self.items(doc,"sources")),2)
        report, = self.items(doc,state="FILE")
        out,member,proof = self.output(doc,entry=report["entry"])
        self.assertEqual([e["segment"] for e in proof["physical_mapping"]["head"]],[2,1])
        self.assertEqual(member.read_bytes(),REPORT)
        self.call("questions.import",text="Q1 文件 SHA256 前 8 位")
        answer = self.call("answer.submit",qid="Q1",value=sha(REPORT)[:8],uri=out["output_uri"],command="按原件复核")
        self.assertTrue(answer["accepted"])
        new = self.file("device1/media.003",bytes(512))
        self.call("case.import",path=str(new),wait=True)
        for call in (lambda:self.items(doc),lambda:self.ws.resolve(out["output_uri"]),
                     lambda:self.call("report.export",format="json")):
            with self.assertRaises(Fault):
                call()
        self.assertEqual(self.scan(anchor)["value"],sha(raw+bytes(512)))

    def test_current_sqlite_with_exact_peers_is_visible_only_as_a_coherent_set(self):
        staged = self.base/"writer"
        with closing(sqlite3.connect(staged)) as db:
            db.execute("CREATE TABLE item(id INTEGER PRIMARY KEY,payload)")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA wal_autocheckpoint=0")
            with db:
                db.execute("INSERT INTO item VALUES (42,'仅日志')")
            files = [("chat.sqlite"+ext,staged.with_name(staged.name+ext).read_bytes())
                     for ext in ("","-wal","-shm")]
            files.append(("chat.sqlite-wal-x",b"unrelated"))
        raw = fat_files(files)
        main = self.file("evidence.safe",raw)
        self.submit(warnings=None)
        job = self.scan(main)
        out,path,proof = self.output(job,entry=1)
        self.assertEqual((out["done"],out["evidence_state"]),(3,"CURRENT_FILE"))
        group = self.items(job,"outputs")
        self.assertEqual({item["sha256"] for item in group},{sha(b) for _,b in files[:3]})
        self.assertEqual(self.call("sql.query",uri=out["output_uri"],sql="SELECT max(id),max(payload) FROM item")["rows"],[[42,"仅日志"]])
        second,other,_ = self.output(job,entry=1,expected_sha256=sha(files[0][1]))
        self.assertEqual((path,out["output_uri"]),(other,second["output_uri"]))
        self.s.close()
        self.open()
        self.assertEqual(self.call("sql.query",uri=out["output_uri"],sql="SELECT count(*) FROM item")["rows"],[[1]])

    def test_partial_checkpoint_is_private_and_survives_pause_close_and_resume(self):
        main = self.file("portable.img",extended_image())
        self.submit(warnings=None)
        arrived,gate = threading.Event(),threading.Event()
        scan = volumes.scan
        def hold(image,part,index):
            if index.unit==2:
                arrived.set()
                gate.wait(6)
            return scan(image,part,index)
        with patch.object(volumes,"scan",hold):
            job = self.call("disk.scan",uri=self.uri(main))
            self.assertTrue(arrived.wait(6))
            self.assertEqual(self.ws.require("disk_checkpoint",job["id"])["unit"],1)
            self.call("job.pause",id=job["id"])
            with self.assertRaises(Fault):
                self.items(job)
            gate.set()
            with self.ws.changed:
                self.assertTrue(self.ws.changed.wait_for(
                    lambda:self.ws.require("job",job["id"])["state"]=="PAUSED",6))
        self.s.close()
        self.open()
        done = self.call("job.resume",id=job["id"],wait=True)
        self.assertEqual((done["state"],done["done"],done["cached"]),("SUCCEEDED",3,1))
        self.assertEqual([r["partition"] for r in self.items(done,state="FILE")],[5,5,6,6,7,7])
        self.assertEqual(len(self.items(done,"volumes")),3)
        self.assertEqual(done["distinct_values"],2)

    def test_verify_before_publication(self):
        raw = fat_image()
        ordinary = self.file("good.raw",raw)
        for i,body in enumerate(classic(raw,sectors=64,broken="digest"),1):
            bad = self.file(f"failed.E{i:02}",body)
        self.submit(warnings=None)
        for path,args in ((ordinary,dict(expected_bytes=len(raw)-1)),(ordinary,dict(expected_sha256="f"*64)),(bad,{})):
            job = self.call("disk.scan",uri=self.uri(path),wait=True,**args)
            self.assertEqual((job["state"],job["verified"]),("FAILED",False))
            with self.assertRaises(Fault):
                self.items(job)
        with self.assertRaises(Fault):
            self.call("disk.scan",uri=self.uri(ordinary),expected_sha256="short")

    def test_catalogue_after_old_directory_page_budget(self):
        from scripts.fixture_disks import directory_image
        raw = directory_image(extra=2300,split=True,gbk=True)
        main = self.file("disk.001",raw)
        self.submit(warnings=None)
        job = self.scan(main,expected_sha256=sha(raw))
        row, = self.items(job,path="00002299")
        self.assertEqual((row["state"],row["bytes"],row["sha256"]),("FILE",0,sha(b"")))
        self.assertGreater(row["entry"],2300)
        self.assertEqual(job["counts"]["FILE"],2303)
        _,empty,_ = self.output(job,entry=row["entry"])
        self.assertEqual(empty.read_bytes(),b"")

    def test_invalid_overlapping_chains_and_disagreeing_mirrors(self):
        data = bytearray(fat_files([("first",b"abc"),("second",b"bad"),("third",b"ok")]))
        struct.pack_into("<H",data,18*512+3*32+26,2)
        cross = self.file("first.001",data)
        alternate = bytearray(fat_files([("example",b"abc")]))
        alternate[18*512:18*512]=alternate[512:18*512]
        alternate[16]=2
        struct.pack_into("<H",alternate,19,len(alternate)//512)
        struct.pack_into("<H",alternate,18*512+4,0)
        mirror = self.file("second.001",alternate)
        self.submit(warnings=None)
        one = self.scan(cross,expected_bytes=len(data))
        two = self.scan(mirror,expected_bytes=len(alternate))
        self.assertTrue(one["partial"] and two["partial"])
        self.assertEqual([e["state"] for e in self.items(one)],["UNREADABLE","UNREADABLE","FILE"])
        self.assertEqual(self.items(two)[0]["state"],"UNREADABLE")
        for job in (one,two):
            with self.assertRaises(Fault):
                self.call("disk.materialize",id=job["id"],entry=1)
        self.assertEqual(self.output(one,entry=3)[1].read_bytes(),b"ok")

    def test_fat32_member_larger_than_legacy_extraction_window(self):
        from tests.image_cases import large_fat
        payload = bytes(range(256))*(1<<17)+b"tail"
        raw = large_fat(payload)
        main = self.file("first.001",raw[:100003])
        self.file("first.002",raw[100003:])
        self.submit(warnings=None)
        job = self.scan(main,expected_bytes=len(raw))
        row, = self.items(job)
        self.assertEqual((row["state"],row["sha256"],row["bytes"]),("FILE",sha(payload),len(payload)))
        self.assertEqual(self.output(job,entry=row["entry"])[1].read_bytes(),payload)

    def test_gpt_array_beyond_prefix_and_tampered_table(self):
        original = fat_image(gpt=True)
        shift = 201
        disk = bytearray(original[:1024]+bytes(512*shift)+original[1024:])
        struct.pack_into("<I",disk,458,len(disk)//512-1)
        struct.pack_into("<4Q",disk,536,1,len(disk)//512-1,34+shift,len(disk)//512-35)
        struct.pack_into("<Q",disk,584,2+shift)
        pos = 1024+shift*512
        struct.pack_into("<QQ",disk,pos+32,34+shift,len(disk)//512-35)
        count,width = struct.unpack_from("<II",disk,592)
        struct.pack_into("<I",disk,600,zlib.crc32(disk[pos:pos+count*width]))
        struct.pack_into("<I",disk,528,0)
        struct.pack_into("<I",disk,528,zlib.crc32(disk[512:512+92]))
        good = self.file("moved.001",disk)
        disk[pos+17]^=1
        bad = self.file("corrupt.001",disk)
        self.submit(warnings=None)
        job = self.scan(good)
        self.assertEqual(self.items(job,"partitions")[0]["offset"],(34+shift)*512)
        self.assertEqual(self.items(job,path=TITLE)[0]["sha256"],sha(REPORT))
        invalid = self.call("disk.scan",uri=self.uri(bad),wait=True)
        self.assertEqual(invalid["state"],"FAILED")
