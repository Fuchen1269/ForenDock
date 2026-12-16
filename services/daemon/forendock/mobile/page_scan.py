"""Repeatable main-page, WAL frame and adjacent-commit units for active recovery."""
from __future__ import annotations

import struct
from array import array
from collections import deque
from contextlib import nullcontext

from ..protocol import Fault, encode
from ..sqlite_cells import locate
from .history import History
from .pages import ENCODINGS, _Budget, _children, leaf_candidates
from .recovery import LiveRows, annotate
from .sqlite_wal import _page

HISTORY = "committed_wal_history"
UNVERIFIED = "wal_frame_unverified"
MAIN = {"freelist_record", "live_freeblock_record", "unallocated_fragment"}
TIERS = MAIN | {HISTORY, UNVERIFIED}


def selected(item, scope):
    if item["tier"] not in scope["tiers"]:
        return False
    table = scope["table"]
    return (table is None or item.get("table") == table or item.get("tree_table") == table
            or table in item.get("schema_matches", ()))


class PageMap:
    """Keep page membership, never page contents. An unowned free page can only suggest tables."""
    def __init__(self, group):
        self.group = group
        head = _page(group.db, 0, 100)
        self.width = int.from_bytes(head[16:18], "big")
        if self.width == 1:
            self.width = 65536
        self.reserved = head[20]
        self.encoding = ENCODINGS.get(int.from_bytes(head[56:60], "big"), "utf-8")
        self.total = group.size // self.width
        self.free = bytearray(self.total+1)
        self.owners = array("I", [0]) * (self.total+1)
        self.issues = []
        self._freelist(*struct.unpack_from(">II", head, 32))
        self._tree()

    def read(self, num):
        self.group.check()
        return _page(self.group.db, (num-1)*self.width, self.width)

    def _freelist(self, trunk, count):
        seen = 0
        while trunk:
            if (not 1 < trunk <= self.total or self.free[trunk] or trunk in self.group.schema
                    or seen >= count):
                self.issues.append(dict(reason="invalid_freelist_trunk", page=trunk))
                break
            self.free[trunk] = 1
            seen += 1
            block = self.read(trunk)
            following, n = struct.unpack_from(">II", block)
            if n > (self.width-self.reserved-8)//4 or n+seen > count:
                self.issues.append(dict(reason="invalid_leaf_count", page=trunk))
                break
            for num in struct.unpack_from(f">{n}I", block, 8):
                if (not 1 < num <= self.total or self.free[num] or num == following
                        or num in self.group.schema):
                    self.issues.append(dict(reason="invalid_freelist_leaf", page=trunk, child=num))
                    return
                self.free[num] = 2
                seen += 1
            trunk = following
        if seen != count:
            self.issues.append(dict(reason="freelist_count", declared=count, inspected=seen))

    def _tree(self):
        pending = deque()
        for root in self.group.schema:
            if 1 < root <= self.total:
                self.owners[root] = root
                pending.append(root)
        while pending:
            num = pending.popleft()
            block = self.read(num)
            if block[0] != 5:
                continue
            for child in _children(block, self.width-self.reserved):
                if not 1 < child <= self.total or self.free[child] or self.owners[child]:
                    if not any(i["reason"] == "tree_conflict" for i in self.issues):
                        self.issues.append(dict(reason="tree_conflict", page=num, child=child))
                    continue
                self.owners[child] = self.owners[num]
                pending.append(child)

    def overflow(self, num):
        return self.read(num) if 1 < num <= self.total and self.free[num] == 2 else b""

    def unit(self, num, frame, scope, live):
        budget = _Budget()
        schema = self.group.schema
        offset, width = (num-1)*self.width, self.width
        info = dict(page=num, partial=False, filtered=0, inspected=0, skipped=False)
        owner = None
        if frame:
            origin = "wal_frame"
            offset, width = frame["offset"], self.group.info["page_size"]
            info.update(frame=frame["frame"], verified_commit=False, wal_status=self.group.info["wal_status"])
            block = _page(self.group.wal, offset, width)
        else:
            if self.free[num] == 1:
                return dict(info, skipped=True, reason="freelist_trunk"), []
            origin = "freelist" if self.free[num] == 2 else "live"
            if root := self.owners[num]:
                schema = {root: schema[root]}
                owner = info["tree_table"] = schema[root][0]
            block = self.read(num)
        info.update(origin=origin, byte_range=[offset, offset+width])
        if not 1 <= num <= 0xfffffffe:
            return dict(info, skipped=True, partial=True, reason="invalid_page"), []
        if block[100 if num == 1 else 0] != 13:
            return dict(info, skipped=True, reason="not_rowid_leaf"), []
        rows = []
        remaining = 16*1024**2
        for item in leaf_candidates(block, num, offset, origin, self.encoding, schema=schema,
                                    reserved=self.reserved if width == self.width else 0,
                                    overflow=None if frame else self.overflow, budget=budget):
            self.group.check()
            info["inspected"] += 1
            if frame:
                item.update(tier=UNVERIFIED, frame=frame["frame"], region=UNVERIFIED,
                            verified_commit=False, confidence="wal_unverified_candidate")
            if owner:
                item["tree_table"] = owner
            if selected(item, scope):
                remaining -= len(encode(item))
                if remaining < 0:
                    info.update(partial=True, reason="page_decode_budget", stopped_at=item["byte_range"])
                    break
                rows.append(item)
            else:
                info["filtered"] += 1
        live.budget = 25000
        classified = annotate({"candidates": rows}, live, self.group.check)
        info.update(evidence_counts=classified["evidence_counts"], comparison_counts=classified["comparison_counts"])
        if budget.partial or classified.get("partial"):
            info.update(partial=True, reason="damaged_or_incomplete_cell" if budget.partial else "comparison_partial")
        return info, rows


