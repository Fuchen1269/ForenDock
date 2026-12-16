"""Inert Windows artifacts generated solely from documented structures."""
import struct
import uuid
import zlib

TICKS = 133485408001234567
EXE = "演示.EXE"
PATH = r"\DEVICE\HARDDISKVOLUME2"
ORIGINAL = r"C:\资料\报表一.txt"
PAYLOAD = b"synthetic payload"
GUID1 = "44332211-6655-1778-8899-00aabbccddee"
GUID4 = "01234567-89ab-4def-8fed-cba987654321"


def wide(text):
    return (text + "\0").encode("utf-16le")


def scca(version, *, variant=1, files=None):
    header_size = {17: 152, 23: 240, 26: 304, 30: 304 if variant == 1 else 296}[version]
    files = files if files is not None else [PATH + "\\" + EXE, PATH + r"\System32\kernel.dll"]
    metrics = bytearray()
    names = bytearray()
    for path in files:
        encoded = wide(path)
        metrics.extend(bytes(8 if version == 17 else 12))
        metrics.extend(struct.pack("<III", len(names), len(encoded) // 2 - 1, 0))
        if version != 17:
            metrics.extend(bytes(8))
        names.extend(encoded)
    volume = bytearray({17: 40, 23: 104, 26: 104, 30: 96}[version])
    device = wide(PATH)
    folder = PATH + r"\System32"
    struct.pack_into("<IIQ5I", volume, 0, len(volume), len(PATH), TICKS - 10000000, 0x12ab3405,
                     0, 0, len(volume) + len(device), 1)
    volume += device + struct.pack("<H", len(folder)) + wide(folder)
    size = header_size + len(metrics) + len(names) + len(volume)
    raw = bytearray(header_size)
    struct.pack_into("<I4sII60sI", raw, 0, version, b"SCCA", 17, size, wide(EXE), 0x0abcde12)
    start = header_size + len(metrics)
    struct.pack_into("<9I", raw, 84, header_size, len(files), start, 0,
                     start, len(names), start + len(names), 1, len(volume))
    for i in range(8 if version >= 26 else 1):
        struct.pack_into("<Q", raw, (120 if version == 17 else 128) + 8 * i, TICKS - i * 10000000)
    struct.pack_into("<I", raw, {17: 144, 23: 152, 26: 208, 30: 208 if variant == 1 else 200}[version], 43)
    return bytes(raw + metrics + names + volume)


def mam(raw, *, crc=False):
    # A complete 8-bit canonical alphabet, 256 byte literals. Each compressed
    # block includes one lookahead word after its final pair of literals.
    header = (b"MAM\x84" if crc else b"MAM\x04") + struct.pack("<I", len(raw))
    payload = bytearray()
    for i in range(0, len(raw), 65536):
        block = raw[i:i+65536]
        if len(block) % 2:
            block += b"\0"
        payload += b"\x88" * 128 + bytes(128)
        words = bytearray(len(block))
        words[0::2], words[1::2] = block[1::2], block[0::2]
        payload += words + bytes(2)
    if crc:
        header += struct.pack("<I", zlib.crc32(header + bytes(4) + payload))
    return header + payload


def deleted(version, original=ORIGINAL):
    raw = struct.pack("<QQQ", version, len(PAYLOAD), TICKS)
    path = wide(original)
    return raw + (path.ljust(520, b"\0") if version == 1 else struct.pack("<I", len(path) // 2) + path)


def shortcut(*, unicode=True, file_id=GUID1, birth_id=GUID4):
    header = bytearray(76)
    struct.pack_into("<I16sIIQQQI", header, 0, 76, bytes.fromhex("0114020000000000c000000000000046"),
                     2 | 8 | 128, 32, TICKS, TICKS, TICKS, 73)
    label = wide("工作盘") if unicode else "资料".encode("gbk") + b"\0"
    start = 20 if unicode else 16
    volume = struct.pack("<4I", start + len(label), 3, 0xcafebabe, start)
    volume += (struct.pack("<I", 20) if unicode else b"") + label
    share, drive = b"\\\\HOST\\share\0", b"Z:\0"
    n = 28 if unicode else 20
    first = n + len(share + drive)
    network = struct.pack("<4I", 1, n, n + len(share), 0)
    if unicode:
        network += struct.pack("<II", first, first + len(wide(r"\\HOST\资料")))
    network += share + drive
    if unicode:
        network += wide(r"\\HOST\资料") + wide("Z:")
    network = struct.pack("<I", len(network) + 4) + network
    local = b"C:\\file.txt\0"
    local_wide = wide(r"C:\资料.txt") if unicode else b""
    start = 36 if unicode else 28
    info = struct.pack("<6I", start, 3, start, start + len(volume), start + len(volume + local),
                       start + len(volume + local + network))
    if unicode:
        info += struct.pack("<II", start + len(volume + local + network) + 1, 0)
    info += volume + local + network + bytes(1) + local_wide
    link = header + struct.pack("<I", len(info) + 4) + info
    relative = r"..\file.txt"
    link += struct.pack("<H", len(relative)) + relative.encode("utf-16le")
    link += struct.pack("<II", 8, 0xa000ffff)  # unknown, skippable block
    link += struct.pack("<4I16s", 96, 0xa0000003, 88, 0, b"LAB-HOST")
    for value in (GUID4, file_id, GUID4, birth_id):
        link += uuid.UUID(value).bytes_le
    link += struct.pack("<II260s520s", 788, 0xa0000001, b"%DOCS%\\report.txt",
                        wide(r"%DOCS%\报表.txt") if unicode else b"")
    return bytes(link + bytes(4))


def samples():
    return {"Prefetch/演示.EXE-0ABCDE12.pf": mam(scca(30)), "Recent/演示.lnk": shortcut(),
            "$Recycle.Bin/S-1-5-21/$IABC123.txt": deleted(2), "$Recycle.Bin/S-1-5-21/$RABC123.txt": PAYLOAD}
