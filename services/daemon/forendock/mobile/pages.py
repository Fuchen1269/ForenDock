"""Bounded, read-only SQLite page recovery. No residual establishes a deletion."""
from __future__ import annotations

import struct
from dataclasses import dataclass
from itertools import chain, islice

from ..native import sqlite_accel
from ..protocol import Fault, encode

MAX_PAGES = 2048
MAX_ROWS = 100
MAX_PAYLOAD = 1024 * 1024
MAX_COLUMNS = 32767  # signed SQLite column ordinal, below the byte budget
ENCODINGS = {1: "utf-8", 2: "utf-16le", 3: "utf-16be"}


def page_schema(connection, status=None):
    """Map ordinary rowid table roots to physical column order in a guarded snapshot."""
    from .history import MAX_SCHEMA_BYTES, _catalog
    ordinary, complete = _catalog(connection)
    tables = {}
    budget = MAX_SCHEMA_BYTES
    for name,info in ordinary.items():
        root = info.get("rootpage")
        if info["without_rowid"]:
            continue
        if not root or root<=1:
            complete = False
            continue
        quoted = '"' + name.replace('"', '""') + '"'
        # A virtual generated column (hidden=2) takes no space in the record.
        fields = list(islice(connection.execute(f"PRAGMA main.table_xinfo({quoted})"), MAX_COLUMNS + 1))
        if not 1 <= len(fields) <= MAX_COLUMNS:
            complete = False
            continue
        columns = [(field[1], field[2] or "") for field in fields if field[6] in (0, 3)]
        budget -= len(encode([name, columns]))
        if budget < 0:
            complete = False
            break
        tables[root] = name, columns
    if status is not None and not complete:
        status["schema_partial"] = True
    return tables


def varint(buf, offset):
    """SQLite uses seven bits per byte except that the ninth byte contributes eight."""
    if offset < 0:
        raise ValueError
    value = 0
    for i in range(9):
        if offset >= len(buf):
            raise ValueError
        byte = buf[offset]
        offset += 1
        if i == 8:
            return value * 256 + byte, offset
        value = value * 128 + (byte & 127)
        if byte < 128:
            return value, offset
    raise ValueError


def _number(buf, offset):
    value, end = varint(buf, offset)
    if end - offset > 1 and value < 1 << (7 * (end - offset - 1)):
        raise ValueError  # non-canonical encoding
    return value, end


def _decode(payload, encoding, budget=None):
    base, field = _number(payload, 0)
    if not 2 <= base <= min(len(payload), MAX_COLUMNS * 9 + 2):
        raise ValueError
    if budget:
        budget.carve -= base
    remaining = len(payload) - base
    serials, lengths = [], []
    while field < base:
        code, field = _number(payload, field)
        if field > base or code in (10, 11) or len(serials) == MAX_COLUMNS:
            raise ValueError
        length = (0, 1, 2, 3, 4, 6, 8, 8, 0, 0)[code] if code < 10 else (code - 12) // 2
        remaining -= length
        if remaining < 0:
            raise ValueError
        serials.append(code)
        lengths.append(length)
    if not serials or remaining:
        raise ValueError
    if budget:
        budget.carve -= len(payload) - base
    values = []
    for code, length in zip(serials, lengths, strict=True):
        data = payload[base:base + length]
        base += length
        if code == 0:
            value = None
        elif code <= 6:
            value = int.from_bytes(data, "big", signed=True)
        elif code == 7:
            value = repr(struct.unpack(">d", data)[0])
        elif code <= 9:
            value = code - 8
        elif code % 2:
            value = bytes(data).decode(encoding)
        else:
            value = {"blob_bytes": length, "hex": data.hex()}
        values.append(value)
    return values, serials


def _prefix(page, pos):
    size, start = _number(page, pos)
    rowid, start = _number(page, start)
    if size < 2:
        raise ValueError
    return size, rowid - 2**64 if rowid >= 2**63 else rowid, start


