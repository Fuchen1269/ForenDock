"""Registered Android backup streams and vendor manifests. No live device or key access."""
from __future__ import annotations

import re
import stat
import struct
import tarfile
import zipfile
import zlib
from pathlib import PurePosixPath

from ..native.archives import MAX_DIRECTORY, PACKAGE, zip_preflight
from ..native.expansion import Expansion
from ..native.headers import BACKUP_MAGIC
from ..native.members import verified_stream
from ..native.nested import json_value
from ..protocol import Fault, encode
from .formats import safe_xml

ADB = b"ANDROID BACKUP\n"
MAX_MEMBERS = 2048
MAX_MEMBER = 64 * 1024**2
MAX_TOTAL = 256 * 1024**2
MAX_RATIO = 200
MAX_MANIFEST = 2 * 1024**2
CHUNK = 65536


def _line(stream, pattern, limit=1024):
    raw = stream.readline(limit+2)
    if len(raw) > limit+1 or not raw.endswith(b"\n") or not re.fullmatch(pattern, raw[:-1]):
        raise Fault("备份头字段无效、超长或截断")
    return raw[:-1].decode("utf-8")


def _adb(stream, data):
    if stream.read(len(ADB)) != ADB:
        raise Fault("Android 备份魔数不符")
    version = int(_line(stream, rb"[1-5]"))
    data["format_version" if data["vendor"] == "android_adb" else "adb_version"] = version
    compressed = _line(stream, rb"[01]") == "1"
    algorithm = _line(stream, rb"none|AES-256")
    data.update(compressed=compressed, encryption=algorithm, encrypted=algorithm != "none")
    if data["encrypted"]:
        salt = rb"(?:[a-fA-F0-9]{2}){1,128}"
        data["user_salt"] = _line(stream, salt)
        data["master_key_checksum_salt"] = _line(stream, salt)
        data["pbkdf2_rounds"] = int(_line(stream, rb"[1-9][0-9]{0,8}"))
        data["user_iv"] = _line(stream, rb"[a-fA-F0-9]{32}")
        data["master_key_blob_bytes"] = len(_line(stream, rb"(?:[a-fA-F0-9]{32}){1,32}")) // 2


def _miui(stream, data):
    stream.seek(len(b"MIUI BACKUP\n"))
    data["format_version"] = int(_line(stream, rb"[1-9][0-9]{0,3}"))
    package = _line(stream, rb"[^\x00\r\n]+").split(maxsplit=1)
    if not package or len(package[0].encode()) > 255 or not PACKAGE.fullmatch(package[0]):
        raise Fault("MIUI 备份包名无效")
    data["package_name"] = package[0]
    # Both the short header and the layout with an extra numeric feature line occur.
    flag = _line(stream, rb"-?[0-9]{1,10}|none|AES-256|true|false")
    at = stream.tell()
    # A leading 1 can be a short-header protection flag even when the payload
    # happens to start with "0\n". Do not downgrade it on ambiguous evidence.
    following_flag = re.fullmatch(rb"(?:[01]|none|AES-256|true|false)\n", stream.readline(9))
    stream.seek(at)
    if following_flag and flag == "1":
        data["ambiguous_miui_header"] = True
    elif following_flag and re.fullmatch(r"-?[0-9]+", flag):
        data["feature"] = int(flag)
        flag = _line(stream, rb"[01]|none|AES-256|true|false")
    if flag not in ("0", "1", "none", "AES-256", "true", "false"):
        raise Fault("MIUI 保护标志无法确定")
    sealed = flag in ("1", "AES-256", "true")
    data.update(encrypted=sealed, miui_encryption_flag=flag)
    if sealed:
        return
    at = stream.tell()
    head = stream.read(len(ADB))
    stream.seek(at)
    if head == ADB:
        _adb(stream, data)
    elif head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        data["payload_format"] = "zip"


