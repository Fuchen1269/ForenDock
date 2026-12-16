"""Deterministic, minimal Jet Blue page writer. Independent of the analysis code."""
from __future__ import annotations

import struct
from struct import pack, pack_into

APP = r"\Device\HarddiskVolume2\程序\sample.exe"
SID = "S-1-5-21-42-1001"
TICKS = 133485408001234567
NETWORK = "{973F5D5C-1D90-4944-BE8E-24B94231A174}"
RESOURCE = "{D10CA2FE-6FCF-4F6D-848E-B2E99266FA89}"


def _old(page):
    val = 0x89abcdef
    for word, in struct.iter_unpack("<I", page[4:]):
        val ^= word
    return val


def _ecc(block, page_no, first):
    # Reference implementation by bit position, deliberately not the reader's folding algorithm.
    low = page_no
    syndrome = 0
    for i, (word,) in enumerate(struct.iter_unpack("<I", block)):
        if first and i < 2:
            continue
        low ^= word
        while word:
            pos = 32*i+(word & -word).bit_length()-1
            syndrome ^= ((len(block)*8-1-pos) << 16) | pos
            word &= word-1
    return pack("<II", low, syndrome)


def seal(buf, n, cb):
    at = (n+1)*cb
    if buf[at+37] & 0x20:
        width = cb//4 if cb > 8192 else cb
        for i in range(1, cb//width):
            pos = at+32+i*8
            buf[pos:pos+8] = _ecc(buf[at+i*width:at+(i+1)*width], n, False)
        buf[at:at+8] = _ecc(buf[at:at+width], n, True)
    else:
        pack_into("<I", buf, at+4, n)
        pack_into("<I", buf, at, _old(buf[at:at+cb]))


def record(last, fixed, variable=(), tags=(), *, large=False, nulls=0):
    fixed += nulls.to_bytes((last+7)//8, "little")
    header = pack("<BBH", last, 127+len(variable), 4+len(fixed))
    sizes, values, tagdir, blobs = bytearray(), bytearray(), bytearray(), bytearray()
    for item in variable:
        values.extend(item or b"")
        sizes.extend(pack("<H", len(values) | (0x8000 if item is None else 0)))
    for fid, flags, value in tags:
        index = len(tags)*4+len(blobs)
        tagdir.extend(pack("<HH", fid, index | (0x4000 if flags and not large else 0)))
        if flags or large:
            blobs.append(flags)
        blobs.extend(value)
    return header+fixed+sizes+values+tagdir+blobs


def catalog(owner, kind, ident, param, name, length=0, offset=0):
    return record(9, pack("<IHIIIIIBH", owner, kind, ident, param, length, 0, 0, 0, offset),
                  (name.encode("ascii"), None))


def srum(cb=4096, *, storage="lv", state=3, duplicate=False, mapped=True, sid="binary",
         branch=10, old=False, broken_lv=False, stamp=45292.5, null_recvd=False,
         app=APP, resource_time=TICKS, variable_time=False):
    large = cb > 8192
    buf = bytearray(14*cb)
    pack_into("<II", buf, 4, 0x89abcdef, 0x620)
    pack_into("<I", buf, 52, state)
    pack_into("<II", buf, 232, 0x122, cb)
    pack_into("<I", buf, 0, _old(buf[:cb]))
    buf[cb:2*cb] = buf[:cb]

    def page(n, owner, flags, rows, prefix=b""):
        at = (n+1)*cb
        high = 0
        head = 80 if large else 40
        tags = [(0, bytes(16) if flags & 1 else prefix)]
        for key, data, bits in rows:
            key_header = pack("<H", len(prefix)) if bits & 4 else b""
            tag = bytearray(key_header+pack("<H", len(key))+key+data)
            if large:
                tag[1] |= bits << 5
            tags.append((bits, tag))
        for i, (bits, data) in enumerate(tags):
            pos = at+head+high
            buf[pos:pos+len(data)] = data
            pack_into("<HH", buf, at+cb-4*(i+1), len(data), high | (0 if large else bits << 13))
            high += len(data)
        free = cb-head-len(tags)*4-high
        assert free >= 0
        pack_into("<IHHHHI", buf, at+24, owner, free, 0, high, len(tags) | 0x1000, flags | (0 if old else 0x2000))
        if large:
            pack_into("<I", buf, at+64, n)
        seal(buf, n, cb)

    definitions = []
    if mapped:
        definitions += [catalog(20, 1, 20, 6, "SruDbIdMapTable"),
                        catalog(20, 2, 1, 14, "IdIndex", 4, 4), catalog(20, 2, 2, 2, "IdType", 1, 8),
                        catalog(20, 2, 128 if storage == "variable" else 256,
                                9 if storage == "variable" else 11, "IdBlob", 0)]
        if storage in ("lv", "lv64"):
            definitions.append(catalog(20, 4, 21, 7, "LV"))
    base = [(1, "AutoIncId", 14, 4, 4), (2, "AppId", 14, 4, 8), (3, "UserId", 14, 4, 12)]
    network = base+[(4, "InterfaceLuid", 18, 8, 16), (5, "BytesSent", 15, 8, 24),
                    (6, "BytesRecvd", 15, 8, 32), (256, "ConnectedTime", 14, 4, 0),
                    (128 if variable_time else 7, "TimeStamp", 8, 8, 0 if variable_time else 40)]
    resource = base+[(4, "TimeStamp", 15, 8, 16), (5, "ForegroundCycleTime", 15, 8, 24),
                     (6, "BackgroundCycleTime", 15, 8, 32), (7, "ForegroundBytesRead", 15, 8, 40),
                     (8, "BackgroundBytesRead", 15, 8, 48), (9, "ForegroundBytesWritten", 15, 8, 56),
                     (10, "BackgroundBytesWritten", 15, 8, 64)]
    for owner, root, name, cols in ((30, 8, NETWORK, network), (40, 11, RESOURCE, resource)):
        definitions.append(catalog(owner, 1, owner, root, name))
        definitions.extend(catalog(owner, 2, fid, typ, key, length, off) for fid, key, typ, length, off in cols)
    page(4, 2, 5, [(b"", pack("<I", 5), 0)])
    page(5, 2, 2, [(pack(">H", i), data, 0) for i, data in enumerate(definitions)])

    if mapped:
        lid = pack(">Q", (1 << 63)+11) if storage == "lv64" else pack(">I", 11)
        path = (app+"\0").encode("utf-16le")
        user = (b"\x01\x03\0\0\0\0\0\x05"+pack("<III", 21, 42, 1001) if sid == "binary"
                else SID.encode(sid))
        if storage in ("lv", "lv64"):
            page(7, 21, 0x81, [(b"", pack("<I", 12), 0)])
            page(12, 21, 0x82, [(b"", pack("<II", 1, len(path)), 4),
                                (pack(">I", 0), path[:8], 4),
                                (pack(">I", 9 if broken_lv else 8), path[8:], 4)], lid)

        def identity(idx, typ, data, flag=1):
            args = ((data,), ()) if storage == "variable" else ((), ((256, flag, data),))
            return pack(">I", idx), record(2, pack("<IB", idx, typ), *args, large=large), 0

        first = (identity(7, 0, lid[::-1], 5) if storage.startswith("lv")
                 else identity(7, 0, path, 3 if storage == "compressed" else 1))
        page(6, 20, 3, [first, identity(8, 3, user)]+([identity(7, 1, b"B\0")] if duplicate else []))

    page(8, 30, 5, [(b"m", pack("<I", 9), 0), (b"", pack("<I", branch), 0)])
    fixed = pack("<IIIQqq", 1, 7, 8, 2**53+41, 999, 123)
    when = pack("<d", stamp) if isinstance(stamp, float) else pack("<Q", stamp)
    data = record(6 if variable_time else 7, fixed+(b"" if variable_time else when),
                  (when,) if variable_time else (), ((256, 0, pack("<I", 61)),), large=large,
                  nulls=32 if null_recvd else 0)
    page(9, 30, 2, [(b"a", data, 4), (b"b", data, 2)], b"prefix")
    page(10, 30, 2, [(b"z", data, 2)])
    resource_row = record(10, pack("<IIIQqqqqqq", 1, 7, 8, resource_time, 111, 22, 50, 9, 4, 8))
    page(11, 40, 3, [(b"r", resource_row, 0)])
    return bytes(buf)
