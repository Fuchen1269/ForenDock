"""Streaming report tables. BCP requires an explicit ordered schema from the handoff."""
from __future__ import annotations

import codecs
import re
import io

from ..protocol import Fault, encode
from .formats import MAX_COLUMNS, _columns, _delimiter, _duplicates

PROJECTION_VERSION = "delimited-source-1"
BLOCK = 65536
MAX_ROW = 4 * 1024**2
ENCODINGS = {"utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "gb18030", "gbk"}


def encoding(stream, declared, check):
    head = stream.read(4)
    stream.seek(0)
    bom = ("utf-16" if head.startswith((b"\xff\xfe", b"\xfe\xff")) else
           "utf-8-sig" if head.startswith(b"\xef\xbb\xbf") else None)
    if declared:
        try:
            name = codecs.lookup(declared).name
        except (LookupError, TypeError, ValueError) as exc:
            raise Fault("报告编码无效") from exc
        if name not in ENCODINGS:
            raise Fault("不支持该报告编码")
        expected = "utf-16-le" if head.startswith(b"\xff\xfe") else "utf-16-be"
        if bom and name not in {bom, expected if bom == "utf-16" else "utf-8"}:
            raise Fault("报告编码声明与 BOM 不符")
        return bom or name
    if bom:
        return bom
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        while block := stream.read(65536):
            check()
            decoder.decode(block)
        decoder.decode(b"", final=True)
        return "utf-8"
    except UnicodeDecodeError:
        return "gb18030"
    finally:
        stream.seek(0)


def _codec(stream, name):
    head = stream.read(3)
    skip = 0
    if name=="utf-16":
        if not head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            raise Fault("无 BOM 的 UTF-16 需要明确字节序")
        name = "utf-16-le" if head.startswith(codecs.BOM_UTF16_LE) else "utf-16-be"
        skip = 2
    elif name=="utf-8-sig":
        name = "utf-8"
        skip = 3 if head.startswith(codecs.BOM_UTF8) else 0
    stream.seek(skip)
    return name, skip


def _decoder(codec):
    invalid = "surrogatepass" if codec.startswith("utf-16") else "surrogateescape"
    return codecs.getincrementaldecoder(codec)(errors=invalid)


INVALID = re.compile(r"[\ud800-\udfff]")


def _blocks(stream, codec, check, stop):
    """Keep original byte widths including GB18030 aliases. Never split CRLF or a code point."""
    decode = _decoder(codec)
    tail, cr = b"", ""
    while True:
        check()
        size = BLOCK if stop is None else min(BLOCK, max(0, stop-stream.tell()))
        block = stream.read(size)
        if not block and codec.startswith("utf-16") and len(decode.getstate()[0])%2:
            # An odd final byte remains part of the damaged lexeme, never a replacement character.
            text = cr+decode.getstate()[0][:-1].decode(codec,errors="surrogatepass")+"\udc00"
        else:
            text = cr+decode.decode(block, final=not block)
        raw = tail+block
        carry = len(decode.getstate()[0]) if block else 0
        cr = ""
        if block and text.endswith("\r"):
            cr = "\r"
            text = text[:-1]
            carry += len(cr.encode(codec))
        if text:
            yield text, raw[:len(raw)-carry]
        if not block:
            return
        tail = raw[len(raw)-carry:]


def records(stream, codec, delim, bcp, check, *, stop=None, line=1):
    """Lex logical rows with bounded cell storage, continuing past a deferred field."""
    from .json_ranges import width
    breaks = re.compile(r'\r\n|[\r\n'+re.escape(delim)+('' if bcp else '"')+']')
    inside = re.compile(r'\r\n|[\r\n"]')
    gb = codec in ("gb18030","gbk")
    tokens = []
    row_start = start = offset = stream.tell()
    first_line = start_line = line
    state, fault = "start", None
    buffer = io.StringIO()
    remaining = MAX_ROW

    def append(text):
        nonlocal offset, fault
        if INVALID.search(text):
            fault = "字段包含不能按所选编码解码的原始字节"
        if gb:
            offset += width(text, raw, offset-base)
        elif codec=="utf-8":
            offset += len(text.encode(codec, errors="surrogateescape"))
        else:
            offset += min(len(raw)-(offset-base), len(text.encode(codec, errors="surrogatepass")))
        if offset-start > remaining:
            fault = "字段超出行内解析预算"
        if not fault:
            buffer.write(text)

    def finish():
        nonlocal buffer, remaining, state, fault
        if len(tokens)>=MAX_COLUMNS:
            raise Fault(f"分隔表第 {line} 行超出列数预算")
        point = dict(offset=start, byte_range=[start,offset], line=start_line, end_field_line=line,
                     quoted=state=="after")
        if state=="inside":
            fault = "引号在文件末尾未闭合"
        if not fault:
            value = buffer.getvalue()
            if state=="after":
                value = value[1:-1].replace('""','"')
            size = len(encode(value))-2
            if size > remaining:
                fault = "字段展开超出行内解析预算"
            else:
                remaining -= size
        if fault:
            point["deferred"] = fault
            value = {"delimited_ref":dict(reason=fault, byte_range=point["byte_range"], encoding=codec)}
        tokens.append((value, point))
        buffer = io.StringIO()
        state, fault = "start", None

    for text, raw in _blocks(stream, codec, check, stop):
        base = offset
        index = 0
        while index < len(text):
            match = (inside if state=="inside" else breaks).search(text,index)
            end = match.start() if match else len(text)
            if end>index:
                if state=="after":
                    fault = "闭合引号后有非分隔内容"
                if state!="inside":
                    state = "text"
                append(text[index:end])
            if not match:
                break
            token = match[0]
            index = match.end()
            newline = token[0] in "\r\n"
            if token=='"':
                append(token)
                if state in ("start","after"):
                    state = "inside"
                elif state=="inside":
                    state = "after"
            elif state=="inside":
                append(token)
                line += int(newline)
            else:
                if tokens or offset!=start or not newline:
                    finish()
                offset += len(token.encode(codec))
                if newline:
                    yield tokens, dict(start_line=first_line,end_line=line), [row_start,offset]
                    tokens, remaining = [], MAX_ROW
                    row_start = offset
                    line += 1
                    first_line = line
                start, start_line = offset, line
    if tokens or offset!=start:
        finish()
        yield tokens, dict(start_line=first_line,end_line=line), [row_start,offset]


def rows(stream, batch, spec):
    fmt = spec["format"]
    bcp = fmt == "bcp"
    name = encoding(stream, spec.get("encoding"), batch.check)
    delim = spec.get("delimiter", "\t" if fmt in {"tsv", "bcp"} else None)
    codec, skip = _codec(stream, name)
    if delim is None:
        preview = _decoder(codec).decode(stream.read(65536))
        stream.seek(skip)
        delim = _delimiter(preview)
    if delim not in (",", "\t", ";", "|", "\x01"):
        raise Fault("分隔表需要逗号、制表符、分号、竖线或 SOH")
    has_header = spec.get("header", not bcp)
    reader = records(stream,codec,delim,bcp,batch.check)
    header, _, _ = next(reader, ([],None,None)) if has_header else ([],None,None)
    headers = [v for v,_ in header] if has_header else spec.get("columns")
    if (not isinstance(headers, list) or not 1 <= len(headers) <= MAX_COLUMNS
            or not all(isinstance(key,str) for key in headers)):
        raise Fault("缺少有序列清单、列数超过预算或表头未能完整解码")
    if bcp and headers != spec.get("columns"):
        raise Fault("BCP 表头与声明列顺序不符")
    duplicate = _duplicates(headers)
    if bcp and (duplicate or not all(headers)):
        raise Fault("BCP 需要唯一且非空的有序列名")
    batch.summary.update(encoding=name, delimiter=delim, headers=headers, duplicate_headers=duplicate,
                         header=has_header)
    if duplicate:
        batch.summary["partial"] = True
    meta = dict(coordinates="delimited_value", encoding=codec, delimiter=delim, bcp=bcp, bom_bytes=skip)
    for logical, (tokens, loc, extent) in enumerate(reader, 2 if has_header else 1):
        loc["logical_row"] = logical
        values = [value for value,_ in tokens]
        row = _columns(headers,values)
        positions, extras = {}, {}
        deferred = []
        for i,(_,coord) in enumerate(tokens):
            key = headers[i] if i<len(headers) else None
            part = dict(meta, **coord, column_index=i+1, record_range=extent)
            if key is not None:
                part["column"] = key
            if i<len(header):
                part.update(key_range=header[i][1]["byte_range"], key_line=header[i][1]["line"])
            if key is not None and key not in positions:
                positions[key] = part
                if "deferred" in part:
                    deferred.append(key)
            else:
                extras[str(i+1)] = part
        if deferred:
            loc["deferred_fields"] = deferred
        if deferred or len(values)!=len(headers) or any("deferred" in point for point in extras.values()):
            batch.summary["partial"] = True
        extra = dict(values=values, extra_fields=row["extra_fields"])
        if extras:
            extra["extra_positions"] = extras
        yield row["fields"], loc, positions, extra


def verify(ws, node, record, loc, column, expected):
    """Replay the recorded logical row and header, including duplicate labels and escaped newlines."""
    import hashlib
    from ..native.members import verified_stream

    if loc.get("deferred"):
        raise Fault("分隔表字段需先复读，不能作为已解释值")
    codec, delim, bcp = loc["encoding"], loc["delimiter"], loc["bcp"]
    begin, end = loc["record_range"]
    left, right = loc["byte_range"]
    skip, index = loc["bom_bytes"], loc["column_index"]-1
    if (codec not in ENCODINGS-{"utf-16","utf-8-sig"} or not 0<=skip<=3 or not 0<=index<MAX_COLUMNS
            or not skip<=begin<=left<=right<=end<=node["size"] or left!=loc["offset"]
            or right-left>MAX_ROW or loc.get("logical_row")!=record["logical_row"]):
        raise Fault("分隔表字段位置无效")
    with verified_stream(ws,node,lambda:None) as stream:
        if "key_range" in loc:
            stream.seek(skip)
            header,_,_ = next(records(stream,codec,delim,bcp,lambda:None,stop=begin),([],None,None))
            if (index>=len(header) or header[index][0]!=column
                    or header[index][1]["byte_range"]!=loc["key_range"]):
                raise Fault("分隔表表头与列位置不一致")
        stream.seek(begin)
        tokens,lines,extent = next(records(stream,codec,delim,bcp,lambda:None,stop=end,
                                           line=record["start_line"]),([],None,None))
        if (extent!=[begin,end] or lines["end_line"]!=record["end_line"] or index>=len(tokens)
                or tokens[index][0]!=expected or any(loc.get(k)!=v for k,v in tokens[index][1].items())):
            raise Fault("分隔表原件行、列位置或取值不一致")
        stream.seek(left)
        raw = stream.read(right-left)
    return dict(loc, sha256=hashlib.sha256(raw).hexdigest())
