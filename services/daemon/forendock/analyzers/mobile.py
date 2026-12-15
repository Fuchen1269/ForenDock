"""Android, iOS and HarmonyOS metadata and SQLite residual record candidates."""
from __future__ import annotations

import hashlib
import json
import plistlib
import re
import struct
import zipfile
from pathlib import PurePosixPath

from ..board import SENSITIVE
from ..native.archives import safe_path, zip_preflight
from ..native.database import database, schema
from ..protocol import Fault
from ..workspace import reader
from .computer import xml_root

TRACK = "mobile"
MAX_PAGES = 2048
MAX_ROWS = 100


def varint(buf, offset):
    integer = 0
    for i in range(9):
        if offset >= len(buf):
            raise ValueError
        byte = buf[offset]
        offset += 1
        if i == 8:
            return integer*256 + byte, offset
        integer = integer*128 + (byte & 127)
        if byte < 128:
            return integer, offset
    raise ValueError


def record(page, at, encoding):
    size, pos = varint(page, at)
    rowid, pos = varint(page, pos)
    end = pos + size
    if not 2 <= size <= 8192 or end > len(page):
        raise ValueError
    header_size, field = varint(page, pos)
    base = pos + header_size
    if not 2 <= header_size <= 256 or base > end:
        raise ValueError
    values, body = [], base
    while field < base:
        code, field = varint(page, field)
        if code in (10, 11) or len(values) >= 64:
            raise ValueError
        n = (0, 1, 2, 3, 4, 6, 8, 8, 0, 0)[code] if code < 10 else (code-12)//2
        if body + n > end:
            raise ValueError
        data = page[body:body+n]
        body += n
        if code == 0:
            value = None
        elif code <= 6:
            value = int.from_bytes(data, "big", signed=True)
        elif code == 7:
            value = repr(struct.unpack(">d", data)[0])
        elif code <= 9:
            value = code-8
        elif code % 2:
            value = data.decode(encoding)
            if not all(c.isprintable() or c in "\t\r\n" for c in value):
                raise ValueError
            if SENSITIVE.search(value):
                value = {"review_bytes": n, "cell_offset": body-n-at}
        else:
            value = {"blob_bytes": n}
        values.append(value)
    if body != end or field != base or not any(isinstance(v, str) and len(v) >= 3 for v in values):
        raise ValueError
    return rowid, values


def leaf_candidates(page, num, file_offset, origin, encoding="utf8"):
    """Read intact cells on free leaf pages. On live pages inspect only unallocated space."""
    hdr = 100 if num == 1 else 0
    if len(page) < hdr+8 or page[hdr] != 13:
        return
    free, count, start = struct.unpack_from(">HHH", page, hdr+1)
    start = start or 65536
    pointers = hdr + 8
    if not pointers + 2*count <= start <= len(page):
        return
    if origin in ("freelist", "wal_frame"):
        for i in range(count):
            pos = struct.unpack_from(">H", page, pointers+2*i)[0]
            if pos < start:
                continue
            try:
                rowid, fields = record(page, pos, encoding)
            except ValueError:
                continue
            yield {"page": num, "offset": file_offset + pos, "region": origin,
                   "rowid": str(rowid), "values": fields, "confidence": "record_candidate"}
        return
    ranges = [(pointers+2*count, start, "unallocated")]
    seen = set()
    while free and free not in seen and start <= free <= len(page)-4:
        seen.add(free)
        nxt, size = struct.unpack_from(">HH", page, free)
        if size < 4 or free+size > len(page):
            break
        ranges.append((free+4, free+size, "freeblock"))
        free = nxt
    for a, b, source in ranges:
        for match in re.finditer(rb"[\x20-\x7e\xc2-\xf4\x80-\xbf]{8,400}", page[a:b]):
            try:
                text = match[0].decode(encoding)
            except UnicodeError:
                continue
            if text.isprintable() and len(text.strip()) >= 6 and not SENSITIVE.search(text):
                yield {"page": num, "offset": file_offset+a+match.start(), "region": source,
                       "text": text, "confidence": "fragment_only"}