class _Payload:
    """Supply tarfile with bounded uncompressed bytes, including metadata and padding."""
    def __init__(self, stream, compressed, check):
        self.stream, self.check = stream, check
        self.decoder = zlib.decompressobj() if compressed else None
        self.consumed = self.expanded = 0

    def read(self, size):
        self.check()
        limit = min(size, MAX_TOTAL + 1 - self.expanded)
        if self.decoder is None:
            part = self.stream.read(limit)
        else:
            decoder = self.decoder
            while not decoder.eof:
                self.check()
                raw = decoder.unconsumed_tail or self.stream.read(CHUNK)
                if not raw:
                    raise Fault("ADB zlib 数据截断")
                part = decoder.decompress(raw, limit)
                self.consumed += len(raw) - len(decoder.unconsumed_tail) - len(decoder.unused_data)
                if self.consumed > MAX_TOTAL + 1024**2:
                    raise Fault("ADB 压缩输入超过预算")
                if self.expanded + len(part) > max(CHUNK, self.consumed * MAX_RATIO):
                    raise Fault("ADB 解压放大比超过预算")
                if part:
                    break
            else:
                if decoder.unused_data or self.stream.read(1):
                    raise Fault("ADB zlib 流末尾存在额外数据")
                return b""
        self.expanded += len(part)
        if self.expanded > MAX_TOTAL:
            raise Fault("TAR 展开总量超过预算")
        return part


class _Entry(tarfile.TarInfo):
    """tarfile normally treats a damaged header after a valid member as EOF."""
    @classmethod
    def frombuf(cls, buf, encoding, errors):
        try:
            return super().frombuf(buf, encoding, errors)
        except tarfile.EOFHeaderError:
            raise
        except tarfile.HeaderError as exc:
            raise Fault("TAR 头校验失败或截断") from exc

    def _proc_member(self, archive):
        # PAX/long names are read recursively before a member reaches the iterator.
        if self.type in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE):
            return super()._proc_member(archive)
        if (self.type not in (tarfile.XHDTYPE, tarfile.GNUTYPE_LONGNAME)
                or not 0 < self.size <= 16384 or getattr(archive, "_in_metadata", False)):
            raise Fault("TAR 链接、特殊成员或扩展头超出支持范围")
        archive._in_metadata = True
        try:
            return super()._proc_member(archive)
        except tarfile.HeaderError as exc:
            raise Fault("TAR 扩展头无效") from exc
        finally:
            archive._in_metadata = False

    def _proc_gnusparse_10(self, *args):
        raise Fault("不支持稀疏 TAR 成员")


class _Members:
    def __init__(self, ctx, vendor):
        self.work = Expansion(ctx.ws, dict(ctx.node, kind=vendor), ctx.check,
                              budget=getattr(ctx, "archive_budget", None),
                              depth=getattr(ctx, "archive_depth", 0))
        self.names = set()
        self.total = 0

    def add(self, name, size, directory, opener, offset, **details):
        work = self.work
        work.check()
        self.total += size
        if (len(self.names) >= MAX_MEMBERS or not 0 <= size <= MAX_MEMBER or self.total > MAX_TOTAL
                or (directory and size)):
            raise Fault("备份成员数、单项大小或展开总量越界")
        if not work.archive.record(name, True, size, offset, directory) or name.rstrip("/") in self.names:
            raise Fault("备份成员路径无效或重名")
        self.names.add(name.rstrip("/"))
        if directory:
            return
        row = work.archive.inventory[-1]
        row.update(details)
        if work.extract(row, opener) is None:
            raise Fault("备份成员未发布，" + row["reason"])
        # The ordinary archive.extract RPC cannot resume a wrapped payload.
        row["extractable"] = False

    def tar(self, stream, compressed):
        payload = _Payload(stream, compressed, self.work.check)
        with tarfile.open(fileobj=payload, mode="r|", tarinfo=_Entry, errors="strict") as archive:
            for item in archive:
                if item.issparse():
                    raise Fault("不支持稀疏 TAR 成员")
                self.add(item.name, item.size, item.isdir(), lambda: archive.extractfile(item),
                         item.offset, data_offset=item.offset_data, method="zlib+tar" if compressed else "tar")
            # The first all-zero header was consumed by tarfile. Drain through the
            # stream wrapper to verify the second block, all padding and Adler-32.
            tail = 0
            while block := archive.fileobj.read(CHUNK):
                tail += len(block)
                if any(block):
                    raise Fault("TAR 尾部存在非填充数据")
            if tail < 512 or tail % 512:
                raise Fault("TAR 终止块截断")

    def zip(self, stream, data):
        # zipfile understands a prefixed ZIP. No member may address the MIUI text header.
        start = stream.tell()
        if self.work.node["size"] - start > MAX_TOTAL + MAX_DIRECTORY:
            raise Fault("MIUI ZIP 输入超过预算")
        zip_preflight(stream)
        with zipfile.ZipFile(stream) as archive:
            if any(item.flag_bits & 1 for item in archive.infolist()):
                data.update(encrypted=True, encryption="zip")
                return
            for item in archive.infolist():
                mode = stat.S_IFMT(item.external_attr >> 16)
                if (item.header_offset < start or item.orig_filename != item.filename
                        or mode not in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG)
                        or item.flag_bits & 0x60 or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                        or item.file_size > MAX_RATIO * max(1, item.compress_size)):
                    raise Fault("MIUI ZIP 成员类型、偏移或压缩比例无效")
                self.add(item.filename, item.file_size, item.is_dir(), lambda: archive.open(item),
                         item.header_offset, method=item.compress_type, compressed_bytes=item.compress_size,
                         crc32=f"{item.CRC:08x}")


