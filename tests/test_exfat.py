"""Independent exFAT 1.00 image with non-adjacent directory and file clusters and a short valid length."""
from __future__ import annotations

import struct

from forendock.protocol import Fault
from tests.image_cases import ImageCase,sha

TEXT = "测量读数与第二组的时间戳记录.txt"
REPORT = b"A"*512+b"B"*101
REMOVED = b"erased document "*50


def rotate(raw,bits):
    n = 0
    for byte in raw:
        n = ((n>>1)+(n%2)*2**(bits-1)+byte)%(2**bits)
    return n


def entries(name,cluster,size,*,continuous=False,valid=None,directory=False,removed=False):
    title = name.encode("utf-16le")
    slots = (len(title)+29)//30
    buf = bytearray(64+slots*32)
    struct.pack_into("<BBHH",buf,0,133,1+slots,0,16 if directory else 32)
    struct.pack_into("<III",buf,8,0x53673421,0x54682512,0x53684523)
    buf[22:25]=b"\xa0\xa0\xa0"
    struct.pack_into("<BBBBHxxQ",buf,32,192,3 if continuous else 1,0,len(title)//2,
                     rotate(name.upper().encode("utf-16le"),16),size if valid is None else valid)
    struct.pack_into("<IQ",buf,52,cluster,size)
    for i in range(slots):
        struct.pack_into("<BB30s",buf,64+i*32,193,0,title[30*i:30*(i+1)])
    struct.pack_into("<H",buf,2,rotate(buf[:2]+buf[4:],16))
    if removed:
        for i in range(0,len(buf),32):
            buf[i]&=127
    return buf


