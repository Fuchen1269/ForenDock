"""Bounded Jet Blue B+ trees and file-local SRUM projections. No log replay or page repair."""
from __future__ import annotations

import math
import re
import struct
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..protocol import Fault, encode
from .hive import filetime_utc

MAGIC = b"\xef\xcd\xab\x89"
SIZES = (4096, 8192, 16384, 32768)
MAX_PAGES, MAX_BYTES, MAX_DEPTH, MAX_BRANCHES = 4096, 64 << 20, 16, 16384
MAX_CATALOG, MAX_COLUMNS, MAX_MAP, MAX_ROWS = 8192, 128, 3072, 2400
MAX_CHUNKS, MAX_LV, MAX_LV_BYTES, MAX_OUTPUT = 8192, 64 << 10, 8 << 20, 16 << 20
ID_MAP = "SruDbIdMapTable"
NETWORK = "{973F5D5C-1D90-4944-BE8E-24B94231A174}"
RESOURCE = "{D10CA2FE-6FCF-4F6D-848E-B2E99266FA89}"
TARGETS = {name.casefold(): name for name in (ID_MAP, NETWORK, RESOURCE)}
INTS = {1: "B", 2: "B", 3: "h", 4: "i", 5: "q", 14: "I", 15: "q", 17: "H", 18: "Q"}
WIDTHS = {k: struct.calcsize("<"+v) for k, v in INTS.items()} | {6: 4, 7: 8, 8: 8, 16: 16}


class Damaged(ValueError):
    """An invalid on-disk structure. Never swallow cancellation, I/O or identity errors."""


def _u16(buf, at):
    return struct.unpack_from("<H", buf, at)[0]


def _u32(buf, at):
    return struct.unpack_from("<I", buf, at)[0]


def _legacy(block):
    value = int.from_bytes(block, "little") & ~0xffffffff
    width = len(block)*8
    while width > 32:
        width //= 2
        value = (value & ((1 << width)-1)) ^ (value >> width)
    return value ^ 0x89abcdef


def _checksum(block, pgno, header):
    # XOR the bit addresses of all set bits. Complementary parity occupies the
    # high word of the HSIAO code. Folding also yields the 32-bit row XOR.
    data = int.from_bytes(block, "little")
    if header:
        data &= ~0xffffffffffffffff
    width = len(block)*8
    complement = width-1 if data.bit_count() & 1 else 0
    parity = 0
    while width > 1:
        if width == 32:
            checksum = data ^ pgno
        width //= 2
        high = data >> width
        if high.bit_count() & 1:
            parity |= width
        data = (data & ((1 << width)-1)) ^ high
    return ((parity ^ complement) << 48) | (parity << 32) | checksum


