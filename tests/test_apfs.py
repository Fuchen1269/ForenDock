"""Minimal APFS unencrypted active checkpoint with fixed physical maps and variable virtual leaves."""
from __future__ import annotations

import struct

from tests.image_cases import ImageCase,sha
from tests.virtual_cases import dmg

BLOCK = 4096
PAYLOAD = b"g"*4096+b"known end after a sparse block"
BODY = PAYLOAD[:4096]+bytes(BLOCK)+PAYLOAD[4096:]


def sign(buf):
    mod = (1<<32)-1
    a,b = 0,0
    for i in range(8,len(buf),4):
        a = (a+int.from_bytes(buf[i:i+4],"little"))%mod
        b = (b+a)%mod
    p = mod-((a+b)%mod)
    q = mod-((a+p)%mod)
    buf[:8]=struct.pack("<II",p,q)
    return buf


def obj(oid,version,kind,sub=0):
    data = bytearray(BLOCK)
    struct.pack_into("<QQII",data,8,oid,version,kind,sub)
    return data


def tree(oid,rows,*,mapping=False,level=0,root=True,nodes=1,entries=None):
    buf = obj(oid,9,(0x40000000 if mapping else 0)+(2 if root else 3),11 if mapping else 14)
    stride = 4 if mapping else 8
    flags = int(root)+int(level==0)*2+int(mapping)*4
    struct.pack_into("<HHIHH",buf,32,flags,level,len(rows),0,64*stride)
    start = 56+64*stride
    end = BLOCK-40*root
    left = right = 0
    for k,(key,val) in enumerate(rows):
        if mapping:
            struct.pack_into("<HH",buf,56+k*4,left,right+len(val))
        else:
            struct.pack_into("<4H",buf,56+k*8,left,len(key),right+len(val),len(val))
        buf[start+left:start+left+len(key)]=key
        left+=len(key)
        buf[end-right-len(val):end-right]=val
        right+=len(val)
    if root:
        struct.pack_into("<6IQQ",buf,end,16 if mapping else 64,BLOCK,16 if mapping else 0,16 if mapping else 0,
                         16,160,len(rows) if entries is None else entries,nodes)
    assert start+left<=end-right
    return buf


