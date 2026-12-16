"""Two MFT extents, an INDX node, two hard links, USA resident content and independently known streams."""
from __future__ import annotations

import struct

from forendock.protocol import Fault
from tests.image_cases import ImageCase,sha

PAGE = 512
WIDTH = PAGE*2
LIVE = bytes(range(256))*2+b"across sector boundary"
SPARSE = b"H"*PAGE+b"L"*PAGE+bytes(23)
GONE = b"This value survived in the unused record"
SECOND = b"stream #2"


def padded(n):
    return (n+7)//8*8


def attr(kind,value=b"",*,name="",pairs=b"",size=0,valid=None,blocks=0,flags=0):
    label = name.encode("utf-16le")
    base = 64 if pairs else 24
    first = padded(base+len(label))
    data = bytearray(padded(first+len(pairs or value)))
    struct.pack_into("<IIBBHHH",data,0,kind,len(data),bool(pairs),len(label)//2,base if label else 0,flags,0)
    data[base:base+len(label)]=label
    if pairs:
        struct.pack_into("<QQHHIQQQ",data,16,0,blocks-1,first,0,0,blocks*PAGE,size,size if valid is None else valid)
        data[first:first+len(pairs)]=pairs
    else:
        struct.pack_into("<IH",data,16,len(value),first)
        data[first:first+len(value)]=value
    return data


def reference(n):
    return n+((n+1)<<48)


def filename(n,parent,name,size=0):
    encoded = name.encode("utf-16le")
    return struct.pack("<7QIIBB",reference(parent),*(132410010000000006+i+n for i in range(4)),size,size,
                       32,0,len(encoded)//2,1)+encoded


def fix(data,base):
    count = len(data)//PAGE
    struct.pack_into("<HHH",data,4,base,count+1,0xb161+base)
    for i in range(1,count+1):
        data[base+i*2:base+i*2+2]=data[i*PAGE-2:i*PAGE]
        data[i*PAGE-2:i*PAGE]=data[base:base+2]
    return data


def pack_record(n,names,attrs,*,active=True,folder=False):
    data = bytearray(WIDTH)
    pos = 56
    title = [attr(48,f) for f in names]
    fixed = attr(16,struct.pack("<4Q",*range(132410010000000001,132410010000000005))+bytes(16))
    for i,a in enumerate([fixed]+title+attrs):
        struct.pack_into("<H",a,14,i)
        data[pos:pos+len(a)]=a
        pos+=len(a)
    assert pos+8<=WIDTH
    struct.pack_into("<I",data,pos,0xffffffff)
    struct.pack_into("<4s4xQ4HIIQH2xI",data,0,b"FILE",n,n+1,len(names),56,active+2*folder,
                     pos+8,WIDTH,0,i+1,n)
    return fix(data,48)


def index_data(keys,branch=False,header=16):
    sizes = b""
    for target,key in keys:
        size = padded(16+len(key))
        sizes+=struct.pack("<QHHI",reference(target),size,len(key),0)+key+bytes(size-16-len(key))
    sizes+=struct.pack("<QHHI",0,24 if branch else 16,0,3 if branch else 2)+(bytes(8) if branch else b"")
    span = header+len(sizes)
    return struct.pack("<4I",header,span,span,int(branch))+bytes(header-16)+sizes


def index(keys,branch=False):
    return attr(144,struct.pack("<4I",48,1,2048,4)+index_data(keys,branch),name="$I30")


def disk(issue=""):
    buf = bytearray(256*PAGE)
    buf[:11]=b"\xeb\x52\x90NTFS    "
    struct.pack_into("<HB",buf,11,PAGE,1)
    struct.pack_into("<QQQb3xb",buf,40,255,4,196,-10,-11)
    buf[510:512]=b"\x55\xaa"
    root = [(0,"$MFT"),(6,"$Bitmap"),(16,"课程"),(18,"第二个名字.bin"),(21,"Dual.dat"),(22,"重新分配")]
    sub = [(17,"跨扇区.txt"),(18,"非连续.bin")]
    names = {}
    for parent,children in ((5,root),(16,sub),(5,[(19,"残留.txt"),(20,"已用.dat")])):
        for n,label in children:
            actual = 15 if n==17 and issue=="parent" else parent
            names.setdefault(n,[]).append(filename(n,actual,label))
    records = {}
    busy = (0,5,6,16,17,18,21,22)
    bits = sum(1<<n for n in busy).to_bytes(8,"little")
    if issue=="mft-bit":
        bits = (int.from_bytes(bits,"little")^(1<<17)).to_bytes(8,"little")
    mft = attr(128,pairs=bytes([17,20,4,17,28,76,0]),blocks=48,size=24*WIDTH)
    records[0]=pack_record(0,names[0],[mft,attr(176,bits)])
    records[5]=pack_record(5,[filename(5,5,".")],[index([],True),
          attr(160,name="$I30",pairs=bytes([33,4,128,0,0]),blocks=4,size=4*PAGE),
          attr(176,b"\0" if issue=="index-bit" else b"\1",name="$I30")],folder=True)
    buf_index = bytearray(4*PAGE)
    buf_index[:4]=b"INDX"
    values = index_data([(n,names[n][0]) for n,_ in root],header=32)
    buf_index[24:24+len(values)] = values
    buf[128*PAGE:132*PAGE]=fix(buf_index,40)
    records[6]=pack_record(6,names[6],[] if issue=="missing" else [
        attr(128,pairs=bytes([33,1,150,0,0]),blocks=1,size=32)])
    records[16]=pack_record(16,names[16],[index([(n,names[n][-1]) for n,_ in sub])],folder=True)
    records[17]=pack_record(17,names[17],[attr(128,LIVE)])
    if issue=="torn":
        records[17][510]^=1
    if issue=="body":
        struct.pack_into("<I",records[17],60,65536)
    payload = bytes([33,1,162,0,17,1,252,1,1,0])
    flags = 0x8000
    if issue=="overflow":
        payload=bytes([33,3,254,0,0])
    if issue=="compressed":
        flags|=1
    records[18]=pack_record(18,names[18],[attr(128,pairs=payload,blocks=3,size=len(SPARSE),flags=flags)])
    records[19]=pack_record(19,names[19],[attr(128,GONE)],active=False)
    records[20]=pack_record(20,names[20],[attr(128,pairs=bytes([33,2,167,0,0]),blocks=2,size=900)],active=False)
    records[21]=pack_record(21,names[21],[attr(128,b"one"),attr(128,SECOND,name="说明")])
    records[22]=pack_record(22,names[22],[attr(128,pairs=bytes([33,1,168,0,0]),blocks=1,size=110,valid=30)])
    for n,value in records.items():
        offset = (4 if n<10 else 60)*PAGE+n*WIDTH
        buf[offset:offset+WIDTH]=value
    for c in [0,*range(4,24),*range(80,108),*range(128,132),150,158,162,168,196,197]:
        if c!=158 or issue!="reused":
            buf[150*PAGE+c//8]|=1<<(c%8)
    buf[162*PAGE:163*PAGE]=SPARSE[:PAGE]
    buf[158*PAGE:159*PAGE]=SPARSE[PAGE:2*PAGE]
    buf[167*PAGE:168*PAGE]=b"G"*512
    buf[168*PAGE:169*PAGE]=b"X"*512
    buf[196*PAGE:198*PAGE]=records[0]
    return bytes(buf)


class NtfsTests(ImageCase):
    def test_index_filetime_resident_nonresident_and_hard_link(self):
        raw = disk()
        f = self.file("random.bin",raw)
        self.submit()
        doc = self.scan(f)
        self.assertFalse(doc["partial"],self.items(doc,"issues"))
        self.assertEqual(doc["counts"]["FILE"],8)
        self.assertEqual(doc["distinct_values"],7)
        self.assertEqual(len(self.items(doc,"history",state="INDEX")),8)
        vol, = self.items(doc,"volumes")
        self.assertEqual((vol["format"],vol["mft_records"],vol["cluster_bitmap"]),("NTFS",24,True))
        row, = self.items(doc,path="跨扇区")
        self.assertEqual((row["record"],row["standard_filetime"]["birth"]),(17,"132410010000000001"))
        self.assertTrue(row["resident"] and row["index_linked"])
        runs = self.items(doc,"extents",entry=row["entry"])
        self.assertEqual(len(runs),3)
        self.assertEqual((runs[1]["logical"],runs[1]["length"]),(row["offset"]+50,2))
        self.assertEqual(b"".join(raw[r["logical"]:r["logical"]+r["length"]] for r in runs),LIVE)
        self.assertEqual(self.output(doc,entry=row["entry"])[1].read_bytes(),LIVE)
        links = [r for r in self.items(doc) if r["record"]==18]
        self.assertEqual({r["path"] for r in links},{"p0/第二个名字.bin","p0/课程/非连续.bin"})
        self.assertEqual([r["sha256"] for r in links],[sha(SPARSE)]*2)
        for item in links:
            self.assertEqual(self.output(doc,entry=item["entry"])[1].read_bytes(),SPARSE)
        byname = self.items(doc,path="Dual.dat")
        self.assertEqual([(r["stream"],r["sha256"]) for r in byname],[("",sha(b"one")),("说明",sha(SECOND))])
        self.assertEqual(self.output(doc,entry=byname[1]["entry"])[1].read_bytes(),SECOND)
        tail, = self.items(doc,path="重新分配")
        self.assertEqual(self.output(doc,entry=tail["entry"])[1].read_bytes(),b"X"*30+bytes(80))

    def test_unused_mft_bytes_do_not_prove_a_deletion_or_unallocated_extents(self):
        f = self.file("disk.001",disk()[:19020])
        self.file("disk.002",disk()[19020:])
        self.submit()
        doc = self.scan(f,expected_sha256=sha(disk()))
        item, = self.items(doc,state="CANDIDATE")
        self.assertEqual(item["assumption"],"unused_resident_attribute")
        with self.assertRaises(Fault):
            self.call("disk.materialize",id=doc["id"],entry=item["entry"])
        output,child,_ = self.output(doc,entry=item["entry"],accept_candidate=True,expected_sha256=sha(GONE))
        self.assertEqual((output["evidence_state"],child.read_bytes()),("VERIFIED_BYTES",GONE))
        first, = self.items(doc,state="FRAGMENT")
        self.assertEqual((first["available_bytes"],first["bytes"]),(512,900))
        evidence,path,_ = self.output(doc,entry=first["entry"],accept_candidate=True)
        self.assertEqual((evidence["evidence_state"],path.read_bytes()),("UNVERIFIED_CONTENT",b"G"*512))

    def test_malformed_torn_missing_replaced_and_unsupported(self):
        inputs = {key:self.file(key+".img",disk(key)) for key in (
            "mft-bit","index-bit","missing","parent","torn","body","reused","overflow","compressed")}
        self.submit(warnings=None)
        for issue,f in inputs.items():
            with self.subTest(issue=issue):
                doc = self.scan(f)
                self.assertTrue(doc["partial"] and self.items(doc,"issues"))
                files = [e["record"] for e in self.items(doc,state="FILE")]
                if issue in ("mft-bit","parent","body","torn"):
                    self.assertNotIn(17,files)
                elif issue=="index-bit":
                    self.assertFalse(files)
                else:
                    self.assertNotIn(18,files)
                    self.assertIn(17,files)
