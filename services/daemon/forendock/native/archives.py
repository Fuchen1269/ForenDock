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
    from .object_axml import pool_entries
    try:
        return [chunk[b:c].decode(codec) for _,b,c,_,codec,_ in pool_entries(chunk)]
    except UnicodeError as exc:
        raise Fault("资源字符串编码无效，请按结构位置回读原始字节") from exc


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
            if start < 20 or step < 20 or header+start+count*step > size:
                raise Fault("AXML 属性越界")
            for i in range(count):
                p = base + start + i*step
                _, attr, raw, _, _, dtype, val = struct.unpack_from("<IIIHBBI", body, p)
                text = string(raw) or (string(val) if dtype == 3 else "")
                if tag == "manifest" and string(attr) == "package" and PACKAGE.fullmatch(text):
                    package = text
                if tag == "uses-permission" and string(attr) == "name" and PACKAGE.fullmatch(text):
                    permissions.append(text)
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
    _, disk, base, per_disk, count, size, _, comment = struct.unpack_from("<4sHHHHIIH", tail, pos)
    if pos+22+comment > len(tail):
        raise Fault("ZIP 注释截断")
    directory_end = start+pos
    if disk or base or per_disk != count:
        raise Fault("分卷 ZIP 或缺卷，需核对完整卷组")
    if pos+start >= 20:
        stream.seek(start+pos-20)
        if stream.read(4) == b"PK\x06\x07":
            volume, offset, disks = struct.unpack("<IQI", exact(stream, 16))
            if volume or disks != 1:
                raise Fault("分卷 ZIP64 或缺卷，需核对完整卷组")
            if offset > end-56:
                raise Fault("ZIP64 偏移无效")
            stream.seek(offset)
            record = exact(stream, 56)
            if not record.startswith(b"PK\x06\x06"):
                raise Fault("ZIP64 目录无效")
            volume, first, local_count, count, size = struct.unpack_from("<IIQQQ", record, 16)
            if volume or first or count != local_count:
                raise Fault("分卷 ZIP64 或缺卷，需核对完整卷组")
            directory_end = offset
    if count > LIMIT or size > MAX_DIRECTORY or size > directory_end:
        raise Fault("ZIP 目录超过自动分析上限")
    # Check the actual directory size and item count before zipfile creates ZipInfo objects.
    stream.seek(directory_end-size)
    for _ in range(count):
        header = exact(stream, 46)
        if header[:4] != b"PK\x01\x02":
            raise Fault("ZIP 中央目录记录无效")
        if struct.unpack_from("<H", header, 34)[0]:
            raise Fault("分卷 ZIP 成员，需核对完整卷组")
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
    def __init__(self, expand=None):
        self.expand = expand
        self.data = {"members": 0, "skipped": 0, "encrypted": 0, "names": [], "configs": [],
                     "warnings": [], "nested": []}
        self.inventory = []
        self.containers = []
        self.remaining = READ_BUDGET
        self.apk = {"binaries": [], "signatures": []}

    def warn(self, message):
        if len(self.data["warnings"]) < 10:
            self.data["warnings"].append(message)

    def member(self, name, size, opener, depth):
        item = self.inventory[-1]
        kind = config_type(name)
        is_manifest = name == "AndroidManifest.xml"
        binary = re.fullmatch(r"classes\d*\.dex|lib/[^/]+/[^/]+\.so", name)
        signature = re.fullmatch(r"META-INF/[^/]+\.(?:RSA|DSA|EC)", name, re.I)
        nested = self.expand is None and depth == 0 and name.lower().endswith((".zip", ".apk", ".tar"))
        if not any((kind, is_manifest, binary, signature, nested)):
            return
        bound = min(self.remaining, CONFIG_LIMIT if kind else MEMBER)
        if not bound or (size > bound and not binary):
            item.update(state="PARTIAL", reason="成员读取预算", read=0)
            self.data["skipped"] += 1
            return
        if kind and len(self.data["configs"]) >= 128:
            item.update(state="PARTIAL", reason="配置摘要预算")
            self.data["skipped"] += 1
            return
        with opener() as f:
            body = f.read(min(size, bound))
        self.remaining -= len(body)
        if len(body) != min(bound, size):
            raise Fault("归档成员截断")
        item.update(read=len(body), state="IDENTIFIED", reason="已读取成员，业务字段待核对")
        if kind:
            decoded = config(name, body)
            self.data["configs"].append(decoded)
            item.update(state="PARTIAL" if decoded.get("partial") else "PARSED", reason="配置字段投影")
        elif is_manifest:
            self.apk["manifest"] = manifest(body)
        elif binary and len(self.apk["binaries"]) < 32:
            self.apk["binaries"].append(dict(file=name[:180], partial=len(body) < size,
                                              **network_literals(body)))
        elif signature and len(self.apk["signatures"]) < 8:
            self.apk["signatures"].append({"entry": name[:180], "sha256": hashlib.sha256(body).hexdigest()})
        elif nested and len(self.data["nested"]) < 8:
            self.data["nested"].append(name[:180])
            self.containers.append(item["entry"])
            try:
                self.scan(io.BytesIO(body), "tar" if name.lower().endswith(".tar") else "zip", depth+1)
            finally:
                self.containers.pop()

    def record(self, name, known_safe, size=0, offset=0, directory=False):
        self.data["members"] += 1
        try:
            name.encode()
        except UnicodeEncodeError:
            raw = name.encode("utf-8", "surrogateescape")
            name = raw.decode("utf-8", "backslashreplace")
            known_safe = False
        else:
            raw = None
        self.inventory.append(dict(path=name, size=size, offset=offset, directory=directory,
                                   entry=self.data["members"], containers=list(self.containers),
                                   read=0, state="DISCOVERED" if directory else "UNPARSED",
                                   reason="目录" if directory else "尚无内容投影"))
        if raw is not None:
            self.inventory[-1]["path_bytes_hex"] = raw.hex()
        if not known_safe or not safe_path(name) or str(PurePosixPath(name)) != name.rstrip("/") or (
                not directory and name.endswith("/")):
            self.inventory[-1].update(state="REVIEW", reason="目录穿越、链接或非常规条目")
            self.data["skipped"] += 1
            return False
        if len(self.data["names"]) < 60:
            self.data["names"].append(name[:200])
        return True

    def inspect(self, name, size, opener, depth):
        entry = self.inventory[-1]
        if self.expand is not None:
            opener = self.expand(entry, opener)
            if opener is None:
                return
        try:
            self.member(name, size, opener, depth)
        except (ValueError, RecursionError, OSError, EOFError, struct.error, tarfile.TarError,
                zipfile.BadZipFile, NotImplementedError):
            entry.update(state="FAILED", reason="成员无法完整读取")
            self.warn(f"无法读取成员 {name[:120]}")

    def scan(self, stream, kind, depth=0):
        if kind in ("zip", "apk"):
            zip_preflight(stream)
            with zipfile.ZipFile(stream) as archive:
                for item in archive.infolist():
                    if self.data["members"] >= LIMIT:
                        self.warn("已达条目上限")
                        break
                    mode = stat.S_IFMT(item.external_attr >> 16)
                    regular = mode in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG)
                    safe = regular and item.orig_filename == item.filename
                    if not self.record(item.orig_filename, safe, item.file_size, item.header_offset, item.is_dir()):
                        continue
                    self.inventory[-1].update(compressed_bytes=item.compress_size,
                                              method=item.compress_type, crc32=f"{item.CRC:08x}",
                                              flags=item.flag_bits)
                    if item.flag_bits & 1:
                        self.inventory[-1].update(state="REVIEW", reason="加密成员")
                        self.data["encrypted"] += 1
                        continue
                    if item.is_dir():
                        continue
                    if item.file_size > max(65536, 200 * item.compress_size):
                        self.inventory[-1].update(state="REVIEW", reason="压缩膨胀比超出自动预算")
                        self.data["skipped"] += 1
                        continue
                    if item.flag_bits & 0x60 or item.compress_type not in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED):
                        self.inventory[-1].update(state="REVIEW", reason="压缩算法或 ZIP 特性未支持")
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
                    if not self.record(item.name, item.isfile() or item.isdir(),
                                       item.size, item.offset, item.isdir()) or not item.isfile():
                        continue
                    if item.size < 0 or (kind == "gzip" and item.offset_data + item.size > 128*1024**2):
                        self.warn("压缩归档超过展开预算")
                        break
                    if item.issparse():
                        self.inventory[-1].update(state="REVIEW", reason="稀疏成员")
                        self.data["skipped"] += 1
                        continue
                    self.inventory[-1]["data_offset"] = item.offset_data
                    self.inspect(item.name, item.size, lambda: archive.extractfile(item), depth)
        if any(self.apk.values()):
            self.data["apk"] = self.apk
        return self.data
