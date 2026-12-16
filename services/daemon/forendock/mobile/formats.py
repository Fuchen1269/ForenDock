"""Bounded, offline mobile report readers. Positions are one-based except
for JSON Pointer array indices, plist array indices and half-open byte ranges.
An incomplete document raises Fault so callers cannot mistake a prefix for a total.
"""
from __future__ import annotations

import base64
import datetime
import io
import json
import math
import plistlib
import re
import stat
import struct
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections import Counter
from html.parser import HTMLParser
from pathlib import PurePosixPath

from ..native.archives import safe_path, zip_preflight
from ..protocol import Fault
from .keyed_archive import inspect_archive

MAX_BYTES = 32 * 1024**2
MAX_NODES = 512_000
MAX_DEPTH = 64
MAX_CELLS = 256_000
MAX_COLUMNS = 16_384


def _limit(value, ceiling):
    if type(value) is not int or not 0 < value <= ceiling:
        raise Fault("解析预算无效或超过硬上限")
    return value


def _read(stream, limit):
    """Bound non-seekable files too, including streams returning short reads."""
    _limit(limit, MAX_BYTES)
    if isinstance(stream, (bytes, bytearray)):
        if len(stream) > limit:
            raise Fault("输入超过字节预算")
        return bytes(stream)
    if not hasattr(stream, "read"):
        raise Fault("需要二进制输入流")
    buf = io.BytesIO()
    while chunk := stream.read(min(65536, limit + 1 - buf.tell())):
        if not isinstance(chunk, bytes) or len(chunk) + buf.tell() > limit:
            raise Fault("需要预算内的二进制输入流")
        buf.write(chunk)
    return buf.getvalue()


def _text(data):
    try:
        encoding = "utf-8-sig" if data.startswith(b"\xef\xbb\xbf") else "utf-8"
        return data.decode(encoding), encoding
    except UnicodeDecodeError:
        if encoding != "utf-8":
            raise Fault("UTF-8 BOM 与正文编码不符") from None
    try:
        return data.decode("gb18030"), "gb18030"
    except UnicodeDecodeError as exc:
        raise Fault("无法按 UTF-8 或 GB18030 解码") from exc


def _lines(text):
    """Keep physical CR/LF endings without splitting Unicode separators in a value."""
    start = 0
    for match in re.finditer(r"\r\n?|\n", text):
        yield text[start:match.end()]
        start = match.end()
    if start < len(text):
        yield text[start:]


def _columns(headers, values):
    fields, extras = {}, {}
    for i, value in enumerate(values):
        if i < len(headers) and headers[i] not in fields:
            fields[headers[i]] = value
        else:
            extras[str(i+1)] = value
    return {"values": values, "fields": fields, "extra_fields": extras}


def _duplicates(headers):
    return [name for name, count in Counter(headers).items() if count > 1]


def _delimiter(text):
    # A quoted multiline header can contain all three separators.
    counts = {",": 0, "\t": 0, ";": 0}
    quoted = False
    for match in re.finditer(r'[";,\t\r\n]', text):
        char = match[0]
        if char == '"':
            quoted = not quoted
        elif not quoted:
            if char in "\r\n":
                break
            counts[char] += 1
    return max(counts, key=counts.get)


def parse_delimited(stream, *, delimiter=None, max_rows=20000, max_bytes=32*1024**2):
    """Header is logical row 1. Duplicate and surplus cells retain their positions."""
    _limit(max_rows, MAX_NODES)
    from types import SimpleNamespace
    from .delimited import rows
    if delimiter is not None and delimiter not in (",", "\t", ";"):
        raise Fault("仅支持逗号、制表符或分号分隔")
    batch = SimpleNamespace(check=lambda:None, summary={})
    source = io.BytesIO(_read(stream, max_bytes))
    table, cells = [], 0
    try:
        for fields, loc, positions, extra in rows(source,batch,dict(format="csv",delimiter=delimiter)):
            if not table:
                headers = batch.summary["headers"]
                cells, key_bytes = len(headers), sum(len(key.encode()) for key in headers)
            values = extra["values"]
            cells += len(values)
            if len(table) >= max_rows or cells > MAX_CELLS or (len(table)+1)*key_bytes > MAX_BYTES:
                raise Fault("分隔表行数、列数或字段展开超过预算")
            if loc.get("deferred_fields") or any(isinstance(v,dict) for v in values):
                raise Fault(f"分隔表第 {loc['start_line']} 行存在未解释字段")
            table.append(dict(fields=fields, values=values, extra_fields=extra["extra_fields"], **loc))
    except UnicodeError as exc:
        raise Fault("分隔表编码无效") from exc
    meta = {k:batch.summary[k] for k in ("encoding","delimiter","headers","duplicate_headers")}
    return dict(meta,rows=table)


