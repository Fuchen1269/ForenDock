"""Non-executing PE, ELF and DEX file structure inspection."""
from __future__ import annotations

import hashlib
import re
import struct
import zlib
from collections import Counter
from datetime import UTC, datetime

from ..native import wxapkg
from ..native.archives import network_literals
from ..native.headers import entropy
from ..protocol import Fault

TRACK = "binary_program"
SAMPLE = 8 * 1024**2
TOPICS = {
    "process_memory": {"VirtualAllocEx", "WriteProcessMemory", "ReadProcessMemory", "OpenProcess"},
    "remote_thread": {"CreateRemoteThread", "CreateRemoteThreadEx"},
    "network": {"socket", "connect", "send", "recv", "InternetOpenA", "WinHttpOpen", "WSAStartup"},
    "filesystem": {"CreateFileW", "ReadFile", "WriteFile", "DeleteFileW"},
    "registry": {"RegOpenKeyExW", "RegSetValueExW", "RegCreateKeyExW"},
    "crypto": {"BCryptEncrypt", "BCryptDecrypt", "CryptEncrypt", "CryptDecrypt"},
}
MACHINES = {0x14c: "x86", 0x8664: "x86_64", 0xaa64: "arm64", 0x1c4: "arm"}


def unpack(raw, fmt, position):
    if position < 0 or position + struct.calcsize(fmt) > len(raw):
        raise Fault("二进制表越界")
    return struct.unpack_from(fmt, raw, position)


def ascii_z(data, pos, limit=180):
    if not 0 <= pos < len(data):
        return ""
    raw = data[pos:pos+limit].split(b"\0", 1)[0]
    return raw.decode("ascii", "replace") if raw.isascii() and raw.isalnum() else "".join(
        chr(c) for c in raw if 32 <= c < 127)


def resource_versions(data):
    marker = b"\xbd\x04\xef\xfe"
    pos = data.find(marker)
    result = {}
    if pos >= 0 and pos+24 <= len(data):
        for key, delta in (("file_version", 8), ("product_version", 16)):
            high, low = unpack(data, "<II", pos+delta)
            result[key] = f"{high>>16}.{high&65535}.{low>>16}.{low&65535}"
    for label in ("CompanyName", "ProductName", "FileDescription", "OriginalFilename"):
        key = (label+"\0").encode("utf-16le")
        start = data.find(key)
        if start >= 0:
            p = (start+len(key)+3) & ~3
            value = data[p:p+300].decode("utf-16le", "replace").split("\0", 1)[0]
            if value:
                result[label] = value
    return result


