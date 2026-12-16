"""Search deferred values on the selected immutable SQLite view, one storage window at a time."""
from __future__ import annotations

import codecs
import re
from collections import deque

from .sqlite_values import open_field, stream


def _original_span(text, folded, start, end):
    """A case fold can expand a character, e.g. ß. Always return a whole original character."""
    if len(text)==len(folded):
        return start,end
    index=left=0
    for i,char in enumerate(text):
        if index<=start:
            left=i
        index+=len(char.casefold())
        if index>=end:
            return left,i+1
    raise ValueError("折叠文本与原始字符不一致")


def _literal(blocks, codec, needle):
    tail=""
    consumed=0
    found=None
    for block in blocks:
        # Finish decoding the entire field even when a prefix has matched.
        if found is not None:
            continue
        text=tail+block
        folded=text.casefold()
        offset=folded.find(needle)
        if offset>=0:
            i,j=_original_span(text,folded,offset,offset+len(needle))
            start=consumed+len(text[:i].encode(codec))
            value=text[i:j]
            found=dict(value=value,field_byte_range=[start,start+len(value.encode(codec))])
        else:
            tail=text[-len(needle):]
            consumed+=len(text[:len(text)-len(tail)].encode(codec))
    return found


def _phone(blocks, codec, needle):
    """Keep a bounded number of digit coordinates even across arbitrarily long separators."""
    digits=""
    offsets=deque(maxlen=len(needle))
    consumed=0
    plus=False
    result=None
    for block in blocks:
        if result:
            continue
        pos=0
        for item in re.finditer(r"[0-9]|\+|[^0-9+ .()\-]+",block):
            token=item[0]
            if plus and item.start()!=pos or not ("0"<=token<="9" or token=="+") or plus and token=="+":
                digits=""
            plus=token=="+"
            if token.isascii() and token.isdigit():
                consumed+=len(block[pos:item.start()].encode(codec))
                offsets.append(consumed)
                consumed+=len(token.encode(codec))
                digits=(digits+token)[-len(needle):]
                if digits==needle:
                    result=dict(field_byte_range=[offsets[0],consumed])
                    break
            else:
                consumed+=len(block[pos:item.end()].encode(codec))
            pos=item.end()
        if plus and pos!=len(block):
            digits=""
            plus=False
        consumed+=len(block[pos:].encode(codec))
    return result


def _hex(blob,check,matcher,suffix):
    if matcher.mode not in ("literal","exact") or not re.fullmatch(r"[0-9a-f]+",matcher.needle):
        return
    if matcher.mode=="exact" and (len(blob)*2!=len(matcher.query) or matcher.needle!=matcher.query):
        return
    tail=""
    for raw in stream(blob,check):
        text=tail+raw.hex()
        i=text.find(matcher.needle)
        if i>=0:
            lo=blob.tell()*2-len(text)+i
            hi=lo+len(matcher.needle)
            return dict(value=text[i:i+len(matcher.needle)],field_byte_range=[lo//2,(hi+1)//2],
                        hex_digit_range=[lo,hi],path_suffix=suffix)
        tail=text[-len(matcher.needle):]


def _decoded(blob,check,codec):
    decoder=codecs.getincrementaldecoder(codec)()
    for raw in stream(blob,check):
        yield decoder.decode(raw)
    yield decoder.decode(b"",final=True)


def match_value(db,entry,rid,line,matcher,check):
    if not matcher.query and matcher.mode=="literal":
        return dict(match="field",value=dict(sqlite_ref=entry))
    if matcher.mode=="hash" and matcher.needle in entry["sha256"]:
        return dict(match="field_digest",value=entry["sha256"],path_suffix="sha256")
    key,codec=entry["column"],entry["encoding"]
    with open_field(db,entry["table"],key,rid,line,entry["storage"]) as blob:
        if not codec:
            return _hex(blob,check,matcher,"hex")
        blocks=_decoded(blob,check,codec)
        try:
            if matcher.mode=="literal":
                return _literal(blocks,codec,matcher.needle)
            if matcher.mode=="phone":
                result=_phone(blocks,codec,matcher.phone)
                if result:
                    lo,hi=result["field_byte_range"]
                    blob.seek(lo)
                    result["value"]=blob.read(min(hi-lo,4096)).decode(codec)
                    result["preview_bytes"]=min(hi-lo,4096)
                return result
            # Exact scalar modes cannot match a value longer than the request
            # (allow 4 stored bytes per Unicode character and the longest digest).
            if len(blob)<=4*max(128,len(matcher.query)):
                value="".join(blocks)
                if matcher.match(key,value,False):
                    return dict(value=value,field_byte_range=[0,len(blob)])
        except UnicodeDecodeError:
            return _hex(blob,check,matcher,"text_hex")
