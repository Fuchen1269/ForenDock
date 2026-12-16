"""Self-contained VMware sparse grains or explicitly supplied extents. No filesystem name lookup."""
from __future__ import annotations

import re
import struct
from pathlib import PurePosixPath

from ..protocol import Fault
from .source import LIMIT,WINDOW
from .virtual import Mapped,aligned,ceil

SECTOR = 512
EXTENT = re.compile(rb'(RW|RDONLY|NOACCESS)\s+([0-9]{1,18})\s+([^\s]+)(?:\s+"([^"]+)")?(?:\s+([0-9]{1,18}))?\s*',re.I)


def descriptor(data):
    body,_,tail = data.partition(b"\0")
    if any(tail):
        raise Fault("VMDK 描述符中包含未解释的尾部内容")
    settings,extents = {},[]
    for line in body.splitlines():
        value = line.strip()
        if not value or value.startswith(b"#"):
            continue
        m = EXTENT.fullmatch(value)
        if m:
            access,n,kind,name,offset = m.groups()
            kind = kind.upper()
            if (access.upper()==b"NOACCESS" or int(n)==0 or kind not in (b"FLAT",b"SPARSE",b"ZERO")
                    or (kind==b"ZERO")!=bool(not name) or offset and kind!=b"FLAT"):
                raise Fault("VMDK 区段不可读取或类型暂不支持")
            extents.append((kind,int(n)*SECTOR,name,int(offset or 0)*SECTOR))
            continue
        key,eq,item = value.partition(b"=")
        key = key.strip().lower()
        if not eq or key in settings:
            raise Fault("VMDK 描述符重复或存在未识别行")
        settings[key]=item.strip().strip(b'"')
    if not extents or settings.get(b"version") not in (b"1",b"2"):
        raise Fault("VMDK 缺少区段或描述符版本错误")
    if settings.get(b"parentcid",b"").lower()!=b"ffffffff" or b"parentfilenamehint" in settings:
        raise Fault("差分 VMDK 需要外部父盘")
    return settings,extents


class VMDK(Mapped):
    def __init__(self,source):
        header = source.read(0,0,min(512,source.parts[0]["size"]))
        if header[:4]==b"KDMV" and len(header)==512:
            if len(source.parts)!=1:
                raise Fault("分段 VMDK 请先指定描述符，再给出有序数据段")
            size = int.from_bytes(header[12:20],"little")*512
            super().__init__(source,size,"VMDK")
            self.sparse(0,size)
            self.finish(type="sparse")
            return
        if source.parts[0]["size"]>WINDOW:
            raise Fault("VMDK 描述符超出本次解析窗口")
        config,spans = descriptor(source.read(0,0,source.parts[0]["size"]))
        super().__init__(source,sum(s[1] for s in spans),"VMDK")
        j = 0
        for kind,size,name,offset in spans:
            if kind==b"ZERO":
                self.add(size,descriptor=1)
                continue
            j+=1
            # Compare the requested label to a registered name only, never interpret a descriptor path.
            if (j>=len(source.parts) or any(c in name for c in (b"/",b"\\",b":"))
                    or PurePosixPath(source.parts[j]["relative"]).name.encode()!=name):
                raise Fault("请按描述符顺序显式选择登记在同一目录的 VMDK 区段")
            if kind==b"FLAT":
                self.add(size,offset,i=j,descriptor=1)
            else:
                self.sparse(j,size)
        if j+1!=len(source.parts):
            raise Fault("VMDK 区段数量与指定输入不同")
        self.finish(type=config.get(b"createtype",b"").decode("ascii","replace"),extent_count=len(spans))

    def sparse(self,index,capacity):
        total = self.source.parts[index]["size"]
        header = self.read_part(0,512,index)
        version,flags,sectors,grain,descriptor_at,desc_sectors,entries,backup,gd,overhead = struct.unpack_from(
            "<IIQQQQIQQQ",header,4)
        method = int.from_bytes(header[77:79],"little")
        if (header[:4]!=b"KDMV" or version not in (1,2,3) or flags&~0x30007 or header[72]
                or sectors*512!=capacity or not 8<=grain<=65536 or grain&(grain-1)
                or entries!=512 or not 0<overhead<=total//512 or flags&1 and header[73:77]!=b"\n \r\n"
                or bool(flags&65536)!=(method==1) or method not in (0,1)):
            raise Fault("VMDK 稀疏头、换行标志、簇几何或压缩类型不受支持")
        self.reserve(0,512,"header",i=index)
        if descriptor_at or desc_sectors:
            if not descriptor_at or desc_sectors*512>WINDOW or not desc_sectors:
                raise Fault("VMDK 内嵌描述符范围无效")
            self.reserve(descriptor_at*512,desc_sectors*512,"descriptor",i=index)
            _,spans = descriptor(self.read_part(descriptor_at*512,desc_sectors*512,index))
            if len(spans)!=1 or spans[0][:2]!=(b"SPARSE",capacity):
                raise Fault("VMDK 内嵌描述符与稀疏头不同")
        elif not index:
            self.issues.append(dict(reason="缺少内嵌描述符，无法确认稀疏区段是否属于差分盘"))
        if gd==2**64-1:
            self.reserve(total-1536,1536,"footer",unit=512,i=index)
            tail = self.read_part(total-1536,1536,index)
            if (struct.unpack_from("<II",tail,8)!=(0,3) or tail[512:568]!=header[:56]
                    or tail[576:591]!=header[64:79] or any(tail[1024:])):
                raise Fault("VMDK 流式页脚或结束标志无效")
            gd = int.from_bytes(tail[568:576],"little")
        grain_bytes = grain*512
        count = ceil(sectors,grain*entries)
        dirbytes = aligned(count*4,512)

        def directory(at):
            if not at or dirbytes>LIMIT:
                raise Fault("VMDK 粒度目录为空或超出读取窗口")
            self.reserve(at*512,dirbytes,"grain directory",i=index)
            return self.read_part(at*512,dirbytes,index)

        def table(data,j):
            n = struct.unpack_from("<I",data,j*4)[0]
            if not n:
                return bytes(entries*4),0
            self.reserve(n*512,entries*4,"grain table",i=index)
            return self.read_part(n*512,entries*4,index),n*512

        active = directory(gd)
        other = directory(backup) if flags&2 else None
        begin = self.cursor
        for j in range(count):
            data,pos = table(active,j)
            if other is not None and table(other,j)[0]!=data:
                raise Fault("VMDK 冗余粒度表与主表不同")
            for k,(unit,) in enumerate(struct.iter_unpack("<I",data)):
                if self.cursor>=begin+capacity:
                    break
                length = min(grain_bytes,begin+capacity-self.cursor)
                origin = pos+4*k if pos else gd*512+4*j
                if not unit or unit==1 and flags&4:
                    self.add(length,i=index,table_offset=origin)
                elif unit<overhead:
                    raise Fault("VMDK 数据指向元数据区")
                elif method:
                    lba,n = struct.unpack("<QI",self.read_part(unit*512,12,index))
                    if not 0<n<=LIMIT or lba*512!=self.cursor-begin or length!=grain_bytes:
                        raise Fault("VMDK 压缩标志逻辑位置或长度不符")
                    self.reserve(unit*512,aligned(12+n,512),"compressed grain",i=index)
                    self.add(length,unit*512+12,"zlib",i=index,stored=n,table_offset=origin)
                else:
                    self.reserve(unit*512,grain_bytes,"grain",i=index)
                    self.add(length,unit*512,i=index,table_offset=origin)
        if not index:
            self.meta.update(grain_bytes=grain_bytes,compression=method,version=version,flags=flags)