def pe(raw, size=None):
    size = len(raw) if size is None else size
    at = unpack(raw, "<I", 60)[0]
    if raw[:2] != b"MZ" or raw[at:at+4] != b"PE\0\0":
        raise Fault("PE 签名不匹配")
    machine, count, stamp, _, _, opt, flags = unpack(raw, "<HHIIIHH", at+4)
    base = at+24
    code = unpack(raw, "<H", base)[0]
    if code not in (0x10b, 0x20b) or not 1 <= count <= 96:
        raise Fault("不支持的 PE 头")
    wide = code == 0x20b
    dir_offset = 112 if wide else 96
    if opt < dir_offset:
        raise Fault("PE 可选头过短")
    dirs = min(unpack(raw, "<I", base+dir_offset-4)[0], (opt-dir_offset)//8)
    sections, resources = [], {}
    for i in range(count):
        p = base+opt+i*40
        name, vsize, rva, length, start, _, _, _, _, attr = unpack(raw, "<8sIIIIIIHHI", p)
        if length and start+length > size:
            raise Fault("PE 节表超出文件")
        body = raw[start:start+min(length, 1024**2)]
        score = entropy(body)
        label = name.rstrip(b"\0").decode("ascii", "replace")
        row = {"name": label, "rva": rva, "virtual_size": vsize, "offset": start, "length": length,
               "entropy": score, "sampled": len(body), "high_entropy": len(body) >= 512 and score >= 7.2,
               "execute": bool(attr & 0x20000000), "writable": bool(attr & 0x80000000)}
        sections.append(row)
        if label == ".rsrc":
            resources.update(resource_versions(body))

    def rva_position(value):
        for item in sections:
            delta = value - item["rva"]
            if 0 <= delta < item["length"] and item["offset"] + delta < len(raw):
                return item["offset"] + delta
        return None

    libraries, counts = [], Counter()
    if dirs > 1:
        addr, nbytes = unpack(raw, "<II", base+dir_offset+8)
        directory = rva_position(addr) if addr else None
        if directory is not None:
            stride = 8 if wide else 4
            for i in range(min(96, nbytes//20 if nbytes else 96)):
                orig, _, _, lib, first = unpack(raw, "<IIIII", directory+i*20)
                if not lib:
                    break
                libpos, symbols = rva_position(lib), rva_position(orig or first)
                if libpos is None or symbols is None:
                    continue
                imports = []
                for j in range(512):
                    ref = unpack(raw, "<Q" if wide else "<I", symbols+j*stride)[0]
                    if not ref:
                        break
                    if ref >> (8*stride - 1):
                        name = f"ordinal:{ref&0xffff}"
                    else:
                        offset = rva_position(ref)
                        if offset is None:
                            break
                        name = ascii_z(raw, offset+2)
                    imports.append(name)
                    for category, names in TOPICS.items():
                        if name in names:
                            counts[category] += 1
                libraries.append({"library": ascii_z(raw, libpos), "symbols": imports[:80], "count": len(imports)})
    info = {"architecture": MACHINES.get(machine, hex(machine)), "bits": 64 if wide else 32,
            "timestamp_raw": stamp, "linker_utc": datetime.fromtimestamp(stamp, UTC).isoformat() if stamp else None,
            "characteristics": flags, "entry_rva": unpack(raw, "<I", base+16)[0],
            "sections": sections, "imports": libraries, "api_groups": dict(counts), "resources": resources,
            "packing_candidate": any(item["high_entropy"] for item in sections),
            "partial": size > len(raw)}
    return info


def elf(raw, size=None):
    if not raw.startswith(b"\x7fELF") or raw[4:5] not in (b"\1", b"\2") or raw[5:6] not in (b"\1", b"\2"):
        raise Fault("ELF 标记无效")
    prefix = "<" if raw[5] == 1 else ">"
    wide = raw[4] == 2
    header = unpack(raw, prefix + ("HHIQQQIHHHHHH" if wide else "HHIIIIIHHHHHH"), 16)
    file_type, machine, _, entry, _, shoff, _, _, _, _, width, count, index = header
    fmt = prefix + ("IIQQQQIIQQ" if wide else "IIIIIIIIII")
    result = {"bits": 64 if wide else 32, "endian": "little" if prefix == "<" else "big",
              "machine": {3: "x86", 62: "x86_64", 183: "aarch64", 40: "arm"}.get(machine, str(machine)),
              "type": file_type, "entry": hex(entry), "sections": [], "symbols": [], "needed": [],
              "partial": bool(size and size > len(raw))}
    if not count:
        return result
    if not index < count <= 4096 or width < struct.calcsize(fmt):
        raise Fault("ELF 节目录无效")
    if shoff + width*count > len(raw):
        result["partial"] = True
        return result
    sections = [unpack(raw, fmt, shoff+width*i) for i in range(count)]

    def section_data(i):
        if not 0 <= i < count:
            return b""
        pos, length = sections[i][4:6]
        return raw[pos:pos+min(length, 2**20)]
    names = section_data(index)
    for i, row in enumerate(sections):
        if i == 0:
            continue
        body = section_data(i) if row[1] != 8 else b""
        name = ascii_z(names, row[0])
        if len(result["sections"]) < 96:
            result["sections"].append({"name": name, "offset": row[4], "size": row[5],
                                       "entropy": entropy(body), "execute": bool(row[2] & 4)})
        if row[1] not in (2, 6, 11):
            continue
        strings = section_data(row[6])
        step = row[9] or ((16 if wide else 8) if row[1] == 6 else (24 if wide else 16))
        if step < 4:
            continue
        for pos in range(0, min(len(body)-step+1, step*8192), step):
            if row[1] == 6:
                tag, offset = unpack(body, prefix+("QQ" if wide else "II"), pos)
                if tag == 1 and len(result["needed"]) < 64:
                    result["needed"].append(ascii_z(strings, offset))
            elif len(result["symbols"]) < 80:
                label = ascii_z(strings, unpack(body, prefix+"I", pos)[0])
                if label:
                    result["symbols"].append(label)
    return result


def dex(raw):
    if not re.fullmatch(rb"dex\n\d{3}\x00", raw[:8]) or len(raw) < 112:
        raise Fault("DEX 头不完整")
    size, header, endian = unpack(raw, "<III", 32)
    if header not in (112, 120) or endian != 0x12345678 or size < 112:
        raise Fault("DEX 头格式错误")
    info = {"version": raw[4:7].decode(), "file_size": size, "partial": size > len(raw)}
    for label, start in (("strings", 56), ("types", 64), ("methods", 88), ("classes", 96)):
        info[label] = unpack(raw, "<I", start)[0]
    if size <= len(raw):
        info["sha1_valid"] = raw[12:32] == hashlib.sha1(raw[32:size], usedforsecurity=False).digest()
        info["adler32_valid"] = int.from_bytes(raw[8:12], "little") == zlib.adler32(raw[12:size])
    return info


def analyze(ctx):
    if wxapkg.matches(ctx):
        wxapkg.analyze(ctx)
        return
    kind = ctx.node["kind"]
    if kind not in {"pe", "elf", "dex"}:
        return
    raw = ctx.read(SAMPLE)
    parser = {"pe": pe, "elf": elf, "dex": dex}[kind]
    info = parser(raw) if kind == "dex" else parser(raw, ctx.node["size"])
    sections = info.pop("sections", [])
    imports = info.pop("imports", [])
    ctx.add(TRACK, kind, info)
    for section in sections:
        ctx.add(TRACK, "section", section, offset=section["offset"])
    for library in imports:
        ctx.add(TRACK, "imports", library)
    ctx.add(TRACK, "network_literals", network_literals(raw))