class Reader:
    def __init__(self, stream, size, check):
        self.stream, self.size, self.check = stream, size, check
        self.seen, self.branches, self.rows, self.used = set(), 0, [], 0
        self.issues, self.counts, self.tables = [], Counter(), []
        check()
        stream.seek(0)
        head = stream.read(min(240, size))
        if len(head) != 240 or head[4:8] != MAGIC:
            raise Fault("ESE 文件头截断或魔数不符")
        self.page_size = cb = _u32(head, 0xec)
        if cb not in SIZES:
            raise Fault(f"ESE cbPageSize 无效 {cb}")
        self.large = cb > 8192
        self.last = size//cb-2  # pgno 1 follows the primary and shadow database headers.
        self.state, self.revision = _u32(head, 52), _u32(head, 232)
        self.summary = dict(page_size=cb, version=_u32(head, 8), revision=self.revision,
                            db_state=self.state, dirty_shutdown=self.state == 2, log_replayed=False,
                            catalog_root=4, catalog_fdp=2, tables=self.tables, issues=self.issues)
        if self.state != 3:
            self.issue("dirty_shutdown" if self.state == 2 else "unclean_state", 52)
        if size % cb or self.last < 4:
            self.issue("truncated_file", size//cb*cb)
        stream.seek(0)
        primary = stream.read(min(size, cb))
        if len(primary) != cb or _legacy(primary) != _u32(head, 0):
            self.issue("header_checksum", 0)

    def issue(self, reason, offset, **context):
        self.counts[reason] += 1
        if len(self.issues) < 64:
            self.issues.append(dict(reason=reason, offset=offset, **context))

    def publish(self, kind, body, offset):
        cost = len(encode(body))
        if self.used+cost > MAX_OUTPUT:
            self.issue("output_budget", offset)
            return False
        self.rows.append((kind, body, offset))
        self.used += cost
        return True

    def page(self, pgno, owner, lv, root):
        cb = self.page_size
        self.stream.seek((pgno+1)*cb)
        page = self.stream.read(cb)
        if len(page) != cb:
            raise Damaged("truncated_page")
        fdp, free, pending, high, state, flags = struct.unpack_from("<IHHHHI", page, 24)
        if fdp != owner or not owner:
            raise Damaged("foreign_fdp")
        if flags & 0x60 or bool(flags & 0x80) != lv or bool(flags & 1) != root:
            raise Damaged("wrong_page_tree")
        if flags & 0x60000:
            raise Damaged("preinitialized_or_deleted_tree")
        if self.large and _u32(page, 64) != pgno:
            raise Damaged("page_number")
        if flags & 0x2000:
            block = cb//4 if self.large else cb
            for start in range(0, cb, block):
                pos = 32+8*(start//block) if start else 0
                if struct.unpack_from("<Q", page, pos)[0] != _checksum(page[start:start+block], pgno, not start):
                    raise Damaged("page_checksum")
        elif _u32(page, 0) or _u32(page, 4):
            if _u32(page, 4) != pgno or _u32(page, 0) != _legacy(page):
                raise Damaged("legacy_checksum")
        else:
            self.issue("missing_checksum", (pgno+1)*cb)
        if flags & 0x4000:
            # Scrubbing free space does not invalidate the live tags on a used page.
            self.summary["scrubbed_pages"] = self.summary.get("scrubbed_pages", 0)+1
        count, reserved = state & 0xfff, (state >> 12) or 1
        header, mask = (80, 0x7fff) if self.large else (40, 0x1fff)
        available = cb-header-count*4
        if count < reserved or high > available or free > available or pending > free:
            raise Damaged("page_bounds")
        if pending:
            self.issue("uncommitted_page", (pgno+1)*cb)
        if flags & 8:
            if count > reserved:
                raise Damaged("empty_page_with_records")
            return True, b"", []
        tags, occupied = [], []
        for i in range(count):
            length, raw = struct.unpack_from("<HH", page, cb-4*(i+1))
            length &= mask
            start = raw & mask
            if length and start+length > high:
                raise Damaged("tag_bounds")
            if length:
                occupied.append((start, start+length))
            at = header+start
            data = page[at:at+length]
            bits = (_u16(data, 0) >> 13 if length >= 2 else 0) if self.large else raw >> 13
            tags.append((bits, data, (pgno+1)*cb+at))
        occupied.sort()
        if any(prev[1] > cur[0] for prev, cur in zip(occupied, occupied[1:])):
            raise Damaged("tag_overlap")
        return bool(flags & 2), b"" if root else tags[0][1], tags[reserved:]

    def walk(self, root, owner, limit, *, lv=False):
        stack, emitted = [(root, 0)], 0
        while stack:
            self.check()
            pgno, depth = stack.pop()
            offset = (pgno+1)*self.page_size
            if depth > MAX_DEPTH:
                self.issue("depth_budget", offset, page=pgno)
                continue
            if pgno < 1 or pgno > self.last:
                self.issue("page_bounds", offset, page=pgno)
                continue
            identity = (owner, lv, pgno)
            if identity in self.seen:
                self.issue("page_cycle_or_reuse", offset, page=pgno)
                continue
            if len(self.seen) >= min(MAX_PAGES, MAX_BYTES//self.page_size):
                self.issue("page_budget", offset, page=pgno)
                return
            self.seen.add(identity)
            try:
                leaf, common, tags = self.page(pgno, owner, lv, depth == 0)
            except Damaged as exc:
                self.issue(str(exc), offset, page=pgno)
                continue
            children = []
            for index, (flags, data, at) in enumerate(tags):
                if not index % 128:
                    self.check()
                if flags & 2:  # Defunct entries cannot establish a live identifier or usage record.
                    continue
                prefix = 2 if flags & 4 else 0
                if len(data) < prefix+2:
                    self.issue("truncated_node", at)
                    continue
                shared = _u16(data, 0) & 0x1fff if prefix else 0
                start = prefix+2
                end = start+(_u16(data, prefix) & 0x1fff)
                if end > len(data) or shared > len(common):
                    self.issue("key_bounds", at)
                    continue
                if not leaf:
                    if len(data)-end != 4:
                        self.issue("branch_size", at)
                        continue
                    if self.branches >= MAX_BRANCHES:
                        self.issue("branch_budget", at)
                        return
                    self.branches += 1
                    children.append((_u32(data, end), depth+1))
                else:
                    if emitted >= limit:
                        self.issue("row_budget", at, owner=owner, limit=limit)
                        return
                    emitted += 1
                    key = common[:shared]+data[start:end] if lv else b""
                    yield key, data[end:], at+end
            if not leaf and not children:
                self.issue("empty_branch", offset)
            stack.extend(reversed(children))

    def result(self):
        self.summary.update(pages_read=len(self.seen), records=dict(Counter(k for k, _, _ in self.rows)),
                            partial=bool(self.counts), issue_counts=dict(self.counts))
        return self.summary, self.rows


class Record:
    def __init__(self, data):
        if len(data) < 4:
            raise Damaged("record_header")
        self.data = data
        self.last, var, end = struct.unpack_from("<BBH", data)
        self.bitmap = end-(self.last+7)//8
        start = end+2*(var-127)
        if self.last > 127 or var < 127 or self.bitmap < 4 or start > len(data):
            raise Damaged("record_layout")
        self.variable = {}
        for fid in range(128, var+1):
            word = _u16(data, end+2*(fid-128))
            nxt = end+2*(var-127)+(word & 0x7fff)
            if nxt < start or nxt > len(data) or (word & 0x8000 and nxt != start):
                raise Damaged("variable_bounds")
            if not word & 0x8000:
                self.variable[fid] = data[start:nxt]
            start = nxt
        self.tagged = data[start:]

    def fixed(self, fid, at, size):
        if fid > self.last or self.data[self.bitmap+(fid-1)//8] & (1 << ((fid-1) % 8)):
            return None
        if at < 4 or at+size > self.bitmap:
            raise Damaged("fixed_bounds")
        return self.data[at:at+size]

    def tags(self, reader, at, values):
        buf = self.tagged
        if not buf:
            return {}
        if len(buf) < 4:
            raise Damaged("tagged_header")
        mask = 0x7fff if reader.large else 0x1fff
        first = _u16(buf, 2) & mask
        if not first or first % 4 or first > min(len(buf), MAX_COLUMNS*4):
            raise Damaged("tagged_directory")
        results = {}
        for index in range(0, first, 4):
            fid, word = struct.unpack_from("<HH", buf, index)
            start = word & mask
            end = _u16(buf, index+6) & mask if index+4 < first else len(buf)
            if fid < 256 or fid in results or not first <= start <= end <= len(buf):
                raise Damaged("tagged_bounds")
            results[fid] = None
            if word & 0x8000:
                reader.issue("template_column", at, fid=fid)
                continue
            if not reader.large and word & 0x2000:
                continue
            flags = 0
            if reader.large or word & 0x4000:
                if start == end:
                    raise Damaged("tagged_flags")
                flags = buf[start]
                start += 1
            if flags & 0x20:
                continue
            if flags & 2:
                reader.issue("compressed_tag", at, fid=fid)
                continue
            if flags & ~5:
                reader.issue("unsupported_tag", at, fid=fid, flags=flags)
                continue
            value = buf[start:end]
            if flags & 4:
                if len(value) not in (4, 8) or value[::-1] not in values:
                    reader.issue("missing_long_value", at, fid=fid)
                    continue
                value = values[value[::-1]]
            results[fid] = value
        return results


@dataclass(frozen=True)
class Column:
    fid: int
    name: str
    typ: int
    size: int
    offset: int

    def extract(self, record, tagged):
        if self.fid < 128:
            return record.fixed(self.fid, self.offset, self.size)
        if self.fid < 256:
            return record.variable.get(self.fid)
        return tagged.get(self.fid)

    def describe(self):
        return dict(fid=self.fid, name=self.name, coltyp=self.typ, size=self.size, offset=self.offset,
                    storage="fixed" if self.fid < 128 else "variable" if self.fid < 256 else "tagged")


def _catalog(reader):
    definitions, columns, long_values = [], {}, {}
    for _, data, at in reader.walk(4, 2, MAX_CATALOG):
        try:
            row = Record(data)
            if row.last < 4 or row.bitmap < 18 or data[row.bitmap] & 15:
                raise Damaged("catalog_fixed")
            owner, kind, ident, value = struct.unpack_from("<IHII", data, 4)
            if kind not in (1, 2, 4):
                continue
            if kind == 4:
                long_values.setdefault(owner, []).append((value, ident))
                continue
            raw = row.variable.get(128, b"")
            if not 1 <= len(raw) <= 255:
                raise Damaged("catalog_name")
            name = raw.decode("cp1252", "replace").rstrip("\0")
            if kind == 1:
                if target := TARGETS.get(name.casefold()):
                    if owner != ident or not owner:
                        raise Damaged("catalog_owner")
                    definitions.append((target, name, owner, value, at))
            else:
                length = int.from_bytes(row.fixed(5, 18, 4) or b"", "little")
                offset = int.from_bytes(row.fixed(9, 31, 2) or b"", "little")
                columns.setdefault(owner, []).append(Column(ident, name, value, length, offset))
        except Damaged as exc:
            reader.issue(str(exc), at)
    occurrences = Counter(t for t, *_ in definitions)
    owners = Counter(entry[2] for entry in definitions)
    found = {}
    for target, name, owner, root, at in definitions:
        if occurrences[target] > 1 or owners[owner] > 1:
            reader.issue("ambiguous_table", at, table=name)
            continue
        source = columns.get(owner, ())
        if not 1 <= len(source) <= MAX_COLUMNS:
            reader.issue("column_count", at, table=name)
            continue
        layout, used = {}, set()
        previous_end, previous_fid = 4, 0
        for col in sorted(source, key=lambda c: c.fid):
            key = col.name.casefold()
            if not 0 < col.fid <= 65535 or col.fid in used or key in layout:
                break
            if col.fid < 128:
                width = WIDTHS.get(col.typ, col.size)
                start = col.offset or (previous_end if previous_fid+1 == col.fid else 0)
                if (not width or col.size not in (0, width) or start < previous_end
                        or start+width > reader.page_size):
                    break
                col = Column(col.fid, col.name, col.typ, width, start)
                previous_end, previous_fid = start+width, col.fid
            layout[key] = col
            used.add(col.fid)
        if len(layout) != len(source):
            reader.issue("column_layout", at, table=name)
            continue
        lv = long_values.get(owner, ())
        if len(lv) > 1:
            reader.issue("ambiguous_long_value_tree", at)
        info = dict(name=name, owner=owner, root=root, offset=at, columns=[c.describe() for c in layout.values()],
                    long_value_root=lv[0][0] if len(lv) == 1 else None)
        found[target] = (info, layout, lv[0] if len(lv) == 1 else None)
        reader.tables.append(info)
    return found


def _long_values(reader, tree):
    if not tree:
        return {}
    lengths, segments, rejected, result = {}, {}, set(), {}
    used = 0
    for key, data, at in reader.walk(*tree, MAX_CHUNKS, lv=True):
        # LID64 uses the top bit to disambiguate its root from a LID32 chunk.
        n = 8 if key and key[0] & 0x80 else 4
        lid = key[:n]
        if len(key) == n:
            if lid in lengths or len(data) != 8 or not _u32(data, 0) or _u32(data, 4) > MAX_LV:
                rejected.add(lid)
                reader.issue("long_value_header", at)
            else:
                lengths[lid] = _u32(data, 4), at
        elif len(key) == n+4:
            offset = int.from_bytes(key[n:], "big")
            group = segments.setdefault(lid, {})
            used += len(data)
            if used > MAX_LV_BYTES:
                reader.issue("long_value_budget", at)
                return {}
            if offset+len(data) > MAX_LV or offset in group or not data:
                rejected.add(lid)
                reader.issue("long_value_chunk", at)
            else:
                group[offset] = data
        else:
            reader.issue("long_value_key", at)
    for lid, (length, at) in lengths.items():
        if lid in rejected:
            continue
        value = bytearray()
        for offset, piece in sorted(segments.get(lid, {}).items()):
            if offset != len(value) or offset+len(piece) > length:
                break
            value.extend(piece)
        else:
            if len(value) == length:
                result[lid] = bytes(value)
                continue
        reader.issue("incomplete_or_compressed_long_value", at)
    return result


def _records(reader, definition, limit):
    info, layout, tree = definition
    values = _long_values(reader, tree)
    info.update(long_values=len(values), rows_read=0)
    for _, raw, at in reader.walk(info["root"], info["owner"], limit):
        try:
            row = Record(raw)
            tags = row.tags(reader, at, values)
            fields = {k: col.extract(row, tags) for k, col in layout.items()}
        except Damaged as exc:
            reader.issue(str(exc), at)
            continue
        info["rows_read"] += 1
        yield fields, at


def _integer(reader, columns, fields, at, name):
    raw = fields.get(name)
    if raw is None:
        return None
    col = columns[name]
    if col.typ not in INTS or len(raw) != WIDTHS[col.typ]:
        reader.issue("integer_type", at, fid=col.fid)
        return None
    return struct.unpack("<"+INTS[col.typ], raw)[0]


def _sid(blob):
    if 12 <= len(blob) <= 68 and blob[0] == 1 and 1 <= blob[1] <= 15 and len(blob) == 8+4*blob[1]:
        authority = int.from_bytes(blob[2:8], "big")
        return f"S-1-{authority}"+"".join(f"-{n}" for n, in struct.iter_unpack("<I", blob[8:]))
    if len(blob) > 400:
        return None
    try:
        text = blob.decode("utf-16le" if blob[1:2] == b"\0" else "ascii").rstrip("\0")
    except UnicodeError:
        return None
    if re.fullmatch(r"S-1-[0-9]{1,15}(?:-[0-9]{1,10}){1,15}", text):
        authority, *items = map(int, text.split("-")[2:])
        if authority < 1 << 48 and all(n < 1 << 32 for n in items):
            return text
    return None


def _identity(reader, definition):
    info, columns, _ = definition
    mapping = {}
    for fields, at in _records(reader, definition, MAX_MAP):
        index = _integer(reader, columns, fields, at, "idindex")
        typ = _integer(reader, columns, fields, at, "idtype")
        blob = fields.get("idblob")
        path = sid = None
        if blob:
            if typ in (0, 1, 2):
                try:
                    text = blob.decode("utf-16le").rstrip("\0")
                    if text and "\0" not in text:
                        path = text
                except UnicodeError:
                    pass
            elif typ is not None:
                sid = _sid(blob)
            if not (path or sid):
                reader.issue("id_blob_encoding", at)
        entry = dict(table=info["name"], id_index=index, id_type=typ, app_path=path, user_sid=sid,
                     id_blob_hex=blob.hex() if blob is not None else None)
        if not reader.publish("srum_id_map", entry, at):
            return {}  # A later row may duplicate an earlier identifier.
        if index is None or typ is None:
            reader.issue("id_columns", at)
        elif index in mapping:
            reader.issue("duplicate_id", at, id_index=index)
            mapping[index] = None
        else:
            mapping[index] = (entry, at)
    return mapping


def _join(row, mapping, role, field):
    ident = row[role+"_id"]
    row[field] = None
    if ident not in mapping:
        status = "missing"
    elif (match := mapping[ident]) is None:
        status = "ambiguous"
    else:
        entry, offset = match
        row[role+"_id_type"] = entry["id_type"]
        row[role+"_map_offset"] = offset
        row[field] = entry[field]
        status = "matched" if entry[field] else "unresolved"
    row[role+"_mapping"] = status


def _timestamp(raw, coltyp):
    if not raw or len(raw) != 8:
        return None, None
    ticks = int.from_bytes(raw, "little")
    if coltyp in (7, 8):
        days = struct.unpack("<d", raw)[0]
        if math.isfinite(days) and -657435 < days < 2958466 and abs(days) >= 1e-9:
            # OLE DATE uses the absolute fractional part even before its origin.
            # Keep the exact binary64 rational until the final nanosecond rounding.
            num, den = days.as_integer_ratio()
            whole, rest = divmod(abs(num), den)
            seconds, ns = divmod((rest*86400*10**9+den//2)//den, 10**9)
            try:
                date = datetime(1899, 12, 30)+timedelta(days=-whole if num < 0 else whole, seconds=seconds)
            except OverflowError:
                return None, None
            return date.isoformat()+f".{ns:09d}Z", "ole_date_utc"
    # A FILETIME stored in a JET DateTime slot looks like a vanishingly small double.
    if coltyp in (5, 8, 15, 18) and ticks and (stamp := filetime_utc(ticks)):
        return stamp, "filetime"
    return None, None


def _usage(reader, definition, target, mapping):
    info, columns, _ = definition
    network = target == NETWORK
    kind = "srum_network_usage" if network else "srum_app_resource"
    metrics = (("interface_luid", "connected_time", "bytes_sent", "bytes_recvd") if network else
               ("foreground_cycle_time", "background_cycle_time", "bytes_read", "bytes_written",
                "foreground_bytes_read", "background_bytes_read", "foreground_bytes_written",
                "background_bytes_written"))
    for fields, at in _records(reader, definition, MAX_ROWS):
        row = dict(table=info["name"], page=at//reader.page_size-1, dirty_shutdown=reader.state == 2)
        for field in ("app_id", "user_id", *metrics):
            name = field.replace("_", "")
            if name == "bytesrecvd" and name not in fields:
                name = "bytesreceived"
            row[field] = _integer(reader, columns, fields, at, name)
        if row["app_id"] is None and row["user_id"] is None:
            reader.issue("usage_identifiers", at)
            continue
        if not network:
            for field in ("bytes_read", "bytes_written"):
                fg, bg = row["foreground_"+field], row["background_"+field]
                if row[field] is None and fg is not None and bg is not None:
                    row[field] = fg+bg
                    row[field+"_basis"] = "foreground_plus_background"
        exact = {key: str(value) for key, value in row.items() if type(value) is int and abs(value) >= 2**53}
        if exact:
            row["integer_decimal"] = exact
        raw = fields.get("timestamp")
        stamp, basis = _timestamp(raw, columns["timestamp"].typ) if raw else (None, None)
        row.update(timestamp_utc=stamp, time_basis=basis, timestamp_hex=raw.hex() if raw else None)
        if basis == "filetime":
            row["timestamp_ticks"] = str(int.from_bytes(raw, "little"))
        elif not stamp:
            reader.issue("timestamp_missing_or_invalid", at)
        _join(row, mapping, "app", "app_path")
        _join(row, mapping, "user", "user_sid")
        if not reader.publish(kind, row, at):
            break


def parse(stream, size, check):
    reader = Reader(stream, size, check)
    tables = _catalog(reader)
    mapping = _identity(reader, tables[ID_MAP]) if ID_MAP in tables else {}
    reader.summary.update(id_map_present=ID_MAP in tables, id_count=len(mapping),
                          ambiguous_ids=sum(row is None for row in mapping.values()))
    for target in (NETWORK, RESOURCE):
        if target in tables:
            _usage(reader, tables[target], target, mapping)
    return reader.result()
