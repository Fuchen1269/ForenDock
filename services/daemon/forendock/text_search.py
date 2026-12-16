"""Keep block coordinates while adding the exact original interval of a literal hit."""
from __future__ import annotations

from .text_evidence import BREAKS


def _span(text, folded, start, stop):
    if len(text) == len(folded):
        return start, stop
    # A case fold may emit several characters, e.g. a single sharp s matches "ss".
    begin = None
    total = 0
    for index, char in enumerate(text):
        total += len(char.casefold())
        if begin is None and total > start:
            begin = index
        if total >= stop:
            return begin, index+1
    raise ValueError("检索命中超出原始文本")


def _mark(row, ref, data, continued, start, match, partial):
    if partial:
        row["range_status"] = "damaged_block"
        return
    codec = data["encoding"]
    prefix = data["text"][:start]
    offset = ref["offset"]+len(prefix.encode(codec))
    line = ref["line"] + sum(1 for _ in BREAKS.finditer(prefix)) - int(continued and prefix.startswith("\n"))
    row.update(match_line=line, match_byte_range=[offset,offset+len(match.encode(codec))], encoding=codec)


class TextHits:
    def __init__(self, matcher):
        self.m = matcher
        self.previous = None

    def block(self, ref, data):
        m = self.m
        text = data["text"]
        continued = False
        if self.previous:
            prev, prior, was_continued = self.previous
            adjacent = prior["end"] == ref["offset"] and prior["encoding"] == data["encoding"]
            continued = adjacent and prior["text"].endswith("\r")
            if (adjacent and m.mode=="literal" and m.query and not m.period and m.field in (None,"text")
                    and not m.table):
                tail = prior["text"][-len(m.needle):]
                window = tail+text[:len(m.needle)]
                folded = window.casefold()
                split = len(tail.casefold())
                at = folded.find(m.needle,max(0,split-len(m.needle)+1))
                if 0 <= at < split:
                    begin, end = _span(window,folded,at,at+len(m.needle))
                    row = dict(prev,layer="text",match="boundary",path=["text"],value=window,
                               next_entity=ref["entity"],next_offset=ref["offset"],value_is_context=True)
                    _mark(row,prev,prior,was_continued,len(prior["text"])-len(tail)+begin,window[begin:end],
                          prior.get("partial") or data.get("partial"))
                    yield row
        self.previous = ref, data, continued
        for row in m.fields({"text":text},ref,"text"):
            if row["match"]=="value" and m.query and m.mode in ("literal","exact"):
                folded = text if m.mode=="exact" else text.casefold()
                term = m.query if m.mode=="exact" else m.needle
                at = folded.index(term)
                begin, end = _span(text,folded,at,at+len(term))
                _mark(row,ref,data,continued,begin,text[begin:end],data.get("partial"))
                if len(text)>1024:
                    start = max(0,begin-120)
                    row.update(value=text[start:end+120],value_is_context=True,char_start=start,match_start=begin,
                               end=data["end"],encoding=data["encoding"])
            elif row["match"]=="value" and len(text)>1024 and m.query:
                # A typed search may normalize e.g. the digits of a telephone number.
                at = text.find(m.query)
                if at >= 0:
                    start = max(0,at-120)
                    row.update(value=text[start:at+len(m.query)+120],value_is_context=True,char_start=start,
                               match_start=at,end=data["end"],encoding=data["encoding"])
            yield row
