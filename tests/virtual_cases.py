"""Synthetic guest layouts from independent binary writers, not exported production metadata."""
from __future__ import annotations

import struct
import zlib


def align(k,size):
    return k+(-k%size)


def checksum(buf,k):
    struct.pack_into(">I",buf,k,0xffffffff-sum(buf))


def vhd(raw,dynamic=False,invalid=""):
    end = bytearray(512)
    struct.pack_into(">8sIIQ",end,0,b"conectix",2,65536,512 if dynamic else (1<<64)-1)
    struct.pack_into(">QQII",end,40,len(raw),len(raw),0,3 if dynamic else 2)
    end[68:84]=bytes(range(16))
    if invalid=="parent":
        end[63]=4
    checksum(end,64)
    if invalid=="footer":
        end[99]^=1
    if not dynamic:
        return raw+end
    width = 65536
    total = align(len(raw),width)//width
    image = bytearray(end)
    header = bytearray(1024)
    struct.pack_into(">8sQQIII",header,0,b"cxsparse",2**64-1,1536,65536,total,width)
    checksum(header,36)
    if invalid=="header":
        header[700]^=1
    image.extend(header)
    image.extend(b"\xff"*align(total*4,512))
    for i in reversed(range(total)):
        data = raw[width*i:width*(i+1)].ljust(width,b"\0")
        if any(data):
            slots = bytearray(512)
            block = bytearray(data)
            struct.pack_into(">I",image,1536+4*i,len(image)//512)
            for j in range(128):
                if any(data[j*512:j*512+512]):
                    slots[j//8]|=128>>(j%8)
                else:
                    block[j*512:j*512+512]=b"?"*512
            image.extend(slots+block)
    if invalid=="metadata":
        struct.pack_into(">I",image,1536,1)
    return image+end


def qcow(raw,version=3,extended=False,invalid=""):
    bits = 14
    unit = 1<<bits
    image = bytearray(5*unit)
    assert len(raw)<unit*unit//16
    struct.pack_into(">4sIQIIQIIQQIIQ",image,0,b"QFI\xfb",version,0,0,bits,len(raw),0,1,unit,2*unit,1,0,0)
    if version==3:
        struct.pack_into(">QQQII",image,72,16 if extended else 0,0,0,4,104)
    struct.pack_into(">Q",image,unit,4*unit+2**63)
    struct.pack_into(">Q",image,2*unit,3*unit)
    for j in reversed(range(align(len(raw),unit)//unit)):
        block = raw[j*unit:(j+1)*unit].ljust(unit,b"\0")
        entry = 4*unit+j*(16 if extended else 8)
        if not any(block):
            if version==3 and not extended and j%2:
                struct.pack_into(">Q",image,entry,1)
            continue
        start = len(image)
        if j%2==0 and not extended:
            compressor = zlib.compressobj(wbits=-12)
            stored = compressor.compress(block)+compressor.flush()
            count = (len(stored)-1)//512
            struct.pack_into(">Q",image,entry,2**62+(count<<(62-(bits-8)))+start)
            image.extend(stored.ljust(unit,b"\0"))
        else:
            struct.pack_into(">Q",image,entry,2**63+start)
            if extended:
                used = 0
                target = bytearray(b"?"*unit)
                for k in range(32):
                    if any(block[k*512:k*512+512]):
                        used|=1<<k
                        target[k*512:k*512+512]=block[k*512:k*512+512]
                struct.pack_into(">Q",image,entry+8,used+((0xffffffff-used)<<32))
                block = target
            image.extend(block)
    for i in range(len(image)//unit):
        struct.pack_into(">H",image,3*unit+i*2,1)
    if invalid=="dirty":
        image[79]|=1
    if invalid=="backing":
        image[15]=111
    if invalid=="ref":
        image[3*unit+9]=0
    if invalid=="overlap":
        struct.pack_into(">Q",image,4*unit,unit)
    if invalid=="subcluster":
        image[4*unit+11]|=1
    if invalid=="deflate":
        image[-unit]^=255
    return image


def vmdk(raw,compressed=False,invalid="",extra=False):
    sectors = len(raw)//512
    grain = 8192
    assert sectors<=512*16
    image = bytearray(12*512)
    flags = 0x30005 if compressed else 7
    struct.pack_into("<4sIIQQQQIQQQ",image,0,b"KDMV",3,flags,sectors,16,1,1,512,
                     7 if not compressed else 0,2,12)
    image[73:77]=b"\n \r\n"
    image[77]=int(compressed)
    label = "streamOptimized" if compressed else "monolithicSparse"
    parent = "10ae121a" if invalid=="parent" else "ffffffff"
    desc = ('# Disk DescriptorFile\nversion=1\nCID=ed668855\nparentCID='+parent+
            '\ncreateType="'+label+'"\nRW '+str(sectors)+' SPARSE "guest.vmdk"\n').encode()
    image[512:512+len(desc)]=desc
    struct.pack_into("<I",image,2*512,3)
    if not compressed:
        struct.pack_into("<I",image,7*512,8)
    for i in range(align(len(raw),grain)//grain):
        block = raw[i*grain:i*grain+grain].ljust(grain,b"\0")
        if not any(block):
            unit = i%2
        else:
            unit = len(image)//512
            if compressed:
                payload = zlib.compress(block)
                image.extend(struct.pack("<QI",i*16+int(invalid=="lba"),len(payload))+payload)
                image.extend(bytes(-len(image)%512))
            else:
                image.extend(block)
        struct.pack_into("<I",image,3*512+i*4,unit)
        if not compressed:
            struct.pack_into("<I",image,8*512+i*4,unit)
    if invalid=="mirror":
        image[8*512]^=1
    if invalid=="dirty":
        image[72]=1
    if invalid=="overlap":
        for pos in (3*512,8*512):
            struct.pack_into("<I",image,pos,1 if compressed else 2)
    if extra:
        footer = bytes(image[:512])
        struct.pack_into("<Q",image,56,2**64-1)
        image.extend(struct.pack("<QII496x",1,0,3)+footer+bytes(512))
    return bytes(image)


def crc32(data):
    # Reference implementation without the production lookup table.
    result = 2**32-1
    for b in data:
        result^=b
        for _ in range(8):
            result = (result>>1)^(0x82f63b78 if result%2 else 0)
    return result^(2**32-1)


def vhdx(raw,invalid=""):
    from uuid import UUID
    unit = 1024*1024
    image = bytearray(4*unit)
    image[:8]=b"vhdxfile"
    for i in range(2):
        head = bytearray(4096)
        struct.pack_into("<4sIQ",head,0,b"head",0,1 if invalid=="tie" else 1+i)
        struct.pack_into("<HHIQ",head,64,0,1,unit,unit)
        if i and invalid=="log":
            head[49]=97
        struct.pack_into("<I",head,4,crc32(head))
        if invalid=="header" and not i or invalid=="headers":
            head[9]^=1
        where = 65536*(i+1)
        image[where:where+4096]=head
    region = bytearray(65536)
    struct.pack_into("<4sII",region,0,b"regi",0,2)
    for k,guid in enumerate(("2DC27766-F623-4200-9D64-115E9BFD4A08","8B7CA206-4790-4B9A-B8FE-575F050F886E")):
        struct.pack_into("<16sQII",region,16+32*k,UUID(guid).bytes_le,(k+2)*unit,unit,1)
    struct.pack_into("<I",region,4,crc32(region))
    image[3*65536:5*65536]=region*2
    meta = 3*unit
    entries = [
        ("CAA16737-FA36-4D43-B3B6-33F0AA44E76B",struct.pack("<II",unit,2 if invalid=="parent" else 0)),
        ("2FA54224-CD1B-4876-B211-5DBED83BF4B8",struct.pack("<Q",len(raw))),
        ("BECA12AB-B2E6-4523-93EF-C309E000C746",bytes(range(16))),
        ("8141BF1D-A96F-4709-BA47-F233A8FAAB5F",struct.pack("<I",512)),
        ("CDA348C7-445D-4471-9CC9-E9885251C556",struct.pack("<I",4096)),
    ]
    struct.pack_into("<8sHH",image,meta,b"metadata",0,4 if invalid=="missing" else 5)
    for k,(guid,body) in enumerate(entries):
        offset = 65536+k*32
        struct.pack_into("<16sIII",image,meta+32*(k+1),UUID(guid).bytes_le,offset,len(body),6 if k else 4)
        image[meta+offset:meta+offset+len(body)]=body
    for i in reversed(range(align(len(raw),unit)//unit)):
        chunk = raw[i*unit:(i+1)*unit].ljust(unit,b"\0")
        location = 0 if invalid=="absent" else 2
        if any(chunk):
            location = len(image)+6
            image.extend(chunk)
        struct.pack_into("<Q",image,unit*2+i*8,location)
    if invalid in ("overlap","undefined","partial"):
        struct.pack_into("<Q",image,unit*2,{"overlap":2*unit+6,"undefined":1,"partial":7}[invalid])
    return image


def dmg(raw,method=5,issue=""):
    import plistlib
    import bz2
    import lzma
    mid = 128
    data = bytearray()
    records = []
    checks = bytearray()
    for start,block in ((0,raw[:mid*512]),(mid,raw[mid*512:])):
        rows = bytearray()
        for k in range(0,len(block),32768):
            value = block[k:k+32768]
            if not any(value):
                code,stored = 2,b""
            elif start==0 and k==0:
                code,stored = 1,value
            else:
                code = 0x80000000+method
                stored = {5:zlib.compress,6:bz2.compress,8:lzma.compress}[method](value)
                if issue=="codec":
                    code = 0x80000007
            rows+=struct.pack(">IIQQQQ",code,0,k//512,len(value)//512,len(data),len(stored))
            data+=stored
        rows+=struct.pack(">IIQQQQ",0xffffffff,0,len(block)//512,0,len(data),0)
        table = bytearray(204)
        struct.pack_into(">4sIQQ",table,0,b"mish",1,start+int(issue=="gap"),len(block)//512)
        struct.pack_into(">III",table,64,2,32,zlib.crc32(block)^int(issue=="logical"))
        checks+=table[72:76]
        struct.pack_into(">I",table,200,len(rows)//40)
        records.append({"Data":bytes(table+rows),"Name":"分区保存"+str(start)})
    xml = plistlib.dumps({"resource-fork":{"blkx":list(reversed(records)) if issue=="order" else records}})
    if issue=="xml":
        xml = b"<plist>"
    trailer = bytearray(512)
    struct.pack_into(">4sIIIQQQ",trailer,0,b"koly",4,512,1,0,0,len(data))
    struct.pack_into(">II",trailer,56,1,1)
    struct.pack_into(">III",trailer,80,2,32,zlib.crc32(data))
    struct.pack_into(">QQ",trailer,216,len(data),len(xml))
    if issue=="order":
        checks = checks[4:]+checks[:4]
    struct.pack_into(">III",trailer,352,2,32,zlib.crc32(checks)^int(issue=="master"))
    struct.pack_into(">IQ",trailer,488,1,len(raw)//512)
    if issue=="data":
        data[10]^=1
    return data+xml+trailer