def image(issue=""):
    total,heap = 4096,64
    count = total-heap
    def pos(n):
        return (heap+n-2)*512
    disk = bytearray(total*512)
    disk[:11] = b"\xeb\x76\x90EXFAT   "
    struct.pack_into("<QQIIIIIIHHBBBBB",disk,64,0,total,24,33,heap,count,2,3571,256,0,9,0,1,128,1)
    for i in range(1,10):
        disk[i*512-2:i*512]=b"\x55\xaa"
    boot = rotate(disk[:106]+disk[108:112]+disk[113:512*11],32)
    disk[11*512:12*512]=struct.pack("<I",boot)*128
    disk[12*512:24*512]=disk[:12*512]
    for n in (0,1,2,3,4,6,8,9):
        link = {0:0xfffffff8,2:9,6:8}.get(n,0xffffffff)
        struct.pack_into("<I",disk,24*512+n*4,link)
    for n in (2,3,4,5,6,8,9,10,11):
        disk[pos(3)+(n-2)//8]|=1<<((n-2)%8)
    upper = b"".join(struct.pack("<H",c) for c in bytes(range(128)).upper())+struct.pack("<HH",65535,65536-128)
    disk[pos(4):pos(4)+len(upper)]=upper
    root = bytearray(1024)
    struct.pack_into("<B19xIQ",root,0,129,3,count//8)
    struct.pack_into("<B3xI12xIQ",root,32,130,rotate(upper,32),4,len(upper))
    struct.pack_into("<BB8s",root,64,131,4,"取证样本".encode("utf-16le"))
    folder = entries("材料",5,512,directory=True,continuous=True)
    root[96:96+len(folder)]=folder
    for i in range(6,15):
        root[i*32]=33
    cursor = 480
    for row in (entries(TEXT,6,len(REPORT)),entries("旧件.txt",12,len(REMOVED),removed=True,continuous=True),
                entries("empty",0,0)):
        root[cursor:cursor+len(row)]=row
        cursor+=len(row)
    disk[pos(2):pos(2)+512],disk[pos(9):pos(9)+512] = root[:512],root[512:]
    small = entries("样本.dat",10,804,continuous=True,valid=500)
    disk[pos(5):pos(5)+len(small)] = small
    disk[pos(6):pos(6)+512]=REPORT[:512]
    disk[pos(8):pos(8)+101]=REPORT[512:]
    disk[pos(10):pos(10)+804]=b"V"*500+b"Z"*304
    disk[pos(12):pos(12)+len(REMOVED)]=REMOVED
    if issue=="checksum":
        disk[pos(9)+42]^=1
    if issue=="bitmap":
        disk[pos(3)]&=~(1<<6)
    if issue=="reuse":
        disk[pos(3)+1]|=8
    if issue=="cycle":
        struct.pack_into("<I",disk,24*512+8*4,6)
    if issue=="missing":
        disk[pos(2)]=1
    if issue=="upper":
        disk[pos(4)]^=1
    if issue=="boot":
        disk[11*512]^=1
    if issue=="backup":
        disk[23*512]^=1
    return bytes(disk)


class ExFatTests(ImageCase):
    def test_fragmented_unicode_compressed_upcase_free_bitmap_and_valid_data(self):
        data = image()
        primary = self.file("school.renamed",data)
        self.submit()
        doc = self.scan(primary)
        self.assertFalse(doc["partial"],self.items(doc,"issues"))
        volume, = self.items(doc,"volumes")
        self.assertEqual((volume["format"],volume["label"],volume["uppercase_verified"]),("exFAT","取证样本",True))
        row, = self.items(doc,path=TEXT)
        self.assertTrue(row["name_hash_verified"] and row["set_checksum_verified"])
        self.assertEqual(row["slot_offsets"][1]-row["slot_offsets"][0],7*512-480)
        self.assertEqual((row["sha256"],row["extents"]),(sha(REPORT),2))
        self.assertEqual(self.output(doc,entry=row["entry"])[1].read_bytes(),REPORT)
        item, = self.items(doc,path="材料/样本.dat")
        self.assertEqual(self.output(doc,entry=item["entry"])[1].read_bytes(),b"V"*500+bytes(304))
        extent, = self.items(doc,"history",state="UNINITIALIZED")
        self.assertEqual(data[extent["offset"]:extent["offset"]+extent["bytes"]],b"Z"*304)
        older, = self.items(doc,state="CANDIDATE")
        self.assertEqual(self.output(doc,entry=older["entry"],accept_candidate=True)[1].read_bytes(),REMOVED)
        self.assertEqual(self.items(doc,path="empty")[0]["sha256"],sha(b""))

    def test_later_cluster_reused_produces_only_the_free_leading_bytes(self):
        a = self.file("case.001",image("reuse"))
        self.submit()
        doc = self.scan(a,expected_bytes=a.stat().st_size)
        row, = self.items(doc,state="FRAGMENT")
        self.assertEqual(row["available_bytes"],512)
        self.assertEqual(self.output(doc,entry=row["entry"],accept_candidate=True)[1].read_bytes(),REMOVED[:512])

    def test_partial_retains_only_independently_readable_files(self):
        cases = ["checksum","bitmap","cycle","missing","upper","boot","backup"]
        paths = {issue:self.file(issue+".img",image(issue)) for issue in cases}
        self.submit(warnings=None)
        for issue,path in paths.items():
            with self.subTest(issue=issue):
                doc = self.scan(path)
                self.assertTrue(doc["partial"])
                self.assertTrue(self.items(doc,"issues"))
                self.assertEqual(self.items(doc,state="CANDIDATE"),[])
                if issue in ("missing","boot"):
                    self.assertEqual(self.items(doc),[])
                else:
                    self.assertEqual(self.items(doc,path="材料/样本.dat")[0]["state"],"FILE")
                    if issue in ("checksum","bitmap","cycle"):
                        row, = self.items(doc,state="UNREADABLE")
                        if issue=="checksum":
                            self.assertFalse(row["name_hash_verified"] or row["set_checksum_verified"])
                            self.assertEqual(bytes.fromhex(row["raw_entry_hex"])[74],image(issue)[(64+7)*512+42])
                        else:
                            self.assertEqual(row["path"],"p0/"+TEXT)
                        self.assertEqual(row["state"],"UNREADABLE")
                        with self.assertRaises(Fault):
                            self.call("disk.materialize",id=doc["id"],entry=row["entry"])