class _UniqueDict(dict):
    def __setitem__(self, key, value):
        if not isinstance(key, str) or key in self:
            raise Fault("键名重复或不是文本，无法无损投影")
        super().__setitem__(key, value)


def _object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise Fault("JSON 重复键无法无损投影")
    return obj


def _json_integer(token):
    if token == "-0" or len(token.lstrip("-")) > 16 or abs(int(token)) >= 2**53:
        return token
    return int(token)


def _invalid_number(_):
    raise Fault("JSON 数值无效")


def _json_preflight(text):
    # Count syntax outside strings before json.loads allocates arrays of objects.
    quoted = False
    depth = nodes = 0
    for match in re.finditer(r'\\.|["{}\[\],:]', text):
        char = match[0]
        if char == '"':
            quoted = not quoted
        elif not quoted:
            if char in ("{", "["):
                depth += 1
            elif char in ("}", "]"):
                depth -= 1
            if char in ("{", "[", ",", ":"):
                nodes += 1
            if depth > MAX_DEPTH or nodes > MAX_NODES:
                raise Fault("JSON 嵌套或节点超过预算")


def _pointer(key):
    return "/" + str(key).replace("~", "~0").replace("/", "~1")


def _pointers(value, segments):
    if isinstance(value, (dict, list)) and value:
        pairs = value.items() if isinstance(value, dict) else enumerate(value)
        for key, child in pairs:
            yield from _pointers(child, [*segments, _pointer(key)])
    else:
        if isinstance(value, str):
            value.encode()  # Reject unpaired escaped surrogates, including leaf strings.
        yield "".join(segments)


def parse_json_stream(stream, *, max_records=20000, max_bytes=32*1024**2):
    """Preserve large integers and decimal lexemes. Each JSONL line is its own root."""
    _limit(max_records, MAX_NODES)
    text, encoding = _text(_read(stream, max_bytes))
    _json_preflight(text)
    decoder = json.JSONDecoder(parse_int=_json_integer, parse_float=str, parse_constant=_invalid_number,
                               object_pairs_hook=_object)
    records = []
    try:
        document = decoder.decode(text)
    except json.JSONDecodeError as exc:
        if exc.msg != "Extra data":
            raise Fault(f"JSON 第 {exc.lineno} 行格式无效") from exc
        document = []
        for number, line in enumerate(_lines(text), 1):
            if not line.strip(" \r\t\n"):
                continue
            if len(records) >= max_records:
                raise Fault("JSONL 记录超过预算")
            try:
                value = decoder.decode(line)
            except json.JSONDecodeError as error:
                raise Fault(f"JSONL 第 {number} 行格式无效") from error
            document.append(value)
            records.append({"json_pointer": "", "line": number, "value": value})
        fmt = "jsonl"
    else:
        fmt = "json"
        if isinstance(document, list):
            if len(document) > max_records:
                raise Fault("JSON 记录超过预算")
            records = [{"json_pointer": _pointer(i), "line": None, "value": value}
                       for i, value in enumerate(document)]
        else:
            # A single JSONL record is also a legal standalone document.
            first_line = next(i for i, line in enumerate(_lines(text), 1) if line.strip(" \t\r\n"))
            records.append({"json_pointer": "", "line": first_line, "value": document})
    remaining = MAX_BYTES
    try:
        for record in records:
            record["pointers"] = []
            for path in _pointers(record["value"], [record["json_pointer"]]):
                remaining -= len(path.encode())
                if remaining < 0:
                    raise Fault("JSON Pointer 展开超过预算")
                record["pointers"].append(path)
    except UnicodeError as exc:
        raise Fault("JSON 字符串包含无效 Unicode") from exc
    return {"format": fmt, "encoding": encoding, "document": document, "records": records}