def _container(ctx, stream, data):
    if data["vendor"] == "android_adb":
        _adb(stream, data)
    elif data["vendor"] == "xiaomi_miui":
        _miui(stream, data)
    else:
        data.update(encrypted=True, encryption_state="oppo_ozip_encrypted")
        return
    data["payload_offset"] = stream.tell()
    if data["encrypted"]:
        return
    members = _Members(ctx, data["vendor"])
    if data.setdefault("payload_format", "tar") == "zip":
        members.zip(stream, data)
        if data["encrypted"]:
            return
    else:
        members.tar(stream, data.get("compressed", False))
    work = members.work
    work.coverage.update(catalog_complete=True, expanded=members.total)
    data.update(status="expanded", member_count=len(work.outputs), expanded_bytes=members.total,
                offset_basis="container" if data["payload_format"] == "zip" else "uncompressed_tar")
    return work


def _candidate(path):
    name = path.name
    if (path.suffix in (".xml", ".json") and ("manifest" in name or "backup" in name or "easyshare" in name)
            and ({"easyshare", "vivo_backup"} & set(path.parts) or name.startswith(("easyshare", "vivo_backup")))):
        return "vivo_easyshare"
    return {"descript.xml": "xiaomi_miui", "info.xml": "huawei_hisuite",
            "backupinfo.ini": "huawei_hisuite", "backupmanifest.xml": "oppo_coloros"}.get(name)


def _key(value):
    return value.rsplit("}", 1)[-1].lower().replace("_", "").replace("-", "")


def _fields(name, raw):
    if name.endswith(".json"):
        def flatten(key, obj):
            if isinstance(obj, dict):
                for child, value in obj.items():
                    label = _key(child)
                    if key in ("apps", "packages", "applications") and label in ("name", "id"):
                        label = "package"
                    yield from flatten(label, value)
            elif isinstance(obj, list):
                for value in obj:
                    yield from flatten(key, value)
            elif obj is not None:
                yield key, str(obj)
        yield from flatten("", json_value(raw))
    elif name.endswith(".ini"):
        for line in raw.decode("utf-8-sig").splitlines():
            if not line.lstrip().startswith(("#", ";")) and (pair := re.match(r"^([^=:]+)[=:](.*)$", line)):
                yield _key(pair[1].strip()), pair[2].strip()
    else:
        for element in safe_xml(raw, max_nodes=32768).iter():
            tag = _key(element.tag)
            yield tag, element.text or ""
            for k, value in element.attrib.items():
                key = _key(k)
                if tag in ("app", "package", "application") and key in ("name", "id"):
                    key = "package"
                yield key, value
            if "name" in element.attrib:
                yield _key(element.attrib["name"]), element.attrib.get("value", element.text or "")


