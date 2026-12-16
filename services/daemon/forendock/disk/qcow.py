"""QCOW2 active L1/L2 mapping and referenced host allocation checks."""
from __future__ import annotations

import struct
import zlib
from functools import lru_cache

from ..protocol import Fault
from .source import WINDOW
from .virtual import Mapped,aligned,ceil

POINTER = ((1<<56)-1)^511
COPIED = 1<<63
COMPRESSED = 1<<62


def inflated_span(data,n):
    obj = zlib.decompressobj(-12)
    try:
        value = obj.decompress(data,n+1)
    except zlib.error as exc:
        raise Fault("QCOW2 压缩簇无效") from exc
    if len(value)!=n or obj.unconsumed_tail or not obj.eof:
        raise Fault("QCOW2 压缩簇展开后缺失数据或超出边界")
    return len(data)-len(obj.unused_data)


class QCOW(Mapped):
    def __init__(self,source):
        header = source.read(0,0,104)
        version,parent,base_len,bits,size,crypt,count,l1,refs,blocks,snapshots,snap_at = struct.unpack_from(
            ">IQIIQIIQQIIQ",header,4)
        if (header[:4]!=b"QFI\xfb" or version not in (2,3) or parent or base_len or crypt
                or not 9<=bits<=21 or not count or not blocks or not size):
            raise Fault("QCOW2 头部无效，或需要父盘、外部文件或加密上下文")
        super().__init__(source,size,"QCOW2")
        self.version,self.bits,self.cluster = version,bits,1<<bits
        features,order,length = 0,4,72
        if version==3:
            features,_,_,order,length = struct.unpack_from(">QQQII",header,72)
            if (features&~16 or not 104<=length<=self.cluster or length%8 or order>6):
                raise Fault("QCOW2 含未清理状态、不兼容特性或头部长度错误")
        self.extended = bool(features&16)
        self.width = 16 if self.extended else 8
        self.stride = self.cluster//self.width
        need = ceil(size,self.cluster*self.stride)
        if count<need or self.extended and bits<14 or count*8>32*WINDOW or blocks*self.cluster>8*WINDOW:
            raise Fault("QCOW2 表容量、扩展簇大小或元数据大小不符合格式范围")
        self.reserve(0,self.cluster,"QCOW2 header")
        self.reserve(l1,aligned(count*8,self.cluster),"L1",unit=self.cluster)
        self.reserve(refs,blocks*self.cluster,"refcount table",unit=self.cluster)
        self.refs = self.read_part(refs,blocks*self.cluster)
        self.order = 1<<order
        self.ref_block = lru_cache(max(1,4*WINDOW//self.cluster))(lambda at:self.read_part(at,self.cluster))
        if snapshots:
            if not snap_at or snap_at%8:
                raise Fault("QCOW2 快照表位置不符")
            self.check_range(snap_at,40*snapshots)
            self.issues.append(dict(reason="仅解释活动 L1，未展开内部快照",snapshot_count=snapshots))
        for i,(offset,) in enumerate(struct.iter_unpack(">Q",self.refs)):
            if not i%4096:
                source.check()
            if offset:
                self.reserve(offset,self.cluster,"refcount block",unit=self.cluster)
        for at,end in self.map.execute("SELECT start,end FROM physical"):
            self.allocated(at,end-at)
        for j in range(0,need,8192):
            page = self.read_part(l1+j*8,min(8192,need-j)*8)
            for k,(entry,) in enumerate(struct.iter_unpack(">Q",page),j):
                source.check()
                if entry&~(COPIED|POINTER) or entry==COPIED:
                    raise Fault("QCOW2 L1 项使用了保留位或未分配地址")
                at = entry&POINTER
                if at:
                    self.reserve(at,self.cluster,"L2",unit=self.cluster,shared=not bool(entry&COPIED))
                    self.allocated(at,self.cluster,bool(entry&COPIED))
                    self.level_two(at)
                else:
                    self.add(self.cluster*self.stride,table_offset=l1+k*8)
        self.finish(version=version,cluster_bytes=self.cluster,extended_l2=self.extended,
                    reference_bits=self.order,header_length=length,active_l1=l1,snapshots=snapshots)

    def allocated(self,at,n,single=False):
        for key in range(at//self.cluster,ceil(at+n,self.cluster)):
            self.source.check()
            group,index = divmod(key,self.cluster*8//self.order)
            if group*8>=len(self.refs):
                raise Fault("QCOW2 引用计数表未覆盖物理簇")
            ptr = struct.unpack_from(">Q",self.refs,group*8)[0]
            if not ptr:
                raise Fault("QCOW2 物理簇缺少引用计数块")
            table = self.ref_block(ptr)
            pos,shift = divmod(index*self.order,8)
            if self.order<8:
                refs = (table[pos]>>shift)&((1<<self.order)-1)
            else:
                refs = int.from_bytes(table[pos:pos+self.order//8],"big")
            if not refs or single and refs!=1:
                raise Fault("QCOW2 使用未分配物理簇或副本计数不符")

    def level_two(self,at):
        table = self.read_part(at,self.cluster)
        for i in range(0,self.cluster,self.width):
            if self.cursor==self.size:
                break
            entry = struct.unpack_from(">Q",table,i)[0]
            mask = struct.unpack_from(">Q",table,i+8)[0] if self.extended else 0
            key = at+i
            if entry&COMPRESSED:
                low = 62-(self.bits-8)
                pos = entry&((1<<low)-1)
                count = ((entry&(COMPRESSED-1))>>low)+1
                stored = count*512-pos%512
                if entry&COPIED or mask or pos>=1<<56:
                    raise Fault("QCOW2 压缩描述符不一致")
                covered = inflated_span(self.read_part(pos,stored),self.cluster)
                self.reserve(pos,covered,"deflate",shared=True)
                self.allocated(pos,covered)
                self.add(self.cluster,pos,"deflate",stored=covered,table_offset=key)
                continue
            pos = entry&POINTER
            if (entry&~(COPIED|POINTER|1) or entry&1 and (self.extended or self.version==2)
                    or not pos and entry&COPIED):
                raise Fault("QCOW2 L2 表项的保留位或簇位置无效")
            if pos:
                self.reserve(pos,self.cluster,"data",unit=self.cluster,shared=not bool(entry&COPIED))
                self.allocated(pos,self.cluster,bool(entry&COPIED))
            if not self.extended:
                self.add(self.cluster,pos if pos and not entry&1 else None,table_offset=key)
                continue
            used = mask&0xffffffff
            if used&(mask>>32) or used and not pos:
                raise Fault("QCOW2 子簇被同时声明为零和已分配")
            unit = self.cluster//32
            j = 0
            while j<32 and self.cursor<self.size:
                present,start = (used>>j)&1,j
                while j<32 and (used>>j)&1==present:
                    j+=1
                self.add((j-start)*unit,pos+unit*start if present else None,table_offset=key,subcluster=start)