class _Tree(ET.TreeBuilder):
    def __init__(self, limit):
        super().__init__()
        self.remaining = limit
        self.depth = 0

    def doctype(self, *_):
        raise Fault("XML 禁止 DTD 与实体声明")

    def start(self, tag, attrs):
        self.depth += 1
        self.remaining -= 1
        if self.depth > MAX_DEPTH or self.remaining < 0 or len(attrs) > 1024:
            raise Fault("XML 嵌套、节点或属性超过预算")
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag)


def safe_xml(data, *, max_nodes=MAX_NODES):
    if not isinstance(data, bytes) or len(data) > MAX_BYTES:
        raise Fault("XML 字节超过预算")
    try:
        return ET.fromstring(data, parser=ET.XMLParser(target=_Tree(_limit(max_nodes, MAX_NODES))))
    except Fault:
        raise
    except (ET.ParseError, ValueError, LookupError) as exc:
        raise Fault("XML 格式或编码无效") from exc


def _xlsx_members(archive, source, limit):
    names = set()
    total = compressed = 0
    size = len(source) if isinstance(source,bytes) else source.seek(0,2)
    for item in archive.infolist():
        name = item.orig_filename
        mode = stat.S_IFMT(item.external_attr >> 16)
        if (not safe_path(name) or name != item.filename or name.rstrip("/") != str(PurePosixPath(name))
                or name.rstrip("/") in names or mode not in (0, stat.S_IFREG, stat.S_IFDIR)
                or (mode == stat.S_IFDIR and not item.is_dir())):
            raise Fault("XLSX 存在特殊文件、重复或不安全路径")
        names.add(name.rstrip("/"))
        if not 0 <= item.header_offset <= size-30:
            raise Fault("XLSX 本地文件头偏移越界")
        if isinstance(source,bytes):
            header = source[item.header_offset:item.header_offset+10]
        else:
            source.seek(item.header_offset)
            header = source.read(10)
        signature, flags, method = struct.unpack("<4s2xHH",header)
        if signature != b"PK\x03\x04" or flags != item.flag_bits or method != item.compress_type:
            raise Fault("XLSX 本地文件头与目录不一致")
        if flags & 0x61 or method not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise Fault("XLSX 成员加密或压缩方式不支持")
        total += item.file_size
        compressed += item.compress_size
        if (total > limit or compressed > limit or item.file_size > 200*max(1, item.compress_size)
                or (item.is_dir() and item.file_size)):
            raise Fault("XLSX 展开大小或压缩比超过预算")
    return names


def _xlsx_paths(workbook, rels):
    relationships = {}
    strings_path = "xl/sharedStrings.xml"
    for rel in rels.findall("{*}Relationship"):
        rid = rel.attrib["Id"]
        if not rid or rid in relationships:
            raise Fault("XLSX 关系 ID 无效")
        kind = rel.get("Type", "").rsplit("/", 1)[-1]
        target = rel.attrib["Target"]
        path = target[1:] if target.startswith("/") else "xl/" + target
        if (rel.get("TargetMode", "Internal") != "Internal" or not safe_path(path)
                or path != str(PurePosixPath(path))):
            path = None
        relationships[rid] = (kind, path)
        if kind == "sharedStrings":
            if not path:
                raise Fault("XLSX 共享字符串路径无效")
            strings_path = path
    sheets, seen = {}, set()
    for sheet in workbook.findall("{*}sheets/{*}sheet"):
        name = sheet.attrib["name"]
        ids = [v for k, v in sheet.attrib.items() if k.rsplit("}", 1)[-1] == "id"]
        if len(ids) != 1 or ids[0] not in relationships:
            raise Fault("XLSX 工作表关系缺失")
        kind, path = relationships[ids[0]]
        if (kind not in ("", "worksheet") or not path or path in seen or not name
                or name in sheets or len(name.encode()) > 256):
            raise Fault("XLSX 工作表名称或关系无效")
        sheets[name] = path
        seen.add(path)
    if not sheets:
        raise Fault("XLSX 缺少工作表")
    return sheets, strings_path