def history_units(group, scope, index, inputs, wal_uri, checkpoint):
    """Rebuild and verify the adjacent pair, then seek the first unstaged change."""
    history = History(check=group.check,table=scope["table"])
    for step in (index-1,index):
        group.check()
        group.advance(step)
        with group.connection() as db:
            history.capture(db,step)
    final = index == len(group.info["commits"]) and not group.info["partial"]
    change = history.finish(final=final,stream=True)
    left,right = change["snapshots"]
    events = change["events"]
    signature = events.digest.hexdigest()
    offset = filtered = returned = 0
    info = dict(from_commit=index-1,to_commit=index,snapshots=[left,right],
                partial=change["partial"], events_truncated=False, inspected=len(events),
                **group.commit_location(index))
    if scope["table"] is not None and not (left["tables"] or right["tables"]):
        info.update(partial=True,reason="no_matching_layout")
    if checkpoint:
        if (checkpoint["commit"] != index or checkpoint["signature"] != signature or
                not 0 < checkpoint["next_event"] < len(events)):
            raise Fault("历史分段与重新验证的事务不一致")
        offset = checkpoint["next_event"]
        filtered = checkpoint["filtered"]
        returned = checkpoint["returned"]
        if checkpoint.get("unlocated"):
            info.update(partial=True,reason="unlocated_cell")
    rows, size = [], 0
    ref = dict(inputs=inputs,wal_uri=wal_uri)
    for number,event in enumerate(events.between(offset,len(events)),offset+1):
        group.check()
        event.update(tier=HISTORY, region="wal_commit", confidence="verified_wal_commit",
                     comparison_window=[index-1,index], verified_commit=True,
                     **{key:info[key] for key in ("first_frame","commit_frame","commit_page","offset","commit_byte_range")})
        snapshot = left if event["row_commit"] == index-1 else right
        table = snapshot["tables"][event["table"]]
        ref["commit_index"] = event["row_commit"]
        chunks,status = locate(group,ref,table["rootpage"],event["rowid"],event["line"],table["without_rowid"])
        event.update(chunks=chunks,physical_status=status)
        if not chunks:
            info.update(partial=True,reason="unlocated_cell")
        if ((scope["first_page"] != 1 or scope["last_page"] is not None) and
                not any(scope["first_page"] <= c["page"] <= (scope["last_page"] or 0xfffffffe) for c in chunks)):
            filtered += 1
        else:
            rows.append(event)
            size += len(encode(event))
            returned += 1
        if number < len(events) and (number-offset >= 512 or size >= 4*1024**2):
            pending = dict(commit=index,signature=signature,next_event=number,filtered=filtered,
                           returned=returned,unlocated=info.get("reason")=="unlocated_cell")
            yield "boundaries",dict(continuation=pending),rows
            rows, size, offset = [], 0, number
    yield "boundaries",dict(info,filtered=filtered,returned=returned),rows


