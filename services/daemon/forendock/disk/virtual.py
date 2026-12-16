"""Bounded, seekable mappings for standalone virtual disks. No external references are resolved."""
from __future__ import annotations

import bz2
import json
import lzma
import sqlite3
import struct
import zlib
from contextlib import closing

from ..protocol import Fault,encode
from .source import Image,LIMIT,WINDOW


def ceil(n,unit):
    return (n+unit-1)//unit


def aligned(n,unit):
    return ceil(n,unit)*unit


def unpack(data,kind,n):
    if not 0<n<=LIMIT:
        raise Fault("虚拟盘解压块越过内存窗口")
    try:
        if kind=="xz":
            obj = lzma.LZMADecompressor(memlimit=64*WINDOW)
        elif kind=="bzip2":
            obj = bz2.BZ2Decompressor()
        else:
            obj = zlib.decompressobj(-12 if kind=="deflate" else zlib.MAX_WBITS)
        raw = obj.decompress(data,n+1)
        if len(raw)!=n or not obj.eof and kind!="deflate":
            raise Fault("虚拟盘压缩块长度不同或未完整结束")
        if kind=="deflate" and not obj.eof and obj.unconsumed_tail:
            raise Fault("QCOW2 压缩流超出逻辑簇")
        if kind!="deflate" and obj.unused_data:
            raise Fault("虚拟盘压缩流有尾随字节")
        return raw
    except (EOFError,OSError,ValueError,zlib.error,lzma.LZMAError) as exc:
        raise Fault("虚拟盘压缩数据损坏") from exc


class Mapped(Image):
    def __init__(self,source,capacity,fmt):
        super().__init__(source,capacity,fmt)
        self.total = source.parts[0]["size"]
        if capacity>max(2048*WINDOW,self.total*4096) and not source.spec.get("expected_bytes"):
            raise Fault("稀疏盘逻辑展开量很大，请提供核实过的逻辑总长度再读取")
        self.map = source.resources.enter_context(closing(sqlite3.connect("")))
        self.map.execute("CREATE TABLE mapping(begin INTEGER PRIMARY KEY,length,offset,codec,stored,segment,info)")
        self.map.execute("CREATE TABLE physical(segment,start,end,kind,PRIMARY KEY(segment,start)) WITHOUT ROWID")
        self.cursor = 0
        self.last = self.cache = None
        self.meta.update(segments=len(source.parts),last_part_proven=True)

    def read_part(self,offset,n,i=0):
        return self.source.read(i,offset,n)

    def check_range(self,offset,size,unit=1,i=0):
        if offset<0 or size<=0 or offset%unit or offset+size>self.source.parts[i]["size"]:
            raise Fault("虚拟盘数据块或元数据区域未对齐、越界")

    def reserve(self,at,size,label,*,unit=1,i=0,shared=False):
        self.check_range(at,size,unit,i)
        hit = self.map.execute("SELECT start,end,kind FROM physical WHERE segment=? AND start<? ORDER BY start DESC LIMIT 1",
                               (i,at+size)).fetchone()
        if hit and hit[1]>at:
            if shared and hit==(at,at+size,label):
                return
            raise Fault(f"虚拟盘范围重叠：{label} / {hit[2]}")
        self.map.execute("INSERT INTO physical VALUES(?,?,?,?)",(i,at,at+size,label))

    def add(self,length,at=None,codec="raw",*,stored=None,i=0,**info):
        self.source.check()
        if self.cursor>=self.size or length<=0:
            raise Fault("虚拟盘逻辑区间重叠或为空")
        if at is None:
            codec = "zero"
        else:
            self.check_range(at,stored or length,1,i)
        size = min(length,self.size-self.cursor)
        if size<length and stored:
            info["block_bytes"]=length
        self.map.execute("INSERT INTO mapping VALUES(?,?,?,?,?,?,?)",
                         (self.cursor,size,at,codec,stored,i+1,encode(info).decode()))
        self.cursor+=size

    def finish(self,**info):
        if self.cursor!=self.size:
            raise Fault("虚拟盘逻辑区间未覆盖全部容量")
        self.map.commit()
        self.meta.update(info,mapped_runs=self.map.execute("SELECT count(*) FROM mapping").fetchone()[0])

    def locate(self,offset,length):
        if not self.last or not self.last[0]<=offset<self.last[0]+self.last[1]:
            self.last = self.map.execute("SELECT * FROM mapping WHERE begin<=? ORDER BY begin DESC LIMIT 1",
                                         (offset,)).fetchone()
        if not self.last:
            raise Fault("逻辑扇区缺失映射")
        start,n,at,codec,stored,segment,info = self.last
        delta = offset-start
        out = dict(segment=segment,codec=codec,length=min(length,n-delta),physical=at,**json.loads(info))
        if stored:
            out.update(stored_bytes=stored,inner=delta,block_bytes=out.get("block_bytes",n))
        elif at is not None:
            out["physical"]+=delta
        return out

    def piece(self,offset,length):
        loc = self.locate(offset,length)
        at,n,kind,i = loc["physical"],loc["length"],loc["codec"],loc["segment"]-1
        if at is None:
            return bytes(n)
        if kind=="raw":
            return self.read_part(at,n,i)
        key = (i,at,loc["stored_bytes"],loc["block_bytes"],kind)
        if self.cache is None or self.cache[0]!=key:
            data = self.read_part(at,loc["stored_bytes"],i)
            self.cache = key,unpack(data,kind,loc["block_bytes"])
        pos = loc["inner"]
        return self.cache[1][pos:pos+n]


