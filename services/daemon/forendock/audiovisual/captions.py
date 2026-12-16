"""Incremental import of timed text, Tesseract TSV and the local recognizer's JSONL."""
from __future__ import annotations

import json
import re

from ..protocol import Fault
from .profile import PPM,location

BUDGET = 1024*1024
TSV = b"level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
TIMING = re.compile(r"([0-9:. ,]+?)[ \t]+-->[ \t]+([0-9:.,]+)(?:[ \t]+(.*))?")
TIME = re.compile(r"(?:(\d{2,9}):)?([0-5]\d):([0-5]\d)([.,])(\d\d\d)",re.ASCII)
BOM = b"\xef\xbb\xbf"


def lines(f,check):
    """Oversized or damaged records invalidate just that unit. Resume at the next physical line."""
    while True:
        at = f.tell()
        raw = f.readline(BUDGET+1)
        if not raw:
            break
        check()
        if len(raw)>BUDGET:
            while raw and not raw.endswith(b"\n"):
                raw=f.readline(BUDGET+1)
                check()
            raw=None
        yield at,f.tell()-at,raw


def detect(f):
    raw=f.readline(BUDGET+1)
    f.seek(0)
    head=raw.removeprefix(BOM).strip()
    if head==TSV:
        return "tsv"
    if head.split(None,1)[:1]==[b"WEBVTT"]:
        return "vtt"
    if head.isdigit() or b"-->" in head:
        return "srt"
    raise Fault("未识别字幕或 OCR 表头，请指定 srt、vtt 或 tsv")


def time_ms(raw,kind):
    m=TIME.fullmatch(raw)
    if not m or (kind=="srt" and m[1] is None) or (kind=="vtt" and m[4]!="."):
        raise Fault("字幕时间格式错误")
    return ((int(m[1] or 0)*60+int(m[2]))*60+int(m[3]))*1000+int(m[5])


def recover(raw):
    if raw is None:
        raise Fault("单个文字单元超过解码预算，保留原始区间")
    try:
        return raw.decode("utf-8")
    except UnicodeError as exc:
        raise Fault(f"UTF-8 编码异常，单元内偏移 {exc.start}") from exc


def blocks(f,check):
    buf=bytearray()
    start=0
    for at,size,raw in lines(f,check):
        if raw is not None and raw.strip(b"\r\n")==b"":
            if at>start:
                yield start,at-start,buf
            start=at+size
            buf=bytearray()
        elif raw is None or at+size-start>BUDGET:
            buf=None
        elif buf is not None:
            buf.extend(raw)
    if f.tell()>start:
        yield start,f.tell()-start,buf


def timed(f,kind,info,check):
    if info.get("category")!="audio":
        raise Fault("字幕需要可复算时长的录音")
    for j,(at,n,raw) in enumerate(blocks(f,check)):
        row=dict(offset=at,bytes=n)
        try:
            block=recover(raw).removeprefix("\ufeff" if at==0 else "")
            text=block.removesuffix("\n").removesuffix("\r")
            fields=text.split("\n")
            first=fields[0].removesuffix("\r")
            if kind=="vtt":
                if not j and first.split(maxsplit=1)[:1]!=["WEBVTT"]:
                    raise Fault("WebVTT 缺少文件头")
                if not j or first in ("STYLE","REGION","NOTE") or first.startswith(("NOTE ","NOTE\t")):
                    if not j and "-->" in text:
                        raise Fault("WebVTT 文件头与字幕之间缺少空行")
                    yield dict(row,type="metadata",text=text)
                    continue
            k=0 if "-->" in first else 1
            if k:
                row["identifier"]=first
            m=TIMING.fullmatch(fields[k].strip()) if k<len(fields) else None
            if not m or len(fields)<=k+1:
                raise Fault("缺少字幕文字或时间行")
            stamp=location(info,dict(start_ms=time_ms(m[1],kind),end_ms=time_ms(m[2],kind)))
            row.update(type="caption",text="\n".join(fields[k+1:]),timing=fields[k].removesuffix("\r"),
                       settings=m[3],location=stamp)
        except Fault as exc:
            row.update(type="issue",issue=str(exc))
        yield row


