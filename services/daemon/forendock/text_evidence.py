"""Case-local, byte-addressed text blocks. Never consult an application profile or follow a path in text."""
from __future__ import annotations

import codecs
import hashlib
import json
import re
import tempfile
from contextlib import contextmanager

from .protocol import Fault, encode
from .workspace import reader

BLOCK = 64 * 1024
BOMS = ((codecs.BOM_UTF32_BE, "utf-32-be"), (codecs.BOM_UTF32_LE, "utf-32-le"),
        (codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be"),
        (codecs.BOM_UTF8, "utf-8"))
BREAKS = re.compile(r"\r\n|\r|\n")
CONTROLS = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def encoding(head):
    for bom, name in BOMS:
        if head.startswith(bom):
            return name, len(bom)
    # Distinguish a likely text stream from a binary format. Damaged UTF-8 can still be indexed.
    if not head or len(CONTROLS.findall(head)) > max(1, len(head)//30):
        return None
    if head.isascii():
        return "utf-8", 0
    invalid = sum(0xdc80 <= ord(c) <= 0xdcff for c in head.decode("utf-8", "surrogateescape"))
    return ("utf-8", 0) if invalid <= max(2, len(head) // 12) else None


def decoded_blocks(stream, codec, check):
    """Yield half-open source ranges. Each decoded code point belongs to exactly one block."""
    decoder = codecs.getincrementaldecoder(codec)(errors="backslashreplace")
    sha = hashlib.sha256()
    carry = b""
    start = 0
    while True:
        check()
        part = stream.read(BLOCK)
        sha.update(part)
        data = carry + part
        text = decoder.decode(part, final=not part)
        carry = decoder.getstate()[0]
        raw = data[:len(data)-len(carry)]
        if raw:
            damaged = False
            try:
                raw.decode(codec)
            except UnicodeError:
                damaged = True
            yield start, raw, text, damaged
            start += len(raw)
        if not part:
            return sha.hexdigest()


@contextmanager
def staged_blocks(ctx):
    """Prepare without holding the case write lock, then publish in the same transaction as facts."""
    head = getattr(ctx, "head", None)
    # Topology-only formats keep the immutable source, without duplicating its
    # authentication material as searchable source_text entities.
    if (getattr(ctx, "metadata_only", False) or not head
            or ctx.node["kind"] not in ("unknown", "text", "xml", "json", "jsonl", "csv", "txt")):
        yield None
        return
    choice = encoding(head)
    if not choice:
        yield None
        return
    codec, bom = choice
    track = ctx.facts[0]["track"]
    with tempfile.SpooledTemporaryFile(max_size=256*1024, dir=ctx.ws.root) as spool:
        with reader(ctx.path) as f:
            count, invalid, line, cr = 0, 0, 1, False
            source = decoded_blocks(f, codec, ctx.check)
            while True:
                try:
                    start, raw, text, damaged = next(source)
                except StopIteration as done:
                    if done.value != ctx.node["sha256"]:
                        raise Fault("原文索引来源摘要已改变")
                    break
                count += 1
                invalid += int(damaged)
                data = {"encoding": codec, "end": start + len(raw), "block": count,
                        "sha256": hashlib.sha256(raw).hexdigest(), "text": text}
                if damaged:
                    data.update(partial=True, reason="存在无效编码，按字节转义显示，按原件区间核对")
                fact = {"track": track, "type": "source_text", "offset": start, "line": line, "data": data}
                spool.write(encode(fact) + b"\n")
                line += sum(1 for _ in BREAKS.finditer(text)) - int(cr and text.startswith("\n"))
                cr = text.endswith("\r")
        spool.seek(0)
        yield (spool, {"encoding": codec, "bom_bytes": bom, "blocks": count,
                       "damaged_blocks": invalid, "bytes": ctx.node["size"], "partial": bool(invalid)})


def insert_blocks(db, node, staged):
    if staged is None:
        return 0
    spool, info = staged
    uri = node["uri"]
    def rows():
        for line in spool:
            body = line[:-1]
            ident = hashlib.sha256(uri.encode()+body).hexdigest()[:20]
            yield ident, uri, json.loads(body)["track"], "source_text", body.decode()
    db.executemany("INSERT INTO entities VALUES(?,?,?,?,?)", rows())
    return info["blocks"]


def line_range(path, number):
    """Locate one physical line, ignoring no bytes other than its BOM and line terminator for comparison."""
    if type(number) is not int or number < 1:
        raise Fault("行号从 1 开始")
    with reader(path) as stream:
        head = stream.read(BLOCK)
        selected = encoding(head)
        if not selected:
            raise Fault("文件无可核对的文本行，请使用字节定位")
        codec, start = selected
        cr, lf = ("\r".encode(codec), "\n".encode(codec))
        width = len(lf)
        separators = re.compile(b"(?=(" + cr + lf + b"|" + cr + b"|" + lf + b"))")
        line, prefix, pos = 1, b"", 0
        stream.seek(0)
        end = None
        while end is None:
            part = stream.read(BLOCK)
            data = prefix + part
            size = len(data)
            if part and data.endswith(cr):
                size -= width
            for match in separators.finditer(data, 0, size):
                at = pos + match.start()
                if at < start or at % width:
                    continue
                if line == number:
                    end = at
                    break
                line += 1
                start = at + len(match[1])
            pos += size
            prefix = data[size:]
            if not part and end is None:
                if line != number or pos <= start:
                    raise Fault("行号超出文本实际范围")
                end = pos
        stream.seek(start)
        sha, remaining = hashlib.sha256(), end-start
        value = bytearray() if remaining <= 16*1024 else None
        while remaining:
            data = stream.read(min(BLOCK, remaining))
            if not data:
                raise Fault("文本行读取不完整")
            sha.update(data)
            remaining -= len(data)
            if value is not None:
                value.extend(data)
        text = None
        if value is not None:
            try:
                text = value.decode(codec)
            except UnicodeDecodeError:
                pass
        return {"line": number, "offset": start, "end": end, "encoding": codec,
                "bytes_sha256": sha.hexdigest()}, text
