"""Signature triage and conservative fixed-length prefix restoration."""
from __future__ import annotations

import math
import re
import shutil
import struct
import zlib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from ..protocol import Fault
from ..workspace import reader

PCAP = {
    b"\xd4\xc3\xb2\xa1": ("<", 10**6), b"\xa1\xb2\xc3\xd4": (">", 10**6),
    b"\x4d\x3c\xb2\xa1": ("<", 10**9), b"\xa1\xb2\x3c\x4d": (">", 10**9),
}
MAGIC = {
    "png": (b"\x89PNG\r\n\x1a\n",), "jpeg": (b"\xff\xd8\xff",),
    "gif": (b"GIF87a", b"GIF89a"), "tiff": (b"II*\0", b"MM\0*"),
    "zip": (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"),
    "rar": (b"Rar!\x1a\x07\x00", b"Rar!\x1a\x07\x01\x00"),
    "7z": (b"7z\xbc\xaf\x27\x1c",), "pdf": (b"%PDF-",),
    "sqlite": (b"SQLite format 3\0",), "pe": (b"MZ",), "elf": (b"\x7fELF",),
    "pcap": tuple(PCAP), "pcapng": (b"\x0a\x0d\x0d\x0a",),
    "regf": (b"regf",), "evtx": (b"ElfFile\0",),
    "blf": (b"LOGG",),
    "android_sparse": (b"\x3a\xff\x26\xed",),
    "ewf": (b"EVF\x09\x0d\x0a\xff\x00", b"EVF2\x0d\x0a\x81\x00", b"LVF\x09\x0d\x0a\xff\x00"),
    "abx": (b"ABX\x00",), "qcow2": (b"QFI\xfb",), "vmdk": (b"KDMV", b"# Disk DescriptorFile"),
    "vhdx": (b"vhdxfile",), "vhd": (b"conectix",), "gzip": (b"\x1f\x8b",),
    "bmp": (b"BM",), "dex": (b"dex\n",), "axml": (b"\x03\x00\x08\x00",),
}
BACKUP_MAGIC = {b"ANDROID BACKUP\n": "android_adb", b"MIUI BACKUP\n": "xiaomi_miui",
                b"OPPOENCRYPT!": "oppo_ozip"}


@dataclass(frozen=True)
class Identification:
    kind: str
    repair: bytes = b""
    reason: str = "magic"


def entropy(sample: bytes) -> float:
    return round(-sum((n / len(sample)) * math.log2(n / len(sample))
                      for n in Counter(sample).values()), 4)


def is_fat(boot):
    """Recognize a volume boot sector before interpreting its bootstrap bytes as an MBR."""
    if (boot[510:512] != b"\x55\xaa" or boot[:1] not in (b"\xeb", b"\xe9")
            or boot[3:11] in (b"EXFAT   ", b"NTFS    ", b"-FVE-FS-")):
        return False
    bps, _, reserved, copies = struct.unpack_from("<HBHB", boot, 11)
    tagged = boot[54:57] == b"FAT" or boot[82:85] == b"FAT"
    # Geometry, FAT capacity and the media descriptor are checked by the volume reader.
    return (bps in (512, 1024, 2048, 4096) and copies in (1, 2) and bool(reserved)) or (
        tagged and (bps in (512, 1024, 2048, 4096) or copies in (1, 2)))


def partition_table(head, size=None):
    """A manager label in a partition must never hide an enclosing partition table."""
    if head[510:512]!=b"\x55\xaa":
        return False
    if any(head[i:i+8]==b"EFI PART" for i in (512,4096)):
        return True
    for i in range(446,510,16):
        status,code,first,count = struct.unpack_from("<B3xB3xII",head,i)
        if (status in (0,128) and code and first and count
                and (size is None or (first+count)*512<=size or code==0xee)):
            return True
    return False


def volume_signature(head, tail=b"", size=None):
    if head.startswith(b"LUKS\xba\xbe"):
        return "LUKS"
    if head[3:11] == b"-FVE-FS-":
        return "-FVE-FS-"
    if not partition_table(head,size):
        from ..disk.volume_managers import signature
        if manager:=signature(head,tail,size):
            return manager[0]
        if head.startswith(b"XFSB"):
            return "XFS"
        if head.startswith(b"hsqs"):
            return "SquashFS"
        if head[1024:1028]==b"\xe2\xe1\xf5\xe0":
            return "EROFS"
        if head[1024:1028]==b"\x10\x20\xf5\xf2":
            return "F2FS"
    if head[510:512]==b"\x55\xaa" and head[3:11] in (b"EXFAT   ",b"NTFS    "):
        return head[3:11].rstrip().decode()
    if (head[1080:1082]==b"\x53\xef" and head[512:520]!=b"EFI PART" and len(head)>=2048
            and int.from_bytes(head[1048:1052],"little")<=6 and all(head[n:n+4]!=bytes(4)
                    for n in (1024,1028,1056,1064))):
        return "ext"
    if head[32:36]==b"NXSB" and int.from_bytes(head[36:40],"little") in (4096,8192,16384,32768,65536):
        return "APFS"


def identify(head: bytes, tail: bytes = b"", suffix="") -> Identification:
    # Data inside a RAW chunk may itself look like a supported disk or an archive.
    # Keep malformed and future versions on the sparse path so they cannot fall back to raw.
    if head.startswith(MAGIC["android_sparse"]):
        return Identification("android_sparse")
    if head[4:8] == b"\xef\xcd\xab\x89":
        return Identification("ese", reason="Jet Blue signature at offset 4")
    for magic, kind in BACKUP_MAGIC.items():
        if head.startswith(magic):
            return Identification(kind)
    if (head[8:16] == b"\0\0\0\rIHDR" and len(head) >= 33
            and zlib.crc32(head[12:29]) == int.from_bytes(head[29:33], "big")):
        sig = MAGIC["png"][0]
        return Identification("png", b"" if head.startswith(sig) else sig, "IHDR CRC32")
    if head[6:11] in (b"JFIF\0", b"Exif\0") and head[3:4] in (b"\xe0", b"\xe1"):
        return Identification("jpeg", b"" if head.startswith(b"\xff\xd8\xff") else b"\xff\xd8\xff",
                              "APP0/APP1")
    if (head[4:16] == b"te format 3\0" and len(head) >= 100 and head[21:24] == b"\x40\x20\x20"):
        return Identification("sqlite", b"" if head.startswith(b"SQLite") else b"SQLi", "SQLite header")
    if head[257:262] == b"ustar":
        return Identification("tar")
    if head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        return Identification("wav")
    if head.startswith(b"ID3") and len(head)>=10 and head[3] in (2,3,4):
        return Identification("id3")
    if head.startswith((b"fLaC",b"OggS")):
        return Identification("flac" if head.startswith(b"fLaC") else "ogg")
    if head[4:8]==b"ftyp" and len(head)>=12 and int.from_bytes(head[:4],"big")>=12:
        return Identification("mov")
    if tail[-512:-508]==b"koly":
        return Identification("dmg",reason="UDIF trailer")
    if tail[-512:-504] == b"conectix":
        return Identification("vhd")
    if fs:=volume_signature(head,tail):
        return Identification("raw", reason=fs+" volume")
    if is_fat(head):
        return Identification("raw", reason="FAT BPB")
    if (head[510:512] == b"\x55\xaa" and (head[512:520] == b"EFI PART"
                                         or any(head[450:510:16]))):
        return Identification("raw", reason="MBR")
    for kind, signatures in MAGIC.items():
        if head.startswith(signatures):
            if kind == "zip" and suffix.lower() == ".apk":
                kind = "apk"
            return Identification(kind)
    if (head[2:4] == b"\x03\x04" and b"PK\x05\x06" in tail and b"PK\x01\x02" in tail):
        return Identification("zip", b"PK", "central directory")
    if (re.fullmatch(rb"-\d\.\d", head[4:8])
            and b"%%EOF" in tail):
        return Identification("pdf", b"%PDF", "PDF version + EOF")
    if head[2:4] == b"F8" and head[4:6] in (b"7a", b"9a") and tail.endswith(b";"):
        return Identification("gif", b"GI", "GIF version + trailer")
    if len(head) >= 64:
        offset = int.from_bytes(head[60:64], "little")
        if 64 <= offset <= len(head) - 4 and head[offset:offset+4] == b"PE\0\0":
            return Identification("pe", b"MZ", "PE signature")
    if head[1:4] == b"ELF" and head[4:7] in (b"\x02\x01\x01", b"\x01\x01\x01",
                                              b"\x01\x02\x01", b"\x02\x02\x01"):
        return Identification("elf", b"\x7f", "ELF ident")
    if head[4:8] == b"\x1a\x07\x01\x00" and head[1:4] == b"ar!":
        return Identification("rar", b"R", "RAR5 marker")
    if (len(head) >= 32 and head[2:6] == b"\xbc\xaf\x27\x1c" and
            zlib.crc32(head[12:32]) == int.from_bytes(head[8:12], "little")):
        return Identification("7z", b"7z", "7z StartHeader CRC")
    if (head[1:8] == MAGIC["ewf"][0][1:] and head[8:9] == b"\x01"):
        return Identification("ewf", b"E", "EWF v1 segment")
    if head[8:12] in (b"\x1a\x2b\x3c\x4d", b"\x4d\x3c\x2b\x1a") and len(head) >= 28:
        order = "little" if head[8] == 77 else "big"
        n = int.from_bytes(head[4:8], order)
        if 28 <= n <= len(head) and head[n-4:n] == head[4:8]:
            return Identification("pcapng", MAGIC["pcapng"][0], "section length + byte order")
    for sig, (order, _) in PCAP.items():
        if head[1:4] == sig[1:] and head[4:8] == struct.pack(order + "HH", 2, 4):
            return Identification("pcap", sig, "pcap v2.4")
    if suffix.lower() in (".raw", ".dd", ".img"):
        return Identification("raw", reason="extension")
    return Identification("unknown", reason="unrecognized")


def examine(path: Path, *, suffix=None):
    with reader(path) as f:
        head = f.read(65536)
        f.seek(max(0, path.stat().st_size - 65557))
        tail = f.read(65557)
    match = identify(head, tail, path.suffix if suffix is None else suffix)
    return match, head, tail


def repair(ws, uri, match):
    if not match.repair:
        raise Fault("没有足够的独立特征支持修复")
    source = ws.resolve(uri)

    def write(out):
        with reader(source) as f:
            f.seek(len(match.repair))
            out.write(match.repair)
            shutil.copyfileobj(f, out, 1024 * 1024)

    return ws.derive(uri, "restored." + match.kind, write, match.kind)


def disk_summary(kind, head, tail, size, *, gpt_table=None):
    out = {"format": kind, "bytes": size}
    if kind == "android_sparse":
        from ..disk.sparse import header
        try:
            out.update(header(head, size), requires_logical_scan=True)
        except Fault as exc:
            out["warning"] = str(exc)
    elif kind == "qcow2" and len(head) >= 32:
        out.update(version=int.from_bytes(head[4:8], "big"),
                   capacity=int.from_bytes(head[24:32], "big"))
    elif kind == "vmdk" and head.startswith(b"KDMV") and len(head) >= 20:
        out["capacity"] = 512 * int.from_bytes(head[12:20], "little")
    elif kind == "vhd" and len(tail) >= 512:
        out["capacity"] = int.from_bytes(tail[-464:-456], "big")
    elif kind=="dmg" and len(tail)>=512:
        out.update(version=int.from_bytes(tail[-508:-504],"big"),
                   capacity=int.from_bytes(tail[-20:-12],"big")*512)
    elif kind == "ewf" and len(head) >= 13:
        out["segment"] = (int.from_bytes(head[12:16], "little") if head[3:4] == b"2"
                          else int.from_bytes(head[9:11], "little"))
    elif kind == "raw":
        out.update(capacity=size, partitions=[])
        if fs:=volume_signature(head,tail,size):
            out.update(scheme="superfloppy",sector_size=512,volume_signature=fs)
            return out
        if head[510:512] != b"\x55\xaa":
            return out
        if is_fat(head):
            out.update(scheme="superfloppy", sector_size=int.from_bytes(head[11:13], "little"))
            return out
        out.update(scheme="MBR", sector_size=512)
        for sector in (512, 4096):
            if head[sector:sector+8] != b"EFI PART" or len(head) < sector + 92:
                continue
            start, count, width, crc = struct.unpack_from("<QIII", head, sector+72)
            out.update(scheme="GPT", sector_size=sector)
            table = gpt_table if gpt_table is not None else head[start*sector:start*sector+count*width]
            if not 128 <= width <= 4096 or len(table) != width * count or zlib.crc32(table) != crc:
                out["warning"] = "GPT 分区表超出采样窗口或 CRC 不匹配"
                return out
            for i in range(count):
                part = table[i*width:(i+1)*width]
                if part[:16] == bytes(16):
                    continue
                a, b = struct.unpack_from("<QQ", part, 32)
                out["partitions"].append({"index": i+1, "type": str(UUID(bytes_le=bytes(part[:16]))),
                                          "start": a, "end": b, "offset": a*sector,
                                          "valid": a <= b and (b+1)*sector <= size,
                                          "name_utf16le_hex":part[56:128].hex(),
                                          "name": part[56:128].decode("utf-16le", "replace").strip("\0")})
            return out
        for i in range(4):
            p = 446 + i*16
            a, length = struct.unpack_from("<II", head, p+8)
            if head[p+4] and length:
                out["partitions"].append({"index": i+1, "type": f"0x{head[p+4]:02x}",
                                          "start": a, "end": a+length-1, "offset": a*512,
                                          "valid": (a+length)*512 <= size})
    return out
