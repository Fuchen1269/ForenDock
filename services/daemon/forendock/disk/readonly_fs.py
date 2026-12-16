"""Bounded inode walks over registered logical images. No mounts and no link traversal."""
from __future__ import annotations

import stat
import struct
import zlib
from functools import lru_cache

from ..protocol import Fault
from .catalog import contiguous

MAX_INODES = 16384
MAX_METADATA = 16*1024**2


def u16(buf,pos):
    return struct.unpack_from("<H",buf,pos)[0]


def u32(buf,pos):
    return struct.unpack_from("<I",buf,pos)[0]


def u64(buf,pos):
    return struct.unpack_from("<Q",buf,pos)[0]


class Tree:
    """Common absolute bounds, path identity, cycle checks and per-member failure handling."""
    def __init__(self,image,part,catalog):
        self.image,self.index,self.check = image,catalog,catalog.check
        self.part,self.start,self.length = part
        self.dirs = set()
        self.entries = self.directory_bytes = 0
        self.fmt = type(self).__name__
        self.index.volume.update(format=self.fmt)

    def pos(self,offset,size):
        if offset<0 or size<0 or offset+size>self.length:
            raise Fault(f"{self.fmt} 读取越过卷边界")
        return self.start+offset

    def read(self,offset,size):
        return self.image.at(self.pos(offset,size),size)

    def directory_budget(self,n):
        self.directory_bytes+=n
        if self.directory_bytes>64*1024**2:
            raise Fault(f"{self.fmt} 目录读取量超限")

    def scan(self,root_prefix=None):
        root_prefix = root_prefix or f"p{self.part}"
        root = self.inode(self.root)
        if not root["directory"]:
            raise Fault(f"{self.fmt} 根 inode 不是目录")
        if root.get("reason"):
            self.index.issue(root["reason"],path=root_prefix,offset=root["inode_offset"])
            info = {k:v for k,v in root.items() if not k.startswith("_")}
            self.index.entry(dict(info,state="UNREADABLE",path=root_prefix,deleted=False,
                                  offset=root["inode_offset"]),case_sensitive=True)
            return
        self.walk(root,root_prefix,0,0)

    def walk(self,node,parent,owner,depth):
        if depth>=64 or node["inode"] in self.dirs:
            raise Fault(f"{self.fmt} 目录重复引用或深度超限")
        self.dirs.add(node["inode"])
        for ref,raw,at,kind in self.children(node,owner):
            self.check()
            if raw in (b".",b".."):
                continue
            if self.entries>=MAX_INODES:
                raise Fault(f"{self.fmt} 目录条目数超限")
            self.entries+=1
            name = raw.decode("utf-8","backslashreplace")
            path = parent+"/"+name
            info = dict(path=path,raw_name=raw.hex(),offset=at,deleted=False,
                        directory=False,bytes=0,type_code=kind,inode_ref=ref)
            if name.encode()!=raw:
                info.update(derived_alias_required=True)
            try:
                if not 0<len(raw)<=256 or b"/" in raw or b"\0" in raw or len(path)>4096:
                    raise Fault(f"{self.fmt} 目录名称或长度无效")
                child = self.inode(ref)
                info.update((k,v) for k,v in child.items() if not k.startswith("_"))
                if child.get("reason"):
                    raise Fault(child["reason"])
                if child["directory"]:
                    if child["inode"] in self.dirs:
                        raise Fault(f"{self.fmt} 目录重复或形成环路")
                    row = self.index.entry(dict(info,state="DIRECTORY"),case_sensitive=True)
                    try:
                        self.walk(child,path,row["entry"],depth+1)
                    except Fault as exc:
                        self.index.issue(str(exc),path=path,offset=at)
                elif stat.S_ISREG(child["mode"]):
                    runs = self.file_map(child,self.index.seq.get("entries",0)+1)
                    self.index.entry(dict(info,state="FILE"),runs,case_sensitive=True)
                else:
                    state = "SYMLINK" if stat.S_ISLNK(child["mode"]) else "SPECIAL"
                    self.index.entry(dict(info,state=state),case_sensitive=True)
            except Fault as exc:
                self.index.issue(str(exc),path=path,offset=at)
                self.index.entry(dict(info,state="UNREADABLE",reason=str(exc)),case_sensitive=True)


