"""UDIF v4 koly / resource-fork / blkx. Preserve sector order and independently declared checksums."""
from __future__ import annotations

import plistlib
import struct
import zlib
from xml.parsers.expat import ExpatError

from ..protocol import Fault
from .source import WINDOW,LIMIT
from .virtual import Mapped


def checksum(buf,pos):
    kind,size,value = struct.unpack_from(">III",buf,pos)
    if kind==0 and not size:
        return None
    if (kind,size)!=(2,32):
        raise Fault("UDIF 声明的校验算法暂不能复核")
    return value


def tables(data):
    if data.startswith(b"bplist"):
        raise Fault("该 UDIF 使用非 XML 资源表")
    try:
        rows = plistlib.loads(data,fmt=plistlib.FMT_XML)["resource-fork"]["blkx"]
    except (ValueError,KeyError,TypeError,AttributeError,OverflowError,ExpatError,RecursionError,plistlib.InvalidFileException) as exc:
        raise Fault("UDIF 资源表格式或 blkx 路径无效") from exc
    if not isinstance(rows,list) or not rows:
        raise Fault("UDIF 未提供块表")
    for index,row in enumerate(rows):
        raw = row.get("Data") if isinstance(row,dict) else None
        if not isinstance(raw,bytes) or len(raw)<244 or raw[:8]!=b"mish\0\0\0\1":
            raise Fault("UDIF 块表头无效")
        start,n,offset = struct.unpack_from(">3Q",raw,8)
        count = struct.unpack_from(">I",raw,200)[0]
        if 204+count*40!=len(raw) or not n:
            raise Fault("UDIF 块表数量或长度不符")
        yield start,n,offset,index,checksum(raw,64),raw


class DMG(Mapped):
    def __init__(self,source):
        end = source.parts[0]["size"]-512
        tail = source.read(0,end,512)
        version,width,flags,running,base,size = struct.unpack_from(">IIIQQQ",tail,4)
        segment,n = struct.unpack_from(">II",tail,56)
        xml,length = struct.unpack_from(">QQ",tail,216)
        variant,sectors = struct.unpack_from(">IQ",tail,488)
        if (tail[:4]!=b"koly" or version!=4 or width!=512 or running or not sectors
                or segment>1 or n>1 or not 0<length<=16*WINDOW or not size or base+size>end
                or xml+length>end or xml<base+size and base<xml+length):
            raise Fault("UDIF 分段、资源表或数据区范围无效")
        super().__init__(source,sectors*512,"UDIF")
        self.reserve(xml,length,"UDIF XML")
        self.reserve(end,512,"UDIF trailer")
        data_crc,master = checksum(tail,80),checksum(tail,352)
        if data_crc is not None:
            crc = 0
            for pos in range(base,base+size,WINDOW):
                source.check()
                crc = zlib.crc32(self.read_part(pos,min(WINDOW,base+size-pos)),crc)
            if crc!=data_crc:
                raise Fault("UDIF 原始数据区 CRC32 校验失败")
        records = list(tables(self.read_part(xml,length)))
        if master is not None:
            vector = b"".join(struct.pack(">I",r[4]) for r in records if r[4] is not None)
            if not vector or zlib.crc32(vector)!=master:
                raise Fault("UDIF 主校验与块表 CRC32 不符")
        self.accumulate = False
        self.checks = {}
        for start,num,relative,idx,declared,table in sorted(records):
            if start*512!=self.cursor or start+num>sectors:
                raise Fault("UDIF 块表覆盖不连续或越界")
            terminated = False
            for j,(kind,comment,first,count,at,stored) in enumerate(struct.iter_unpack(">IIQQQQ",table[204:])):
                if terminated:
                    raise Fault("UDIF 块表结束符后含附加描述")
                if kind==0xffffffff:
                    terminated=True
                    continue
                if kind==0x7ffffffe:
                    continue
                pos = base+relative+at
                if (not count or (first+start)*512!=self.cursor or first+count>num
                        or pos+stored>base+size):
                    raise Fault("UDIF 逻辑扇区或物理范围异常")
                info = dict(table_index=idx,run=j)
                take = count*512
                if kind in (0,2) and not stored:
                    self.add(take,**info)
                    continue
                self.reserve(pos,stored,"UDIF data")
                if kind==1 and stored==take:
                    self.add(take,pos,**info)
                elif kind in (0x80000005,0x80000006,0x80000008) and max(take,stored)<=LIMIT:
                    codec = {0x80000005:"zlib",0x80000006:"bzip2",0x80000008:"xz"}[kind]
                    self.add(take,pos,codec,stored=stored,**info)
                else:
                    raise Fault(f"UDIF 块 {j} 未支持的编码或长度 {kind:#x}")
            if not terminated or self.cursor!=(start+num)*512:
                raise Fault("UDIF 块表缺失结束符或未全部映射")
            self.checks[self.cursor]=declared
        self.finish(version=version,variant=variant,flags=flags,segment_id=tail[64:80].hex(),
                    data_crc32=data_crc,master_crc32=master,table_count=len(records))

    def verify(self,progress):
        self.accumulate = True
        self.running = 0
        try:
            return super().verify(progress)
        finally:
            self.accumulate = False

    def piece(self,offset,length):
        data = super().piece(offset,length)
        if self.accumulate:
            self.running = zlib.crc32(data,self.running)
            end = offset+len(data)
            if end in self.checks:
                if self.checks[end] is not None and self.running!=self.checks[end]:
                    raise Fault("UDIF 声明的逻辑分区校验不符")
                self.running = 0
        return data
