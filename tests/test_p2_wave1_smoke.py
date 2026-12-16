"""Small synthetic partition slices. Exercise the public scan, proof and extraction path."""
import io
import struct
import zipfile
import zlib

from tests.image_cases import ImageCase,sha
from tests.test_exfat import image as exfat_image

B = 4096
PDF = b"%PDF-1.7\nxref\nstartxref\n9\n%%EOF\n"
pack = struct.pack_into


def crc(data,seed,poly=0xedb88320):
    for byte in data:
        seed^=byte
        for _ in range(8):
            seed = (seed>>1)^(poly if seed&1 else 0)
    return seed


def lvm_erofs():
    disk = bytearray(4*B)
    text = (b'vg { id="vg1" seqno=3 extent_size=8 physical_volumes { pv0 { id="012345-6789-abcd-ef01-2345-6789-abcdef"'
            b' pe_start=16 pe_count=2 } } logical_volumes { lv { segment1 { type="striped" stripe_count=1'
            b' start_extent=0 extent_count=2 stripes=["pv0",0] } } } }\0')
    seed = 0xf597a6cf
    pack("<8sQII8s32s9Q",disk,512,b"LABELONE",1,0,32,b"LVM2 001",b"0123456789abcdef"*2,
         len(disk),8192,0,0,0,B,B,0,0)
    pack("<I",disk,528,crc(disk[532:1024],seed))
    pack("<16sI4QI",disk,B+4,b" LVM2 x[5A%r0N*>",1,B,B,B-64,len(text),crc(text,seed))
    pack("<I",disk,B,crc(disk[B+4:B+512],seed))
    disk[2*B-64:2*B] = text[:64]
    disk[B+512:B+512+len(text)-64] = text[64:]
    pack("<I8xB",disk,2*B+1024,0xe0f5e1e2,12)
    pack("<II",disk,2*B+1060,2,1)
    pack("<4HI",disk,3*B,4,0,0o40755,2,13)
    pack("<QHBxc",disk,3*B+32,2,12,1,b"e")
    pack("<4HQ",disk,3*B+64,5,0,0o100644,0,2)
    disk[3*B+128:3*B+130] = b"ER"
    return disk


def md_xfs():
    disk = bytearray(10*B)
    pack("<II24x32sQi16xI",disk,B,0xa92b4efc,1,b"array",1704067200,1,2)
    pack("<QQQ",disk,B+128,16,64,8)
    pack("<Q20xI",disk,B+192,1704067201,1)
    total = sum(struct.unpack_from("<64I",disk,B))
    pack("<I",disk,B+216,((total>>32)+(total&0xffffffff))&0xffffffff)
    fs = 2*B
    pack(">4sIQ",disk,fs,b"XFSB",B,8)
    pack(">Q",disk,fs+56,8)
    pack(">II",disk,fs+84,8,1)
    pack(">4H",disk,fs+100,5,512,512,8)
    disk[fs+120:fs+125] = bytes((12,9,9,3,3))
    root = struct.pack(">BBIBHcI",1,0,8,1,48,b"x",9)
    runs = ((2<<21)+1).to_bytes(16,"big")+((1<<127)+(1<<73)+(3<<21)+1).to_bytes(16,"big")
    for ino,mode,fmt,size,data in ((8,0o40755,1,len(root),root),(9,0o100644,2,B+2,runs)):
        pos = fs+ino*512
        pack(">2sHBB",disk,pos,b"IN",mode,3,fmt)
        pack(">Q12xI",disk,pos+56,size,2 if fmt==2 else 0)
        pack(">Q",disk,pos+152,ino)
        disk[pos+176:pos+176+len(data)] = data
        pack("<I",disk,pos+100,crc(disk[pos:pos+512],0xffffffff,0x82f63b78)^0xffffffff)
    pack("<I",disk,fs+224,crc(disk[fs:fs+512],0xffffffff,0x82f63b78)^0xffffffff)
    disk[fs+2*B:fs+4*B] = b"X"*B+b"Z"*B
    return disk


def squash():
    root = struct.pack("<H10xIIIHHI",1,1,0,2,24,0,1)
    file = struct.pack("<H10x5I",2,2,96,0,2,2)
    encoded = zlib.compress(root+file)
    disk = bytearray(96)+b"--SQ"+struct.pack("<H",len(encoded))+encoded
    directory = len(disk)
    disk+=struct.pack("<HIII4Hc",0x8015,0,0,1,len(root),1,2,0,b"s")
    fragment = len(disk)
    disk+=struct.pack("<HQI4xQ",0x8010,96,(1<<24)+4,fragment)
    pack("<4s4I6H8Q",disk,0,b"hsqs",2,0,B,1,1,12,0,1,4,0,0,len(disk),0,0,100,directory,len(disk)-8,0)
    return disk.ljust(512,b"\0")


