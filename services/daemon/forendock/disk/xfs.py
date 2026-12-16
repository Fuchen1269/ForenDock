"""Big-endian XFS v4/v5. Convert AG-relative addresses before reading any file data."""
from __future__ import annotations

import stat
import struct

from ..native.crc32c import crc32c
from ..protocol import Fault
from .readonly_fs import Tree

MAX_NODES = 65536
LOCAL,EXTENTS,BTREE = 1,2,3


def be(buf,offset,size=4):
    if offset<0 or offset+size>len(buf):
        raise Fault("XFS 记录截断")
    return int.from_bytes(buf[offset:offset+size],"big")


def verified(buf,pos):
    return crc32c(buf[:pos]+bytes(4)+buf[pos+4:])==int.from_bytes(buf[pos:pos+4],"little")


def power(n,lo,hi):
    return lo<=n<=hi and not n&(n-1)


def timestamp(buf,pos,big):
    if big:
        sec,ns = divmod(be(buf,pos,8),10**9)
        sec-=1<<31
    else:
        sec,ns = struct.unpack_from(">iI",buf,pos)
    if ns>=10**9:
        raise Fault("XFS 时间戳纳秒部分越界")
    return dict(seconds=sec,nanoseconds=ns)


class XFS(Tree):
    def __init__(self,image,part,catalog):
        super().__init__(image,part,catalog)
        sb = self.read(0,512)
        self.block,self.blocks = struct.unpack_from(">IQ",sb,4)
        self.root = be(sb,56,8)
        self.agblocks,self.agcount = struct.unpack_from(">II",sb,84)
        version,self.sector,self.width,per_block = struct.unpack_from(">4H",sb,100)
        self.version = version&15
        self.iplog,self.aglog = sb[123:125]
        self.dirblock = self.block<<sb[192]
        self.ftype = bool(be(sb,216)&1 if self.version==5 else be(sb,200)&0x200)
        if (sb[:4]!=b"XFSB" or self.version not in (4,5) or not power(self.block,512,65536)
                or not power(self.sector,512,self.block) or not power(self.width,256,min(2048,self.block))
                or not self.root or (1<<self.iplog)*self.width!=self.block
                or per_block not in (0,1<<self.iplog) or self.dirblock>65536
                or not self.agblocks or self.aglog!=(self.agblocks-1).bit_length()
                or not 1<=self.agcount<=MAX_NODES or self.blocks*self.block>self.length
                or not (self.agcount-1)*self.agblocks<self.blocks<=self.agcount*self.agblocks):
            raise Fault("XFS 超级块版本、AG 几何参数或 inode 宽度不符")
        if self.version==5 and not verified(self.read(0,self.sector),224):
            raise Fault("XFS v5 超级块 CRC32C 校验失败")
        if sb[126]:
            raise Fault("XFS 创建过程未完成")
        self.length = self.blocks*self.block
        self.uuid = sb[32:48]
        self.meta_uuid = sb[248:264] if be(sb,216)&4 else self.uuid
        self.inode_blocks = set()
        self.nodes = 0
        label = sb[108:120].rstrip(b"\0").decode("utf-8","replace")
        catalog.volume.update(version=self.version,block_bytes=self.block,blocks=self.blocks,sector_bytes=self.sector,
                              agblocks=self.agblocks,agcount=self.agcount,inode_bytes=self.width,
                              agblklog=self.aglog,inopblog=self.iplog,rootino=self.root,label=label,
                              uuid=self.uuid.hex(),crc_verified=self.version==5,ftype=self.ftype,
                              directory_block_bytes=self.dirblock,case_sensitive=True)
        self.reserved = (4*self.sector+self.block-1)//self.block
        if self.blocks-(self.agcount-1)*self.agblocks<self.reserved:
            raise Fault("XFS 最后一个 AG 无法容纳保留元数据")
        for ag in range(self.agcount):
            catalog.claim(self.start+ag*self.agblocks*self.block,self.reserved*self.block,0)
        log,blocks = be(sb,48,8),be(sb,96)
        if log and blocks:
            catalog.claim(self.fsb(log,blocks),blocks*self.block,0)

    def fsb(self,number,n=1):
        ag,b = divmod(number,1<<self.aglog)
        if ag>=self.agcount or b<self.reserved or n<1 or b+n>self.agblocks:
            raise Fault("XFS fsblock 指向 AG 头或跨越 AG 边界")
        return self.pos((ag*self.agblocks+b)*self.block,n*self.block)

    def inode(self,ino):
        number,slot = divmod(ino,1<<self.iplog)
        block = self.fsb(number)
        if block not in self.inode_blocks:
            self.index.claim(block,self.block,0)
            self.inode_blocks.add(block)
        at = block+slot*self.width
        raw = self.image.at(at,self.width)
        mode,version,fmt = struct.unpack_from(">HBB",raw,2)
        if (raw[:2]!=b"IN" or version not in (1,2,3) or (version==3)!=(self.version==5)
                or not stat.S_IFMT(mode)):
            raise Fault("XFS dinode 签名、版本或模式错误")
        if version==3 and (not verified(raw,100) or be(raw,152,8) not in (0,ino)
                           or raw[160:176] not in (bytes(16),self.meta_uuid)):
            raise Fault("XFS v3 dinode CRC32C、inode 号或 UUID 不符")
        size = be(raw,56,8)
        core = 176 if version==3 else 100
        end = core+raw[82]*8 if raw[82] else len(raw)
        if end>len(raw) or size>=2**63:
            raise Fault("XFS 数据 fork 或 inode 长度越界")
        flags2 = be(raw,120,8) if version==3 else 0
        times = {key:timestamp(raw,pos,flags2&8) for key,pos in (("atime",32),("mtime",40),("ctime",48))}
        if version==3:
            times["crtime"] = timestamp(raw,144,flags2&8)
        node = dict(inode=ino,inode_offset=at,inode_version=version,mode=mode,uid=be(raw,8),gid=be(raw,12),
                    links=be(raw,6,2) if version==1 else be(raw,16),bytes=size,flags=be(raw,90,2),
                    directory=stat.S_ISDIR(mode),times_raw=times,crc_verified=version==3,
                    fork_format=fmt,nextents=be(raw,24,8) if flags2&16 else be(raw,76),
                    _fork=raw[core:end],_fork_pos=at+core)
        if node["flags"]&1:
            node["reason"] = "XFS 实时设备数据不能按本盘块寻址"
        elif fmt==LOCAL:
            if size>end-core:
                raise Fault("XFS 内联数据越过 fork")
            if stat.S_ISLNK(mode):
                node["inline_target_hex"] = raw[core:core+size].hex()
            elif not node["directory"]:
                node["reason"] = "XFS 常规文件不支持 LOCAL 格式"
        elif (node["directory"] or stat.S_ISREG(mode)) and fmt not in (EXTENTS,BTREE):
            node["reason"] = "未支持此 XFS 数据 fork 格式"
        return node

    def tree(self,buf,level,owner,ino,seen,lo=0,hi=1<<54):
        root = level is None
        if root:
            header,depth,count = 4,be(buf,0,2),be(buf,2,2)
        else:
            if buf[:4] not in (b"BMAP",b"BMA3"):
                raise Fault("XFS BMBT 块签名无效")
            header = 72 if buf[:4]==b"BMA3" else 24
            depth,count = struct.unpack_from(">HH",buf,4)
            if depth!=level:
                raise Fault("XFS BMBT 层级不一致")
        capacity = (len(buf)-header)//16
        if depth>5 or not 1<=count<=capacity or root and not depth:
            raise Fault("XFS BMBT 层级、记录数或节点容量无效")
        if not depth:
            yield from self.leaf(buf[header:],count,lo,hi)
            return
        for i in range(count):
            key = be(buf,header+8*i,8)
            end = be(buf,header+8*(i+1),8) if i+1<count else hi
            ptr = be(buf,header+8*(capacity+i),8)
            if not lo<=key<end<=hi or ptr in seen or self.nodes>=MAX_NODES:
                raise Fault("XFS BMBT 索引重叠、回环或超过节点上限")
            self.nodes+=1
            seen.add(ptr)
            pos = self.fsb(ptr)
            self.index.claim(pos,self.block,owner,f"bmbt/{ino}")
            yield from self.tree(self.image.at(pos,self.block),depth-1,owner,ino,seen,key,end)

    def leaf(self,buf,count,lo=0,hi=1<<54):
        if count>len(buf)//16:
            raise Fault("XFS extent 表超出数据 fork")
        for i in range(count):
            record = be(buf,i*16,16)
            offset = (record>>73)&((1<<54)-1)
            fsblock = (record>>21)&((1<<52)-1)
            n = record&0x1fffff
            if not n or offset<lo or offset+n>hi:
                raise Fault("XFS extent 文件区间无效")
            yield offset,fsblock,n,record>>127
            lo = offset+n

    def mapped(self,node,owner):
        fork,ino = node["_fork"],node["inode"]
        count = node["nextents"]
        if count>MAX_NODES:
            raise Fault("XFS extent 数量超限")
        it = (self.leaf(fork,count) if node["fork_format"]==EXTENTS else
              self.tree(fork,None,owner,ino,set()))
        size = node["bytes"]
        for logical,block,n,unwritten in it:
            count-=1
            if count<0:
                raise Fault("XFS BMBT 叶记录多于声明数量")
            pos = self.fsb(block,n)
            self.index.claim(pos,n*self.block,owner,f"data/{ino}")
            start = logical*self.block
            if start>=size:
                continue
            take = min(size-start,n*self.block)
            if unwritten:
                self.index.record("history",dict(state="UNINITIALIZED",entry=owner,partition=self.part,
                                                inode=ino,offset=pos,bytes=take))
            yield start,None if unwritten else pos,take
        if count:
            raise Fault("XFS BMBT 叶记录数不足")

    def file_map(self,node,owner):
        current = 0
        for start,pos,n in self.mapped(node,owner):
            if start>current:
                yield None,start-current
            yield pos,n
            current = start+n
        if current<node["bytes"]:
            yield None,node["bytes"]-current

    def shortform(self,node):
        raw = node["_fork"][:node["bytes"]]
        if len(raw)<2:
            raise Fault("XFS shortform 目录头截断")
        width = 8 if raw[1] else 4
        pos = 2+width
        for _ in range(raw[0]):
            length = be(raw,pos,1)
            begin = pos+3
            after = begin+length
            ino = be(raw,after+int(self.ftype),width)
            yield ino,raw[begin:after],node["_fork_pos"]+pos,raw[after] if self.ftype else 0
            pos = after+int(self.ftype)+width
        if pos!=len(raw):
            raise Fault("XFS shortform 目录与声明长度不符")

    def dirents(self,raw,locations):
        magic = raw[:4]
        if magic not in (b"XD2B",b"XDB3",b"XD2D",b"XDD3"):
            raise Fault("XFS 目录数据块类型错误")
        pos = 64 if magic[-1:]==b"3" else 16
        end = len(raw)
        if magic in (b"XD2B",b"XDB3"):
            count,stale = struct.unpack_from(">II",raw,end-8)
            end-=8+count*8
            if end<pos or stale>count:
                raise Fault("XFS 目录尾部索引越界")
        while pos<end:
            if be(raw,pos,2)==0xffff:
                length = be(raw,pos+2,2)
                if length<8 or length%8 or pos+length>end:
                    raise Fault("XFS 空闲目录槽长度无效")
            else:
                ino = be(raw,pos,8)
                if not ino and not any(raw[pos:end]):
                    break
                n = be(raw,pos+8,1)
                length = (11+n+int(self.ftype)+7)&~7
                if not ino or not n or pos+length>end:
                    raise Fault("XFS 目录槽越界")
                kind = raw[pos+9+n] if self.ftype else 0
                at = locations[pos//self.block]+pos%self.block
                yield ino,raw[pos+9:pos+9+n],at,kind
            pos+=length

    def children(self,node,owner):
        if node["fork_format"]==LOCAL:
            yield from self.shortform(node)
            return
        chunks,positions = [],[]
        following = 0
        for start,at,n in self.mapped(node,owner):
            if at is None or n%self.block or (start!=following and (chunks or start%self.dirblock)):
                raise Fault("XFS 目录块不完整或未初始化")
            self.directory_budget(n)
            for pos in range(at,at+n,self.block):
                chunks.append(self.image.at(pos,self.block))
                positions.append(pos)
                if len(chunks)*self.block==self.dirblock:
                    yield from self.dirents(b"".join(chunks),positions)
                    chunks,positions = [],[]
            following = start+n
        if chunks or following!=node["bytes"]:
            raise Fault("XFS 目录分配范围截断")

    def free_ranges(self):
        """Only AGF block-number btree leaves establish free space, never absence of a file claim."""
        for ag in range(self.agcount):
            base = self.start+ag*self.agblocks*self.block
            length = min(self.agblocks,self.blocks-ag*self.agblocks)
            agf = self.image.at(base+self.sector,self.sector)
            root,levels = be(agf,16),be(agf,28)
            if (agf[:4]!=b"XAGF" or be(agf,8)!=ag or be(agf,12)!=length or not 1<=levels<=6
                    or self.version==5 and not verified(agf,216)):
                raise Fault("XFS AGF 未提供可核对的空闲块树")
            previous = self.reserved
            total = 0
            for block,n in self.bno(base,root,levels-1,length,set()):
                if block<previous or not n or block+n>length:
                    raise Fault("XFS 空闲范围重叠或越过 AG")
                previous = block+n
                total+=n
                yield base+block*self.block,base+previous*self.block
            if total!=be(agf,52):
                raise Fault("XFS 空闲树与 AGF 声明不一致")

    def bno(self,base,block,level,length,seen):
        self.check()
        if block in seen or self.nodes>=MAX_NODES or not self.reserved<=block<length:
            raise Fault("XFS 空闲树越界或回环")
        self.nodes+=1
        seen.add(block)
        at = base+block*self.block
        raw = self.image.at(at,self.block)
        modern = self.version==5
        if (raw[:4]!=(b"AB3B" if modern else b"ABTB") or be(raw,4,2)!=level
                or modern and not verified(raw,52)):
            raise Fault("XFS 空闲树签名、层级或校验失败")
        header = 56 if modern else 16
        count = be(raw,6,2)
        capacity = (self.block-header)//(12 if level else 8)
        if count>capacity or level and not count:
            raise Fault("XFS 空闲树记录数无效")
        if self.index.occupied(at,self.block):
            raise Fault("XFS 空闲树与已占用块重叠")
        self.index.claim(at,self.block,0)
        for i in range(count):
            if level:
                child = be(raw,header+capacity*8+i*4)
                yield from self.bno(base,child,level-1,length,seen)
            else:
                yield struct.unpack_from(">II",raw,header+i*8)
