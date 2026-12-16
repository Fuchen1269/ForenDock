"""Independent deterministic container writers for fixed logical byte sequences."""
from __future__ import annotations

import bz2
import hashlib
import json
import struct
import zlib

from tests.device_cases import DeviceCase


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def checksum(raw):
    return bytes(raw)+struct.pack("<I",zlib.adler32(raw))


def classic(raw,*,segments=2,sectors=4,base=True,broken=""):
    assert len(raw)%512==0
    size = sectors*512
    chunks = [raw[k:k+size] for k in range(0,len(raw),size)]
    assert len(chunks)>=segments
    files = []
    for index in range(segments):
        buf = bytearray(b"EVF\t\r\n\xff\0\x01"+struct.pack("<HH",index+1,0))

        def emit(name,data=b"",end=False):
            desc = bytearray(72)
            desc[:len(name)] = name
            n = 0 if end else 76+len(data)
            struct.pack_into("<QQ",desc,16,len(buf)+n,n)
            buf.extend(checksum(desc))
            buf.extend(data)

        info = bytearray(1048)
        info[0]=1
        struct.pack_into("<IIIQ",info,4,len(chunks),sectors,512,len(raw)//512)
        info[64:80]=bytes(range(16))
        if index and broken=="set":
            info[64] ^= 1
        emit(b"data" if index else b"volume",checksum(info))
        addresses = bytearray()
        target = len(buf)+76
        origin = len(buf) if base else 0
        payload = bytearray()
        for k in range(index*len(chunks)//segments,(index+1)*len(chunks)//segments):
            compressed = k%2==0
            entry = target+len(payload)-origin+(0x80000000 if compressed else 0)
            addresses.extend(struct.pack("<I",entry))
            payload.extend(zlib.compress(chunks[k]) if compressed else checksum(chunks[k]))
        if broken=="content" and not index:
            payload[-1]^=1
        emit(b"sectors",payload)
        table = checksum(struct.pack("<I4xQ4x",len(addresses)//4,origin))+checksum(addresses)
        emit(b"table",table)
        if broken=="duplicate":
            addresses[0]^=1
            table = table[:24]+checksum(addresses)
        emit(b"table2",table)
        if index+1==segments:
            digest = hashlib.md5(raw,usedforsecurity=False).digest()+hashlib.sha1(raw,usedforsecurity=False).digest()
            if broken=="digest":
                digest = digest[:-1]+bytes([digest[-1]^1])
            emit(b"digest",checksum(digest+bytes(40)))
        emit(b"done" if index+1==segments else b"next",end=True)
        files.append(bytes(buf))
    return files


def extended(raw,*,segments=2,sectors=4,method=1,broken=""):
    assert len(raw)%512==0
    size = sectors*512
    chunks = [raw[k:k+size] for k in range(0,len(raw),size)]
    compress = zlib.compress if method==1 else bz2.compress
    result = []
    for i in range(segments):
        buf = bytearray(b"EVF2\r\n\x81\0\2\1"+struct.pack("<HI",method,i+1)+bytes(range(16)))
        prior = 0

        def emit(tag,data=b"",pad=None):
            nonlocal prior
            n = (-len(data))%16
            body = data+bytes(n)
            dig = hashlib.md5(body,usedforsecurity=False).digest()
            flags = 3 if tag==4 and broken=="flags" else 1
            if tag==4 and broken=="checksum":
                dig=bytes(16)
            info = struct.pack("<IIQQII16s12x",tag,flags,prior,len(body),64,n if pad is None else pad,dig)
            buf.extend(body)
            prior = len(buf)
            buf.extend(checksum(info))

        for t,description in ((1,f"bp\tts\tdt\n512\t{len(raw)//512}\tf"),
                              (2,f"tb\tsb\tcp\n{len(chunks)}\t{sectors}\t{method}")):
            text = f"\ufeff1\nmain\n{description}\n\n".encode("utf-16le")
            emit(t,compress(text))
        data,items = bytearray(),bytearray()
        first = i*len(chunks)//segments
        for k in range(first,(i+1)*len(chunks)//segments):
            block = chunks[k]
            if block==block[:8]*(len(block)//8):
                items.extend(struct.pack("<8sII",block[:8],0,5))
            else:
                code = 1 if k%2==0 else 2
                value = compress(block) if code==1 else checksum(block)
                items.extend(struct.pack("<QII",len(buf)+len(data),len(value),code))
                data.extend(value+bytes(-len(value)%16))
        emit(3,data)
        head = struct.pack("<QII",first+int(broken=="offset"),len(items)//16,0)
        emit(4,checksum(head)+bytes(12)+checksum(items)+bytes(12),24)
        if i+1==segments:
            emit(9,checksum(hashlib.sha1(raw,usedforsecurity=False).digest()))
        emit(13 if i+1<segments else 15)
        result.append(bytes(buf))
    return result


def fat_files(files,removed=()):
    """FAT16 has one sector per cluster. Each deleted proposal has explicit free or reused units."""
    from scripts.fixture_disks import fat_image,long_slots,entry
    disk = bytearray(fat_image(bare=True))
    address = 512
    first = 20*512
    directory = 18*512
    disk[512:] = bytes(len(disk)-512)
    disk[512:516]=bytes.fromhex("f8ffffff")
    n = 2

    def link(k,v):
        struct.pack_into("<H",disk,address+k*2,v)

    entries = bytearray()
    for i,(path,raw) in enumerate(files):
        alias = f"D{i:07d}DAT".encode()
        entries.extend(long_slots(path,alias)+entry(alias,n,len(raw)))
        disk[first+(n-2)*512:first+(n-2)*512+len(raw)] = raw
        for j in range((len(raw)+511)//512):
            link(n,65535 if (j+1)*512>=len(raw) else n+1)
            n+=1
    for name,raw,allocated in removed:
        entries.extend(entry(b"\xe5"+name,n,len(raw)))
        disk[first+(n-2)*512:first+(n-2)*512+len(raw)]=raw
        for j in allocated:
            link(n+j,65535)
        n+=(len(raw)+511)//512
    assert len(entries)<1024 and n<4095
    disk[directory:directory+len(entries)]=entries
    return bytes(disk)


def large_fat(payload):
    """FAT32 root and one independently generated long chain, tolerating a short final cluster."""
    from scripts.fixture_disks import entry
    count = max(65525,1+(len(payload)+511)//512)
    fsize = ((2+count)*4+511)//512
    sectors = 32+fsize+count
    disk = bytearray(sectors*512)
    disk[:11] = b"\xeb\x58\x90FATLAB01"
    struct.pack_into("<HBHBHHBH",disk,11,512,1,32,1,0,0,248,0)
    struct.pack_into("<4I",disk,32,sectors,fsize,0,2)
    disk[82:90],disk[510:512] = b"FAT32   ",b"\x55\xaa"
    table,root = 32*512,(32+fsize)*512
    struct.pack_into("<III",disk,table,0xffffff8,0xfffffff,0xfffffff)
    length = (len(payload)+511)//512
    for i in range(length):
        struct.pack_into("<I",disk,table+(3+i)*4,i+4 if i+1<length else 0xfffffff)
    disk[root:root+32] = entry(b"LARGE   DAT",3,len(payload))
    disk[root+512:root+512+len(payload)] = payload
    return bytes(disk)


class ImageCase(DeviceCase):
    def uri(self,path):
        return self.ws.db.execute("SELECT uri FROM nodes WHERE path=? AND is_current=1",(str(path),)).fetchone()[0]

    def scan(self,path,**args):
        job = self.call("disk.scan",uri=self.uri(path),wait=True,**args)
        self.assertEqual(job["state"],"SUCCEEDED",job)
        self.assertTrue(job["verified"])
        return job

    def items(self,job,section="entries",**params):
        return self.rows("disk.contents",id=job["id"],section=section,**params)

    def output(self,job,**params):
        data = self.call("disk.materialize",id=job["id"],wait=True,**params)
        self.assertEqual(data["state"],"SUCCEEDED",data)
        path = self.ws.resolve(data["output_uri"])
        self.assertEqual(sha(path.read_bytes()),data["value"])
        proof = json.loads(path.with_name(path.name+".provenance.json").read_text())
        self.assertEqual(proof["sha256"],data["value"])
        self.assertEqual(proof["details"]["selection"]["logical_sha256"],job["value"])
        return data,path,proof["details"]