def f2fs():
    disk = bytearray(32*B)
    pack("<I12xII12xQ",disk,1024,0xf2f52010,12,2,32)
    pack("<I4x6I",disk,1024+68,1,2,10,18,26,28,3)
    for block,version in ((2,1),(6,2)):
        page = bytearray(B)
        pack("<Q",page,0,version)
        pack("<3I12x3I",page,132,5,3,1,1,1,B-4)
        pack("<I",page,B-4,crc(page[:-4],0xf2f52010))
        disk[block*B:(block+1)*B] = disk[(block+2)*B:(block+3)*B] = page
    pack("<HIxII",disk,7*B,1,4,4,29)
    pack("<HB",disk,10*B,3,0xe0)
    pack("<II",disk,18*B+28,3,28)
    for block,ino,mode,size,flags in ((28,3,0o40755,B,0),(29,4,0o100644,2,10)):
        pack("<HxB12xQ",disk,block*B,mode,flags,size)
        pack("<II",disk,(block+1)*B-24,ino,ino)
    pack("<I",disk,28*B+360,30)
    disk[29*B+364:29*B+366] = b"F2"
    disk[30*B] = 1
    pack("<IHB",disk,30*B+34,4,1,1)
    disk[30*B+2384] = ord("f")
    disk[31*B:31*B+len(PDF)] = PDF
    return disk


def objects():
    def chunk(kind,data):
        return struct.pack(">I",len(data))+kind+data+struct.pack(">I",zlib.crc32(kind+data))
    png = b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",1,1,8,0,0,0,0))
    png+=chunk(b"IDAT",zlib.compress(b"\0\0"))+chunk(b"IEND",b"")
    archive = io.BytesIO()
    with zipfile.ZipFile(archive,"w") as z:
        z.writestr(zipfile.ZipInfo("x"),bytes(481)+png)
    reg = bytearray(8192)
    pack("<4s36xI",reg,0,b"regf",4096)
    pack("<I",reg,508,int.from_bytes(b"regf","little")^4096)
    reg[4096:4100] = b"hbin"
    return dict(png=png,jpeg=bytes.fromhex("ffd8ffe000046162ffda0008010100003f0011ff00ffd1ffd9"),
                sqlite=struct.pack(">16sH10xI480x",b"SQLite format 3\0",512,1),pdf=PDF,
                zip=archive.getvalue(),evtx=struct.pack("<8s34xH4052x8s65528x",b"ElfFile",1,b"ElfChnk"),regf=reg)


class WaveOne(ImageCase):
    def test_free_space_only(self):
        disk = bytearray(exfat_image())
        # Current file, deleted proposal, unclaimed free space, bitmap-only allocation.
        for sector in (68,74,78,79):
            disk[sector*512:sector*512+len(PDF)] = PDF
        disk[65*512+1]|=128
        disk[65*512+2]|=2
        pack(">16sH10xI",disk,80*512,b"SQLite format 3\0",512,2)
        source = self.file("free.img",disk)
        self.submit()
        job = self.scan(source)
        self.assertFalse(job["partial"],self.items(job,"issues"))
        hits = [r for r in self.items(job) if r.get("carved")]
        self.assertEqual([(r["offset"],r["state"],r["available_bytes"]) for r in hits],
                         [(78*512,"CANDIDATE",len(PDF)),(80*512,"FRAGMENT",512)])

    def test_partition_scans_and_carving(self):
        disk = bytearray(512)
        disk[510:] = b"\x55\xaa"
        for i,part in enumerate((lvm_erofs(),md_xfs(),squash(),f2fs())):
            pack("<B3xII",disk,450+16*i,0x83,len(disk)//512,len(part)//512)
            disk+=part
        source = self.file("layers.img",disk)
        ldm = bytearray(64*512)
        pack(">8s4xHH",ldm,3072,b"PRIVHEAD",2,12)
        pack(">4Q",ldm,3072+0x11b,8,16,24,40)
        ldm[25*512:25*512+8] = b"TOCBLOCK"
        ldm[41*512:41*512+4] = b"VMDB"
        dynamic = self.file("dynamic.img",ldm)
        samples = objects()
        raw = self.file("deleted.img",bytes(512)+b"".join(b+bytes(-len(b)%512) for b in samples.values()))
        self.submit(warnings=None)
        job = self.scan(source)
        self.assertFalse(job["partial"],self.items(job,"issues"))
        self.assertEqual({r["path"]:r["sha256"] for r in self.items(job,state="FILE")},
                         {"p1/lvm/vg/lv/e":sha(b"ER"),"p2/md/array/x":sha(b"X"*B+bytes(2)),
                          "p3/s":sha(b"SQ"),"p4/f":sha(b"F2")})
        self.assertEqual(self.items(job,state="CANDIDATE")[0]["sha256"],sha(PDF))
        self.assertEqual([r["status"] for r in self.items(job,"outputs")],["TOPOLOGY_INDEX"]*2)
        self.assertEqual([r["data"]["field"] for r in self.rows("analysis.timeline",track="server")],
                         ["created_utc","updated_utc"])
        row, = self.items(self.scan(dynamic),"history",state="VOLUME_TOPOLOGY")
        self.assertTrue(row["partial"] and row["vmdb"] and row["tocblock"])
        job = self.scan(raw)
        hits = self.items(job,state="CANDIDATE")
        self.assertEqual([(r["carved_kind"],r["sha256"]) for r in hits],[(k,sha(v)) for k,v in samples.items()])
        self.assertEqual(self.output(job,entry=hits[0]["entry"],accept_candidate=True)[1].read_bytes(),samples["png"])
