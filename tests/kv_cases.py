"""Independent tiny writers for the static storage layouts accepted by the case reader."""
import struct


def mask(raw):
    value = 0xffffffff
    for b in raw:
        value ^= b
        for _ in range(8):
            value = (value>>1) ^ (0x82f63b78 if value&1 else 0)
    value ^= 0xffffffff
    return (((value<<17)|(value>>15))+0xa282ead8)&0xffffffff


def var(n):
    return bytes([n]) if n<128 else bytes([128+n%128])+var(n//128)


def string(buf):
    return var(len(buf))+buf


def fragment(tag,raw):
    part = bytes((tag,))+raw
    return struct.pack("<IH",mask(part),len(raw))+part


def batch(seq,items):
    body = bytearray(struct.pack("<QI",seq,len(items)))
    for key,value in items:
        body.extend((b"\x00" if value is None else b"\x01")+string(key))
        if value is not None:
            body.extend(string(value))
    return bytes(body)


def log(raw):
    result = bytearray()
    while raw:
        part,raw = raw[:32761],raw[32761:]
        result.extend(fragment((3 if raw else 4) if result else (2 if raw else 1),part))
    return bytes(result)


def block(items):
    previous = b""
    result = bytearray()
    for key,value in items:
        common=0
        for x,y in zip(key,previous):
            if x!=y:
                break
            common += 1
        result.extend(var(common)+var(len(key)-common)+var(len(value))+key[common:]+value)
        previous = key
    return bytes(result)+struct.pack("<II",0,1)


def sst(groups,*,version=0,compression=0,corrupt=None,bad_restart=False,oversized=False):
    output = bytearray()
    def put(data,codec=0,broken=False):
        if codec==1:
            if oversized:
                data = var(9*1024**2)+b"\x00z"
            elif len(data)<=60:
                data = var(len(data))+bytes([(len(data)-1)*4])+data
            else:
                data = var(len(data))+b"\xf4"+struct.pack("<H",len(data)-1)+data
        handle = var(len(output))+var(len(data))
        raw = data+bytes([codec])
        output.extend(raw+struct.pack("<I",mask(raw)^int(broken)))
        return handle
    refs=[]
    for i,group in enumerate(groups):
        rows = [(k+struct.pack("<Q",seq*256+tag),value) for k,seq,tag,value in group]
        data = block(rows)
        if bad_restart:
            data = data[:-8]+struct.pack("<II",1,1)
        refs.append((rows[-1][0],put(data,compression,i==corrupt)))
    metadata = put(block([]))
    index = put(block(refs))
    handles = (metadata+index).ljust(40,b"\0")
    if version:
        return bytes(output)+b"\x01"+handles+struct.pack("<IQ",version,0x88e241b785f4cff7)
    return bytes(output)+handles+struct.pack("<Q",0xdb4775248b80fb57)
