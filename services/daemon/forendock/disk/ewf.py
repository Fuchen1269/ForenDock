"""Read E01 physical sector tables and the backward section chain of Ex01. No mounting."""
from __future__ import annotations

import bz2
import hashlib
import struct
import zlib
from bisect import bisect_right

from ..protocol import Fault
from .source import Image,LIMIT,WINDOW

V1 = b"EVF\t\r\n\xff\0"
V2 = b"EVF2\r\n\x81\0"
MAX_CHUNK = 16*WINDOW
MAX_SECTIONS = 65536


def u32(data,at=0):
    return struct.unpack_from("<I",data,at)[0]


def adler(data,what):
    if len(data)<4 or zlib.adler32(data[:-4])!=u32(data,len(data)-4):
        raise Fault(f"EWF {what} Adler-32 不一致")
    return data[:-4]


def inflate(data,method,limit,*,padding=False):
    if not data or limit>MAX_CHUNK:
        raise Fault("EWF 压缩块尺寸错误")
    # zlib can encode large zero runs. The declared chunk size, ratio and memory window all apply.
    budget = min(limit,max(65536,len(data)*4096))
    try:
        if method==1:
            reader = zlib.decompressobj()
            value = reader.decompress(data,budget+1)
        elif method==2:
            reader = bz2.BZ2Decompressor()
            value = reader.decompress(data,max_length=budget+1)
        else:
            raise Fault("未支持的 EWF 压缩方式")
    except (EOFError,ValueError,OSError,zlib.error) as exc:
        raise Fault("EWF 压缩块或其内置校验无效") from exc
    if not reader.eof or len(value)>budget or (reader.unused_data and (
            not padding or len(reader.unused_data)>15 or any(reader.unused_data))):
        raise Fault("EWF 压缩块展开超限、不完整或有未解释的尾部")
    return value


def _metadata(data,method):
    raw = inflate(data,method,WINDOW,padding=True) if method else data
    try:
        text = raw.decode("utf-16-le").lstrip("\ufeff").rstrip("\0")
        lines = text.splitlines()
        tags,values = lines[2].split("\t"),lines[3].split("\t")
        if lines[:2]!=["1","main"] or len(set(tags))!=len(tags) or len(values)!=len(tags):
            raise ValueError
        return dict(zip(tags,values))
    except (UnicodeError,IndexError,ValueError) as exc:
        raise Fault("Ex01 介质或案件描述的文本结构无效") from exc


def _positive(values,k):
    v = values.get(k,"")
    if not v.isascii() or not v.isdigit() or len(v)>20 or int(v)<=0:
        raise Fault("Ex01 容量参数缺少或无效 "+k)
    return int(v)


