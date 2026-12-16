"""Small deterministic codecs, clocks, integrity checks and bounded carving."""
from __future__ import annotations

import base64
import binascii
import codecs
import ctypes
import hashlib
import io
import json
import re
import sys
import zlib
from datetime import timedelta, timezone
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from urllib.parse import quote_from_bytes, unquote_to_bytes

from .native.headers import MAGIC
from .native.vectors import vector
from .protocol import Fault, result
from .workspace import reader

HASHES = {"md5", "sha1", "sha256", "sha512", "crc32", "crc64"}
VECTORS = {"xor", "rc4", "aes-ecb", "aes-cbc", "des-ecb", "des-cbc"}
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
CLOCKS = {"unix": (0, 1), "unix_ms": (0, 1000), "unix_us": (0, 10**6), "unix_ns": (0, 10**9),
          "filetime": (11644473600, 10**7), "webkit": (11644473600, 10**6), "cocoa": (-978307200, 1)}
MARKERS = {sig: kind for kind in ("png", "zip", "pdf", "gif", "jpeg", "rar", "7z", "sqlite",
                                    "elf", "abx", "pcap", "pcapng")
           for sig in MAGIC[kind] if kind != "zip" or sig == b"PK\x03\x04"}
SEARCH = re.compile(b"|".join(map(re.escape, MARKERS)))


def _crc64_byte(value):
    value <<= 56
    for _ in range(8):
        value = ((value << 1) ^ (0x42F0E1EBA9EA3693 if value >> 63 else 0)) & 0xffffffffffffffff
    return value


CRC_TABLE = tuple(_crc64_byte(i) for i in range(256))


def _native_crc64(update, data, seed):
    # Pin both the original and each bounded binary copy while ctypes releases the GIL.
    if not data:
        return ctypes.c_uint64(seed).value  # preserve the original ABI's seed conversion
    source = memoryview(data)
    window = 1024**2
    for offset in range(0, len(source), window):
        part = source[offset:offset + window]
        buffer = (ctypes.c_ubyte * len(part)).from_buffer_copy(part)
        seed = update(seed, buffer, len(part))
    return seed


def _accelerator():
    suffix = {"win32": "fd_crc64.dll", "darwin": "libfd_crc64.dylib"}.get(sys.platform, "libfd_crc64.so")
    library = Path(__file__).resolve().parent / "native/target" / suffix
    try:
        if not library.is_file() or library.resolve() != library:
            return None
        update = ctypes.CDLL(str(library)).fd_crc64
        update.argtypes = [ctypes.c_uint64, ctypes.POINTER(ctypes.c_ubyte), ctypes.c_size_t]
        update.restype = ctypes.c_uint64
        if _native_crc64(update, b"123456789", 0) == 0x6c40df5f0b497347:
            return update
    except (OSError, AttributeError, ctypes.ArgumentError):
        pass
    return None


_NATIVE_CRC = _accelerator()


def crc64(data, seed=0):
    if _NATIVE_CRC is not None and type(data) is bytes:
        return _native_crc64(_NATIVE_CRC, data, seed)
    for byte in data:
        seed = ((seed << 8) & 0xffffffffffffffff) ^ CRC_TABLE[(seed >> 56) ^ byte]
    return seed


def checksum(op, stream, progress=None):
    if op not in HASHES:
        raise Fault("未知哈希算法")
    update = {"crc64": crc64, "crc32": zlib.crc32}.get(op)
    value = total = 0
    h = None if update else hashlib.new(op, usedforsecurity=False)
    while block := stream.read(1024**2):
        if update:
            value = update(block, value)
        else:
            h.update(block)
        if progress:
            total += len(block)
            progress(total)
    if h:
        return h.hexdigest()
    return f"{value:016x}" if op == "crc64" else f"{value:08x}"


def base58(raw):
    value, digits = int.from_bytes(raw, "big"), ""
    while value:
        value, rem = divmod(value, 58)
        digits = B58[rem] + digits
    return "1"*(len(raw)-len(raw.lstrip(b"\0"))) + digits