def record(page, at, encoding):
    """Decode a contiguous table-leaf cell, retaining the original public API."""
    size, rowid, start = _prefix(page, at)
    if size > MAX_PAYLOAD or start + size > len(page):
        raise ValueError
    values, _ = _decode(page[start:start + size], encoding)
    return rowid, values


def _local(size, usable):
    # Table leaf cells reserve 4 bytes for a pointer when payload spills.
    if size <= usable - 35:
        return size
    minimum = (usable - 12) * 32 // 255 - 23
    local = minimum + (size - minimum) % (usable - 4)
    return local if local <= usable - 35 else minimum


def _location(num, file_offset, pos, end, region):
    return {"page": num, "page_offset": pos, "offset": file_offset + pos,
            "byte_range": [file_offset + pos, file_offset + end], "region": region}


def _compatible(serial, declared):
    declared = declared.upper()
    if not serial or not declared:
        return True
    if "INT" in declared:
        return serial <= 9
    if any(name in declared for name in ("CHAR", "CLOB", "TEXT")):
        return serial >= 13 and serial % 2 == 1
    if "BLOB" in declared or declared == "ANY":
        return True
    return serial <= 9


def _cell(page, num, file_offset, pos, limit, region, encoding, usable, schema, overflow, budget=None):
    size, rowid, start = _prefix(page, pos)
    local = _local(size, usable)
    end = start + local + (4 if local < size else 0)
    if end > limit or size > MAX_PAYLOAD:
        raise ValueError
    item = _location(num, file_offset, pos, end, region)
    ranges = [item["byte_range"]]
    chain = []
    payload = memoryview(page)[start:start + local]
    if local < size:
        if overflow is None:
            raise ValueError
        payload = bytearray(payload)
        nxt, = struct.unpack_from(">I", page, end - 4)
        seen = {num}
        while len(payload) < size:
            if not nxt or nxt in seen or len(chain) >= MAX_PAGES:
                raise ValueError
            block = overflow(nxt)
            if len(block) != len(page):
                raise ValueError
            chain.append(nxt)
            seen.add(nxt)
            length = min(size - len(payload), usable - 4)
            begin = (nxt - 1) * len(page) + 4
            ranges.append([begin, begin + length])
            payload.extend(block[4:4 + length])
            nxt, = struct.unpack_from(">I", block)
        if nxt:
            raise ValueError
    values, serials = _decode(payload, encoding, budget)
    if region == "freeblock":
        # No cell pointer survives here. Require a self-contained, readable text field.
        if not any(code >= 13 and code % 2 and len(value.strip()) >= 3 and
                   all(c.isprintable() or c in "\r\n\t" for c in value)
                   for code, value in zip(serials, values, strict=True)):
            raise ValueError
        item.update(tier="live_freeblock_record", confidence="freeblock_record_candidate")
    else:
        item.update(tier="freelist_record", confidence="record_candidate")
    matches = [(name, columns) for name, columns in schema.values()
               if len(columns) == len(serials) and
               all(_compatible(code, kind) for code, (_, kind) in zip(serials, columns, strict=True))]
    if len(matches) == 1:
        item.update(table_candidate=matches[0][0], columns=[col for col, _ in matches[0][1]])
    item.update(rowid=str(rowid), values=values, serial_types=serials, byte_ranges=ranges,
                overflow_pages=chain, schema_matches=[name for name, _ in matches], verified_commit=False)
    return item


def _runs_python(raw, codec, shift):
    """Split on undecodable bytes and controls, preserving byte positions through Unicode."""
    utf8 = codec == "utf-8"
    if utf8:
        text = raw.decode(codec, "surrogateescape")
    else:
        text = raw[shift:shift + ((len(raw) - shift) & ~1)].decode(codec, "surrogatepass")
    offset = start = shift
    first = 0
    for i, c in enumerate(text):
        if utf8:
            width = 1 if c.isascii() else len(c.encode(codec, "surrogateescape"))
        else:
            width = 4 if ord(c) > 65535 else 2
        if c.isprintable() or c in "\r\n\t":
            offset += width
            continue
        if i - first >= 4 and len((value := text[first:i]).strip()) >= 4:
            yield start, offset, value
        offset += width
        start, first = offset, i + 1
    if len(text) - first >= 4 and len((value := text[first:]).strip()) >= 4:
        yield start, offset, value