def apfs(issue=""):
    disk = bytearray(32*BLOCK)
    def put(k,b):
        assert len(b)==BLOCK
        disk[k*BLOCK:(k+1)*BLOCK]=sign(b)

    for k,xid in ((0,7),(1,8),(2,9)):
        nx = obj(1,xid,0x80000001)
        struct.pack_into("<4sIQQQQ",nx,32,b"NXSB",BLOCK,32,0,0,2)
        nx[72:88]=bytes(range(16))
        struct.pack_into("<IIQ",nx,104,2,1,1)
        struct.pack_into("<Q",nx,160,3 if xid==9 else 25)
        struct.pack_into("<IQ",nx,180,3,100)
        put(k,nx)
    for k in (3,6):
        mapping = obj(k,9,0x4000000b)
        struct.pack_into("<I",mapping,40,0x40000002)
        struct.pack_into("<Q",mapping,48,k+1)
        put(k,mapping)

    def bind(oid,xid,pos,flags=0):
        return struct.pack("<QQ",oid,xid),struct.pack("<IIQ",flags,BLOCK,pos)

    put(4,tree(4,[bind(100,7,26),bind(100,9,5),bind(100,10,25)],mapping=True))
    head = obj(100,9,13)
    head[32:36]=b"APSB"
    struct.pack_into("<Q",head,56,32 if issue=="sealed" else 0)
    struct.pack_into("<I",head,116,2)
    struct.pack_into("<QQ",head,128,6,200)
    struct.pack_into("<QQ",head,184,2,2)
    struct.pack_into("<Q",head,264,0 if issue=="encrypted" else 1)
    head[704:712]=b"Evidence"
    put(5,head)
    put(7,tree(7,[bind(200,9,8),bind(201,9,9,1 if issue=="deleted-map" else 0),bind(202,9,10)],mapping=True))

    def key(i,n):
        return struct.pack("<Q",(n<<60)+i)

    def inode(i,parent,directory=False):
        body = bytearray(92)
        struct.pack_into("<7QI",body,0,parent,i,1689812345001111000,1689812345001111001,
                         1689812345001111002,1689812345001111003,0,1)
        struct.pack_into("<H",body,80,0o40755 if directory else 0o100644)
        if not directory:
            body.extend(struct.pack("<HHBBH5Q",1,40,8,0,40,len(BODY),2*BLOCK,0,len(BODY),0))
        return key(i,3),body

    def directory(i,n,label,kind=8):
        name = label.encode()+b"\0"
        return key(i,9)+struct.pack("<H",len(name))+name,struct.pack("<QQH",n,1689812345001111011,kind)

    def extents(i):
        for j,pos in enumerate((14,0,12)):
            if j==1 and issue=="hole":
                continue
            if issue=="bounds" and j==2:
                pos = 45
            yield key(i,8)+struct.pack("<Q",j*BLOCK),struct.pack("<3Q",BLOCK,pos,0)
    first = [inode(2,1,True),directory(2,18,"备注",4),directory(2,20,"副本.dat"),
             inode(18,2,True),directory(18,19,"原件.dat")]
    second = [inode(19,18),*extents(19),inode(20,2),*extents(20)]
    put(8,tree(200,[(first[0][0],struct.pack("<Q",201)),(second[0][0],struct.pack("<Q",202))],
               level=1,entries=len(first)+len(second),nodes=3))
    put(9,tree(201,first,root=False))
    leaf = tree(202,second,root=False)
    if issue=="offset":
        struct.pack_into("<H",leaf,56,65535)
    put(10,leaf)
    disk[14*BLOCK:15*BLOCK]=PAYLOAD[:BLOCK]
    disk[12*BLOCK:12*BLOCK+len(PAYLOAD)-BLOCK]=PAYLOAD[BLOCK:]
    if issue=="checksum":
        disk[10*BLOCK+82]^=1
    return bytes(disk)


class ApfsTests(ImageCase):
    def test_container_and_udif_use_the_latest_checkpoint_and_clones(self):
        original = apfs()
        inputs = [self.file("renamed",original),self.file("compressed",dmg(original))]
        self.submit()
        for source in inputs:
            job = self.scan(source)
            self.assertFalse(job["partial"],self.items(job,"issues"))
            self.assertEqual(job["value"],sha(original))
            vol, = self.items(job,"volumes")
            self.assertEqual((vol["format"],vol["checkpoint"],vol["volumes"]),("APFS","9",1))
            self.assertEqual([h["xid"] for h in self.items(job,"history",state="CHECKPOINT")],["8","9"])
            names = self.items(job,state="FILE")
            self.assertEqual({n["path"] for n in names},{"p0/volume-0/备注/原件.dat","p0/volume-0/副本.dat"})
            self.assertEqual(job["distinct_values"],1)
            for n in names:
                self.assertEqual((n["sha256"],n["times_ns"]["birth"]),(sha(BODY),"1689812345001111000"))
                self.assertEqual(self.output(job,entry=n["entry"])[1].read_bytes(),BODY)
                self.assertEqual([r["logical"] for r in self.items(job,"extents",entry=n["entry"])],
                                 [14*BLOCK,None,12*BLOCK])

    def test_checksums_tombstones_missing_extents_and_unsupported_volume_features(self):
        files = {issue:self.file(issue+".img",apfs(issue)) for issue in (
            "checksum","offset","encrypted","sealed","deleted-map","hole","bounds")}
        self.submit(warnings=None)
        for issue,p in files.items():
            with self.subTest(issue=issue):
                job = self.scan(p)
                self.assertTrue(job["partial"])
                self.assertTrue(self.items(job,"issues"))
                self.assertEqual(self.items(job,state="FILE"),[])
