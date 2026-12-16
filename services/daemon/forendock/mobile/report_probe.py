"""Identify report layouts from bounded registered content. Full parsers still validate every entry."""
from __future__ import annotations

import codecs
import csv
import io
import json
import zipfile
from pathlib import PurePosixPath

from ..native.archives import zip_preflight
from ..native.members import verified_stream
from .context import report_path
from .formats import _delimiter, _json_preflight

VERSION = "report-probe-2"
CHAT_TYPES = {"personal_chat","saved_messages","private_group","private_supergroup","public_supergroup",
              "private_channel","public_channel","bot_chat","group","channel","supergroup"}


def _fields(names):
    from .exports import mapping
    keys = mapping(names).keys()
    return bool(keys & {"body_text","card_title","attachment_path","url"} and
                "msg_id" in keys and keys & {"chat_id","sender_id","sender_name","sent_ts"})


def _sample(text):
    """Return the first complete row of a candidate array, even when the array crosses the sample."""
    _json_preflight(text)
    read = json.JSONDecoder().raw_decode

    def skip(p):
        while p<len(text) and text[p] in " \r\n\t":
            p += 1
        return p

    def record(pos,depth):
        head = {}
        pos = skip(pos+1)
        while pos<len(text) and text[pos]=='"':
            key,pos = read(text,pos)
            pos = skip(pos)
            if text[pos:pos+1]!=":":
                break
            pos = skip(pos+1)
            tag = text[pos:pos+1]
            if key in ("chats","left_chats") and tag=="{" and depth==0:
                if result := record(pos,depth+1):
                    return result
            if key=="list" and tag=="[" and depth==1:
                pos = skip(pos+1)
                if text[pos:pos+1]=="{":
                    return record(pos,depth+1)
            if key in ("messages","rows","records") and tag=="[":
                if key=="messages" and "id" in head and isinstance(head.get("type"),str) and head["type"] in CHAT_TYPES:
                    return ("json","会话类型、原生标识及消息数组")
                first,_ = read(text,skip(pos+1))
                if isinstance(first,dict) and _fields(first):
                    return ("json","报告行集合与消息字段")
                break
            value,pos = read(text,pos)
            head[key] = value
            pos = skip(pos)
            if text[pos:pos+1]=="}":
                if depth==0 and _fields(head):
                    rest = text[pos+1:]
                    if not rest.strip():
                        return ("json","完整消息对象")
                    if "\n" in rest[:len(rest)-len(rest.lstrip())] and rest.lstrip().startswith("{"):
                        return ("jsonl","连续行对象与消息字段")
                break
            if text[pos:pos+1]!=",":
                break
            pos = skip(pos+1)

    if text.startswith("["):
        first,_ = read(text,skip(1))
        if isinstance(first,dict) and _fields(first):
            return ("json","顶层数组与消息字段")
    elif text.startswith("{"):
        return record(0,0)


def _markup(text):
    from .html_events import ReportReader
    reader = ReportReader("utf-8",0)
    reader.consume(text,False)
    for kind,_,data in reader.visitor.pending:
        if kind=="row" and _fields(data["values"]):
            return ("html","静态表格中存在消息字段标题")
        if kind=="block":
            attrs = data["attrs"]
            if "data-message-id" in attrs or "data-msg-id" in attrs or "data-chat-id" in attrs:
                return ("html","静态消息或卡片及消息属性")


def _layout(head):
    if head.startswith((codecs.BOM_UTF16_BE,codecs.BOM_UTF16_LE)):
        choices = ("utf-16",)
    elif head.startswith(codecs.BOM_UTF8):
        choices = ("utf-8-sig",)
    else:
        choices = ("utf-8","gb18030")
    for codec in choices:
        try:
            text = codecs.getincrementaldecoder(codec)().decode(head).lstrip(" \r\n\t")
        except UnicodeDecodeError:
            continue
        if "\0" in text:
            return
        if text.startswith("<"):
            return _markup(text)
        if text.startswith(("{","[")):
            if codec!="utf-16":
                return _sample(text)
            return
        if not any(ch in text for ch in ",\t;"):
            return
        delim = _delimiter(text)
        rows = csv.reader(io.StringIO(text,newline=""),delimiter=delim,strict=True)
        header = next(rows,[])
        if _fields(header) and len(next(rows,[]))==len(header):
            return ("tsv" if delim=="\t" else "csv","消息列标题、分隔符及数据行宽度")
        return


def _spreadsheet(stream):
    from .sheets import ZIP_ERRORS
    try:
        zip_preflight(stream)
        with zipfile.ZipFile(stream) as book:
            if {"xl/workbook.xml","xl/_rels/workbook.xml.rels"}<=book.NameToInfo.keys():
                return ("xlsx","中央目录包含工作簿与工作表关系文件")
    except (*ZIP_ERRORS, ValueError):
        # The archive reader reports structural failures. This probe cannot assert a workbook.
        return None


def annotate(ws,node,check,head=None):
    """Annotate graph inputs only. The registered native kind, original name and logical path stay intact."""
    if node["kind"] not in ("zip","unknown","text","csv","json","html"):
        return node
    suffix = PurePosixPath(node["relative"]).suffix.casefold().lstrip(".")
    if node["kind"]=="zip":
        if suffix=="xlsx" and report_path(node):
            return node
        with verified_stream(ws,node,check) as stream:
            candidate = _spreadsheet(stream)
    else:
        if head is None:
            from ..workspace import reader
            with reader(ws.resolve(node["uri"])) as stream:
                head = stream.read(65536)
        if suffix in ("html","htm") and report_path(node) and head.removeprefix(codecs.BOM_UTF8).lstrip().startswith(b"<"):
            return node
        if suffix in ("json","jsonl") and report_path(node) and head.removeprefix(codecs.BOM_UTF8).lstrip().startswith((b"{",b"[")):
            return node
        try:
            candidate = _layout(head[:65536])
        except (ValueError, RecursionError, csv.Error, AssertionError, TypeError):
            # No validated structure in this prefix. Existing parsers still inspect the registered file.
            candidate = None
    if not candidate or candidate[0]==suffix and report_path(node):
        return node
    fmt,basis = candidate
    hint = dict(format=fmt,basis=basis,version=VERSION)
    if not node["source"]:
        ws.put("report_hint",node["uri"],hint)
    return dict(node,report_hint=hint)