def _runs(raw, codec, shift, *, backend=None):
    """Refine complete UTF ranges with this interpreter's Unicode tables."""
    ranges = sqlite_accel.printable_runs(raw, codec, shift, backend=backend)
    if ranges is None:
        yield from _runs_python(raw, codec, shift)
        return
    for start, end in ranges:
        chunk = raw[start:end]
        value = chunk.decode(codec)
        if value.isprintable():
            if len(value.strip()) >= 4:
                yield start, end, value
        else:
            # The native prefilter retains uncertain Unicode categories and
            # whitespace. Split them using exactly the reference predicates.
            for a, b, text in _runs_python(chunk, codec, 0):
                yield start + a, start + b, text


def _coherent_fallback(value):
    """Speculative UTF-16 runs on a non-matching DB encoding must look like real text, not binary headers."""
    scripts = set()
    usable = 0
    for c in value:
        o = ord(c)
        if c.isascii() and (c.isprintable() or c in "\r\n\t"):
            usable += 1
            if c.isalpha():
                scripts.add("latin")
        elif 0x4e00 <= o <= 0x9fff or 0x3000 <= o <= 0x303f or 0xff00 <= o <= 0xffef:
            usable += 1
            scripts.add("cjk")
        elif o > 0xffff:
            usable += 1
        elif c in " \t\r\n":
            usable += 1
    return usable == len(value) and len(scripts) <= 2 and (len(value.strip()) >= 6 or "cjk" in scripts)


def _fragments(page, num, file_offset, a, b, region, encoding, *, backend=None):
    raw = page[a:b]
    if len(raw) < 4:
        return
    # Leave one zero byte on either side for UTF-16 code units.
    trimmed = raw.lstrip(b"\0")
    if not trimmed:
        return
    b = min(b, a + len(raw.rstrip(b"\0")) + 1)
    a += max(0, len(raw) - len(trimmed) - 1)
    raw = page[a:b]
    preferred = "utf-8" if encoding == "utf8" else encoding
    covered = []
    for codec in dict.fromkeys((preferred, *ENCODINGS.values())):
        for shift in ((0,) if codec == "utf-8" else (0, 1)):
            for start, end, value in _runs(raw, codec, shift, backend=backend):
                if codec != preferred:
                    if any(start < ce and cs < end for cs, ce in covered):
                        continue
                    data = raw[start:end]
                    if (codec != "utf-8" and data.isascii() and data.decode("ascii").isprintable()
                            and not all("\u3400" <= c <= "\u9fff" for c in value)):
                        continue
                    if codec != "utf-8" and not _coherent_fallback(value):
                        continue
                else:
                    if end - start >= 8 or not raw[start:end].isascii():
                        covered.append((start, end))
                yield dict(_location(num, file_offset, a + start, a + end, region),
                           text=value, encoding=codec, tier="unallocated_fragment", confidence="fragment_only")


@dataclass
class _Budget:
    # In addition to limits on pages read and rows emitted, bound speculative parsing.
    carve: int = 4 * 1024**2
    fragments: int = 16 * 1024**2
    partial: bool = False


def _live_ranges(page, usable, free, start, pointers):
    used, blocks = [], []
    for pos in pointers:
        if not start <= pos < usable:
            raise ValueError
        size, _, body = _prefix(page, pos)
        local = _local(size, usable)
        end = body + local + (4 if local < size else 0)
        if end > usable:
            raise ValueError
        used.append((pos, end))
    while free:
        if not start <= free <= usable - 4:
            raise ValueError
        nxt, size = struct.unpack_from(">HH", page, free)
        end = free + size
        if size < 4 or end > usable or (nxt and nxt <= end):
            raise ValueError
        used.append((free, end))
        blocks.append((free + 4, end))
        free = nxt
    used.sort()
    if any(right > following for (_, right), (following, _) in zip(used, used[1:])):
        raise ValueError
    return blocks