def residuals(stream, size):
    head = stream.read(100)
    if not head.startswith(b"SQLite format 3\0") or len(head) != 100:
        raise Fault("SQLite 页头损坏")
    width = int.from_bytes(head[16:18], "big")
    width = 65536 if width == 1 else width
    if not 512 <= width <= 65536 or width & (width-1):
        raise Fault("SQLite 页大小无效")
    total = size // width
    trunk, count = struct.unpack_from(">II", head, 32)
    encoding = {1: "utf8", 2: "utf-16le", 3: "utf-16be"}.get(int.from_bytes(head[56:60], "big"), "utf8")
    visited, leaves, rows = set(), [], []

    def get(n):
        stream.seek((n-1)*width)
        return stream.read(width)

    while 1 < trunk <= total and trunk not in visited and len(visited) < MAX_PAGES:
        visited.add(trunk)
        block = get(trunk)
        nxt, n = struct.unpack_from(">II", block)
        if n > (width-8)//4:
            break
        for idx in struct.unpack_from(f">{n}I", block, 8):
            if idx not in visited and 1 < idx <= total:
                visited.add(idx)
                leaves.append(idx)
            if len(visited) >= MAX_PAGES:
                break
        trunk = nxt
    pages = leaves + [i for i in range(1, min(total, MAX_PAGES)+1) if i not in visited]
    inspected = 0
    for num in pages[:MAX_PAGES]:
        origin = "freelist" if num in visited else "live"
        inspected += 1
        for row in leaf_candidates(get(num), num, (num-1)*width, origin, encoding):
            rows.append(row)
            if len(rows) >= MAX_ROWS:
                break
        if len(rows) >= MAX_ROWS:
            break
    return {"page_size": width, "pages": total, "free_pages": count, "inspected": inspected,
            "partial": inspected < total or len(rows) == MAX_ROWS, "candidates": rows}


def wal_records(stream):
    header = stream.read(32)
    if len(header) != 32 or header[:4] not in (b"7\x7f\x06\x82", b"7\x7f\x06\x83"):
        raise Fault("WAL 文件头无效")
    width = int.from_bytes(header[8:12], "big")
    if not 512 <= width <= 65536 or width & (width-1):
        raise Fault("WAL 页大小无效")
    rows, frames = [], 0
    for _ in range(MAX_PAGES):
        frame = stream.read(24)
        if len(frame) != 24 or frame[8:16] != header[16:24]:
            break
        offset = stream.tell()
        page = stream.read(width)
        if len(page) != width:
            break
        frames += 1
        for row in leaf_candidates(page, int.from_bytes(frame[:4], "big"), offset, "wal_frame"):
            rows.append(dict(row, frame=frames))
            if len(rows) >= MAX_ROWS:
                break
        if len(rows) >= MAX_ROWS:
            break
    return {"frames": frames, "candidates": rows, "verified_commit": False}