def _rich_text(container):
    if container is None:
        return ""
    # A phonetic guide (rPh/t) is not part of the displayed text.
    return (container.findtext("{*}t") or "") + "".join(
        node.text or "" for node in container.iterfind("{*}r/{*}t"))


def _column_name(index):
    if not 1 <= index <= MAX_COLUMNS:
        raise Fault("XLSX 列号越界")
    name = ""
    while index:
        index, offset = divmod(index-1, 26)
        name = chr(65+offset) + name
    return name


def _address(ref):
    match = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,6})", ref)
    if not match:
        raise Fault("XLSX 格号无效")
    column = 0
    for char in match[1]:
        column = column*26 + ord(char)-64
    row = int(match[2])
    if row > 1048576 or column > MAX_COLUMNS:
        raise Fault("XLSX 格号越界")
    return row, column


def _xlsx_cell(name, ref, cell, strings):
    kind = cell.get("t", "n")
    raw = cell.findtext("{*}v")
    formula = cell.findtext("{*}f")
    display = raw
    loss = False
    if kind == "s":
        if not raw or not re.fullmatch("[0-9]{1,9}", raw) or int(raw) >= len(strings):
            raise Fault("XLSX 共享字符串索引越界")
        display = strings[int(raw)]
    elif kind == "inlineStr":
        raw = display = _rich_text(cell.find("{*}is"))
    elif kind == "b" and raw in ("0", "1"):
        display = "TRUE" if raw == "1" else "FALSE"
    elif kind == "n" and raw:
        loss = "e" in raw.lower() or sum(c.isdigit() for c in raw) > 15
    return {"coordinate": f"{name}!{ref}", "column": ref.rstrip("0123456789"),
            "type": kind, "raw": raw, "display": display, "formula": formula,
            "cached": raw if formula is not None else None, "precision_loss": loss}


def _workbook(archive, source, max_rows, max_bytes):
    names = _xlsx_members(archive, source, max_bytes)

    def xml(path):
        with archive.open(path) as member:
            data = _read(member, max_bytes)
        if len(data) != archive.getinfo(path).file_size:
            raise Fault("XLSX 成员截断")
        return safe_xml(data)

    sheets, strings_path = _xlsx_paths(xml("xl/workbook.xml"), xml("xl/_rels/workbook.xml.rels"))
    strings = []
    if strings_path in names:
        strings = [_rich_text(si) for si in xml(strings_path).findall("{*}si")]
    result, cells_left, expanded = [], MAX_CELLS, MAX_BYTES
    for name, path in sheets.items():
        sheet = xml(path)
        if sheet.tag.rsplit("}", 1)[-1] != "worksheet":
            raise Fault("XLSX 工作表类型无效")
        rows, merged_cells, last = [], [], 0
        for merge in sheet.iterfind("{*}mergeCells/{*}mergeCell"):
            ref = merge.attrib["ref"]
            start, end = ref.split(":")
            r1, c1 = _address(start)
            r2, c2 = _address(end)
            if r1 > r2 or c1 > c2:
                raise Fault("XLSX 合并格范围无效")
            merged_cells.append(ref)
        for row in sheet.iterfind("{*}sheetData/{*}row"):
            max_rows -= 1
            if max_rows < 0:
                raise Fault("XLSX 总行数超过预算")
            first = row.find("{*}c")
            number = last+1
            if "r" in row.attrib:
                number = int(row.attrib["r"])
            elif first is not None and first.get("r"):
                number = _address(first.get("r"))[0]
            if not last < number <= 1048576:
                raise Fault("XLSX 行号无效")
            last = number
            cells, column = [], 0
            for cell in row.iterfind("{*}c"):
                cells_left -= 1
                ref = cell.get("r") or f"{_column_name(column+1)}{number}"
                actual, index = _address(ref)
                if cells_left < 0 or actual != number or index <= column:
                    raise Fault("XLSX 格号冲突或单元格超过预算")
                column = index
                item = _xlsx_cell(name, ref, cell, strings)
                expanded -= len((item["display"] or "").encode()) + len(item["coordinate"].encode())
                if expanded < 0:
                    raise Fault("XLSX 显示值展开超过预算")
                cells.append(item)
            rows.append({"row": number, "cells": cells})
        result.append({"name": name, "merged_cells": merged_cells, "rows": rows})
    return {"sheets": result}


