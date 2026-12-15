"""Inspect bounded ZIP/TAR members in memory. Archive paths never become host paths."""
from __future__ import annotations

import gzip
import hashlib
import io
import ipaddress
import re
import stat
import struct
import tarfile
import zipfile
import zlib
from pathlib import PurePosixPath

from .configs import LIMIT as CONFIG_LIMIT
from .configs import config, config_type
from .media import exact
from .members import Member
from ..protocol import Fault

LIMIT = 4096
READ_BUDGET = 32 * 1024**2
MEMBER = 4 * 1024**2
MAX_DIRECTORY = 8 * 1024**2
HOST = re.compile(rb"https?://([a-z0-9][a-z0-9.-]{0,180})(?=[:/?#\x00\s]|$)", re.I)
IP = re.compile(rb"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
PACKAGE = re.compile(r"[a-zA-Z]\w*(?:\.[a-zA-Z]\w*)+\Z")


def safe_path(name):
    p = PurePosixPath(name)
    return (bool(p.parts) and not p.is_absolute() and ".." not in p.parts
            and "\\" not in name and ":" not in name and len(name) <= 1024
            and not any(ord(c) < 32 for c in name))


def network_literals(body):
    domains, addresses = set(), set()
    for match in HOST.finditer(body):
        domains.add(match[1].decode().lower())
        if len(domains) >= 32:
            break
    for match in IP.finditer(body):
        try:
            addresses.add(str(ipaddress.IPv4Address(match[0].decode())))
        except ValueError:
            continue
        if len(addresses) >= 32:
            break
    return {"hosts": sorted(domains), "addresses": sorted(addresses)}


def pool_strings(chunk):
    if len(chunk) < 28:
        raise Fault("资源字符串池截断")
    _, header, size, count, _, flags, base = struct.unpack_from("<HHIIIII", chunk)
    if header < 28 or size > len(chunk) or header+4*count > base or base > size:
        raise Fault("资源字符串池越界")
    utf8 = bool(flags & 0x100)
    strings = []
    for i in range(min(count, 8192)):
        pos = base + struct.unpack_from("<I", chunk, header+i*4)[0]
        if pos+2 > size:
            raise Fault("字符串偏移越界")
        if utf8:
            pos += 2 if chunk[pos] & 128 else 1
            if pos >= size:
                raise Fault("UTF-8 长度截断")
            length = chunk[pos]
            pos += 1
            if length & 128:
                if pos >= size:
                    raise Fault("UTF-8 长度截断")
                length = (length & 127) << 8 | chunk[pos]
                pos += 1
            encoding = "utf8"
        else:
            length = struct.unpack_from("<H", chunk, pos)[0]
            pos += 2
            if length & 0x8000:
                if pos+2 > size:
                    raise Fault("UTF-16 长度截断")
                length = ((length & 0x7fff) << 16) | struct.unpack_from("<H", chunk, pos)[0]
                pos += 2
            length *= 2
            encoding = "utf-16le"
        if pos+length > size:
            raise Fault("资源字符串截断")
        strings.append(chunk[pos:pos+min(512, length)].decode(encoding, "replace"))
    return strings


def manifest(body):
    if not body.startswith(b"\x03\x00\x08\x00"):
        match = re.search(rb'\bpackage\s*=\s*["\']([\w.]{1,180})["\']', body)
        return {"encoding": "xml", "package": match[1].decode() if match else None}
    if len(body) < 8:
        raise Fault("AXML 头截断")
    end = struct.unpack_from("<I", body, 4)[0]
    if end > len(body) or end < 8:
        raise Fault("AXML 长度无效")
    strings, permissions, package = [], [], None

    def string(idx):
        return strings[idx] if 0 <= idx < len(strings) else ""

    pos = 8
    while pos + 8 <= end:
        kind, header, size = struct.unpack_from("<HHI", body, pos)
        if not 8 <= header <= size or pos + size > end:
            raise Fault("AXML 块越界")
        if kind == 1:
            strings = pool_strings(body[pos:pos+size])
        if kind == 0x102 and header+20 <= size:
            base = pos + header
            _, name, start, step, count = struct.unpack_from("<IIHHH", body, base)
            tag = string(name)
            if step < 20 or header+start+count*step > size:
                raise Fault("AXML 属性越界")
            for i in range(min(count, 256)):
                p = base + start + i*step
                _, attr, raw, _, _, dtype, val = struct.unpack_from("<IIIHBBI", body, p)
                text = string(raw) or (string(val) if dtype == 3 else "")
                if tag == "manifest" and string(attr) == "package" and PACKAGE.fullmatch(text):
                    package = text[:180]
                if tag == "uses-permission" and string(attr) == "name" and PACKAGE.fullmatch(text):
                    if len(permissions) < 64:
                        permissions.append(text[:180])
        pos += size
    return {"encoding": "axml", "package": package, "permissions": sorted(set(permissions))}


def zip_preflight(stream):
    """Bound the central directory before zipfile allocates per-member objects."""
    end = stream.seek(0, 2)
    start = max(0, end - 65557)
    stream.seek(start)
    tail = stream.read(65557)
    pos = tail.rfind(b"PK\x05\x06")
    if pos < 0 or pos + 22 > len(tail):
        raise Fault("ZIP 缺少完整目录")
    _, disk, base, _, count, size, _, comment = struct.unpack_from("<4sHHHHIIH", tail, pos)
    if pos+22+comment > len(tail):
        raise Fault("ZIP 注释截断")
    directory_end = start+pos
    if disk or base:
        raise Fault("分卷 ZIP 需人工复核")
    if pos+start >= 20:
        stream.seek(start+pos-20)
        if stream.read(4) == b"PK\x06\x07":
            _, offset, _ = struct.unpack("<IQI", exact(stream, 16))
            if offset > end-56:
                raise Fault("ZIP64 偏移无效")
            stream.seek(offset)
            record = exact(stream, 56)
            if not record.startswith(b"PK\x06\x06"):
                raise Fault("ZIP64 目录无效")
            count, size = struct.unpack_from("<QQ", record, 32)
            directory_end = offset
    if count > LIMIT or size > MAX_DIRECTORY or size > directory_end:
        raise Fault("ZIP 目录超过自动分析上限")
    # Check the actual directory size and item count before zipfile creates ZipInfo objects.
    stream.seek(directory_end-size)
    for _ in range(count):
        header = exact(stream, 46)
        if header[:4] != b"PK\x01\x02":
            raise Fault("ZIP 中央目录记录无效")
        stream.seek(sum(struct.unpack_from("<HHH", header, 28)), 1)
        if stream.tell() > directory_end:
            raise Fault("ZIP 目录记录越界")
    if stream.tell() != directory_end:
        raise Fault("ZIP 目录计数与长度不符")
    stream.seek(0)


def zip_members(stream, password, check):
    """Read a single user-selected ZipCrypto archive. No search, caching or password reuse."""
    if not password or len(password.encode()) > 512:
        raise Fault("请输入已知的归档口令，最多 512 字节")
    zip_preflight(stream)
    try:
        with zipfile.ZipFile(stream, "r") as archive:
            entries = archive.infolist()
            if len(entries) > 128:
                raise Fault("ZIP 成员超过 128 个")
            paths, total, compressed, files = set(), 0, 0, []
            for item in entries:
                check()
                name = item.orig_filename
                mode = stat.S_IFMT(item.external_attr >> 16)
                if (not safe_path(name) or name != item.filename or name.rstrip("/") != str(PurePosixPath(name))
                        or mode not in (0, stat.S_IFREG, stat.S_IFDIR) or name.rstrip("/") in paths):
                    raise Fault("归档包含不安全路径、重复路径或特殊文件")
                paths.add(name.rstrip("/"))
                if item.is_dir():
                    if item.file_size or mode == stat.S_IFREG:
                        raise Fault("ZIP 目录项无效")
                    continue
                if (mode == stat.S_IFDIR or item.flag_bits & 0x60 or
                        item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                    raise Fault("仅支持标准 ZipCrypto 及存储或 Deflate 成员")
                total += item.file_size
                compressed += item.compress_size
                if (total > READ_BUDGET or compressed > READ_BUDGET or item.file_size > MEMBER or
                        item.file_size > 200*max(1, item.compress_size) or
                        (item.flag_bits & 1 and item.compress_size < 12)):
                    raise Fault("ZIP 成员、展开总量或压缩比例超过预算")
                files.append(item)
            if not any(item.flag_bits & 1 and item.file_size > 0 for item in files):
                raise Fault("没有可校验的非空加密 ZIP 成员")
            members = []
            for item in files:
                check()
                with archive.open(item, pwd=password.encode("utf8")) as part:
                    chunks = []
                    while block := part.read(64*1024):
                        check()
                        chunks.append(block)
                body = b"".join(chunks)
                if len(body) != item.file_size or zlib.crc32(body) != item.CRC:
                    raise Fault("ZIP 长度或 CRC-32 校验失败")
                members.append(Member(item.filename, body, {
                    "header_offset": item.header_offset, "compressed_bytes": item.compress_size,
                    "bytes": item.file_size, "crc32": f"{item.CRC:08x}", "method": item.compress_type,
                    "encrypted": bool(item.flag_bits & 1),
                }))
            return members
    except Fault:
        raise
    except (zipfile.BadZipFile, RuntimeError, zlib.error, EOFError, ValueError, struct.error) as exc:
        raise Fault("无法解压所选 ZIP，请核对口令、压缩格式与文件完整性") from exc


class TarEntry(tarfile.TarInfo):
    def _proc_member(self, archive):
        # tarfile processes PAX and long-name bodies before returning a member.
        if self.type not in (tarfile.REGTYPE, tarfile.AREGTYPE) and self.size > 1024**2:
            raise Fault("TAR 元数据超过预算")
        return super()._proc_member(archive)


class Archive:
    def __init__(self):
        self.data = {"members": 0, "skipped": 0, "encrypted": 0, "names": [], "configs": [],
                     "warnings": [], "nested": []}
        self.remaining = READ_BUDGET
        self.apk = {"binaries": [], "signatures": []}

    def warn(self, message):
        if len(self.data["warnings"]) < 10:
            self.data["warnings"].append(message)

    def member(self, name, size, opener, depth):
        kind = config_type(name)
        is_manifest = name == "AndroidManifest.xml"
        binary = re.fullmatch(r"classes\d*\.dex|lib/[^/]+/[^/]+\.so", name)
        signature = re.fullmatch(r"META-INF/[^/]+\.(?:RSA|DSA|EC)", name, re.I)
        nested = depth == 0 and name.lower().endswith((".zip", ".apk", ".tar"))
        if not any((kind, is_manifest, binary, signature, nested)):
            return
        bound = min(self.remaining, CONFIG_LIMIT if kind else MEMBER)
        if not bound or (size > bound and not binary):
            self.data["skipped"] += 1
            return
        if kind and len(self.data["configs"]) >= 128:
            self.data["skipped"] += 1
            return
        with opener() as f:
            body = f.read(min(size, bound))
        self.remaining -= len(body)
        if len(body) != min(bound, size):
            raise Fault("归档成员截断")
        if kind:
            self.data["configs"].append(config(name, body))
        elif is_manifest:
            self.apk["manifest"] = manifest(body)
        elif binary and len(self.apk["binaries"]) < 32:
            self.apk["binaries"].append(dict(file=name[:180], partial=len(body) < size,
                                              **network_literals(body)))
        elif signature and len(self.apk["signatures"]) < 8:
            self.apk["signatures"].append({"entry": name[:180], "sha256": hashlib.sha256(body).hexdigest()})
        elif nested and len(self.data["nested"]) < 8:
            self.data["nested"].append(name[:180])
            self.scan(io.BytesIO(body), "tar" if name.lower().endswith(".tar") else "zip", depth+1)

    def record(self, name, known_safe):
        self.data["members"] += 1
        if not known_safe or not safe_path(name):
            self.data["skipped"] += 1
            return False
        if len(self.data["names"]) < 60:
            self.data["names"].append(name[:200])
        return True

    def inspect(self, name, size, opener, depth):
        try:
            self.member(name, size, opener, depth)
        except (ValueError, RecursionError, OSError, EOFError, struct.error, tarfile.TarError,
                zipfile.BadZipFile, NotImplementedError):
            self.warn(f"无法读取成员 {name[:120]}")

    def scan(self, stream, kind, depth=0):
        if kind in ("zip", "apk"):
            zip_preflight(stream)
            with zipfile.ZipFile(stream) as archive:
                for item in archive.infolist():
                    if self.data["members"] >= LIMIT:
                        self.warn("已达条目上限")
                        break
                    if not self.record(item.filename, not stat.S_ISLNK(item.external_attr >> 16)):
                        continue
                    if item.flag_bits & 1:
                        self.data["encrypted"] += 1
                        continue
                    if item.is_dir():
                        continue
                    if item.file_size > max(65536, 200 * item.compress_size):
                        self.data["skipped"] += 1
                        continue
                    self.inspect(item.filename, item.file_size, lambda: archive.open(item), depth)
        else:
            if kind == "gzip":
                stream = gzip.GzipFile(fileobj=stream, mode="rb")
            with tarfile.open(fileobj=stream, mode="r:", tarinfo=TarEntry) as archive:
                for item in archive:
                    if self.data["members"] >= LIMIT:
                        self.warn("已达条目上限")
                        break
                    if not self.record(item.name, item.isfile() or item.isdir()) or not item.isfile():
                        continue
                    if item.size < 0 or (kind == "gzip" and item.offset_data + item.size > 128*1024**2):
                        self.warn("压缩归档超过展开预算")
                        break
                    if item.issparse():
                        self.data["skipped"] += 1
                        continue
                    self.inspect(item.name, item.size, lambda: archive.extractfile(item), depth)
        if any(self.apk.values()):
            self.data["apk"] = self.apk
        return self.data
