"""Hand-built ext2, ext3 and checksummed ext4 images. No mount, system tools or original file modifications."""
from __future__ import annotations

import struct

from forendock.protocol import Fault
from tests.image_cases import ImageCase,sha

B = 1024
UUID = bytes(range(16))
BODY = b"T"*B+bytes(B)+b"Q"*123
GONE = b"Archived material."*70


def crc(data):
    n = 0xffffffff
    for b in data:
        n^=b
        for _ in range(8):
            n = (n>>1)^(0x82f63b78 if n&1 else 0)
    return n


def put(data,offset,*values):
    struct.pack_into("<"+"I"*len(values),data,offset,*values)


def entry(n,name,kind=1,space=0):
    raw = name.encode() if isinstance(name,str) else name
    length = space or (len(raw)+11)//4*4
    return (struct.pack("<IHBB",n,length,len(raw),kind)+raw).ljust(length,b"\0")


def volume(fmt=4,issue=""):
    cs = fmt==4
    stride = 64 if cs else 32
    buf = bytearray(128*B)
    sb = bytearray(B)
    put(sb,0,32,128)
    put(sb,20,1,0,0,128,128,32)
    struct.pack_into("<HH",sb,56,0xef53,1)
    put(sb,76,1)
    struct.pack_into("<H",sb,88,256)
    put(sb,92,4 if fmt>2 else 0,2+(64+128 if cs else 0)+(4 if issue=="dirty" else 0),0x400 if cs else 0)
    sb[104:120]=UUID
    sb[120:127]=b"Archive"
    if cs:
        struct.pack_into("<H",sb,254,64)
        sb[373]=1
        put(sb,1020,crc(sb[:-4]))
    buf[B:2*B]=sb

    def inode(n,mode,size,mapping,flags=0,links=1,old=False):
        data = bytearray(256)
        struct.pack_into("<HHI",data,0,mode,1000,size)
        put(data,8,1670000001,1670100010,1670111111,1670222222 if old else 0)
        struct.pack_into("<HH",data,24,2011,links)
        put(data,28,(size+B-1)//B*2,flags)
        data[40:40+len(mapping)]=mapping
        put(data,100,n+240)
        if cs:
            struct.pack_into("<H",data,128,32)
            put(data,144,1669999999)
            c = crc(UUID+struct.pack("<II",n,n+240)+data)
            struct.pack_into("<H",data,124,c&65535)
            struct.pack_into("<H",data,130,c>>16)
        offset = 5*B+(n-1)*256
        buf[offset:offset+256]=data

    def directory(block,n,rows):
        data = bytearray(B)
        cursor = 0
        for raw in rows:
            data[cursor:cursor+len(raw)]=raw
            cursor+=len(raw)
        end = B-12 if cs else B
        data[cursor:end]=entry(0,b"",kind=0,space=end-cursor)
        if cs:
            data[-12:]=struct.pack("<IHBBI",0,12,0,222,crc(UUID+struct.pack("<II",n,n+240)+data[:-12]))
        buf[block*B:(block+1)*B]=data

    def pointers(*nums):
        return struct.pack("<"+"I"*len(nums),*nums)

    def leaf(values,depth=0,full=False):
        data = bytearray(B if full else 60)
        struct.pack_into("<5H",data,0,0xf30a,len(values),84 if full else 4,depth,0)
        for k,(logical,count,pos) in enumerate(values):
            if depth:
                struct.pack_into("<IIHH",data,12+12*k,logical,pos,0,0)
            else:
                struct.pack_into("<IHHI",data,12+12*k,logical,count,0,pos)
        if full and cs:
            put(data,1020,crc(UUID+struct.pack("<II",12,252)+data[:-4]))
        return data

    root = [entry(2,".",2),entry(2,"..",2),entry(11,"资料",2),entry(12,"alias.dat"),entry(14,"link",7)]
    before = bytearray(entry(13,"多级.bin",space=88))
    removed = entry(16,"旧文件.txt",space=68)
    before[20:88]=removed
    root.append(before)
    root.append(entry(15,b"\xff\xff-demo"))
    directory(13,2,root)
    directory(14,11,[entry(11,".",2),entry(2,"..",2),entry(12,"readme.dat")])
    inode(2,0o40755,B,pointers(13),links=3)
    inode(11,0o40755,B,pointers(14),links=2)
    if cs:
        mapping = leaf([(0,0,20)],depth=1)
        buf[20*B:21*B]=leaf([(0,1,24),(1,32769,25),(2,1,21)],full=True)
    else:
        mapping = pointers(24,0,21)
    inode(12,0o100644,len(BODY),mapping,flags=0x80000 if cs else 0,links=2)
    inode(13,0o100600,(12+256)*B+19,pointers(*([0]*12),30,31))
    inode(14,0o120777,13,b"../elsewhere/")
    inode(15,0o100644,6,pointers(29))
    inode(16,0o100600,len(GONE),pointers(26,27),old=True,links=0)
    put(buf,30*B,32)
    put(buf,31*B,33)
    put(buf,33*B,34)
    buf[32*B:33*B]=b"1"*B
    buf[34*B:34*B+19]=b"2"*19
    buf[24*B:25*B]=BODY[:B]
    buf[25*B:26*B]=b"U"*B
    buf[21*B:21*B+123]=BODY[2*B:]
    buf[26*B:26*B+len(GONE)]=GONE
    buf[29*B:29*B+6]=b"opaque"

    allocated = [*range(1,15),20,21,24,25,29,30,31,32,33,34]
    if issue=="reuse":
        allocated.append(27)
    elif issue=="unallocated":
        allocated.remove(21)
    for k in allocated:
        buf[3*B+(k-1)//8]|=1<<((k-1)%8)
    for k in (2,11,12,13,14,15):
        buf[4*B+(k-1)//8]|=1<<((k-1)%8)
    group = bytearray(stride)
    put(group,0,3,4,5)
    if cs:
        for i,size in enumerate((16,4)):
            start = (i+3)*B
            c = crc(UUID+buf[start:start+size])
            struct.pack_into("<H",group,24+i*2,c&65535)
            struct.pack_into("<H",group,56+i*2,c>>16)
        struct.pack_into("<H",group,30,crc(UUID+bytes(4)+group)&65535)
    buf[2*B:2*B+stride]=group
    points = {"super":B+120,"group":2*B+10,"bitmap":3*B,"inode":5*B+11*256+44,
              "tree":20*B+16,"directory":14*B+37}
    if issue in points:
        buf[points[issue]]^=1
    return bytes(buf)


class ExtTests(ImageCase):
    def test_three_variants_with_aliases_indirect_mappings_and_symlinks(self):
        inputs = {n:self.file(f"set-{n}.evidence",volume(n)) for n in (2,3,4)}
        self.submit()
        for n,path in inputs.items():
            with self.subTest(n=n):
                doc = self.scan(path)
                self.assertFalse(doc["partial"],self.items(doc,"issues"))
                vol, = self.items(doc,"volumes")
                self.assertEqual((vol["format"],vol["metadata_csum"]),(f"ext{n}",n==4))
                rows = self.items(doc)
                aliases = [row for row in rows if row["inode"]==12]
                self.assertEqual([e["sha256"] for e in aliases],[sha(BODY)]*2)
                self.assertEqual({e["path"] for e in aliases},{"p0/alias.dat","p0/资料/readme.dat"})
                self.assertEqual(self.output(doc,entry=aliases[0]["entry"])[1].read_bytes(),BODY)
                q, = self.items(doc,path="多级")
                self.assertEqual(q["sha256"],sha(bytes(12*B)+b"1"*B+bytes(255*B)+b"2"*19))
                self.assertEqual(self.output(doc,entry=q["entry"],offset=268*B,length=19)[1].read_bytes(),b"2"*19)
                strange, = [r for r in rows if r["inode"]==15]
                self.assertFalse(strange["utf8"])
                self.assertEqual(strange["raw_name"],b"\xff\xff-demo".hex())
                self.assertEqual(self.output(doc,entry=strange["entry"])[1].read_bytes(),b"opaque")
                link, = self.items(doc,state="SYMLINK")
                with self.assertRaises(Fault):
                    self.call("disk.materialize",id=doc["id"],entry=link["entry"])
                old, = self.items(doc,state="CANDIDATE")
                self.assertEqual(old["times_raw"]["dtime"],1670222222)
                self.assertEqual(self.output(doc,entry=old["entry"],accept_candidate=True)[1].read_bytes(),GONE)
                self.assertEqual(len(self.items(doc,"history",state="DIRECTORY_SLACK")),1)

    def test_unallocated_inode_and_reused_blocks(self):
        main = self.file("retired.img",volume(issue="reuse"))
        self.submit()
        doc = self.scan(main)
        row, = self.items(doc,state="FRAGMENT")
        self.assertEqual((row["bytes"],row["available_bytes"]),(len(GONE),B))
        self.assertEqual(self.output(doc,entry=row["entry"],accept_candidate=True)[1].read_bytes(),GONE[:B])

    def test_damaged_structures_do_not_publish_complete_content(self):
        paths = {issue:self.file(issue+".img",volume(issue=issue)) for issue in
                 ("super","group","bitmap","inode","tree","directory","unallocated","dirty")}
        self.submit(warnings=None)
        for problem,path in paths.items():
            with self.subTest(problem=problem):
                doc = self.scan(path)
                self.assertTrue(doc["partial"])
                self.assertTrue(self.items(doc,"issues"))
                if problem=="dirty":
                    self.assertFalse(self.items(doc,state="CANDIDATE"))
                elif problem=="directory":
                    self.assertEqual(self.items(doc,path="alias.dat")[0]["sha256"],sha(BODY))
                    self.assertFalse(self.items(doc,path="readme"))
                else:
                    self.assertFalse([r for r in self.items(doc,state="FILE") if r["inode"]==12])
