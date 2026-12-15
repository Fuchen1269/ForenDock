"""Host artifacts, structured document properties and local inference model headers."""
from __future__ import annotations

import configparser
import io
import json
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
from datetime import UTC, datetime, timedelta

from ..microtools import scan
from ..native import evtx
from ..native.archives import safe_path, zip_preflight
from ..native.configs import port, safe_name
from ..native.database import database
from ..native.hive import Hive
from ..native.media import exact
from ..native.members import verified_stream
from ..protocol import Fault
from ..workspace import reader

TRACK = "computer"
LNK_CLSID = bytes.fromhex("0114020000000000c000000000000046")
MODEL_TYPES = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?",
               10: "Q", 11: "q", 12: "d"}
MODEL_FIELDS = {"general.name", "general.architecture", "general.file_type", "general.size_label",
                "general.author", "general.quantization_version", "general.license", "tokenizer.ggml.model"}


def xml_root(raw):
    if len(raw) > 2**20 or b"<!DOCTYPE" in raw.replace(b"\0", b"").upper():
        raise Fault("文档 XML 太大或包含 DTD")
    try:
        return ET.fromstring(raw)
    except ET.ParseError as exc:
        raise Fault("文档 XML 解析失败") from exc


def local(tag):
    return tag.rsplit("}", 1)[-1]