class EROFS(Tree):
    def __init__(self,image,part,catalog):
        super().__init__(image,part,catalog)
        sb = self.read(1024,128)
        bits = sb[12]
        if u32(sb,0)!=0xe0f5e1e2 or not 9<=bits<=16:
            raise Fault("EROFS 超级块签名或块大小无效")
        self.block,self.root,self.meta = 1<<bits,u16(sb,14),u32(sb,40)
        self.build = u64(sb,24)
        blocks = u32(sb,36)
        if blocks*self.block>self.length or u32(sb,80)&(0x80|0x100):
            raise Fault("EROFS 容量越界或未支持 48 位、metabox 布局")
        if blocks:
            self.length = blocks*self.block
        self.pos(self.meta*self.block+self.root*32,32)
        self.metadata_nodes = set()
        catalog.claim(self.pos(1024,128+sb[13]*16),128+sb[13]*16,0)
        label = sb[64:80].split(b"\0",1)[0].decode("utf-8","replace")
        catalog.volume.update(blkszbits=bits,block_bytes=self.block,blocks=blocks,root_nid=self.root,
                              meta_blkaddr=self.meta,build_time=self.build,uuid=sb[48:64].hex(),
                              volume_name=label,label=label,inodes=u64(sb,16))

    def inode(self,nid):
        offset = self.meta*self.block+nid*32
        raw = self.read(offset,32)
        flags,attrs,mode = struct.unpack_from("<HHH",raw)
        layout = (flags>>1)&7
        width = 64 if flags&1 else 32
        if width==64:
            raw+=self.read(offset+32,32)
            size,uid,gid,mtime,links = u64(raw,8),u32(raw,24),u32(raw,28),u64(raw,32),u32(raw,44)
        else:
            size,uid,gid,mtime = u32(raw,8),u16(raw,24),u16(raw,26),self.build+u32(raw,12)
            links = 1 if flags&16 else u16(raw,6)
        tail = offset+width+(8+4*attrs if attrs else 0)
        if not stat.S_IFMT(mode):
            raise Fault("EROFS inode 类型无效")
        if nid not in self.metadata_nodes:
            self.index.claim(self.pos(offset,tail-offset),tail-offset,0)
            self.metadata_nodes.add(nid)
        node = dict(inode=nid,nid=nid,inode_offset=self.start+offset,mode=mode,bytes=size,
                    directory=stat.S_ISDIR(mode),inode_bytes=width,uid=uid,gid=gid,links=links,
                    mtime=mtime,datalayout=layout,raw_blkaddr=u32(raw,16),_tail=tail)
        if layout not in (0,2):
            node["reason"] = f"EROFS 压缩或分块布局 datalayout={layout} 未直映"
        elif stat.S_ISLNK(mode) and size<=4096:
            node["inline_target_hex"] = b"".join(self.image.at(a,n) for a,n in self.runs(node)).hex()
        return node

    def runs(self,node):
        size = node["bytes"]
        tail = size%self.block if node["datalayout"]==2 else 0
        if size>tail:
            offset = node["raw_blkaddr"]*self.block
            if offset<1024+128:
                raise Fault("EROFS 数据块与超级块区域冲突")
            yield self.pos(offset,size-tail),size-tail
        if tail:
            at = node["_tail"]
            if at%self.block+tail>self.block:
                raise Fault("EROFS 内联尾部跨越元数据块")
            yield self.pos(at,tail),tail

    def file_map(self,node,owner):
        runs = list(self.runs(node))
        for at,n in runs:
            self.index.claim(at,n,owner,str(node["inode"]))
        return runs

    def children(self,node,owner):
        self.directory_budget(node["bytes"])
        for at,size in self.file_map(node,owner):
            for pos in range(at,at+size,self.block):
                raw = self.image.at(pos,min(self.block,at+size-pos))
                if len(raw)<12 or not 12<=u16(raw,8)<=len(raw) or u16(raw,8)%12:
                    raise Fault("EROFS 目录名称区起点无效")
                limit = u16(raw,8)
                for i in range(0,limit,12):
                    nid,start,kind = struct.unpack_from("<QHB",raw,i)
                    end = u16(raw,i+20) if i+12<limit else len(raw)
                    if not limit<=start<end<=len(raw):
                        raise Fault("EROFS 目录名称偏移越界")
                    name = raw[start:end]
                    if i+12==limit:
                        name = name.split(b"\0",1)[0]
                    yield nid,name,pos+i,kind


