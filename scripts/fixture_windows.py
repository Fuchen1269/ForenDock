"""Deterministic offline Windows hives and a chunk with an inline and reused BinXML template."""
import struct
import zlib
from functools import reduce
from operator import xor

BLOCK = 4096
CHUNK = 65536
TICKS = 133485408001234567  # 2024-01-01T00:00:00.1234567Z
TREES = {
    "SYSTEM": {"ControlSet001": {"Control": {
        "ComputerName": {"ComputerName": {"ComputerName": "FD-LAB-17"}},
        "TimeZoneInformation": {"TimeZoneKeyName": "China Standard Time", "Bias": -480,
                                "StandardStart": bytes(16)},
    }}},
    "SOFTWARE": {"Microsoft": {
        "Windows NT": {"CurrentVersion": {
            "ProductName": "Windows 11 Pro", "CurrentBuild": "22631", "DisplayVersion": "23H2",
            "CurrentMajorVersionNumber": 10, "UBR": 2861,
        }},
        "Windows": {"CurrentVersion": {
            "Run": {"蓝桥时钟": r'"C:\Program Files\Lab Clock\Clock.exe" /tray'},
            "RunOnce": {"Setup": r"%SystemRoot%\Lab\Welcome.exe"},
        }},
    }},
    "SAM": {"SAM": {"Domains": {"Account": {"Users": {
        "000003E9": {}, "000001F4": {},
        "Names": {"林晓": {"": None}},
    }}}}},
}


def checksum(data):
    value = reduce(xor, struct.unpack_from("<127I", data))
    struct.pack_into("<I", data, 508, {0: 1, 0xffffffff: 0xfffffffe}.get(value, value))


def hive(label, tree=None):
    # Keep the root NK in its own bin so even the small sample uses cross-bin references.
    image = bytearray(3*BLOCK)
    for base in (0, BLOCK):
        struct.pack_into("<4sII", image, BLOCK+base, b"hbin", base, BLOCK)
    pos = 32

    def cell(data):
        nonlocal pos
        place = pos
        size = (4+len(data)+7) & ~7
        assert (pos % BLOCK)+size <= BLOCK
        struct.pack_into("<i", image, BLOCK+pos, -size)
        image[BLOCK+pos+4:BLOCK+pos+4+len(data)] = data
        pos += size
        return place

    def free():
        struct.pack_into("<i", image, BLOCK+pos, BLOCK-pos % BLOCK)

    def vk(name, value):
        key = name.encode("ascii" if name.isascii() else "utf-16le")
        if value is None:
            kind, length, pointer = 1001, 0, 0
        elif isinstance(value, int):
            kind, length, pointer = 4, 0x80000004, value & 0xffffffff
        else:
            raw = value if isinstance(value, bytes) else (value+"\0").encode("utf-16le")
            kind = 3 if isinstance(value, bytes) else (2 if "%" in value else 1)
            length, pointer = len(raw), cell(raw)
        return cell(struct.pack("<2sHIIIHH", b"vk", len(key), length, pointer, kind, name.isascii(), 0)+key)

    def nk(name, entries, parent=0xffffffff, depth=0):
        nonlocal pos
        key = name.encode("ascii" if name.isascii() else "utf-16le")
        flags = (0x20 if name.isascii() else 0) | (0 if depth else 0x0c)
        head = bytearray(76)
        struct.pack_into("<2sHQ", head, 0, b"nk", flags, TICKS)
        struct.pack_into("<H", head, 72, len(key))
        link = cell(head+key)
        if not depth:
            free()
            pos = BLOCK+32
        children, values = [], []
        for sub, value in entries.items():
            if isinstance(value, dict):
                children.append(nk(sub, value, link, depth+1))
            else:
                # REGF permits a subkey and a value with the same name (BagMRU).
                values.append(vk(sub[1] if isinstance(sub, tuple) and sub[0] == "value" else sub, value))
        subkeys = refs = 0xffffffff
        if children:
            mode = (b"lh", b"li", b"lf")[depth % 3]
            template = "<I" if mode == b"li" else "<I4x"
            index = b"".join(struct.pack(template, child) for child in children)
            subkeys = cell(struct.pack("<2sH", mode, len(children))+index)
            if not depth:
                subkeys = cell(struct.pack("<2sHI", b"ri", 1, subkeys))
        if values:
            refs = cell(struct.pack(f"<{len(values)}I", *values))
        struct.pack_into("<7I", image, BLOCK+link+4+16, parent, len(children), 0, subkeys, 0xffffffff,
                         len(values), refs)
        return link

    root = nk(label, TREES[label] if tree is None else tree)
    free()
    struct.pack_into("<4sIIQ7I", image, 0, b"regf", 3, 3, TICKS, 1, 5, 0, 1, root, 2*BLOCK, 1)
    title = label.encode("utf-16le")
    image[48:48+len(title)] = title
    checksum(image)
    return bytes(image)