def check_vhd(buf,offset):
    if (~(sum(buf[:offset])+sum(buf[offset+4:]))&0xffffffff)!=int.from_bytes(buf[offset:offset+4],"big"):
        raise Fault("VHD 校验和错误")


class VHD(Mapped):
    def __init__(self,source):
        end = source.parts[0]["size"]-512
        footer = source.read(0,end,512)
        check_vhd(footer,64)
        flags,version,header = struct.unpack_from(">IIQ",footer,8)
        capacity,geom,kind = struct.unpack_from(">QII",footer,48)
        if (footer[:8]!=b"conectix" or flags&2==0 or flags&~3 or version!=65536 or end%512
                or capacity%512 or kind not in (2,3)):
            raise Fault("不支持此 VHD 引导、版本、容量或差分类型")
        super().__init__(source,capacity,"VHD")
        self.reserve(end,512,"footer")
        if kind==2:
            if header!=0xffffffffffffffff or capacity!=end:
                raise Fault("固定 VHD 页脚位置或逻辑长度有误")
            self.add(capacity,0)
        else:
            self.reserve(0,512,"footer copy")
            if self.read_part(0,512)!=footer:
                raise Fault("动态 VHD 首尾页脚副本不同")
            self.reserve(header,1024,"dynamic header",unit=512)
            data = self.read_part(header,1024)
            check_vhd(data,36)
            nxt,bat,revision,count,block = struct.unpack_from(">QQIII",data,8)
            bits = aligned(ceil(block//512,8),512)
            if (data[:8]!=b"cxsparse" or nxt!=0xffffffffffffffff or revision!=65536
                    or not 512<=block<=1<<31 or block&(block-1) or count!=ceil(capacity,block)
                    or any(data[40:56])):
                raise Fault("VHD 动态头无效或引用外部父盘")
            self.reserve(bat,aligned(count*4,512),"BAT",unit=512)
            self.meta.update(block_bytes=block,bat=bat)
            for j in range(0,count,16384):
                page = self.read_part(bat+j*4,min(count-j,16384)*4)
                for k,(sector,) in enumerate(struct.iter_unpack(">I",page),j):
                    if sector==0xffffffff:
                        self.add(block,table_offset=bat+k*4)
                        continue
                    pos = sector*512
                    self.reserve(pos,bits+block,"VHD data")
                    bitmap = self.read_part(pos,bits)
                    self.region(pos,bits,bitmap,min(block,capacity-self.cursor)//512,bat+k*4)
        self.finish(type="fixed" if kind==2 else "dynamic",geometry=geom,saved_state=footer[84],
                    uuid=footer[68:84].hex())

    def region(self,pos,bits,bitmap,sectors,entry):
        i = 0
        while i<sectors:
            present = bool(bitmap[i//8]&(128>>(i%8)))
            start = i
            while i<sectors and bool(bitmap[i//8]&(128>>(i%8)))==present:
                if i%8==0 and i+8<=sectors and bitmap[i//8]==(255 if present else 0):
                    i+=8
                else:
                    i+=1
            self.add((i-start)*512,pos+bits+start*512 if present else None,table_offset=entry,bitmap_offset=pos)
