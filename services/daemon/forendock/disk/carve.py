"""Sector-aligned, structure-bounded candidates in independently proven free ranges."""
from __future__ import annotations

import re
import struct
import zlib
from functools import reduce
from operator import xor

from ..protocol import Fault
from .source import WINDOW

MAX_CARVE_SCAN_BYTES = 64*WINDOW
MAX_CARVE_HITS = 256
MAX_SINGLE_CARVE_BYTES = 16*WINDOW
MAX_INTERVALS = 262144
HEALTHY = {"FAT12","FAT16","FAT32","exFAT","NTFS","ext2","ext3","ext4","XFS","F2FS"}
EOF = re.compile(rb"startxref[\t\n\r ]+([0-9]{1,20})[\t\n\r ]+%%EOF(?:\r\n?|\n)?")


class More(Exception):
    """A larger contiguous prefix might finish the object. Only a real boundary permits fragments."""
    def __init__(self,declared=None,available=0):
        self.declared,self.available = declared,available


class Budget(Exception):
    pass


def png(data):
    if (data[:16]!=b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" or len(data)<33
            or zlib.crc32(data[12:29])!=int.from_bytes(data[29:33],"big")):
        return
    pos = 33
    for _ in range(65536):
        if pos+8>len(data):
            raise More(None,pos if pos>33 else 0)
        length,kind = struct.unpack_from(">I4s",data,pos)
        end = pos+12+length
        if not kind.isalpha() or kind==b"IHDR" or length>=1<<31:
            return
        if end>len(data):
            raise More(end,pos if pos>33 else 0)
        if zlib.crc32(data[pos+4:end-4])!=int.from_bytes(data[end-4:end],"big"):
            return
        if kind==b"IEND":
            return end if not length else None
        pos = end


def jpeg(data):
    if not data.startswith(b"\xff\xd8\xff"):
        return
    pos,entropy = 2,False
    for _ in range(262144):
        if entropy:
            pos = data.find(b"\xff",pos)
            if pos<0:
                raise More
        if pos>=len(data):
            raise More
        if data[pos]!=255:
            return
        while pos<len(data) and data[pos]==255:
            pos+=1
        if pos==len(data):
            raise More
        code = data[pos]
        pos+=1
        if entropy and (code==0 or 0xd0<=code<=0xd7):
            continue
        if code==0xd9:
            return pos if entropy else None
        if not 0xc0<=code<=0xfe or 0xd0<=code<=0xd8:
            return
        if pos+2>len(data):
            raise More
        n = int.from_bytes(data[pos:pos+2],"big")
        if n<2:
            return
        pos+=n
        if pos>len(data):
            raise More
        entropy = code==0xda