def json5_object(raw):
    """A conservative JSON5 subset for module.json5, never evaluated as code."""
    text = raw.decode("utf-8-sig")
    token = re.compile(r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|//[^\n]*|/\*.*?\*/''', re.S)
    strings = []

    def hold(match):
        value = match[0]
        if value[0] == "/":
            return " "
        if value[0] == "'":
            value = '"' + value[1:-1].replace("\\'", "'").replace('"', '\\"') + '"'
        strings.append(value)
        return "\x00" + str(len(strings)-1) + "\x00"

    if "\x00" in text:
        raise Fault("JSON5 含非法空字符")
    stripped = token.sub(hold, text)
    stripped = re.sub(r"([,{]\s*)([a-zA-Z_$][\w$]*)(\s*:)", r'\1"\2"\3', stripped)
    stripped = re.sub(r",(\s*[\]}])", r"\1", stripped)
    clean = re.sub(r"\x00(\d+)\x00", lambda m: strings[int(m[1])], stripped)
    data = json.loads(clean)
    if not isinstance(data, dict):
        raise Fault("需要 JSON 对象")
    return data


def harmony(ctx):
    with reader(ctx.path) as f:
        zip_preflight(f)
        remaining = 16*1024**2
        with zipfile.ZipFile(f) as z:
            for i, entry in enumerate(z.infolist()[:256]):
                if (entry.flag_bits & 1 or not safe_path(entry.filename)
                        or entry.file_size > min(remaining, 4*1024**2)):
                    continue
                name = PurePosixPath(entry.filename).name
                remaining -= entry.file_size
                if name in ("module.json5", "module.json", "pack.info"):
                    doc = json5_object(z.read(entry))
                    details = doc.get("module", doc.get("summary", {}).get("app", {}))
                    data = {k: details[k] for k in ("name", "type", "bundleName", "deviceTypes", "mainElement")
                            if k in details}
                    ctx.add(TRACK, "harmony_module", dict(data, file=entry.filename))
                elif name.endswith((".rdb", ".db")):
                    raw = z.read(entry)
                    if raw.startswith(b"SQLite format 3\0"):
                        derived = ctx.ws.derive(ctx.node["uri"], f"arkdata-{i}.rdb",
                                                lambda o: o.write(raw), "sqlite",
                                                metadata={"member": entry.filename})
                        info = schema(ctx.ws.resolve(derived["uri"]))
                        ctx.add(TRACK, "arkdata", dict(info, derived=derived["uri"], member=entry.filename))
                elif "/preferences/" in entry.filename and entry.file_size <= 2**18:
                    raw = z.read(entry)
                    if raw.lstrip().startswith(b"<"):
                        fields = [el.get("name", "") for el in xml_root(raw).iter() if el.get("name")]
                        ctx.add(TRACK, "harmony_preferences", {"file": entry.filename, "fields": fields[:40]})


def ios(ctx):
    lookup = {n["name"].lower(): n["uri"] for n in ctx.files}
    with database(ctx.path) as (db, tables, _):
        if "Files" not in tables:
            return
        rows = db.execute("SELECT fileID, domain, relativePath, flags FROM Files ORDER BY fileID LIMIT 5000")
        for line, (id, domain, relative, flags) in enumerate(rows, 1):
            if not isinstance(id, str) or not re.fullmatch("[0-9a-fA-F]{40}", id):
                continue
            if not isinstance(domain, str) or not isinstance(relative, str):
                continue
            match = hashlib.sha1(f"{domain}-{relative}".encode(), usedforsecurity=False).hexdigest()
            ctx.add(TRACK, "ios_file", {"file_id": id, "domain": domain[:240], "path": relative[:400],
                                        "flags": flags, "name_verified": match == id.lower(),
                                        "mapped_uri": lookup.get(id.lower())}, line=line)


def analyze(ctx):
    name, kind = ctx.node["name"].lower(), ctx.node["kind"]
    rel = ctx.node["relative"].lower()
    if name in {"info.plist", "manifest.plist"}:
        doc = plistlib.loads(ctx.read(2**20))
        fields = ("Device Name", "Product Type", "Product Version", "IsEncrypted",
                  "Last Backup Date", "Version", "Build Version")
        ctx.add(TRACK, "ios_backup", {k: str(doc[k])[:200] for k in fields if k in doc})
    if kind == "sqlite" and name == "manifest.db":
        ios(ctx)
    if name == "build.prop":
        props = {}
        for line in ctx.head.decode("utf8", "replace").splitlines():
            k, _, v = line.partition("=")
            if k.startswith(("ro.product.", "ro.build.version.", "ro.build.fingerprint", "persist.sys.timezone")):
                props[k] = v[:200]
        ctx.add(TRACK, "android_build", props)
    if name == "packages.xml" and kind != "abx":
        root = xml_root(ctx.read(2**20))
        for element in root.findall("package")[:500]:
            ctx.add(TRACK, "android_package", {k: element.attrib[k] for k in
                                              ("name", "version", "codePath", "ft", "it", "ut", "userId")
                                              if k in element.attrib})
    if "dropbox/" in rel and (match := re.match(r"system_(boot|restart)@(\d{13})", name)):
        ctx.add(TRACK, "android_boot", {"epoch_ms": match[2], "event": match[1]})
    if name.endswith((".hap", ".app")) and kind == "zip":
        harmony(ctx)
    if name.endswith(".rdb") and kind == "sqlite":
        ctx.add(TRACK, "arkdata", schema(ctx.path))
    chat = ("chat" in name or "message" in name or "mobile/" in rel or name.endswith(".rdb"))
    if chat and (kind == "sqlite" or name.endswith("-wal")) and name != "manifest.db":
        with reader(ctx.path) as stream:
            info = wal_records(stream) if name.endswith("-wal") else residuals(stream, ctx.node["size"])
        candidates = info.pop("candidates")
        ctx.add(TRACK, "sqlite_pages", dict(info, candidates=len(candidates)))
        for item in candidates:
            ctx.add(TRACK, "residual", item, offset=item["offset"])