def units(group, spec, start, checkpoint=None):
    scope = spec["scope"]
    info = group.info
    count = len(info["commits"])
    history = HISTORY in scope["tiers"]
    first, last = scope["from_commit"], scope["to_commit"]
    if history and (last is not None and last > count or first > max(1, count)):
        raise Fault("历史区间超出已验证提交")
    pages = PageMap(group) if MAIN.intersection(scope["tiers"]) or UNVERIFIED in scope["tiers"] else None
    main = bool(MAIN.intersection(scope["tiers"]))
    a, b = scope["first_page"], scope["last_page"]
    numbers = range(a, min(pages.total, b or pages.total)+1) if main else ()
    frame_count, frames = 0, ()
    if UNVERIFIED in scope["tiers"] and info["frames"]:
        limits = () if a == 1 and b is None else (a, b or 0xfffffffe)
        frame_count, frames = info["frames"].unverified(*limits)
    commits = range(first, (last if last is not None else count)+1) if history else ()
    baseline = group._baseline() if commits else 0
    header = dict(wal_status=info["wal_status"], verified_commits=count, baseline=baseline,
                  frames=len(info["frames"]), unverified=info.get("unverified_frames",0),
                  tail_bytes=info.get("tail_bytes", 0), wal_limited=bool(info.get("limit_reached")),
                  page_count=pages.total if pages else group.size // info["page_size"],
                  issues=pages.issues if pages else [], schema_partial=info.get("schema_partial", False))
    if main and (a > pages.total or b is not None and b > pages.total):
        header["issues"].append(dict(reason="page_range_beyond_main", first_page=a, last_page=b))
    if scope["table"] and scope["table"] not in (v[0] for v in group.schema.values()) and not commits:
        header["issues"].append(dict(reason="no_matching_layout", table=scope["table"]))
    header["partial"] = bool(header["issues"] or info["partial"] or header["schema_partial"])
    header["units"] = 1+len(commits)+len(numbers)+frame_count
    if not start:
        yield "coverage", header, []
    ordinal = 1
    for index in commits:
        if ordinal >= start:
            group.check()
            if index <= baseline:
                yield "boundaries", dict(from_commit=index-1, to_commit=index, partial=True, skipped=True,
                                         reason="checkpoint_overlap"), []
            else:
                yield from history_units(group,scope,index,spec["inputs"],spec["wal_uri"],checkpoint)
                checkpoint = None
        ordinal += 1
    if not numbers and not frame_count:
        return
    group.advance(count)
    with (nullcontext(None) if info["partial"] else group.connection()) as db:
        live = LiveRows(db)
        for num in numbers:
            if ordinal >= start:
                group.check()
                yield "coverage", *pages.unit(num, None, scope, live)
            ordinal += 1
        for frame in frames:
            if ordinal >= start:
                group.check()
                yield "coverage", *pages.unit(frame["page"], frame, scope, live)
            ordinal += 1
