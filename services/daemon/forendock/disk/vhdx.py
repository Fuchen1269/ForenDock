"""MS-VHDX 1.0. Validate redundant headers and regions, then map a standalone clean BAT."""
from __future__ import annotations

import struct
from uuid import UUID

from ..native.crc32c import crc32c
from ..protocol import Fault
from .source import WINDOW as MB
from .virtual import Mapped,ceil

BAT = "2dc27766-f623-4200-9d64-115e9bfd4a08"
META = "8b7ca206-4790-4b9a-b8fe-575f050f886e"
ITEMS = {
    "caa16737-fa36-4d43-b3b6-33f0aa44e76b":("parameters",8,4),
    "2fa54224-cd1b-4876-b211-5dbed83bf4b8":("size",8,6),
    "beca12ab-b2e6-4523-93ef-c309e000c746":("id",16,6),
    "8141bf1d-a96f-4709-ba47-f233a8faab5f":("logical",4,6),
    "cda348c7-445d-4471-9cc9-e9885251c556":("physical",4,6),
}


def checked(data,magic):
    return data[:4]==magic and crc32c(data[:4]+bytes(4)+data[8:])==int.from_bytes(data[4:8],"little")


def regions(data):
    count = struct.unpack_from("<I",data,8)[0]
    if not 2<=count<=2047:
        raise Fault("VHDX 区域表长度无效")
    info = {}
    for j in range(count):
        raw,at,length,flags = struct.unpack_from("<16sQII",data,16+j*32)
        guid = str(UUID(bytes_le=raw))
        if (guid in info or at<MB or at%MB or not length or length%MB or flags&~1
                or bool(flags&1)!=(guid in (BAT,META))):
            raise Fault("VHDX 区域重复、未对齐或有未知必要区域")
        info[guid]=(at,length)
    if not {BAT,META}<=info.keys():
        raise Fault("VHDX 缺少 BAT 或元数据区域")
    return info


def metadata(source,offset,length):
    data = source.read(0,offset,65536)
    count = struct.unpack_from("<H",data,10)[0]
    if data[:8]!=b"metadata" or count>2047:
        raise Fault("VHDX 元数据表头错误")
    entries,spans,seen = {},[],set()
    for j in range(count):
        raw,pos,n,flags = struct.unpack_from("<16sIII",data,32+j*32)
        guid = str(UUID(bytes_le=raw))
        if guid in seen or pos+n>length or n and pos<65536 or n>MB or flags&~7:
            raise Fault("VHDX 元数据项有重复、越界或标志未知")
        seen.add(guid)
        if n:
            spans.append((pos,pos+n))
        if guid in ITEMS:
            key,size,expected = ITEMS[guid]
            if flags!=expected or size!=n:
                raise Fault("VHDX 必要项的长度或标志错误")
            entries[key]=source.read(0,offset+pos,n)
        elif flags&4 or guid=="a8d35f2d-b30b-454d-abf7-d3d84834ab0c":
            raise Fault("VHDX 包含父盘或未知必要元数据")
    if len(entries)!=len(ITEMS):
        raise Fault("VHDX 必要项缺失")
    spans.sort()
    if any(a[1]>b[0] for a,b in zip(spans,spans[1:])):
        raise Fault("VHDX 元数据值重叠")
    return entries


class VHDX(Mapped):
    def __init__(self,source):
        if source.read(0,0,8)!=b"vhdxfile":
            raise Fault("VHDX 标志值不同")
        headers = []
        for at in (65536,131072):
            head = source.read(0,at,4096)
            if checked(head,b"head"):
                headers.append((struct.unpack_from("<Q",head,8)[0],head))
        if not headers or len(headers)>1 and headers[0][0]==headers[1][0]:
            raise Fault("VHDX 活动文件头不唯一或校验失败")
        sequence,current = max(headers)
        log_version,revision,length,where = struct.unpack_from("<HHIQ",current,64)
        if (log_version or revision!=1 or length%MB or not length or any(current[48:64])):
            raise Fault("VHDX 保留未回放日志或不支持的头部版本")
        tables = []
        for at in (196608,262144):
            raw = source.read(0,at,65536)
            if checked(raw,b"regi"):
                tables.append(regions(raw))
        if not tables or len(tables)>1 and tables[0]!=tables[1]:
            raise Fault("VHDX 区域表校验失败或两份索引不同")
        table = tables[0]
        entries = metadata(source,*table[META])
        size = int.from_bytes(entries["size"],"little")
        block,flags = struct.unpack("<II",entries["parameters"])
        logical,physical = (int.from_bytes(entries[k],"little") for k in ("logical","physical"))
        if (flags&~1 or logical not in (512,4096) or physical not in (512,4096)
                or not MB<=block<=256*MB or block&(block-1) or size%logical or size>64*1024**4):
            raise Fault("VHDX 差分盘或虚拟几何无效")
        super().__init__(source,size,"VHDX")
        self.reserve(0,MB,"VHDX header")
        self.reserve(where,length,"VHDX log",unit=MB)
        for key,(at,n) in table.items():
            self.reserve(at,n,key,unit=MB)
        if len(headers)!=2 or len(tables)!=2:
            self.issues.append(dict(reason="VHDX 主备结构中存在损坏副本",headers=len(headers),regions=len(tables)))
        stride = (1<<23)*logical//block
        payload = ceil(size,block)
        n = payload+(payload-1)//stride
        bat,bytes_total = table[BAT]
        if bytes_total<n*8:
            raise Fault("VHDX BAT 长度不足")
        absent = 0
        for j in range(0,n,8192):
            buf = self.read_part(bat+j*8,min(n-j,8192)*8)
            for k,(entry,) in enumerate(struct.iter_unpack("<Q",buf),j):
                if k%(stride+1)==stride:
                    if entry:
                        raise Fault("VHDX 非差分盘不应引用扇区位图")
                    continue
                pos,state = entry&~(MB-1),entry&7
                if entry&(MB-8) or state not in (0,2,6) or state==0 and pos or state==6 and not pos:
                    raise Fault("VHDX BAT 包含未定义、部分分配或无效块")
                if pos:
                    self.reserve(pos,block,"payload",unit=MB)
                if state==0:
                    absent+=1
                self.add(block,pos if state==6 else None,table_offset=bat+k*8,bat_state=state)
        if absent:
            self.issues.append(dict(reason="未分配的 VHDX 块按零解释，未证明物理介质内容",blocks=absent))
        self.finish(block_bytes=block,logical_sector=logical,physical_sector=physical,sequence=str(sequence),
                    disk_id=str(UUID(bytes_le=entries["id"])),bat=bat,unallocated=absent,
                    type="fixed" if flags&1 else "dynamic")