def _bit(bitmap,n):
    if n<0 or n>=len(bitmap)*8:
        raise Fault("F2FS 版本位图未覆盖指定块")
    return int(bool(bitmap[n//8]&(0x80>>(n%8))))


class F2FS(Tree):
    """Use one complete CP pack, its version-selected NAT/SIT copies and its own journals."""
    def __init__(self,image,part,catalog):
        super().__init__(image,part,catalog)
        sb = self.read(1024,3072)
        log,seglog = u32(sb,16),u32(sb,20)
        if u32(sb,0)!=0xf2f52010 or not 12<=log<=16 or not 2<=seglog<=9:
            raise Fault("F2FS 超级块或块、段几何参数错误")
        self.block,self.seg = 1<<log,1<<seglog
        self.blocks = u64(sb,36)
        self.cp,self.sit,self.nat,self.ssa,self.main,self.root = struct.unpack_from("<6I",sb,76)
        self.segments,self.features,self.payload = u32(sb,68),u32(sb,2180),u32(sb,1664)
        if (not self.root or self.blocks*self.block>self.length or not self.segments
                or not 2<=self.cp<self.cp+2*self.seg<=self.sit<self.nat<self.ssa<=self.main
                or self.main+self.segments*self.seg>self.blocks
                or self.payload>=self.seg or self.payload*self.block>2*1024**2):
            raise Fault("F2FS 元数据区间重叠、截断或 CP 扩展过长")
        self.length = self.blocks*self.block
        self.main_end = self.main+self.segments*self.seg
        self.table = lru_cache(64)(self._block)
        self.nodes = {}
        self.sit_copy = (self.nat-self.sit)//2
        catalog.claim(self.start,self.main*self.block,0)
        catalog.volume.update(version=f"{u16(sb,4)}.{u16(sb,6)}",block_bytes=self.block,blocks=self.blocks,
                              blocks_per_segment=self.seg,root_ino=self.root,cp_blkaddr=self.cp,
                              sit_blkaddr=self.sit,nat_blkaddr=self.nat,main_blkaddr=self.main,
                              uuid=sb[108:124].hex(),label=sb[124:1148].decode("utf-16le","replace").rstrip("\0"))
        packs = []
        for block in (self.cp,self.cp+self.seg):
            try:
                packs.append(self.checkpoint(block))
            except Fault as exc:
                catalog.record("history",dict(state="CHECKPOINT_REJECTED",partition=self.part,
                                              offset=self.start+block*self.block,reason=str(exc)))
        if not packs:
            raise Fault("F2FS 两套 Checkpoint 均未通过头尾与 CRC 核对")
        version,block,flags,self.nat_map,self.sit_map,self.nat_log,self.sit_log = max(packs,key=lambda p:p[0])
        catalog.volume.update(checkpoint_version=version,checkpoint_block=block,checkpoint_flags=flags,
                              nat_journal_entries=len(self.nat_log),sit_journal_entries=len(self.sit_log))
        if flags&(0x08|0x10):
            catalog.issue("F2FS 检查点标记异常或需修复，仅展示盘面结果",flags=flags)

    def _block(self,block):
        return self.read(block*self.block,self.block)

    def cp_page(self,block):
        buf = self._block(block)
        offset = u32(buf,164)
        if not 192<=offset<=self.block-4:
            raise Fault("F2FS Checkpoint 校验字段越界")
        crc = zlib.crc32(buf[:offset],0xf2f52010^0xffffffff)
        crc = zlib.crc32(buf[offset+4:],crc)^0xffffffff
        if crc!=u32(buf,offset):
            raise Fault("F2FS Checkpoint CRC 校验失败")
        return buf

    def journal(self,buf,width):
        count = u16(buf,0)
        if 2+count*width>len(buf):
            raise Fault("F2FS Checkpoint 日志条目数量越界")
        rows = {}
        for k in range(2,2+count*width,width):
            n = u32(buf,k)
            if n in rows:
                raise Fault("F2FS Checkpoint 日志存在重复编号")
            rows[n] = buf[k+4:k+width]
        return rows

    def checkpoint(self,block):
        buf = self.cp_page(block)
        version = u64(buf,0)
        flags,total,summary = struct.unpack_from("<III",buf,132)
        if not self.payload+2<=total<=self.seg or not 1+self.payload<=summary<=total-1:
            raise Fault("F2FS Checkpoint 包长度或摘要位置错误")
        if u64(self.cp_page(block+total-1),0)!=version:
            raise Fault("F2FS Checkpoint 首尾版本不符")
        ns,nn,crc = struct.unpack_from("<III",buf,156)
        if self.payload:
            buf+=self.read((block+1)*self.block,self.payload*self.block)
        if flags&0x400:
            nat,sit = 196,196+nn
            if crc!=192:
                raise Fault("F2FS 大 NAT 位图校验位置无效")
        elif self.payload:
            nat,sit = 192,self.block
        else:
            nat,sit = 192+ns,192
        for start,n in ((sit,ns),(nat,nn)):
            if start+n>len(buf) or start<crc+4 and start+n>crc:
                raise Fault("F2FS 版本位图越过检查点数据")
        nat_log,sit_log = {},{}
        if summary<total-1:
            data = self._block(block+summary)
            journal_at = 512*7
            width = self.block-journal_at-5
            if flags&4:
                nat_log = self.journal(data[:width],13)
                sit_log = self.journal(data[width:2*width],78)
            else:
                nat_log = self.journal(data[journal_at:-5],13)
                if summary+2<total-1:
                    sit_log = self.journal(self._block(block+summary+2)[journal_at:-5],78)
        return version,block,flags,buf[nat:nat+nn],buf[sit:sit+ns],nat_log,sit_log

    def address(self,block):
        if not self.main<=block<self.main_end:
            raise Fault("F2FS 数据块不在 Main 区")
        return self.start+block*self.block

    def node(self,nid,ino):
        if not nid:
            raise Fault("F2FS Node 引用为空")
        record = self.nat_log.get(nid)
        if record is None:
            page,slot = divmod(nid,self.block//9)
            group,local = divmod(page,self.seg)
            block = self.nat+(group*2+_bit(self.nat_map,page))*self.seg+local
            if block>=self.ssa:
                raise Fault("F2FS NAT 项越界")
            record = self.table(block)[slot*9:slot*9+9]
        owner,block = struct.unpack_from("<II",record,1)
        at = self.address(block)
        if owner!=ino or self.nodes.get(block,nid)!=nid:
            raise Fault("F2FS NAT 的 inode 所属关系无效")
        buf = self.table(block)
        if struct.unpack_from("<II",buf,self.block-24)!=(nid,ino):
            raise Fault("F2FS Node footer 的 nid/ino 与 NAT 不符")
        if block not in self.nodes:
            self.index.claim(at,self.block,0)
            self.nodes[block] = nid
        return buf,at

    def inode(self,nid):
        raw,at = self.node(nid,nid)
        mode,advice,inline = struct.unpack_from("<HBB",raw)
        size,flags = u64(raw,16),u32(raw,80)
        extra = u16(raw,360) if inline&32 else 0
        xattrs = u16(raw,362) if self.features&0x40 and extra>=4 else (50 if inline&5 else 0)
        begin,end = 360+extra,self.block-44-4*xattrs
        if extra%4 or begin+4>end or not stat.S_IFMT(mode):
            raise Fault("F2FS inode 扩展区或模式无效")
        direct = struct.unpack_from("<5I",raw,self.block-44)
        node = dict(inode=nid,inode_offset=at,mode=mode,directory=stat.S_ISDIR(mode),
                    uid=u32(raw,4),gid=u32(raw,8),links=u32(raw,12),bytes=size,
                    inline_flags=inline,flags=flags,mtime=u64(raw,48),mtime_ns=u32(raw,64),
                    _raw=raw,_begin=begin,_end=end,_direct=direct)
        if advice&4 or flags&0x800:
            node["reason"] = "F2FS FBE 加密 inode，未解释明文"
        elif flags&4 or inline&128:
            node["reason"] = "F2FS 压缩文件未直映"
        elif any(direct[2:]) or size>((end-begin)//4+2*((self.block-24)//4))*self.block:
            node["reason"] = "F2FS 多级间接 Node 超出直读范围"
        elif inline&6:
            if inline&6!=(4 if node["directory"] else 2) or not node["directory"] and size>end-begin-4:
                node["reason"] = "F2FS 内联布局、类型或长度无效"
            elif stat.S_ISLNK(mode):
                node["inline_target_hex"] = raw[begin+4:begin+4+size].hex()
        return node

    def addresses(self,node):
        buf = node["_raw"]
        for pos in range(node["_begin"],node["_end"],4):
            yield u32(buf,pos)
        for nid in node["_direct"][:2]:
            raw = self.node(nid,node["inode"])[0] if nid else None
            for pos in range(0,self.block-24,4):
                yield u32(raw,pos) if raw else 0

    def file_map(self,node,owner):
        remain = node["bytes"]
        if node["inline_flags"]&2:
            return [(node["inode_offset"]+node["_begin"]+4,remain)] if remain else []
        runs = []
        pointers = self.addresses(node)
        while remain:
            block = next(pointers,None)
            if block is None or block==0xfffffffe:
                raise Fault("F2FS 间接或压缩数据块无法完整映射")
            at = None
            if block not in (0,0xffffffff):
                at = self.address(block)
                self.index.claim(at,self.block,owner,str(node["inode"]))
            n = min(remain,self.block)
            runs.append((at,n))
            remain-=n
        return runs

    def slots(self,buf,at):
        count = len(buf)*8//153
        first = len(buf)-count*19
        names = first+count*11
        bit = 0
        while bit<count:
            if not buf[bit//8]&(1<<(bit%8)):
                bit+=1
                continue
            pos = first+11*bit
            nid,n,kind = struct.unpack_from("<IHB",buf,pos+4)
            span = (n+7)//8
            if not 0<n<=255 or bit+span>count or any(not buf[i//8]&(1<<(i%8)) for i in range(bit,bit+span)):
                raise Fault("F2FS 目录项位图或名称跨槽范围无效")
            start = names+8*bit
            yield nid,buf[start:start+n],at+pos,kind
            bit+=span

    def children(self,node,owner):
        if node["inline_flags"]&4:
            start = node["_begin"]+4
            yield from self.slots(node["_raw"][start:node["_end"]],node["inode_offset"]+start)
            return
        self.directory_budget(node["bytes"])
        for at,n in self.file_map(node,owner):
            if at is not None:
                if n!=self.block:
                    raise Fault("F2FS 目录块截断")
                yield from self.slots(self.image.at(at,n),at)

    def free_ranges(self):
        """SIT journal entries supersede the selected SIT block, just as for NAT lookups."""
        if not self.sit_map or not self.sit_copy:
            raise Fault("F2FS 无可核对的 SIT 位图")
        for segment in range(self.segments):
            self.check()
            record = self.sit_log.get(segment)
            if record is None:
                page,slot = divmod(segment,self.block//74)
                if page>=self.sit_copy:
                    raise Fault("F2FS SIT 表越界")
                block = self.sit+page+self.sit_copy*_bit(self.sit_map,page)
                record = self.table(block)[74*slot:74*slot+74]
            valid = record[2:66]
            if (u16(record,0)&1023)!=sum(v.bit_count() for v in valid):
                raise Fault("F2FS SIT 有效块计数与位图冲突")
            number = self.main+segment*self.seg
            if not any(valid):
                yield self.address(number),self.start+(number+self.seg)*self.block
                continue
            if (u16(record,0)&1023)==self.seg and self.seg==512:
                continue
            first = None
            for i in range(self.seg+1):
                if i==self.seg or _bit(valid,i):
                    if first is not None:
                        yield self.address(number+first),self.start+(number+i)*self.block
                        first = None
                elif first is None:
                    first = i


class MetaCursor:
    """A SquashFS reference is an encoded block offset plus an offset in the decoded block."""
    def __init__(self,fs,block,inside,limit):
        self.fs,self.block,self.inside,self.limit = fs,block,inside,limit
        self.buf,self.next,self.plain = fs.metadata(block,limit)
        if inside>=len(self.buf):
            raise Fault("SquashFS 元数据块内偏移越界")

    def offset(self):
        if self.inside==len(self.buf):
            self.block,self.inside = self.next,0
            self.buf,self.next,self.plain = self.fs.metadata(self.block,self.limit)
        # A compressed record is located by its physical metadata block, never a fictitious byte offset.
        return self.fs.start+self.block+(2+self.inside if self.plain else 0)

    def read(self,n):
        if not 0<=n<=MAX_METADATA:
            raise Fault("SquashFS 元数据请求过大")
        result = bytearray()
        while n:
            self.offset()
            take = min(n,len(self.buf)-self.inside)
            result.extend(self.buf[self.inside:self.inside+take])
            self.inside+=take
            n-=take
        return bytes(result)


class SquashFS(Tree):
    def __init__(self,image,part,catalog):
        super().__init__(image,part,catalog)
        sb = self.read(0,96)
        self.count,created,self.block,self.fragments = struct.unpack_from("<4I",sb,4)
        compression,log,flags,ids,major,minor = struct.unpack_from("<6H",sb,20)
        self.root,used,id_table,xattrs,self.inodes,self.directory,self.frags,exports = struct.unpack_from("<8Q",sb,32)
        catalog.volume.update(version=f"{major}.{minor}",compression=compression,block_bytes=self.block,
                              bytes_used=used,inodes=self.count,fragments=self.fragments,mkfs_time=created,
                              flags=flags,ids=ids,root_inode=self.root,inode_table_start=self.inodes,
                              directory_table_start=self.directory,fragment_table_start=self.frags)
        if sb[:4]!=b"hsqs" or (major,minor)!=(4,0):
            raise Fault("SquashFS 仅支持 v4.0")
        if compression!=1:
            raise Fault(f"SquashFS 未支持压缩算法 {compression}")
        if (not 12<=log<=20 or self.block!=1<<log or not 1<=self.count<=MAX_INODES
                or not 96<=self.inodes<self.directory<=used<=self.length
                or self.fragments>self.count or self.fragments and
                not self.directory<=self.frags<=used-8*((self.fragments+511)//512)):
            raise Fault("SquashFS 超级块、元数据范围或 inode 数量无效")
        self.length = used
        self.dir_end = min(v for v in (used,id_table,xattrs,exports,self.frags) if v>=self.directory)
        self.meta_bytes = 0
        self.metadata = lru_cache(128)(self._metadata)
        catalog.claim(self.start,96,0)
        catalog.claim(self.start+self.inodes,used-self.inodes,0)

    def _metadata(self,block,limit):
        self.check()
        if not self.inodes<=block<block+2<=limit<=self.length:
            raise Fault("SquashFS 元数据头越界")
        header = u16(self.read(block,2),0)
        n,plain = header&0x7fff,bool(header&0x8000)
        if not 0<n<=8192 or block+2+n>limit:
            raise Fault("SquashFS 元数据块长度无效")
        buf = self.read(block+2,n)
        if not plain:
            try:
                dec = zlib.decompressobj()
                buf = dec.decompress(buf,8193)
                if not dec.eof or dec.unused_data or dec.unconsumed_tail or not 0<len(buf)<=8192:
                    raise Fault("SquashFS 元数据解压不完整或超过 8 KiB")
            except zlib.error as exc:
                raise Fault("SquashFS zlib 元数据损坏") from exc
        self.meta_bytes+=len(buf)
        if self.meta_bytes>MAX_METADATA:
            raise Fault("SquashFS 元数据展开量超过 16 MiB")
        return buf,block+2+n,plain

    def inode(self,ref):
        cur = MetaCursor(self,self.inodes+(ref>>16),ref&65535,self.directory)
        at = cur.offset()
        kind,mode,uid,gid,mtime,number = struct.unpack("<4HII",cur.read(16))
        if not 1<=number<=self.count or not 1<=kind<=14:
            raise Fault("SquashFS inode 编号或类型无效")
        fmt = (kind-1)%7+1
        mode = (mode&0xfff)|(0,stat.S_IFDIR,stat.S_IFREG,stat.S_IFLNK,stat.S_IFBLK,stat.S_IFCHR,
                             stat.S_IFIFO,stat.S_IFSOCK)[fmt]
        node = dict(inode=number,inode_offset=at,inode_type=kind,mode=mode,bytes=0,uid_index=uid,
                    gid_index=gid,mtime=mtime,directory=fmt==1,metadata_offset=ref&65535)
        if fmt==1:
            if kind==1:
                block,links,size,inside,parent = struct.unpack("<IIHHI",cur.read(16))
            else:
                links,size,block,parent,_,inside,_ = struct.unpack("<4IHHI",cur.read(24))
            if not 3<=size<=MAX_METADATA+3:
                raise Fault("SquashFS 目录长度越界")
            node.update(bytes=size-3,links=links,parent_inode=parent,_block=block,_inside=inside)
        elif fmt==2:
            if kind==2:
                block,frag,offset,size = struct.unpack("<4I",cur.read(16))
            else:
                block,size,sparse,links,frag,offset,_ = struct.unpack("<QQQ4I",cur.read(40))
                node.update(sparse_bytes=sparse,links=links)
            node.update(bytes=size,fragment=frag,fragment_offset=offset,_block=block,_cur=cur)
        elif fmt==3:
            links,size = struct.unpack("<II",cur.read(8))
            if size>65536:
                raise Fault("SquashFS 符号链接过长")
            node.update(links=links,bytes=size,inline_target_hex=cur.read(size).hex())
        return node

    def children(self,node,owner):
        remain = node["bytes"]
        if not remain:
            return
        self.directory_budget(remain)
        cur = MetaCursor(self,self.directory+node["_block"],node["_inside"],self.dir_end)
        while remain:
            if remain<12:
                raise Fault("SquashFS 目录头截断")
            last,block,base = struct.unpack("<III",cur.read(12))
            remain-=12
            if last>=256:
                raise Fault("SquashFS 同组目录条目过多")
            for _ in range(last+1):
                if remain<8:
                    raise Fault("SquashFS 目录项截断")
                at = cur.offset()
                inside,delta,kind,n = struct.unpack("<HhHH",cur.read(8))
                if n>=256 or remain<9+n or not 1<=base+delta<=self.count or inside>=8192:
                    raise Fault("SquashFS 目录名称或 inode 引用越界")
                remain-=9+n
                yield (block<<16)|inside,cur.read(n+1),at,kind

    def fragment(self,index):
        if index>=self.fragments:
            raise Fault("SquashFS 尾分片索引越界")
        ptr = u64(self.read(self.frags+8*(index//512),8),0)
        if not self.directory<=ptr<self.frags:
            raise Fault("SquashFS 尾分片表块位置无效")
        cur = MetaCursor(self,ptr,(index%512)*16,self.frags)
        return struct.unpack("<QI4x",cur.read(16))

    def data(self,at,word):
        if not word&(1<<24):
            raise Fault("SquashFS 含压缩数据块或压缩尾分片，未生成物理映射")
        n = word&0xffffff
        if word>>25 or not 0<n<=self.block or not 96<=at<at+n<=self.inodes:
            raise Fault("SquashFS 数据块长度或存储边界无效")
        return self.start+at,n

    def file_map(self,node,owner):
        size,at,frag = node["bytes"],node["_block"],node["fragment"]
        tail = size%self.block if frag!=0xffffffff else 0
        count = (size-tail+self.block-1)//self.block
        if count>MAX_METADATA//4:
            raise Fault("SquashFS 数据块索引过长")

        def spans():
            nonlocal at
            remain = size-tail
            for _ in range(count):
                word = u32(node["_cur"].read(4),0)
                n = min(self.block,remain)
                if word:
                    pos,stored = self.data(at,word)
                    if n!=stored:
                        raise Fault("SquashFS 未压缩块与逻辑长度不符")
                    yield pos,n
                    at+=n
                else:
                    yield None,n
                remain-=n
            if tail:
                pos,n = self.data(*self.fragment(frag))
                offset = node["fragment_offset"]
                if offset+tail>n:
                    raise Fault("SquashFS 分片未覆盖文件尾部")
                yield pos+offset,tail

        # Validate the complete list before emitting even the first extent of a mixed file.
        runs = []
        for pos,n in contiguous(spans()):
            if len(runs)>=65536:
                raise Fault("SquashFS 稀疏区间数量超限")
            runs.append((pos,n))
        for pos,n in runs:
            if pos is not None:
                self.index.claim(pos,n,owner,f"squash/{pos}/{n}")
        return runs