def leaf_candidates(page, num, file_offset, origin, encoding="utf8", *, schema=None,
                    reserved=0, overflow=None, budget=None, backend=None):
    """Interpret intact pointed cells in free/WAL pages and only unused bytes in live leaves."""
    schema = schema or {}
    budget = budget or _Budget()
    hdr = 100 if num == 1 else 0
    usable = len(page) - reserved
    if not 1 <= num <= 0xfffffffe or not hdr + 8 <= usable <= len(page) <= 65536 or page[hdr] != 13:
        return
    free, count, start = struct.unpack_from(">HHH", page, hdr + 1)
    start = start or 65536
    end = hdr + 8 + 2 * count
    if not end <= start <= usable - 4 * count or page[hdr + 7] > 60:
        budget.partial = True
        return
    pointers = struct.unpack_from(f">{count}H", page, hdr + 8)
    if origin in ("freelist", "wal_frame"):
        # Bound each local cell by the next physical cell, regardless of rowid order.
        ordered = sorted(set(pointers))
        limits = dict(zip(ordered, ordered[1:] + [usable]))
        for pos in pointers:
            limit = limits.pop(pos, None)
            if pos < start or limit is None:
                budget.partial = True
                continue
            try:
                yield _cell(page, num, file_offset, pos, limit, origin, encoding, usable, schema, overflow)
            except Fault:
                raise
            except ValueError:
                budget.partial = True
        return

    try:
        blocks = _live_ranges(page, usable, free, start, pointers)
    except ValueError:
        budget.partial = True
        return
    gaps = [(end, start, "unallocated")]
    native_page = None
    if blocks and usable >= 480 and budget.carve >= 8 and sqlite_accel.enabled(backend):
        native_page = sqlite_accel.pin_page(page)
    for a, b in blocks:
        # SQLite overwrites four bytes with the freeblock header. Never invent those
        # bytes. A merged block may still contain one or more whole, prefixed cells.
        pos = first = a
        offsets = None
        if native_page is not None and b - a >= 4 and budget.carve >= 8:
            probe = sqlite_accel.probe_freeblock(native_page, a, b, usable, encoding, backend=backend)
            # Near exhaustion the original loop must stop at exactly the same
            # byte, even if a failed _decode spent the last of the budget.
            if probe is not None and probe[1][-1] <= budget.carve:
                hits, costs = probe
                offsets = iter(hits)
        while pos <= b - 4:
            if offsets is not None:
                candidate = next(offsets, b)
                if candidate < pos:
                    continue  # inside a cell already accepted by _cell
                # Charge rejected positions only. _cell spends its own budget.
                budget.carve -= costs[candidate - first] - costs[pos - first]
                pos = candidate
                if pos == b:
                    break
            elif page[pos] < 2:
                pos += 1
                continue
            budget.carve -= 8
            if budget.carve < 0:
                budget.partial = True
                break
            try:
                row = _cell(page, num, file_offset, pos, b, "freeblock", encoding, usable, schema, None, budget)
            except ValueError:
                pos += 1
                continue
            yield row
            gaps.append((a, pos, "freeblock"))
            a = pos = row["byte_range"][1] - file_offset
        gaps.append((a, b, "freeblock"))
    for a, b, region in gaps:
        budget.fragments -= b - a
        if budget.fragments < 0:
            budget.partial = True
            break
        yield from _fragments(page, num, file_offset, a, b, region, encoding, backend=backend)


def _children(page, usable):
    """Table interior pages contain a rightmost page and a child at every cell."""
    count, start = struct.unpack_from(">HH", page, 3)
    start = start or 65536
    if not 12 + 2 * count <= start <= usable:
        return
    yield int.from_bytes(page[8:12], "big")
    for pos in struct.unpack_from(f">{count}H", page, 12):
        if start <= pos <= usable - 5:
            yield int.from_bytes(page[pos:pos + 4], "big")


