"""Seekable result pages. Keep each UTF-8 JSON slice independently within the RPC budget."""
from __future__ import annotations

import json

from ..protocol import BUDGET, Fault, encode, result

STRIDE = 1 << 20
SLICE = 512


def indexed_page(title, rows, cursor, **meta):
    """rows(sequence, offset) retrieves (sequence, serialized JSON text) at or after sequence."""
    if type(cursor) is not int or not 0 <= cursor < 2**53:
        raise Fault("无效分页位置")
    seq, offset = divmod(cursor, STRIDE)
    items, used, following = [], len(encode(meta))+92, None
    threshold = min(2560,BUDGET-len(encode(meta))-112)
    for number, text in rows(seq):
        start = offset if number == seq else 0
        split = bool(start) or len(text) > threshold or len(text.encode()) > threshold
        if start and start*SLICE >= len(text):
            raise Fault("分页片段位置无效")
        for part in range(start, (len(text)+SLICE-1)//SLICE if split else 1):
            item = (dict(row_index=number, part=part, json=text[part*SLICE:(part+1)*SLICE],
                         last=(part+1)*SLICE >= len(text)) if split else json.loads(text))
            used += len(encode(item))+1
            if used > BUDGET or len(items) == 50:
                if not items:
                    raise Fault("单项结果超出分页预算")
                following = number*STRIDE + part
                break
            items.append(item)
        if following is not None:
            break
    return result(title, dict(meta, items=items, next=following))


def offset_page(title, rows, cursor, anchors, query, **meta):
    """Keep existing logical piece offsets, caching only physical seek positions per query version."""
    begin = anchors.get((query,cursor))
    skipped = 0 if begin is not None else cursor
    begin = begin or 0
    while True:
        response = indexed_page(title, rows, begin, **meta)
        data = response["data"]
        count = len(data["items"])
        if skipped >= count and data["next"] is not None:
            skipped -= count
            begin = data["next"]
            continue
        if skipped:
            data["items"] = data["items"][skipped:]
        if data["next"] is not None:
            following = cursor + len(data["items"])
            anchors[query,following] = data["next"]
            if len(anchors) > 512:
                del anchors[next(iter(anchors))]
            data["next"] = following
        return response