def _manifest(ctx, stream, data, path):
    if ctx.node["size"] > MAX_MANIFEST:
        raise Fault("备份清单超过预算")
    packages = {}
    protected = backup = declared = False
    for i, (key, value) in enumerate(_fields(path.name, stream.read(MAX_MANIFEST+1))):
        if i % 256 == 0:
            ctx.check()
        backup |= key.startswith(("backup", "hisuite", "huawei", "miui", "bakversion"))
        if key in ("brand", "manufacturer", "vendor", "product"):
            backup |= value.strip().casefold() in ("hisuite", "huawei")
        if key in ("package", "packages", "packagename", "packagenames", "pkg", "pkgname",
                   "apppackage", "applicationid", "app", "apps", "bundleid"):
            for package in re.split(r"[,;\s]+", value):
                if len(package.encode()) <= 255 and PACKAGE.fullmatch(package):
                    packages[package] = None
                    if len(packages) > 8192:
                        raise Fault("备份清单包名超过预算")
        if key in ("time", "date", "timestamp", "backuptime", "backupdate", "createtime", "starttime"):
            if value and len(encode(value)) <= 256:
                data.setdefault("backup_time_raw", value)
        if key in ("encrypt", "isencrypt", "encrypted", "isencrypted", "encryption", "encrypttype",
                   "encryptflag", "isencryptbackup", "backupencrypted", "encryptionstate"):
            declared = True
            protected |= value.strip().casefold() not in ("0", "no", "false", "none", "off", "unencrypted")
    if path.name == "info.xml" and not (backup or packages and declared or {"hisuite", "huawei"} & set(path.parts)):
        return False
    if not (packages or declared or backup or "backup_time_raw" in data):
        return False
    data.update(status="manifest", encrypted=protected, encryption_declared=declared)
    return list(packages)


def _publish(ctx, data, packages):
    if data.get("encrypted"):
        data.setdefault("encryption_state", "encrypted")
        if data["status"] != "invalid":
            data.update(status="protected", reason="检测到保护标志，未解密或派生载荷")
            ctx.flag("移动备份存在加密标记，未解密")
    elif data["status"] != "invalid":
        data["encryption_state"] = "none"
    data["packages"] = []
    data["package_count"] = len(packages)
    page = data["packages"]
    for index, package in enumerate(packages):
        if len(encode(page)) + len(package.encode()) + 3 > 1000:
            data["packages_paged"] = True
            page = []
            ctx.add("mobile", "mobile_backup_packages", dict(vendor=data["vendor"], start=index, packages=page))
        page.append(package)
    ctx.add("mobile", "mobile_backup_container", data)


def analyze(ctx):
    path = PurePosixPath(ctx.node["relative"].lower())
    vendor = next((name for magic, name in BACKUP_MAGIC.items() if ctx.head.startswith(magic)), None)
    if vendor == "oppo_ozip":
        vendor = "oppo_coloros"
    candidate = None if vendor else _candidate(path)
    if not vendor and (not candidate or ctx.node["kind"] not in ("unknown", "xml", "json", "ini", "text")):
        return False
    # A generic info.xml without a product or backup marker is not a HiSuite source.
    if (path.name == "info.xml" and candidate and
            not re.search(rb"hisuite|huawei|backup|encrypt", ctx.head, re.I)
            and not {"hisuite", "huawei"} & set(path.parts)):
        return False
    data = dict(vendor=vendor or candidate, status="identified")
    work = None
    packages = []
    try:
        with ctx.ws.transaction(), verified_stream(ctx.ws, ctx.node, ctx.check) as stream:
            if vendor:
                work = _container(ctx, stream, data)
                if "package_name" in data:
                    packages = [data["package_name"]]
            else:
                packages = _manifest(ctx, stream, data, path)
                if packages is False:
                    return False
    except (Fault, ValueError, EOFError, zlib.error, tarfile.TarError, zipfile.BadZipFile,
            struct.error, OverflowError, NotImplementedError) as exc:
        reason = str(exc) if isinstance(exc, Fault) else f"备份格式无效 ({type(exc).__name__})"
        data.update(status="invalid", partial=True, reason=reason[:240])
        _publish(ctx, data, [])
        raise Fault(reason) from exc
    if work is not None:
        ctx.coverage = work.coverage
        ctx.archive_budget = work.budget
        ctx.members.extend(work.outputs.values())
        for child in work.outputs.values():
            parts = PurePosixPath(child["relative"]).parts
            if len(parts) > 2 and parts[0] == "apps" and len(parts[1].encode()) <= 255 and PACKAGE.fullmatch(parts[1]):
                packages.append(parts[1])
        packages = list(dict.fromkeys(packages))
    ctx.add("mobile", "signature", dict(format=data["vendor"], basis="magic" if vendor else "manifest"))
    _publish(ctx, data, packages)
    return True