def residuals(stream, size, *, max_pages=MAX_PAGES, max_rows=MAX_ROWS, schema=None, check=lambda: None,
              backend=None):
    """Scan an already opened main database. Only listed freelist leaves can supply overflow."""
    if (type(max_pages) is not int or not 1 <= max_pages <= MAX_PAGES or
            type(max_rows) is not int or not 1 <= max_rows <= 5000):
        raise Fault("SQLite 残留扫描预算无效")
    stream.seek(0)
    head = stream.read(100)
    if len(head) != 100 or not head.startswith(b"SQLite format 3\0"):
        raise Fault("SQLite 页头损坏")
    width = int.from_bytes(head[16:18], "big")
    width = 65536 if width == 1 else width
    reserved = head[20]
    usable = width - reserved
    if not 512 <= width <= 65536 or width & (width - 1) or usable < 480 or size < width:
        raise Fault("SQLite 页大小无效")
    total = size // width
    trunk, count = struct.unpack_from(">II", head, 32)
    encoding = ENCODINGS.get(int.from_bytes(head[56:60], "big"), "utf-8")
    schema = schema or {}
    budget = _Budget(partial=bool(size % width))
    inspected = set()
    reads = 0

    def get(num):
        nonlocal reads
        check()
        if (not 1 <= num <= total or reads >= max_pages * 2 or
                (num not in inspected and len(inspected) >= max_pages)):
            budget.partial = True
            return b""
        inspected.add(num)
        reads += 1
        stream.seek((num - 1) * width)
        page = stream.read(width)
        if len(page) != width:
            budget.partial = True
            return b""
        return page

    listed, leaves = set(), []
    while trunk:
        if not 1 < trunk <= total or trunk in listed or trunk in schema or len(listed) >= min(max_pages, count):
            budget.partial = True
            break
        listed.add(trunk)
        block = get(trunk)
        if not block:
            break
        trunk, n = struct.unpack_from(">II", block)
        if n > (usable - 8) // 4 or n + len(listed) > count:
            budget.partial = True
            break
        for num in struct.unpack_from(f">{n}I", block, 8):
            if len(listed) >= max_pages:
                budget.partial = True
                break
            if not 1 < num <= total or num in listed or num == trunk or num in schema:
                budget.partial = True
                continue
            listed.add(num)
            leaves.append(num)
    if len(listed) != count:
        budget.partial = True
    free_leaves = set(leaves)

    def overflow(num):
        return get(num) if num in free_leaves else b""

    # Traverse known table roots before examining the remaining physical pages.
    # A free page has lost its owner and a matching layout is only a suggestion.
    owners = {root: root for root in schema if 1 < root <= total}
    pending = list(owners)

    def live_pages():
        for num in pending:
            yield num
        for num in range(1, min(total, max_pages) + 1):
            if num not in listed and num not in owners:
                yield num

    rows = []
    remaining = 8 * 1024**2
    for num in chain(leaves, live_pages()):
        page = get(num)
        if not page:
            break
        owner = owners.get(num)
        if owner and page[0] == 5:
            for child in _children(page, usable):
                if len(owners) >= max_pages:
                    budget.partial = True
                    break
                if 1 < child <= total and child not in owners and child not in listed:
                    owners[child] = owner
                    pending.append(child)
            continue
        origin = "freelist" if num in free_leaves else "live"
        for item in leaf_candidates(page, num, (num - 1) * width, origin, encoding,
                                    schema={owner: schema[owner]} if owner else schema,
                                    reserved=reserved, overflow=overflow, budget=budget, backend=backend):
            remaining -= len(encode(item))
            if remaining < 0:
                break
            rows.append(item)
            if len(rows) >= max_rows:
                break
        if remaining < 0 or len(rows) >= max_rows:
            budget.partial = True
            break
    return {"page_size": width, "pages": total, "free_pages": count, "inspected": len(inspected),
            "partial": budget.partial or len(inspected) < total, "candidates": rows}