def unbase58(text):
    value = 0
    for char in text:
        value = value*58 + B58.index(char)
    return bytes(len(text)-len(text.lstrip("1"))) + value.to_bytes((value.bit_length()+7)//8, "big")


def codec(op, value, decode=False, alphabet=None):
    if not isinstance(value, str) or type(decode) is not bool or len(value.encode()) > 3200:
        raise Fault("仅支持 3,200 字节内的文本")
    if op == "rot13":
        return codecs.decode(value, "rot_13")
    if op == "unicode":
        return json.loads('"' + value + '"') if decode else json.dumps(value, ensure_ascii=True)[1:-1]
    if alphabet is not None and (op != "base64" or not isinstance(alphabet, str)
            or len(alphabet) != 64 or len(set(alphabet)) != 64 or "=" in alphabet
            or not alphabet.isascii() or not alphabet.isprintable()):
        raise Fault("Base64 自定义字母表须包含 64 个不同的 ASCII 字符，不含等号")
    if op == "base64" and alphabet and decode:
        value = value.translate(str.maketrans(alphabet, B64))
    known = {"base16": (base64.b16encode, lambda s: base64.b16decode(s, casefold=True)),
             "base32": (base64.b32encode, lambda s: base64.b32decode(s, casefold=True)),
             "base64": (base64.b64encode, lambda s: base64.b64decode(s, validate=True)),
             "base85": (base64.b85encode, base64.b85decode),
             "hex": (bytes.hex, bytes.fromhex), "base58": (base58, unbase58),
             "url": (lambda data: quote_from_bytes(data, safe=""), unquote_to_bytes)}
    if op not in known:
        raise Fault("未知编码")
    if decode:
        return known[op][1](value).decode("utf8")
    data = known[op][0](value.encode())
    text = data if isinstance(data, str) else data.decode("ascii")
    return text.translate(str.maketrans(B64, alphabet)) if alphabet else text


def clock(value, source="unix", target="iso", zone="UTC+08:00"):
    from .gate import EPOCH, epoch
    from .settings import validate
    validate({"timezone": zone}, "case")
    sign = -1 if zone[3] == "-" else 1
    offset = timezone(sign * timedelta(hours=int(zone[4:6]), minutes=int(zone[-2:])))
    with localcontext() as ctx:
        ctx.prec = 40
        if source == "iso":
            epoch_value = epoch(value)
        else:
            if source not in CLOCKS or not re.fullmatch(r"-?\d{1,22}(?:\.\d{1,9})?", value):
                raise Fault("时间输入无效")
            shift, scale = CLOCKS[source]
            epoch_value = Decimal(value)/scale - shift
        if target == "iso":
            sec = int(epoch_value.__floor__())
            local = (EPOCH + timedelta(seconds=sec)).astimezone(offset)
            frac = format(epoch_value-sec, "f")[1:].rstrip("0").rstrip(".")
            return local.strftime("%Y-%m-%dT%H:%M:%S") + frac + zone[3:]
        if target not in CLOCKS:
            raise Fault("目标时间体系无效")
        shift, scale = CLOCKS[target]
        text = format((epoch_value+shift)*scale, "f")
        return text.rstrip("0").rstrip(".") if "." in text else text


def scan(stream, *, limit=64, max_bytes=64*1024**2):
    """Yield candidate offsets. Preserve overlap across window boundaries."""
    overlap = max(map(len, MARKERS)) - 1
    prefix, pos, previous = b"", 0, -1
    found = []
    while pos < max_bytes:
        data = stream.read(min(1024**2, max_bytes-pos))
        if not data:
            break
        buf = prefix + data
        for hit in SEARCH.finditer(buf):
            offset = pos-len(prefix)+hit.start()
            if offset > previous:
                found.append({"offset": offset, "kind": MARKERS[hit[0]]})
                previous = offset
                if len(found) >= limit:
                    return found
        pos += len(data)
        prefix = buf[-overlap:]
    return found


def carve(ws, uri, offset, length):
    path = ws.resolve(uri)
    if (type(offset) is not int or type(length) is not int or offset < 0 or
            not 1 <= length <= 256*1024**2 or offset+length > path.stat().st_size):
        raise Fault("切分范围越界或超过 256 MiB")
    with reader(path) as stream:
        stream.seek(offset)
        head = stream.read(min(32, length))
        kind = next((k for sig, k in MARKERS.items() if head.startswith(sig)), None)
        if not kind:
            raise Fault("请提供可识别的嵌套签名位置")
        stream.seek(offset)

        def write(out):
            left = length
            while left:
                chunk = stream.read(min(left, 1024**2))
                if not chunk:
                    raise Fault("提取范围截断")
                out.write(chunk)
                left -= len(chunk)
        item = ws.derive(uri, f"slice-{offset}-{length}.{kind}", write, kind,
                         metadata={"offset": offset, "length": length, "operation": "carve"})
    return result("已提取嵌套候选", {"uri": item["uri"], "sha256": item["sha256"],
                               "offset": offset, "length": length}, item["path"])


class Microtools:
    def __init__(self, ws, settings, file_hash):
        self.ws, self.settings, self.file_hash = ws, settings, file_hash

    def run(self, op, value="", uri=None, options=None, background=False):
        opts = options or {}
        try:
            if background and (not uri or op not in HASHES):
                raise Fault("后台复算只适用于文件摘要")
            if op in HASHES:
                if uri:
                    data = self.file_hash(op, uri, background=background)
                    if data.get("queued"):
                        return result("文件摘要已排队", data, hints=["通过 job.get 检查计算进度和结果"])
                    return result("文件摘要已核对", data)
                else:
                    text = checksum(op, io.BytesIO(value.encode()))
            elif op == "scan":
                source = self.ws.resolve(uri) if uri else None
                if not source:
                    raise Fault("需要检材 URI")
                with reader(source) as stream:
                    matches = scan(stream)
                return result("嵌套签名候选", {"items": matches, "max_bytes": 64*1024**2,
                                           "partial": source.stat().st_size > 64*1024**2 or len(matches) == 64})
            elif op == "carve" and uri:
                return carve(self.ws, uri, **opts)
            elif uri:
                raise Fault("文本与已知参数变换不读取检材指针")
            elif op == "time":
                text = clock(value, **{"zone": self.settings.current()["timezone"], **opts})
            elif op in VECTORS:
                data = vector(op, value, **opts)
                out = {"hex": data.hex(), "length": len(data)}
                try:
                    decoded = data.decode("utf8")
                    if decoded and all(c.isprintable() or c in "\t\r\n" for c in decoded):
                        out["text"] = decoded
                except UnicodeError:
                    pass
                return result("已知输入变换完成", out)
            else:
                text = codec(op, value, **opts)
            return result("本地计算完成", {"op": op, "value": text})
        except Fault:
            raise
        except (ValueError, TypeError, binascii.Error, InvalidOperation, OverflowError, AttributeError) as exc:
            raise Fault("数据、参数或目标格式无效") from exc