def template(base):
    """Emit Event/System/EventID with a Qualifiers attribute before the actual ID slot."""
    buf = bytearray(b"\x0f\x01\x01\x00")
    sizes = []

    def named(value):
        checksum = 0
        for char in value:
            checksum = (checksum*37+ord(char)) & 65535
        buf.extend(struct.pack("<IIHH", base+len(buf)+4, 0, checksum, len(value)))
        buf.extend((value+"\0").encode("utf-16le"))

    def start(name, attr=False):
        buf.extend(struct.pack("<BH", 0x41 if attr else 1, 0xffff))
        sizes.append(len(buf))
        buf.extend(bytes(4))
        named(name)

    def end():
        buf.append(4)
        start = sizes.pop()
        struct.pack_into("<I", buf, start, len(buf)-start-4)

    start("Event")
    buf.append(2)
    start("System")
    buf.append(2)
    start("Provider", True)
    attr = len(buf)
    buf.extend(bytes(4)+b"\x06")
    named("Name")
    buf.extend(b"\x05\x01\x03\x00"+"Lab".encode("utf-16le"))
    struct.pack_into("<I", buf, attr, len(buf)-attr-4)
    buf.append(3)
    start_pos = sizes.pop()
    struct.pack_into("<I", buf, start_pos, len(buf)-start_pos-4)
    start("EventID", True)
    attr = len(buf)
    buf.extend(bytes(4)+b"\x06")
    named("Qualifiers")
    buf.extend(b"\x0e\x00\x00\x06")
    struct.pack_into("<I", buf, attr, len(buf)-attr-4)
    buf.extend(b"\x02\x0d\x01\x00\x06")
    end()
    end()
    end()
    buf.append(0)
    return bytes(buf)


def chunk_crc(chunk):
    free, = struct.unpack_from("<I", chunk, 48)
    struct.pack_into("<I", chunk, 52, zlib.crc32(chunk[512:free]))
    struct.pack_into("<I", chunk, 124, zlib.crc32(chunk[:120]+chunk[128:512]))


def evtx(ids=(6005, 6006)):
    header, chunk = bytearray(BLOCK), bytearray(CHUNK)
    struct.pack_into("<8sQQQI4H", header, 0, b"ElfFile\0", 0, 0, 11+len(ids), 128, 1, 3, BLOCK, 1)
    struct.pack_into("<I", header, 124, zlib.crc32(header[:120]))
    pos = 512
    for i, code in enumerate(ids):
        last = pos
        xml = bytearray(b"\x0f\x01\x01\x00")
        if not i:
            ref = pos+24+len(xml)+10
        xml.extend(struct.pack("<BBII", 12, 1, 42, ref))
        if not i:
            body = template(ref+24)
            xml.extend(struct.pack("<II12xI", 0, 42, len(body))+body)
            struct.pack_into("<I", chunk, 384+(42 % 32)*4, ref)
        xml.extend(struct.pack("<IHBBHBBHHB", 2, 2, 6, 0, 2, 6, 0, 7, code, 0))
        size = (28+len(xml)+7) & ~7
        struct.pack_into("<IIQQ", chunk, pos, 0x2a2a, size, 11+i, TICKS+i)
        chunk[pos+24:pos+24+len(xml)] = xml
        pos += size
        struct.pack_into("<I", chunk, pos-4, size)
    struct.pack_into("<8sQQQQIII", chunk, 0, b"ElfChnk\0", 1, len(ids), 11, 10+len(ids), 128, last, pos)
    chunk_crc(chunk)
    return bytes(header+chunk)


def files():
    return {**{f"computer/Windows/{label}": hive(label) for label in TREES},
            "computer/Windows/System.evtx": evtx()}