def windows_time(ticks):
    if not ticks:
        return None
    try:
        return (datetime(1601, 1, 1, tzinfo=UTC) + timedelta(microseconds=ticks//10)).isoformat()
    except OverflowError:
        return None


def link_data(raw):
    if len(raw) < 76 or raw[:4] != b"L\0\0\0" or raw[4:20] != LNK_CLSID:
        raise Fault("不是有效 Shell Link")
    flags, attrs, created, accessed, modified, size = struct.unpack_from("<IIQQQI", raw, 20)
    out = {"created_utc": windows_time(created), "accessed_utc": windows_time(accessed),
           "modified_utc": windows_time(modified), "file_size": size, "attributes": attrs}
    pos = 76
    if flags & 1:
        pos += 2 + struct.unpack_from("<H", raw, pos)[0]
    if flags & 2:
        length, header, _, _, base = struct.unpack_from("<IIIII", raw, pos)
        if length < 28 or pos+length > len(raw) or header > length:
            raise Fault("LNK 路径块无效")
        if header >= 36:
            wide = struct.unpack_from("<I", raw, pos+28)[0]
            if 0 < wide < length:
                out["local_path"] = raw[pos+wide:pos+length].decode("utf-16le", "replace").split("\0")[0][:320]
        if "local_path" not in out and 0 < base < length:
            out["local_path"] = raw[pos+base:pos+length].split(b"\0", 1)[0].decode("cp1252", "replace")[:320]
        pos += length
    for i, name in enumerate(("description", "relative_path", "working_directory", None, "icon")):
        if flags & (4 << i):
            if pos+2 > len(raw):
                raise Fault("LNK 文本长度缺失")
            length = int.from_bytes(raw[pos:pos+2], "little") * (2 if flags & 128 else 1)
            pos += 2
            if pos+length > len(raw):
                raise Fault("LNK 文本截断")
            if name:
                out[name] = raw[pos:pos+length].decode("utf-16le" if flags & 128 else "cp1252", "replace")[:300]
            pos += length
    return out


def windows_registry(raw):
    if raw.startswith(b"regf"):
        return Hive(io.BytesIO(raw), len(raw), lambda: None).parse()[0]
    text = raw.decode("utf-16" if raw.startswith(b"\xff\xfe") else "utf8", "replace")
    if not text.lstrip("\ufeff").startswith(("Windows Registry Editor Version", "REGEDIT4")):
        raise Fault("未识别注册表导出版本")
    keys = re.findall(r"^\[([^]\n]{1,240})\]", text, re.M)
    info = {}
    for name, value in re.findall(r'^"(\w+)"="([^"\r\n]{1,180})"', text, re.M):
        if name in {"ProductName", "DisplayVersion", "CurrentBuild", "ComputerName", "InstallDate"}:
            info[name] = value
    return {"format": "reg", "keys": keys[:32], "properties": info}


def windows_binary(ctx):
    # Publish findings only after verifying the entire stream against the case identity.
    size = ctx.node["size"]
    with verified_stream(ctx.ws, ctx.node, ctx.check) as stream:
        if ctx.head.startswith(b"regf"):
            kind = "registry"
            summary, rows = Hive(stream, size, ctx.check).parse()
        else:
            kind = "evtx"
            summary, rows = evtx.parse(stream, size, ctx.check)
    ctx.add(TRACK, kind, summary)
    for fact, body, offset in rows:
        ctx.add(TRACK, fact, body, offset=offset)
    if summary.get("synchronized") is False:
        ctx.flag("注册表头序号不一致，未重放事务日志")
    if summary.get("next_offset") is not None:
        ctx.flag("EVTX 达到解析预算，剩余记录请按摘要偏移复核")
    if summary.get("invalid_chunks"):
        raise Fault("EVTX 存在校验失败的块，仅收录通过校验的记录")


def os_release(raw):
    values = {}
    for line in raw.decode("utf8", "replace").splitlines():
        k, _, v = line.partition("=")
        if k in {"NAME", "VERSION", "ID", "VERSION_ID", "PRETTY_NAME", "BUILD_ID", "ID_LIKE"}:
            values[k] = v.strip().strip("\"'")[:160]
    summary = " ".join(values.values()).lower()
    family = ("UOS" if "uos" in summary or "uniontech" in summary else
              "Kylin" if "kylin" in summary or "麒麟" in summary else values.get("ID", "Linux"))
    return {"family": family, "properties": values}


def connections(name, raw):
    """Read topology, account labels and connection modes from static exports."""
    text = raw.decode("utf-16" if raw.startswith(b"\xff\xfe") else "utf-8-sig", "replace")
    rows = []
    if name.endswith(".ncx"):
        records = [n.attrib for n in xml_root(raw).iter() if local(n.tag).lower() == "connection"]
    elif name.endswith(".xsh"):
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            parser.read_string(text)
        except configparser.Error as exc:
            raise Fault("会话配置格式无效") from exc
        records = [dict(parser[s]) for s in parser.sections()]
        # Xshell stores the account label in a separate section of a single-session file.
        sessions = [r for r in records if "host" in r or "hostname" in r]
        if len(sessions) == 1:
            for section in parser.sections():
                if section.casefold() in ("connection:authentication", "authentication"):
                    for key in ("user", "username", "authmethod", "password", "passphrase", "savepassword"):
                        if key in parser[section]:
                            sessions[0].setdefault(key, parser[section][key])
            records = sessions
    else:
        data = json.loads(text)
        if not isinstance(data, dict):
            return []
        records = ([{**c, **c["configuration"]} if isinstance(c.get("configuration"), dict) else c
                    for c in data["connections"].values() if isinstance(c, dict)]
                   if isinstance(data.get("connections"), dict) else [data])
    for record in records[:100]:
        if not isinstance(record, dict):
            continue
        lower = {k.lower(): v for k, v in record.items()}
        host = safe_name(lower.get("host", lower.get("hostname")), r"[\w.:-]{1,180}")
        if host:
            entry = {"host": host, "port": port(lower.get("port")),
                     "protocol": safe_name(lower.get("protocol", lower.get("conntype")))}
            for field in ("user", "username", "database", "schema", "charset", "provider", "driver"):
                if label := safe_name(lower.get(field), r"[\w .@\\\-]{1,160}"):
                    entry[field] = label
            for field in ("authtype", "authmethod", "authentication"):
                if mode := safe_name(lower.get(field), r"(?i)password|publickey|agent|integrated|kerberos|none|sspi"):
                    entry[field] = mode
            for field in ("password", "pwd", "encrypted_password", "passphrase", "savepassword", "secret", "token"):
                val = lower.get(field)
                if isinstance(val, str) and 0 < len(val) <= 512 and all(c.isprintable() for c in val):
                    entry[field] = val
            rows.append(entry)
    return rows


def gguf(raw):
    stream = io.BytesIO(raw)
    if exact(stream, 4) != b"GGUF":
        raise Fault("GGUF 头无效")
    version, tensors, count = struct.unpack("<IQQ", exact(stream, 20))
    if version not in (2, 3) or count > 100000:
        raise Fault("不支持的 GGUF 版本或条目数")

    def val(kind, array=False):
        if kind == 8:
            n = int.from_bytes(exact(stream, 8), "little")
            if n > len(raw)-stream.tell():
                raise EOFError
            value = exact(stream, min(n, 512)).decode("utf8", "replace")
            stream.seek(max(0, n-512), 1)
            return value
        if kind == 9 and not array:
            item, n = struct.unpack("<IQ", exact(stream, 12))
            if item in MODEL_TYPES:
                stream.seek(n*struct.calcsize("<"+MODEL_TYPES[item]), 1)
            elif item == 8 and n <= 500000:
                for _ in range(n):
                    val(item, True)
            else:
                raise EOFError
            return {"items": n}
        if kind not in MODEL_TYPES:
            raise Fault("未知 GGUF 参数类型")
        fmt = "<" + MODEL_TYPES[kind]
        return struct.unpack(fmt, exact(stream, struct.calcsize(fmt)))[0]

    props, partial = {}, False
    for _ in range(min(count, 8192)):
        try:
            name = val(8)
            value = val(4)
            value = val(value)
        except (EOFError, Fault, OverflowError):
            partial = True
            break
        if name in MODEL_FIELDS or name.endswith((".context_length", ".block_count", ".embedding_length")):
            props[name] = value
    return {"format": "GGUF", "version": version, "tensors": tensors, "metadata_count": count,
            "metadata": props, "partial": partial or count > 8192}


def safetensors(raw, size):
    length = int.from_bytes(raw[:8], "little")
    if not 2 <= length <= len(raw)-8:
        raise Fault("Safetensors 头超出采样范围")
    data = json.loads(raw[8:8+length])
    if not isinstance(data, dict):
        raise Fault("模型头无效")
    meta = data.pop("__metadata__", {})
    dtypes, params = set(), 0
    for tensor in data.values():
        if not isinstance(tensor, dict):
            raise Fault("张量结构不完整")
        offsets, shape = tensor.get("data_offsets"), tensor.get("shape")
        if (not isinstance(offsets, list) or len(offsets) != 2 or
                any(type(n) is not int for n in offsets) or not 0 <= offsets[0] <= offsets[1] <= size-length-8):
            raise Fault("张量数据偏移越界")
        if not isinstance(shape, list) or len(shape) > 16:
            raise Fault("张量维度异常")
        product = 1
        for dim in shape:
            if type(dim) is not int or not 0 <= dim <= 2**40:
                raise Fault("张量形状异常")
            product *= dim
        params += product
        dtypes.add(str(tensor.get("dtype"))[:32])
    return {"format": "Safetensors", "tensors": len(data), "parameters": params,
            "dtypes": sorted(dtypes)[:32], "metadata": {k: str(v)[:160] for k, v in meta.items()
                                                       if k in ("format", "architecture", "model_name")}}


def office(ctx):
    path, uri = ctx.path, ctx.node["uri"]
    media = []
    with reader(path) as f:
        zip_preflight(f)
        with zipfile.ZipFile(f) as z:
            props, comments = {}, []
            total = 0
            for item in z.infolist():
                name = item.filename
                if not safe_path(name) or item.flag_bits & 1 or item.file_size > 2**20:
                    continue
                if total+item.file_size > 8*1024**2:
                    break
                if name in ("docProps/core.xml", "docProps/app.xml"):
                    total += item.file_size
                    root = xml_root(z.read(item))
                    for child in root:
                        k = local(child.tag)
                        if k in {"creator", "lastModifiedBy", "created", "modified", "revision",
                                 "title", "Application", "Company", "Pages", "TotalTime"}:
                            props[k] = (child.text or "")[:240]
                elif re.fullmatch(r"(?:word|xl|ppt)/comments/?(?:comment)?\d*\.xml", name):
                    total += item.file_size
                    root = xml_root(z.read(item))
                    for child in root.iter():
                        if local(child.tag) in ("comment", "cm") and len(comments) < 20:
                            comments.append({"author": next((v[:80] for k, v in child.attrib.items()
                                                             if local(k) == "author"), None),
                                             "text": "".join(child.itertext())[:360]})
                elif name.startswith(("word/media/", "xl/media/", "ppt/media/")) and len(media) < 12:
                    total += item.file_size
                    blob = z.read(item)
                    if not blob.startswith((b"\xff\xd8\xff", b"\x89PNG", b"GIF8")):
                        continue
                    ext = "jpg" if blob.startswith(b"\xff") else "png" if blob.startswith(b"\x89") else "gif"
                    item = ctx.ws.derive(uri, f"office-{len(media)}.{ext}", lambda o: o.write(blob),
                                         "jpeg" if ext == "jpg" else ext, metadata={"member": name})
                    media.append({"name": name, "derived": item["uri"]})
    ctx.add(TRACK, "office", {"properties": props, "comments": comments, "media": media})


def ole_summary(raw):
    """Read OLE compound-file directory and SummaryInformation streams within sample."""
    if len(raw) < 512:
        raise Fault("OLE 复合文件过短")
    shift, mini_shift = struct.unpack_from("<HH", raw, 30)
    if shift not in (9, 12) or mini_shift != 6:
        raise Fault("OLE 扇区大小异常")
    width = 1 << shift

    def sector(n):
        if (n+2)*width > len(raw):
            raise Fault("OLE 扇区超出窗口")
        return raw[(n+1)*width:(n+2)*width]

    count, first = struct.unpack_from("<II", raw, 44)
    cutoff, mini, nmini = struct.unpack_from("<III", raw, 56)
    if count > 109 or nmini > 2048:
        raise Fault("OLE 扩展 FAT 需专用查看器")
    fat = []
    for idx in struct.unpack_from(f"<{count}I", raw, 76):
        fat.extend(struct.unpack(f"<{width//4}I", sector(idx)))

    def chain(n, table, fetch, limit=2**20):
        data, seen = bytearray(), set()
        while n < 0xfffffffa and len(data) < limit:
            if n in seen or n >= len(table):
                raise Fault("OLE 分配链异常")
            seen.add(n)
            data.extend(fetch(n))
            n = table[n]
        return data[:limit]

    directory = chain(first, fat, sector)
    entries = {}
    for pos in range(0, len(directory)-127, 128):
        n = struct.unpack_from("<H", directory, pos+64)[0]
        if not 2 <= n <= 64:
            continue
        title = directory[pos:pos+n-2].decode("utf-16le", "replace")
        entries[title] = struct.unpack_from("<IQ", directory, pos+116)
    out = {"streams": list(entries)[:48], "properties": {}}
    if "\x05SummaryInformation" not in entries:
        return out
    start, length = entries["\x05SummaryInformation"]
    if length < cutoff and "Root Entry" in entries:
        table = chain(mini, fat, sector, min(2**20, nmini*width))
        root = chain(entries["Root Entry"][0], fat, sector)
        info = chain(start, struct.unpack(f"<{len(table)//4}I", table),
                     lambda i: root[i*64:(i+1)*64], length)
    else:
        info = chain(start, fat, sector, min(length, 2**20))
    if len(info) < 48:
        return out
    section = struct.unpack_from("<I", info, 44)[0]
    size, count = struct.unpack_from("<II", info, section)
    if section+size > len(info) or 8+count*8 > size:
        raise Fault("OLE 属性表截断")
    names = {2: "title", 4: "creator", 8: "lastModifiedBy", 9: "revision", 12: "created", 13: "modified"}
    for i in range(min(count, 256)):
        ident, relative = struct.unpack_from("<II", info, section+8+8*i)
        pos = section + relative
        if ident not in names or pos+8 > len(info):
            continue
        typ, n = struct.unpack_from("<II", info, pos)
        if typ in (30, 31) and n < 512:
            value = info[pos+8:pos+8+n*(2 if typ == 31 else 1)]
            out["properties"][names[ident]] = value.decode("utf-16le" if typ == 31 else "cp1252",
                                                            "replace").strip("\0")
        elif typ == 64 and pos+12 <= len(info):
            out["properties"][names[ident]] = windows_time(struct.unpack_from("<Q", info, pos+4)[0])
    return out


def pdf_properties(raw):
    props = {}
    for name, value in re.findall(rb"/(Author|Title|Creator|ModDate|CreationDate|Producer)\s*\(([^)]{1,500})\)", raw):
        encoding = "utf-16" if value.startswith((b"\xfe\xff", b"\xff\xfe")) else "utf8"
        props[name.decode()] = value.decode(encoding, "replace")
    return props


def analyze(ctx):
    name = ctx.node["name"].lower()
    rel = ctx.node["relative"].lower()
    kind = ctx.node["kind"]
    ext = ctx.path.suffix.lower()
    head = ctx.head
    if kind == "zip" and ext in (".docx", ".xlsx", ".pptx", ".docm", ".xlsm", ".pptm"):
        office(ctx)
    if kind == "pdf":
        ctx.add(TRACK, "pdf", {"properties": pdf_properties(head+ctx.tail)})
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        ctx.add(TRACK, "ole", ole_summary(ctx.read(4*1024**2)))
    if name in ("os-release", "lsb-release", "uos-release", "kylin-release"):
        ctx.add(TRACK, "os", os_release(head))
    elif name.endswith(".lnk"):
        ctx.add(TRACK, "shortcut", link_data(head))
    elif head.startswith((b"regf", b"ElfFile\0")) or name.endswith(".evtx"):
        windows_binary(ctx)
    elif name.endswith(".reg"):
        ctx.add(TRACK, "registry", windows_registry(head))
    elif name in ("syslog", "messages", "boot.log", "kern.log"):
        lines = head.decode("utf8", "replace").splitlines()
        hits = [{"line": i, "prefix": line[:24]} for i, line in enumerate(lines, 1)
                if re.search(r"Linux version|systemd\[1\]: (?:Starting|Started)|reboot", line)]
        ctx.add(TRACK, "boot_log", {"count": len(hits), "events": hits[:20], "sampled": len(head)})
    elif name.endswith((".xsh", ".ncx", "_connect_config.json")) or name == "data-sources.json":
        for info in connections(name, ctx.read(2**20)):
            ctx.add(TRACK, "connection", info)
    if head[:4] == b"GGUF":
        ctx.add(TRACK, "model", gguf(ctx.read(4*1024**2)))
    elif ext == ".safetensors":
        ctx.add(TRACK, "model", safetensors(ctx.read(4*1024**2), ctx.node["size"]))
    elif name == "modelfile":
        fields = [line.split(None, 1) for line in head.decode("utf8", "replace").splitlines() if line.strip()]
        ctx.add(TRACK, "ollama", {"base": next((v[1][:160] for v in fields
                                                if len(v) > 1 and v[0].upper() == "FROM"), None),
                                   "directives": [v[0] for v in fields[:50] if v[0].isupper()]})
    elif "manifests/" in rel and head.lstrip().startswith(b"{"):
        doc = json.loads(ctx.read(2**20))
        if isinstance(doc.get("layers"), list):
            layers = [{"digest": v.get("digest"), "size": v.get("size")}
                      for v in doc["layers"][:64] if isinstance(v, dict)]
            ctx.add(TRACK, "model_manifest", {"name": name, "layers": layers})
    if kind == "sqlite" and ("chat" in name or "conversation" in name):
        with database(ctx.path) as (db, tables, _):
            for table in {"messages", "conversations", "chat"}.intersection(tables):
                n = db.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
                ctx.add(TRACK, "local_chat", {"table": table, "rows": n})
    if kind in ("jpeg", "png", "gif", "bmp", "pdf", "unknown") and ctx.node["size"] >= 32:
        with reader(ctx.path) as stream:
            hits = [item for item in scan(stream, max_bytes=4*1024**2) if item["offset"] > 0]
        for item in hits[:20]:
            ctx.add(TRACK, "embedded_signature", item, offset=item["offset"])
