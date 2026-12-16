"""Byte-level registry activity and automatic destination writers. No device inputs."""
from __future__ import annotations

import struct
from uuid import UUID

if __package__:
    from .fixture_windows import TICKS, hive
    from .fixture_windows_artifacts import GUID1, GUID4, shortcut
else:
    from fixture_windows import TICKS, hive
    from fixture_windows_artifacts import GUID1, GUID4, shortcut

APP_ID = "abcdef12457890ab"
TARGET = "C:\\比赛\\目录🧭"
HASH = "0123456789ABCDEF0123456789ABCDEF01234567"
FREE = 0xffffffff
END = 0xfffffffe


def shell_item(kind, name, version=9):
    if kind == 0x2f:
        data = bytes([kind])+name.encode("ascii")+bytes(19)
    else:
        data = bytes([kind])+bytes(11)+b"FOLDER~1\0\0"
        if version:
            longname = (name+"\0").encode("utf-16le")
            offset = {3: 20, 7: 38, 8: 42, 9: 46}[version]
            extra = bytearray(offset)
            struct.pack_into("<HHI", extra, 0, offset+len(longname)+2, version, 0xbeef0004)
            struct.pack_into("<H", extra, 16, offset)
            data += extra+longname+struct.pack("<H", len(data)+2)
    return struct.pack("<H", len(data)+2)+data+b"\0\0"


def registry_samples():
    modern = dict(FileId="0000"+HASH, LowerCaseLongPath=r"c:\app\test.exe", Name="test.exe", Publisher="课题组",
                  Version="1.2.3", BinaryType="pe64", Size=1101, LinkDate="2023-09-01 12:10:01")
    inventory = {"InventoryApplicationFile": {"record": modern, "partial": dict(FileId="0000"+HASH[:-1])},
                 "InventoryApplication": {"app-1": dict(Name="ForenDock", Publisher="教学", Version="3.41",
                                                        ProgramId="P01", RootDirPath="C:\\app")}}
    old = {"File": {"vol-1": {"file-2": {"0": "reader", "1": "lab", "6": 42, "f": 1700000000,
                                          "15": r"C:\Old\read.exe", "101": "0000"+HASH, "100": "P02"}}}}
    explorer = {"TypedPaths": {"url10": r"C:\Ten", "url2": r"C:\Two", "url1": r"C:\First", "extra": "x"},
                "RecentDocs": {"MRUListEx": struct.pack("<III", 9, 2, FREE),
                               "2": "材料.txt\0".encode("utf-16le")+b"\0other",
                               "9": "报告.docx\0".encode("utf-16le")+b"tail",
                               ".pdf": {"4": "参考.pdf\0".encode("utf-16le"), "MRUListEx": struct.pack("<II", 4, FREE)}}}
    bags = {("value", "0"): shell_item(0x2f, "C:\\"), "MRUListEx": struct.pack("<II", 0, FREE),
            "0": {("value", "5"): shell_item(0x31, "比赛"), "5": {"2": shell_item(0x32, "目录🧭", 7)}}}
    return {"Amcache.hve": hive("Amcache", {"Root": inventory}), "legacy/Amcache.hve": hive("Root", old),
            "NTUSER.DAT": hive("NTUSER", {"Software": {"Microsoft": {"Windows": {
                "CurrentVersion": {"Explorer": explorer}, "Shell": {"BagMRU": bags}}}}}),
            "UsrClass.dat": hive("UsrClass", {"Local Settings": {"Software": {"Microsoft": {"Windows": {
                "Shell": {"BagMRU": bags}}}}}})}


def destinations(version, numbers=(1, 10), path=TARGET):
    data = bytearray(struct.pack("<III20x", version, len(numbers), 1))
    for i, number in enumerate(numbers):
        entry = bytearray(114 if version == 1 else 130)
        struct.pack_into("<16s16s", entry, 8, UUID(GUID4).bytes_le, UUID(GUID1).bytes_le)
        struct.pack_into("<16sI4xfQI", entry, 72, b"LAB-PC", number, 7.5+i, TICKS+i, 0 if not i else FREE)
        if version != 1:
            struct.pack_into("<I", entry, 116, 12+i)
        encoded = (path+str(number)).encode("utf-16le")
        struct.pack_into("<H", entry, len(entry)-2, len(encoded)//2)
        data += entry+encoded
        if version != 1:
            data += bytes(4)
    return bytes(data)


def compound(streams, version=3, *, extended=False):
    """One root directory with both regular and short streams. Sector numbers start at zero."""
    width, shift = (512, 9) if version == 3 else (4096, 12)
    fats = 110 if extended else 1
    directory = fats+int(extended)
    assert len(streams)+1 <= width//128
    mini, mchain = bytearray(), []
    normal = []
    for name, data in streams.items():
        if len(data) < 4096:
            start = len(mini)//64
            mini.extend(data+bytes(-len(data) % 64))
            mchain.extend([*range(start+1, len(mini)//64), END])
            normal.append((name, start, len(data), None))
        else:
            normal.append((name, None, len(data), data))
    blocks = [bytearray(width) for _ in range(directory+1)]
    fat = [0xfffffffd]*fats+([0xfffffffc] if extended else [])+[END]
    if extended:
        blocks[fats][:] = struct.pack("<I", 109)+b"\xff"*(width-8)+struct.pack("<I", END)

    def chain(data):
        index = len(blocks)
        for pos in range(0, len(data), width):
            blocks.append(data[pos:pos+width].ljust(width, b"\0"))
            fat.append(len(blocks) if pos+width < len(data) else END)
        return index

    small = chain(struct.pack(f"<{len(mchain)}I", *mchain).ljust(width, b"\xff")) if mchain else END
    root = chain(mini) if mini else END
    directory_data = blocks[directory]
    for i, (name, start, length, data) in enumerate([("Root Entry", root, len(mini), None)]+normal):
        title = (name+"\0").encode("utf-16le")
        if data is not None:
            start = chain(data)
        struct.pack_into("<64sHBBIII", directory_data, i*128, title, len(title), 2 if i else 5, 1,
                         FREE, i+1 if 0 < i < len(streams) else FREE, FREE if i else 1)
        struct.pack_into("<IQ", directory_data, i*128+116, start, length)
    if extended:
        blocks.extend([bytes(width)]*(109*width//4+1-len(blocks)))
    payload = struct.pack(f"<{len(fat)}I", *fat).ljust(fats*width, b"\xff")
    for i in range(fats):
        blocks[i] = payload[i*width:(i+1)*width]
    head = bytearray(width)
    head[:8] = bytes.fromhex("d0cf11e0a1b11ae1")
    struct.pack_into("<5H", head, 24, 62, version, 0xfffe, shift, 6)
    struct.pack_into("<9I", head, 40, int(version == 4), fats, directory, 0, 4096, small,
                     int(bool(mini)), fats if extended else END, int(extended))
    head[76:512] = struct.pack("<109I", *(list(range(min(fats, 109)))+[FREE]*max(0, 109-fats)))
    return bytes(head)+b"".join(blocks)


def jump(version=4, *, cfb=3):
    return compound({"DestList": destinations(version), "1": shortcut(), "a": shortcut(unicode=False)}, cfb)