def tesseract(f,info,check):
    if info.get("category")!="image":
        raise Fault("OCR 坐标需要图片来源")
    w,h=info["display_width"],info["display_height"]
    if info.get("orientation",1)!=1:
        raise Fault("TSV 无法证明旋转方向，请先核对显示方向")
    confirmed=False
    for i,(at,n,raw) in enumerate(lines(f,check)):
        row=dict(offset=at,bytes=n)
        if not i:
            if raw is None or raw.removeprefix(BOM).rstrip(b"\r\n")!=TSV:
                raise Fault("Tesseract TSV 缺失表头")
            continue
        try:
            fields=recover(raw).removesuffix("\n").removesuffix("\r").split("\t",11)
            if len(fields)!=12 or any(not re.fullmatch("[0-9]{1,10}",k) for k in fields[:10]):
                raise Fault("TSV 结构或坐标错误")
            level,page,block,par,line,word,x,y,width,height=map(int,fields[:10])
            if (page!=1 or level not in range(1,6) or not 0<=x<x+width<=w or not 0<=y<y+height<=h):
                raise Fault("TSV 位置不在首张图片范围内")
            if level==1:
                if confirmed or (x,y,width,height)!=(0,0,w,h):
                    raise Fault("TSV 声明的图片尺寸不匹配")
                confirmed=True
            if not confirmed:
                raise Fault("TSV 缺少可核对尺寸的页面行")
            row.update(level=level,pixel_box=[x,y,x+width,y+height],confidence_raw=fields[10],
                       path=[page,block,par,line,word])
            if level!=5:
                row.update(type="layout",text=fields[11])
            else:
                rect=[x*PPM//w,y*PPM//h,((x+width)*PPM+w-1)//w,((y+height)*PPM+h-1)//h]
                stamp=location(info,dict(rect_ppm=rect))
                stamp["pixels"]=row["pixel_box"]
                row.update(type="caption",text=fields[11],location=stamp)
        except Fault as exc:
            row.update(type="issue",issue=str(exc))
        yield row


def apple(f,engine,language,info,check):
    complete=started=False
    for at,n,raw in lines(f,check):
        try:
            data=json.loads(recover(raw),parse_float=str)
        except (ValueError,RecursionError) as exc:
            raise Fault("系统识别响应损坏") from exc
        if not isinstance(data,dict) or complete:
            raise Fault("识别输出存在多余内容")
        kind=data.get("type")
        if not started:
            if kind!="header" or data.get("engine")!=engine or data.get("language")!=language:
                raise Fault("系统识别响应与请求语言或引擎不符")
            started=True
            if engine=="speech" and (data.get("frames")!=info["frames"] or data.get("sample_rate")!=info["sample_rate"]):
                raise Fault("识别响应与原始录音时基不符")
            if engine=="vision":
                w,h=data.get("width"),data.get("height")
                a,b=info["display_width"],info["display_height"]
                if (type(w)!=int or type(h)!=int or min(w,h)<1 or abs(w*b-h*a)>max(a,b)
                        or data.get("orientation")!="display" or data.get("frame")!=0):
                    raise Fault("OCR 图片方向、页面或比例与登记输入不符")
                if data.get("frames")!=1:
                    data["issue"]="只识别了图片的第一帧，其他帧未处理"
        elif kind=="caption" and isinstance(data.get("text"),str):
            field="time" if engine=="speech" else "rect_ppm"
            data["location"]=location(info,{field:data.get(field)})
            if field=="time":
                for token in data.get("tokens",[]):
                    if not isinstance(token,dict) or not isinstance(token.get("text"),str):
                        raise Fault("无效语音词级区间")
                    if token.get("time"):
                        try:
                            token["location"]=location(info,dict(time=token["time"]))
                        except Fault:
                            token["issue"]="该字词无独立有效时间范围"
        elif kind=="complete":
            complete=True
        else:
            raise Fault("识别响应不完整或无法定位")
        yield dict(data,offset=at,bytes=n)
    if not complete:
        raise Fault("本地识别未发出完整结束记录")