class EWF(Image):
    def __init__(self,source):
        self.source = source
        self.signature = source.read(0,0,8)
        self.tables,self.bases = [],[]
        self.total = 0
        self.config = None
        self.guid = None
        self.method = 1
        self.cache = None
        self.declared = {}
        self.diagnostics = []
        self.sections = 0
        self.meta_fields = {}
        if self.signature not in (V1,V2):
            raise Fault("仅支持物理 E01 或 Ex01 分段，不接受逻辑文件容器或未知版本")
        for i,part in enumerate(source.parts):
            source.check()
            before = self.total
            if self.signature==V1:
                self._classic(i,part["size"])
            else:
                self._extended(i,part["size"])
            if self.total==before:
                raise Fault("EWF 段没有可复核的数据块")
        if not self.config or self.total!=self.config[0]:
            raise Fault("EWF 数据块数与整盘声明不一致")
        count,sectors,unit,blocks = self.config
        self.chunk = sectors*unit
        super().__init__(source,blocks*unit,"E01" if self.signature==V1 else "Ex01")
        self.meta.update(chunks=count,chunk_bytes=self.chunk,sector_bytes=unit,sectors=blocks,
                         container_sections=self.sections,segments=len(source.parts),
                         set_id=self.guid,compression=self.method,tables=len(self.tables),last_part_proven=True)
        self.hashes = self.declared
        self.issues = self.diagnostics

    def _geometry(self,count,sectors,unit,blocks):
        values = count,sectors,unit,blocks
        if (not sectors or unit not in (512,1024,2048,4096) or sectors*unit>MAX_CHUNK
                or not blocks or count!=(blocks+sectors-1)//sectors or self.config and self.config!=values):
            raise Fault("EWF 各段几何参数存在冲突、越界或不受支持")
        self.config = values

    def _id(self,data):
        if self.guid is not None and self.guid!=data.hex():
            raise Fault("EWF 分段集合标识不一致")
        self.guid = data.hex()

    def _hash(self,algorithm,raw):
        if any(raw):
            if self.declared.setdefault(algorithm,raw.hex())!=raw.hex():
                raise Fault(f"EWF 声明的 {algorithm} 相互冲突")

    def _mark(self):
        self.source.check()
        self.sections += 1
        if self.sections>MAX_SECTIONS:
            raise Fault("EWF 节目录过大，尚未完成读取")

    def _classic(self,i,size):
        read = self.source.read
        header = read(i,0,13)
        if header[:8]!=V1 or header[8]!=1 or int.from_bytes(header[9:11],"little")!=i+1 or any(header[11:]):
            raise Fault("E01 文件头或连续段号无效")
        pos = 13
        data_range = duplicate = None
        while pos+76<=size:
            self._mark()
            descriptor = adler(read(i,pos,76),"段描述")
            tag = descriptor[:16].split(b"\0",1)[0]
            nxt,length = struct.unpack_from("<QQ",descriptor,16)
            if tag in (b"next",b"done"):
                if (data_range or (tag==b"done")!=(i==len(self.source.parts)-1) or length not in (0,76)
                        or nxt!=pos or pos+76!=size):
                    raise Fault("E01 缺卷、多余分段或结束描述无效")
                return
            if not tag or length<76 or nxt!=pos+length or nxt>size:
                raise Fault("E01 节指针、尺寸无效或发生截断")
            start,n = pos+76,length-76
            if tag in (b"volume",b"data"):
                if n!=1052:
                    raise Fault("该 EWF 介质描述版本尚未支持")
                buf = adler(read(i,start,n),"介质描述")
                if buf[0]==0x0e:
                    raise Fault("不支持 EWF 逻辑文件描述")
                self._geometry(*struct.unpack_from("<IIIQ",buf,4))
                self._id(buf[64:80])
            elif tag==b"sectors":
                if data_range:
                    raise Fault("E01 扇区未对应块表")
                data_range,duplicate = (start,nxt),None
            elif tag in (b"table",b"table2"):
                if not 28<=n<=LIMIT:
                    raise Fault("E01 块表超过单次目录读取预算或被截断")
                buf = read(i,start,n)
                header = adler(buf[:24],"块表头")
                count = u32(header)
                base = int.from_bytes(header[8:16],"little")
                if not count or n!=28+4*count:
                    raise Fault("E01 块表条数与数据尺寸不符")
                adler(buf[24:],"块表")
                fingerprint = hashlib.sha256(buf).digest()
                if tag==b"table2":
                    if duplicate!=fingerprint:
                        raise Fault("E01 冗余块表与主表不符")
                    duplicate = None
                else:
                    if not data_range:
                        raise Fault("E01 块表缺少对应扇区数据")
                    self._table(i,count,start+24,data_range,base)
                    data_range,duplicate = None,fingerprint
            elif tag in (b"hash",b"digest"):
                if n!=(36 if tag==b"hash" else 80):
                    raise Fault("E01 哈希段长度错误")
                raw = adler(read(i,start,n),"媒体摘要")
                self._hash("md5",raw[:16])
                if tag==b"digest":
                    self._hash("sha1",raw[16:36])
            elif tag in (b"error2",b"error"):
                self.diagnostics.append(dict(segment=i+1,physical=pos,reason="存在采集错误记录，逻辑字节可能含替代数据"))
            elif tag in (b"ltree",b"ltypes"):
                raise Fault("E01 逻辑文件对象不支持按连续扇区读取")
            elif tag not in (b"header",b"header2",b"xheader",b"xhash",b"session"):
                self.diagnostics.append(dict(segment=i+1,physical=pos,section_hex=tag.hex(),reason="未解释的辅助节"))
            pos = nxt
        raise Fault("E01 缺少结束节")

    def _extended(self,i,size):
        read = self.source.read
        header = read(i,0,32)
        method = int.from_bytes(header[10:12],"little")
        if (header[:8]!=V2 or header[8:10]!=b"\2\1" or u32(header,12)!=i+1 or method not in (0,1,2)
                or i and method!=self.method):
            raise Fault("Ex01 版本、压缩方式或段序号无效")
        self.method = method
        self._id(header[16:32])
        sections = []
        pos = size-64
        while True:
            self._mark()
            buf = adler(read(i,pos,64),"Ex01 段描述")
            tag,flags,previous,n,descriptor,padding = struct.unpack_from("<IIQQII",buf)
            if flags&2 or tag==11:
                raise Fault("Ex01 节不可直接读取，保留容器原始字节")
            start = pos-n
            if (descriptor!=64 or flags&~1 or start<32 or padding>n
                    or start!=(previous+64 if previous else 32) or start%16):
                raise Fault("Ex01 反向指针、节尺寸或数据标记异常")
            if flags&1:
                digest = hashlib.md5(usedforsecurity=False)
                for p in range(start,pos,WINDOW):
                    self.source.check()
                    digest.update(read(i,p,min(WINDOW,pos-p)))
                if digest.digest()!=buf[32:48]:
                    raise Fault("Ex01 节完整性摘要不一致")
            sections.append((tag,start,n,padding))
            if not previous:
                break
            pos = previous
        if sections[0][0]!=(15 if i==len(self.source.parts)-1 else 13):
            raise Fault("Ex01 缺卷或结束标记有误")
        data_range = None
        for tag,start,n,padding in reversed(sections):
            self.source.check()
            if tag in (1,2):
                if n>WINDOW:
                    raise Fault("Ex01 介质说明单节过大")
                metadata = _metadata(read(i,start,n-padding),method)
                for k in (("ts","bp") if tag==1 else ("tb","sb")):
                    value = _positive(metadata,k)
                    if self.meta_fields.setdefault(k,value)!=value:
                        raise Fault("Ex01 分段容量声明冲突")
                if len(self.meta_fields)==4:
                    self._geometry(*(self.meta_fields[k] for k in ("tb","sb","bp","ts")))
            elif tag==3:
                if data_range:
                    raise Fault("Ex01 扇区缺少对应块表")
                data_range = (start,start+n)
            elif tag==4:
                if not data_range or not 48<=n<=LIMIT:
                    raise Fault("Ex01 扇区表缺失数据节、过长或截断")
                buf = read(i,start,n)
                first,count = struct.unpack_from("<QI",adler(buf[:20],"Ex01 表头"))
                if first!=self.total or count==0 or n!=48+count*16 or any(buf[20:32]+buf[-12:]):
                    raise Fault("Ex01 块表缺失、重复或条数有误")
                adler(buf[32:-12],"Ex01 块表")
                self._table(i,count,start+32,data_range,None)
                data_range = None
            elif tag in (8,9):
                width = 16 if tag==8 else 20
                if n!=32:
                    raise Fault("Ex01 媒体摘要尺寸无效")
                self._hash("md5" if tag==8 else "sha1",adler(read(i,start,width+4),"Ex01 摘要"))
            elif tag in (13,15):
                if start+n+64!=size or n:
                    raise Fault("Ex01 结束描述不在段尾")
            elif tag in (7,12) or tag>=32:
                raise Fault("未支持增量、非连续内存或逻辑文件的 Ex01 布局")
            elif tag not in (6,10,14,16):
                self.diagnostics.append(dict(segment=i+1,physical=start,tag=tag,
                    reason="存在采集错误表，可能含替代数据" if tag==5 else "未解释的辅助节"))
        if data_range:
            raise Fault("Ex01 扇区缺少块表")

    def _table(self,i,count,offset,region,base):
        self.bases.append(self.total)
        self.tables.append((i,self.total,count,offset,*region,base))
        self.total += count

    def locate(self,offset,length):
        chunk,within = divmod(offset,self.chunk)
        idx = bisect_right(self.bases,chunk)-1
        i,start,count,table,low,high,base = self.tables[idx]
        k = chunk-start
        if not 0<=k<count:
            raise Fault("EWF 逻辑块未在表内")
        if base is not None:
            pos = table+4*k
            pair = self.source.read(i,pos,8 if k+1<count else 4)
            raw = u32(pair)
            a = base+(raw&0x7fffffff)
            b = base+(u32(pair,4)&0x7fffffff) if k+1<count else high
            flags = 1 if raw>>31 else 2
        else:
            pos = table+16*k
            raw = self.source.read(i,pos,16)
            a,n,flags = struct.unpack("<QII",raw)
            b = a+n
            if flags not in (1,2,5):
                raise Fault("未识别的 Ex01 块标志")
        ref = dict(segment=i+1,chunk=chunk,table_offset=pos,within=within,
                   length=min(length,self.chunk-within),stored_bytes=b-a)
        if flags==5:
            if b!=a:
                raise Fault("Ex01 充填块带有非空载荷")
            return dict(ref,codec="pattern",pattern=a.to_bytes(8,"little").hex())
        if not low<=a<b<=high or b-a>MAX_CHUNK+WINDOW:
            raise Fault("EWF 块位置超过扇区数据范围")
        return dict(ref,physical=a,codec="stored_adler" if flags==2 else "zlib" if self.method==1 else "bzip2")

    def piece(self,offset,length):
        number,within = divmod(offset,self.chunk)
        if not self.cache or self.cache[0]!=number:
            info = self.locate(offset,length)
            needed = min(self.chunk,self.size-number*self.chunk)
            if info["codec"]=="pattern":
                value = (bytes.fromhex(info["pattern"])*((needed+7)//8))[:needed]
            else:
                raw = self.source.read(info["segment"]-1,info["physical"],info["stored_bytes"])
                if info["codec"]=="stored_adler":
                    value = adler(raw,"扇区数据")
                else:
                    value = inflate(raw,self.method,self.chunk)
            if len(value)!=needed:
                raise Fault("EWF 块的解码长度与介质描述不符")
            self.cache = number,value
        return self.cache[1][within:within+length]
