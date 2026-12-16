"""Translate the selected logical row to a table b-tree cell, independently of the closing WAL frame."""
from __future__ import annotations

import struct

from .mobile.pages import _local, _number, _prefix
from .protocol import Fault


def _signed(value):
    return value - 2**64 if value >= 2**63 else value


def locate(group, snapshot, root, rowid, line, without_rowid):
    return _traverse(group,snapshot,root,rowid,line,without_rowid,slot=False)


def _traverse(group,snapshot,root,rowid,line,without_rowid,*,slot):
    width = group.info["page_size"]
    if not root or not width or rowid is None and not line:
        return [], "no_physical_key"
    index = snapshot.get("commit_index", group.index)
    # Seek only the versions along this cell's b-tree path and overflow chain.
    frames = {}
    seen = set()
    count = group.info["commits"][index-1]["db_size_after_commit"] if index else group.size // width

    def get(number):
        if number in seen or not 1 <= number <= count or len(seen) >= 65536:
            raise ValueError
        seen.add(number)
        group.check()
        frame = group.info["frames"].written(number, index) if index else None
        if frame:
            frames[number] = frame
        stream = group.wal if frame else group.db
        stream.seek(frame["offset"] if frame else (number - 1)*width)
        page = stream.read(width)
        if len(page) != width:
            raise ValueError
        return page

    def position(number, kind, start, stop):
        frame = frames.get(number)
        offset = frame["offset"] if frame else (number-1)*width
        item = dict(page=number, kind=kind, page_byte_range=[offset, offset+width],
                    byte_range=[offset+start, offset+stop],
                    uri=snapshot["wal_uri"] if frame else snapshot["inputs"][0]["uri"])
        if frame:
            item.update(frame=frame["frame"], written_at=frame["commit_index"])
        return item

    def find(number, depth):
        nonlocal ordinal
        if depth > 64:
            raise ValueError
        page = get(number)
        header = 100 if number == 1 else 0
        tag = page[header]
        if tag not in ((2, 10) if without_rowid else (5, 13)):
            raise ValueError
        interior = tag in (2, 5)
        cells, start = struct.unpack_from(">HH", page, header+3)
        pointers = header + (12 if interior else 8)
        start = start or 65536
        if not pointers+2*cells <= start <= usable:
            raise ValueError
        for offset in struct.unpack_from(f">{cells}H", page, pointers):
            if offset < start or offset >= usable:
                raise ValueError
            if interior:
                child = struct.unpack_from(">I", page, offset)[0]
                if not without_rowid and rowid is not None:
                    boundary, _ = _number(page, offset+4)
                    if rowid <= _signed(boundary):
                        return find(child, depth+1)
                    continue
                # A WITHOUT ROWID index stores real records in interior nodes too.
                found = find(child, depth+1)
                if found:
                    return found
                if not without_rowid:
                    continue
            if without_rowid:
                ordinal -= 1
                if ordinal:
                    continue
                size, payload = _number(page, offset+(4 if interior else 0))
                minimum = (usable-12)*32//255-23
                maximum = (usable-12)*64//255-23
                local = minimum+(size-minimum) % (usable-4) if size > maximum else size
                if local > maximum:
                    local = minimum
            else:
                size, key, payload = _prefix(page, offset)
                if rowid is None:
                    ordinal-=1
                    if ordinal:
                        continue
                elif key != rowid:
                    continue
                local = _local(size, usable)
            if not 2 <= size <= min(count*width,0x7fffffff) or payload+local+4*(local < size) > usable:
                raise ValueError
            if slot:
                return (number,payload,size,local,usable)
            end = payload+local
            chunks = [position(number, "cell", offset, end+4*(local < size))]
            remaining = size-local
            while remaining:
                number = struct.unpack_from(">I", page, end)[0]
                page = get(number)
                n = min(remaining, usable-4)
                chunks.append(position(number, "overflow", 4, n+4))
                remaining -= n
                end = 0
            if size > local and page[:4] != bytes(4):
                raise ValueError
            return chunks
        if interior:
            return find(struct.unpack_from(">I", page, header+8)[0], depth+1)
        return None

    ordinal = line
    try:
        usable = width - get(1)[20]
        seen.clear()
        if usable < 480:
            raise Fault("SQLite 页面可用区无效")
        fragments = find(root, 0)
    except (IndexError, ValueError, struct.error):
        return [], "invalid_or_over_budget"
    return (fragments, "located") if fragments else ([], "cell_missing")