def sqlite(data):
    if len(data)<100 or data[:16]!=b"SQLite format 3\0":
        return
    page = int.from_bytes(data[16:18],"big")
    page = 65536 if page==1 else page
    count = int.from_bytes(data[28:32],"big")
    if not 512<=page<=65536 or page&(page-1) or not count:
        return
    size = page*count
    if size>len(data):
        raise More(size,len(data)//page*page)
    return size


def pdf(data):
    if not re.match(rb"%PDF-[12]\.[0-9]",data):
        return
    for match in EOF.finditer(data,8):
        if int(match[1])<match.start():
            return match.end()
    raise More


def zip_archive(data):
    pos = 4
    while True:
        pos = data.find(b"PK\x05\x06",pos)
        if pos<0 or pos+22>len(data):
            raise More
        disk,first,here,count,size,offset,comment = struct.unpack_from("<4HIIH",data,pos+4)
        if (not disk and not first and here==count and count and offset+size==pos
                and data[offset:offset+4]==b"PK\x01\x02"):
            end = pos+22+comment
            if end>len(data):
                raise More(end)
            return end
        pos+=4


def evtx(data):
    if data[:8]!=b"ElfFile\0":
        return
    if len(data)<4096+8:
        raise More
    count = int.from_bytes(data[42:44],"little")
    declared = 4096+65536*count if count else None
    pos = 4096
    while not count or pos<declared:
        if pos+8>len(data):
            if count:
                raise More(declared,pos if pos>4096 else 0)
            raise More(pos,pos if pos>4096 else 0)
        if data[pos:pos+8]!=b"ElfChnk\0":
            if count and pos>4096:
                raise More(declared,pos)
            return pos if pos>4096 else None
        if pos+65536>len(data):
            raise More(declared or pos+65536,len(data))
        pos+=65536
    return pos


def regf(data):
    if len(data)<512:
        return
    crc = reduce(xor,struct.unpack_from("<127I",data))
    crc = {0:1,0xffffffff:0xfffffffe}.get(crc,crc)
    bins = int.from_bytes(data[40:44],"little")
    if crc!=int.from_bytes(data[508:512],"little") or not bins or bins%4096:
        return
    if len(data)<4100:
        raise More(4096+bins)
    if data[4096:4100]!=b"hbin":
        return
    if len(data)<4096+bins:
        raise More(4096+bins)
    return 4096+bins


SIGNATURES = {b"\x89PNG":("png","png",png),b"SQLi":("sqlite","sqlite",sqlite),
              b"%PDF":("pdf","pdf",pdf),b"PK\x03\x04":("zip","zip",zip_archive),
              b"ElfF":("evtx","evtx",evtx),b"regf":("regf","regf",regf)}


def _metadata(fs):
    """Reserve every ext group table, including flex_bg placements and backup superblocks."""
    if fs.groups>MAX_INTERVALS:
        raise Budget("ext_groups")
    sb = fs.image.at(fs.start+1024,1024)
    compat = int.from_bytes(sb[92:96],"little")
    sparse = int.from_bytes(sb[100:104],"little")&1
    backups = {0,*struct.unpack_from("<II",sb,588)}
    table = (fs.groups*fs.stride+fs.block-1)//fs.block
    extra = int.from_bytes(sb[206:208],"little") if compat&16 else 0
    width = (fs.inode_count*fs.width+fs.block-1)//fs.block
    if not compat&0x200:
        backups.add(1)
        for base in (3,5,7):
            n = base
            while n<fs.groups:
                backups.add(n)
                n*=base
    for i in range(fs.groups):
        fs.check()
        if i in backups or not sparse and not compat&0x200:
            at = fs.pos(fs.first+i*fs.per)
            yield at,at+(1+table+extra)*fs.block
        _,(bm,im,it) = fs.group(i)
        for block,size in ((bm,1),(im,1),(it,width)):
            at = fs.pos(block,size)
            yield at,at+size*fs.block


def _layout(catalog,fs,fmt):
    """Return independently eligible ranges and optional allocation-unit checks."""
    db = catalog.db
    db.execute("CREATE TABLE IF NOT EXISTS carve_exclude(a,b)")
    db.execute("DELETE FROM carve_exclude")
    if fmt=="unknown":
        return [(catalog.low,catalog.high)],None
    if fmt in ("XFS","F2FS"):
        # Validate the complete allocation view before exposing a prefix of a corrupt tree.
        if fmt=="F2FS" and fs.segments>MAX_INTERVALS:
            raise Budget("sit_segments")
        db.execute("CREATE TABLE IF NOT EXISTS carve_free(a,b)")
        db.execute("DELETE FROM carve_free")
        previous = catalog.low
        for i,(a,b) in enumerate(fs.free_ranges()):
            if i>=MAX_INTERVALS:
                raise Budget("free_intervals")
            if not previous<=a<b<=catalog.high:
                raise Fault("空闲范围重叠或越界")
            db.execute("INSERT INTO carve_free VALUES(?,?)",(a,b))
            previous = b
        return db.execute("SELECT a,b FROM carve_free ORDER BY rowid"),None
    if fmt.startswith("FAT"):
        start = fs.start+fs.first_data
        limit = min(fs.end_cluster,fs.mask-16)
        return [(start,start+(limit-1)*fs.cluster_size)],(start,fs.cluster_size,2,fs._next)
    if fmt=="exFAT":
        return [(fs.heap,fs.heap+(fs.limit-1)*fs.cluster)],(fs.heap,fs.cluster,2,fs.used)
    if fmt=="NTFS":
        if not fs.bitmap:
            raise Fault("NTFS 缺少簇位图")
        end = fs.start+fs.clusters*fs.cluster
        mirror = fs.start+catalog.volume["mirror_cluster"]*fs.cluster
        db.execute("INSERT INTO carve_exclude VALUES(?,?)",(mirror,mirror+max(4*fs.width,fs.cluster)))
        # $Boot covers at least 8 KiB. Do not use a cluster containing a backup boot sector.
        end = min(end,catalog.high-catalog.volume["sector_bytes"])
        return [(fs.start+max(8192,fs.cluster),end)],(fs.start,fs.cluster,0,fs.bitmap)
    db.executemany("INSERT INTO carve_exclude VALUES(?,?)",_metadata(fs))
    return [(fs.pos(fs.first),fs.start+fs.count*fs.block)],(fs.start,fs.block,0,fs.used)


def _gaps(catalog,ranges):
    # Freeze the pre-carve extent set. It includes unclaimed deleted candidates and fragments.
    query = """SELECT a,b FROM carve_exclude UNION ALL SELECT begin,end FROM allocations
               UNION ALL SELECT json_extract(body,'$.logical') AS a,
                                json_extract(body,'$.logical')+json_extract(body,'$.length') AS b
               FROM stage WHERE section='extents' AND seq<=? AND json_extract(body,'$.logical') IS NOT NULL
               ORDER BY 1,2"""
    occupied = catalog.db.execute(query,(catalog.seq.get("extents",0),))
    hit = next(occupied,None)
    for low,high in ranges:
        while hit and hit[0]<high:
            catalog.check()
            if low<hit[0]:
                yield low,hit[0]
            low = max(low,hit[1])
            if low>=high:
                break
            hit = next(occupied,None)
        if low<high:
            yield low,high


def _physical(image,catalog,ranges,bitmap):
    probes = 0
    for low,high in _gaps(catalog,ranges):
        while low<high:
            catalog.check()
            loc = image.locate(low,high-low)
            length = loc["length"]
            if not 0<length<=high-low:
                raise Fault("雕复区间缺少有效的物理映射")
            if loc.get("physical") is None or loc.get("codec") in ("zero","hole","dont_care"):
                low+=length
                continue
            end = low+min(length,WINDOW)
            if bitmap is None:
                yield low,end
            else:
                origin,width,first,used = bitmap
                at = free = low
                while at<end:
                    k = (at-origin)//width
                    following = min(end,origin+(k+1)*width)
                    probes+=1
                    if probes>2**20:
                        raise Budget("allocation_probes")
                    if not probes%1024:
                        catalog.check()
                    if used(first+k):
                        if free<at:
                            yield free,at
                        free = following
                    at = following
                if free<end:
                    yield free,end
            low = end


class Scanner:
    def __init__(self,image,catalog,prefix):
        self.image,self.catalog,self.prefix = image,catalog,prefix
        self.hits = self.scanned = self.work = 0
        self.limits = set()
        self.buf = bytearray()
        self.base = self.cursor = 0
        self.wait = 512

    def identify(self,at,final):
        head = bytes(self.buf[at:at+4])
        spec = ("jpeg","jpg",jpeg) if head.startswith(b"\xff\xd8\xff") else SIGNATURES.get(head)
        if not spec:
            return
        kind,ext,parse = spec
        avail = len(self.buf)-at
        n = min(self.wait,avail,MAX_SINGLE_CARVE_BYTES)
        while True:
            self.catalog.check()
            self.work+=n
            if self.work>8*MAX_CARVE_SCAN_BYTES:
                raise Budget("parser_work")
            try:
                size = parse(self.buf[at:at+n])
            except More as exc:
                if (exc.declared or 0)>MAX_SINGLE_CARVE_BYTES or n>=MAX_SINGLE_CARVE_BYTES:
                    self.limits.add("MAX_SINGLE_CARVE_BYTES")
                    return
                if n<avail:
                    n = min(MAX_SINGLE_CARVE_BYTES,avail,n*2)
                    continue
                if not final:
                    self.wait = min(MAX_SINGLE_CARVE_BYTES,n*2)
                    raise
                if not exc.available:
                    return
                declared = exc.declared or exc.available
                state = "CANDIDATE" if kind=="evtx" and exc.declared==exc.available else "FRAGMENT"
                return kind,ext,state,declared,exc.available
            if size:
                return kind,ext,"CANDIDATE",size,size
            return

    def drain(self,final=False):
        while self.cursor<len(self.buf) and (final or len(self.buf)-self.cursor>=self.wait):
            if self.hits>=MAX_CARVE_HITS:
                raise Budget("MAX_CARVE_HITS")
            try:
                hit = self.identify(self.cursor,final)
            except More:
                break
            self.wait = 512
            if not hit:
                self.cursor+=512
                continue
            kind,ext,state,size,available = hit
            offset = self.base+self.cursor
            if self.catalog.read_bytes+available>max(256*WINDOW,8*(self.catalog.high-self.catalog.low)):
                raise Budget("logical_expansion")
            self.catalog.entry(dict(path=f"{self.prefix}/carved/{offset:012x}.{ext}",offset=offset,
                                    directory=False,deleted=True,carved=True,carved_kind=kind,
                                    state=state,content_verified=False,assumption="contiguous_unallocated_carve",
                                    bytes=size,available_bytes=available),[(offset,available)],case_sensitive=True)
            self.hits+=1
            self.cursor+=(available+511)//512*512
        skip = min(self.cursor,len(self.buf))
        del self.buf[:skip]
        self.cursor-=skip
        self.base+=skip

    def run(self,spans):
        for low,high in spans:
            if low!=self.base+len(self.buf):
                self.drain(True)
                self.base,self.cursor,self.wait = low,(-low)%512,512
            n = min(high-low,MAX_CARVE_SCAN_BYTES-self.scanned)
            if n:
                self.buf.extend(self.image.at(low,n))
                self.scanned+=n
                self.drain()
            if low+n!=high:
                raise Budget("MAX_CARVE_SCAN_BYTES")
        self.drain(True)


def eligible(volume):
    return not volume.get("depth") and (volume["format"]=="unknown" or
            volume["format"] in HEALTHY and volume.get("partial") is False)


def scan(image,catalog,fs=None,root_prefix=None):
    volume = catalog.volume
    fmt = volume["format"]
    if not eligible(volume) or getattr(catalog,"preflight",False):
        return
    if fmt!="unknown" and fs is None:
        return
    prefix = root_prefix or f"p{volume['partition']}"
    scanner = Scanner(image,catalog,prefix)
    try:
        ranges,bitmap = _layout(catalog,fs,fmt)
        scanner.run(_physical(image,catalog,ranges,bitmap))
    except Budget as exc:
        scanner.limits.add(str(exc))
    except Fault as exc:
        catalog.record("history",dict(state="CARVE_SKIPPED",partition=volume["partition"],reason=str(exc)))
    if scanner.limits:
        catalog.record("history",dict(state="CARVE_BUDGET",partition=volume["partition"],
                                      limits=sorted(scanner.limits),scanned_bytes=scanner.scanned,hits=scanner.hits))
