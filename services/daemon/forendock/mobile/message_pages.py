"""Seekable fused-message windows. Keep only immutable pieces and versioned resume points."""
from __future__ import annotations

import hashlib
import json
from bisect import bisect_right, insort
from collections import OrderedDict

from ..protocol import BUDGET, Fault, encode, page, result

MAX_BYTES = 12*1024**2
MAX_WINDOWS = 256
MAX_POSITIONS = 4096
MAX_QUERIES = 128
MAX_KEYS = 32768
UNSET = object()


class Positions:
    def __init__(self):
        self.starts = [0]
        self.marks = {0:(0,None)}
        self.total = None
        self.selection = UNSET

    def focus(self, select, limit):
        # None denotes a full scan. An empty tuple is a valid cached candidate set.
        if self.selection is not UNSET:
            return self.selection
        hits = select()
        if hits is None or len(hits)<=limit:
            self.selection = None if hits is None else tuple(hits)
        return hits

    def cost(self):
        return len(self.marks)+(len(self.selection) if isinstance(self.selection,tuple) else 0)

    def remember(self, offset, index, mark):
        if offset not in self.marks:
            if len(self.starts)>=MAX_POSITIONS:
                del self.marks[self.starts.pop(1)]
            insort(self.starts,offset)
        self.marks[offset] = (index,mark)


class MessagePages:
    """Per-case, under MobileStore.read. Never pin a DB cursor or a generator across RPCs."""

    def __init__(self):
        self.version = None
        self.plans = OrderedDict()
        self.windows = OrderedDict()
        self.bytes = 0

    def query(self, filters, meta):
        version = meta["state_version"]
        if self.version!=version:
            self.windows.clear()
            self.plans.clear()
            self.bytes = 0
            self.version = version
        key = hashlib.sha256(encode([filters,meta])).digest()
        return key,self._plan(key)

    def _plan(self, key):
        if key not in self.plans:
            self.plans[key] = Positions()
        self.plans.move_to_end(key)
        self._trim()
        return self.plans[key]

    def _trim(self):
        # Charge actual resume marks and posting IDs. Empty searches and point lookups
        # should not consume a deep cursor's entire allowance.
        used = sum(p.cost() for p in self.plans.values())
        while len(self.plans)>1 and (len(self.plans)>MAX_QUERIES or used>MAX_KEYS):
            old,plan = self.plans.popitem(last=False)
            used -= plan.cost()
            for ref in [ref for ref in self.windows if ref[0]==old]:
                self.bytes -= self.windows.pop(ref)[1]

    def _keep(self, key, rows, size):
        if key in self.windows:
            self.bytes -= self.windows.pop(key)[1]
        self.windows[key] = rows,size
        self.bytes += size
        while self.bytes>MAX_BYTES or len(self.windows)>MAX_WINDOWS:
            _,(_,removed) = self.windows.popitem(last=False)
            self.bytes -= removed

    def read(self, key, cursor, windows, pieces, **meta):
        if type(cursor) is not int or not 0<=cursor<2**53:
            raise Fault("无效的移动分页游标")
        budget = BUDGET-len(encode(meta))-96
        plan = self.plans[key]

        def stream():
            if plan.total is not None and cursor>=plan.total:
                return
            start = plan.starts[bisect_right(plan.starts,cursor)-1]
            while (key,start) in self.windows:
                ref = (key,start)
                cached,_ = self.windows[ref]
                end = start+len(cached)
                if end not in plan.marks:
                    break
                self.windows.move_to_end(ref)
                for i in range(max(0,cursor-start),len(cached)):
                    yield json.loads(cached[i])
                start = end
                if start==plan.total:
                    return

            index, mark = plan.marks[start]
            for rows, after in windows(mark):
                count = size = 0
                cached = []
                for piece in pieces(rows,budget,index):
                    if "part" not in piece or piece.get("last"):
                        index += 1
                    if cached is not None:
                        data = encode(piece)
                        size += len(data)
                        if size<=MAX_BYTES:
                            cached.append(data)
                        else:
                            # Very long rows keep their original fragments, without retaining a whole window.
                            for i in range(max(0,cursor-start),len(cached)):
                                yield json.loads(cached[i])
                            cached = None
                    if cached is None and start+count>=cursor:
                        yield piece
                    count += 1
                plan.remember(start+count,index,after)
                if cached:
                    self._keep((key,start),cached,size)
                    for i in range(max(0,cursor-start),len(cached)):
                        yield json.loads(cached[i])
                start += count
            plan.total = start

        try:
            data = page(stream(),cursor,budget=budget)
        finally:
            self._trim()
        return result("移动消息与证据引用",{**meta,**data})