def parse_xlsx(stream, *, max_rows=20000, max_bytes=32*1024**2):
    """Follow internal workbook relationships only. Never evaluate cell contents."""
    _limit(max_rows, MAX_NODES)
    source = _read(stream, max_bytes)
    data = io.BytesIO(source)
    zip_preflight(data)
    try:
        with zipfile.ZipFile(data) as archive:
            return _workbook(archive, source, max_rows, max_bytes)
    except Fault:
        raise
    except (KeyError, ValueError, EOFError, OSError, struct.error, RuntimeError,
            zipfile.BadZipFile, zlib.error) as exc:
        raise Fault("XLSX 成员、关系或数据格式无效") from exc


_VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())


def _relative(value):
    # References only. The parser does not resolve, fetch or open any URI.
    return (value and value == value.strip() and not value.startswith(("/", "#", "?", "\\"))
            and not re.match(r"[a-zA-Z][a-zA-Z0-9+.\-]*:", value))


class _StaticReport(HTMLParser):
    def __init__(self, limit, visitor=None):
        super().__init__(convert_charrefs=True)
        self.visitor = visitor
        self.left, self.cells, self.nodes = limit, MAX_CELLS, MAX_NODES
        self.max_tables = limit
        self.expansion = MAX_BYTES
        self.tables, self.blocks, self.links = [], [], []
        self.tags, self.active = [], []
        self.table = self.row = self.cell = self.hidden = None

    def _record(self):
        self.left -= 1
        if self.left < 0:
            raise Fault("HTML 记录超过预算")

    def handle_starttag(self, tag, attrs):
        if self.hidden:
            return
        if tag in ("script", "style"):
            self.hidden = tag
            return
        self.nodes -= 1+len(attrs)
        if self.nodes < 0 or len(self.tags) >= MAX_DEPTH:
            raise Fault("HTML 节点或嵌套超过预算")
        # HTML permits omission of the previous row/cell's closing tag.
        # Close it before registering any block attached to the new element.
        if self.row is not None and tag == "tr":
            self.handle_endtag("tr")
        if self.cell is not None and tag in ("td", "th"):
            self.handle_endtag(self.cell[0])
        if len(dict(attrs)) != len(attrs):
            raise Fault("HTML 属性重复，无法无损投影")
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").lower().split()
        block = None
        kind = next((c for c in ("message", "card") if c in classes or c == tag), None)
        if kind or "data-message-id" in attrs:
            self._record()
            block = {"block_index": len(self.blocks)+1, "kind": kind or "message", "attrs": attrs,
                     "text": [], "relative_links": []}
            self.blocks.append(block)
            self.active.append(block)
        if tag == "table":
            if self.table is not None:
                raise Fault("嵌套 HTML 表格需人工复核")
            if len(self.tables) >= self.max_tables:
                raise Fault("HTML 表格数量超过预算")
            self.table = {"table_index": len(self.tables)+1, "headers": [], "rows": []}
            self.tables.append(self.table)
        elif self.table is not None and tag == "tr":
            self.row = {"row_index": len(self.table["rows"])+1, "values": [], "relative_links": [],
                        "header": any(t == "thead" for t, _ in self.tags)}
            self.table["rows"].append(self.row)
        elif self.row is not None and tag in ("td", "th"):
            self.cells -= 1
            if self.cells < 0 or len(self.row["values"]) >= MAX_COLUMNS:
                raise Fault("HTML 单元格超过预算")
            self.cell = (tag, [])
            self.row["header"] |= tag == "th"
        elif tag == "br":
            self.handle_data("\n")
        if self.visitor:
            self.visitor.start(self,tag,block)
        for key in ("href", "src", "poster"):
            link = attrs.get(key)
            if link:
                self.expansion -= (64 + len(link.encode()))*(1 + len(self.active) + int(self.row is not None))
                if self.expansion < 0:
                    raise Fault("HTML 附件路径展开超过预算")
                # Keep absolute hrefs as evidence too, separate from resolvable local files.
                ref = {"attribute": key, "value": link}
                if self.visitor:
                    self.visitor.reference(self,ref)
                if self.row is not None:
                    cell = len(self.row["values"])+1 if self.cell is not None else None
                    self.row.setdefault("references", []).append(dict(ref, cell_index=cell))
                for item in self.active:
                    item.setdefault("references", []).append(ref)
                if not _relative(link):
                    continue
                if not self.visitor:
                    self.links.append(link)
                if self.row is not None:
                    self.row["relative_links"].append(link)
                for item in self.active:
                    item["relative_links"].append(link)
        self.tags.append((tag, block))
        if tag in _VOID:
            self.handle_endtag(tag)

    def handle_data(self, data):
        if self.hidden:
            return
        self.expansion -= len(data) * (len(self.active) + int(self.cell is not None))
        if self.expansion < 0:
            raise Fault("HTML 文本展开超过预算")
        if self.cell is not None:
            self.cell[1].append(data)
        for item in self.active:
            item["text"].append(data)

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden:
                self.hidden = None
            return
        if not any(t == tag for t, _ in reversed(self.tags)):
            return
        while self.tags:
            opened, block = self.tags.pop()
            if block is not None:
                self.active.pop()
                block["text"] = "".join(block["text"])
                if self.visitor:
                    self.visitor.block(self,block,opened==tag)
            if opened in ("td", "th") and self.cell is not None:
                self.row["values"].append("".join(self.cell[1]))
                if self.visitor:
                    self.visitor.cell(self,opened==tag)
                self.cell = None
            elif opened == "tr" and self.row is not None:
                if self.row["row_index"] != 1 or not self.row["header"]:
                    self._record()
                if self.visitor:
                    self.visitor.row(self,opened==tag)
                self.row = None
            elif opened == "table":
                self.table = None
            if opened == tag:
                break

    def result(self):
        self.close()
        if self.hidden:
            raise Fault("HTML 脚本或样式标签未闭合")
        while self.tags:
            self.handle_endtag(self.tags[-1][0])
        for table in self.tables:
            rows = table["rows"]
            if rows and rows[0]["header"]:
                header = rows.pop(0)
                table["headers"] = header["values"]
                table["header_row_index"] = header["row_index"]
            table["duplicate_headers"] = _duplicates(table["headers"])
            self.expansion -= len(rows)*sum(len(x.encode()) for x in table["headers"])
            if self.expansion < 0:
                raise Fault("HTML 表头展开超过预算")
            for row in rows:
                del row["header"]
                row.update(_columns(table["headers"], row["values"]))
        return {"tables": self.tables, "blocks": self.blocks, "relative_links": self.links}


def parse_static_html(stream, *, max_records=10000, max_bytes=16*1024**2):
    text, encoding = _text(_read(stream, _limit(max_bytes, MAX_BYTES//2)))
    report = _StaticReport(_limit(max_records, MAX_NODES))
    try:
        report.feed(text)
        return dict(report.result(), encoding=encoding)
    except (AssertionError, TypeError) as exc:
        raise Fault("HTML 标记无效") from exc


class _WireError(Fault):
    """A length-delimited field may be opaque bytes, not an embedded message."""


def _varint(data, pos, end):
    value = 0
    for shift in range(0, 70, 7):
        if pos >= end or (shift == 63 and data[pos] > 1):
            raise _WireError(f"Protobuf varint 截断或溢出，偏移 {pos}")
        byte = data[pos]
        pos += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, pos
    raise _WireError(f"Protobuf varint 过长，偏移 {pos}")


def _wire_iter(data, pos, end):
    """Validate one entire candidate before charging its fields to the caller."""
    count = 0
    while pos < end:
        start = pos
        key, pos = _varint(data, pos, end)
        number, wire = key >> 3, key & 7
        if not 1 <= number < 2**29 or wire not in (0, 1, 2, 5):
            raise _WireError(f"Protobuf 字段号或 wire type 无效，偏移 {start}")
        if wire == 0:
            value, pos = _varint(data, pos, end)
        else:
            if wire == 2:
                size, pos = _varint(data, pos, end)
            else:
                size = 8 if wire == 1 else 4
            if size > end-pos:
                raise _WireError(f"Protobuf 值越界，偏移 {pos}")
            value = pos if wire == 2 else int.from_bytes(data[pos:pos+size], "little")
            pos += size
        if count >= 65536:
            raise Fault(f"Protobuf 字段数量超过预算，偏移 {start}")
        count += 1
        yield number, wire, start, pos, value


def _wire_entries(data, pos, end):
    return list(_wire_iter(data,pos,end))


def decode_protobuf_wire(data, *, max_depth=16, max_fields=2048):
    """No schema assumptions. Wire 2 retains hex even for valid UTF-8 or nested candidates."""
    _limit(max_depth, MAX_DEPTH)
    _limit(max_fields, 65536)
    if not isinstance(data, bytes) or len(data) > MAX_BYTES//4:
        raise Fault("Protobuf 字节超过预算")
    remaining, expansion = max_fields, MAX_BYTES

    def message(pos, end, depth):
        nonlocal remaining, expansion
        entries = _wire_entries(data, pos, end)
        remaining -= len(entries)
        if depth > max_depth or remaining < 0:
            raise Fault(f"Protobuf 嵌套或字段数量超过预算，偏移 {pos}")
        fields = []
        for number, wire, start, stop, value in entries:
            item = {"field_number": number, "wire_type": wire, "byte_range": [start, stop],
                    "value": value, "nested": []}
            if wire == 2:
                expansion -= (stop-value)*2
                if expansion < 0:
                    raise Fault(f"Protobuf 嵌套展开超过预算，偏移 {value}")
                payload = data[value:stop]
                item["value"] = payload.hex()
                try:
                    item["text_preview"] = payload.decode("utf-8")[:512]
                except UnicodeDecodeError:
                    pass
                if payload:
                    try:
                        item["nested"] = message(value, stop, depth+1)
                    except _WireError:
                        pass
            fields.append(item)
        return fields

    fields = message(0, len(data), 1)
    return {"fields": fields, "field_count": max_fields-remaining}


# The stdlib XML plist writer emits this inert declaration by default.
# Remove only that exact prologue for validation. Custom DTDs remain forbidden.
_PLIST_DTD = re.compile(
    rb'^(\xef\xbb\xbf)?((?:<\?xml[^?]*\?>)?\s*)'
    rb'<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1\.0//EN" "http://www\.apple\.com/DTDs/PropertyList-1\.0\.dtd">'
)


def _plist_xml(data, max_nodes):
    data = _PLIST_DTD.sub(rb"\1\2", data, 1)
    root = safe_xml(data, max_nodes=2*max_nodes+1)
    if root.tag != "plist" or len(root) != 1 or root[0].tag == "key":
        raise Fault("XML plist 根节点无效")
    if root.get("version", "1.0") != "1.0":
        raise Fault("未知 XML plist 版本")
    scalar = {"key", "integer", "real", "true", "false", "string", "data", "date"}
    for node in root[0].iter():
        if node.tag in ("dict", "array"):
            if node.tag == "dict" and len(node) % 2:
                raise Fault("XML plist 键缺少值")
            for i, child in enumerate(node):
                if (child.tag == "key") != (node.tag == "dict" and i % 2 == 0):
                    raise Fault("XML plist 键位置无效")
        elif node.tag not in scalar or len(node):
            raise Fault("XML plist 节点无效")
        elif node.tag == "integer" and len((node.text or "").strip()) > 256:
            raise Fault("XML plist 整数过长")
        elif node.tag == "data":
            try:
                base64.b64decode("".join((node.text or "").split()), validate=True)
            except ValueError as exc:
                raise Fault("XML plist 数据编码无效") from exc
    return data


def _binary_plist_preflight(data, limit):
    # Bound plistlib's offset array and reference tuples before it allocates them.
    if len(data) < 41:
        raise Fault("二进制 plist 截断")
    width, ref, count, top, table = struct.unpack_from(">6xBBQQQ", data, len(data)-32)
    if (not 1 <= width <= 8 or not 1 <= ref <= 8 or not top < count <= limit*2
            or not 8 < table or table+count*width != len(data)-32):
        raise Fault("二进制 plist 目录无效或对象超过预算")
    offsets = sorted(int.from_bytes(data[i:i+width], "big") for i in range(table, len(data)-32, width))
    refs = 0
    for pos, end in zip(offsets, offsets[1:]+[table]):
        if not 8 <= pos < end <= table:
            raise Fault("二进制 plist 对象偏移越界")
        token = data[pos]
        kind, size = token >> 4, token & 15
        pos += 1
        if kind in (4, 5, 6, 10, 13):
            if size == 15:
                if pos >= end or not 16 <= data[pos] <= 19:
                    raise Fault("二进制 plist 长度标记无效")
                length = 1 << (data[pos] & 3)
                pos += 1
                size = int.from_bytes(data[pos:pos+length], "big")
                pos += length
            if kind in (10, 13):
                size *= 2 if kind == 13 else 1
                refs += size
                size *= ref
            elif kind == 6:
                size *= 2
        elif kind in (1, 2, 3):
            size = 1 << size
            if size > 16:
                raise Fault("二进制 plist 数值长度无效")
        elif kind == 8:
            size += 1
        else:
            size = 0
        if refs > limit*2 or size > end-pos:
            raise Fault("二进制 plist 引用超过预算或对象截断")


def _plist_node(value):
    if isinstance(value, (dict, list)):
        return ("dict" if isinstance(value, dict) else "list"), len(value)
    if isinstance(value, bytes):
        return "bytes", value.hex()
    if isinstance(value, plistlib.UID):
        return "uid", value.data
    if isinstance(value, datetime.datetime):
        return "datetime", value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return "float", repr(value)
    return type(value).__name__, value


def inspect_plist(data, *, max_nodes=4096, max_archive_depth=32, max_archive_nodes=4096):
    """Keep physical plist nodes even if a keyed archive has invalid references."""
    _limit(max_nodes, MAX_NODES//2-1)
    _limit(max_archive_depth, MAX_DEPTH)
    _limit(max_archive_nodes, MAX_NODES//2-1)
    if not isinstance(data, bytes) or len(data) > MAX_BYTES//4:
        raise Fault("plist 字节超过预算")
    binary = data.startswith(b"bplist")
    if binary:
        if len(data) < 8:
            raise Fault("二进制 plist 版本头截断")
        if data[6:8] != b"00":
            raise Fault("未知二进制 plist 版本")
        _binary_plist_preflight(data, max_nodes)
    else:
        data = _plist_xml(data, max_nodes)
    try:
        document = plistlib.loads(data, dict_type=_UniqueDict,
                                  fmt=plistlib.FMT_BINARY if binary else plistlib.FMT_XML)
    except (plistlib.InvalidFileException, ValueError, TypeError, IndexError, AttributeError,
            OverflowError, RecursionError, struct.error) as exc:
        raise Fault("plist 格式无效") from exc
    nodes, counts = [], Counter()
    remaining = MAX_BYTES

    def visit(value, path, path_size):
        nonlocal remaining
        if len(path) >= MAX_DEPTH or len(nodes) >= max_nodes:
            raise Fault("plist 嵌套或节点超过预算")
        kind, display = _plist_node(value)
        remaining -= path_size + (len(display.encode()) if isinstance(display, str) else 0)
        if remaining < 0:
            raise Fault("plist 引用展开超过预算")
        nodes.append({"key_path": path, "type": kind, "value": display})
        counts[kind] += 1
        if isinstance(value, (dict, list)):
            pairs = value.items() if isinstance(value, dict) else enumerate(value)
            for key, child in pairs:
                visit(child, [*path, key], path_size+len(str(key).encode()))

    visit(document, [], 0)
    result = {"format": "binary" if binary else "xml", "document": document,
              "nodes": nodes, "counts": dict(counts)}
    if isinstance(document, dict) and document.get("$archiver") == "NSKeyedArchiver":
        result["archive"] = inspect_archive(document, nodes, max_archive_depth, max_archive_nodes,
                                            remaining, xml=not binary)
    return result
