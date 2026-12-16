"""Unmodified ext2/3/4 volumes. Group metadata, allocation and logical block mappings are independent."""
from __future__ import annotations

import stat
import struct
from functools import lru_cache

from ..native.crc32c import update
from ..protocol import Fault


def u16(buf,i):
    return struct.unpack_from("<H",buf,i)[0]


def u32(buf,i):
    return struct.unpack_from("<I",buf,i)[0]


def crc16(data):
    code = 65535
    for b in data:
        code^=b
        for _ in range(8):
            code = (code>>1)^(0xa001 if code&1 else 0)
    return code


def name_of(raw):
    if not raw or b"/" in raw or b"\0" in raw:
        raise Fault("ext 目录名称为空、包含 NUL 或分隔符")
    try:
        return raw.decode(),True
    except UnicodeError:
        return raw.decode("utf-8","backslashreplace"),False


class Ext:
    def __init__(self,image,part,catalog):
        self.image,self.index = image,catalog
        self.check = catalog.check
        self.part,self.start,self.size = part
        main = image.at(self.start+1024,1024)
        self.uuid = main[104:120]
        self.inodes = u32(main,0)
        shift = u32(main,24)
        self.first = u32(main,20)
        self.per,self.inode_count = u32(main,32),u32(main,40)
        self.width = u16(main,88) if u32(main,76) else 128
        compat,flags,ro = struct.unpack_from("<III",main,92)
        wide = bool(flags&128)
        self.stride = u16(main,254) if wide else 32
        self.count = u32(main,4)+(u32(main,336)<<32 if wide else 0)
        self.csum,self.gdt,self.filetype = bool(ro&1024),bool(ro&16),bool(flags&2)
        fmt = "ext4" if flags&0x2c0 or self.csum else "ext3" if compat&4 else "ext2"
        self.index.volume.update(format=fmt,label=main[120:136].rstrip(b"\0").decode("utf-8","replace"),
                          label_raw=main[120:136].hex(),uuid=self.uuid.hex(),feature_compat=compat,
                          feature_incompat=flags,feature_ro=ro,metadata_csum=self.csum,first_data_block=self.first)
        if u16(main,56)!=0xef53 or shift>6 or self.first!=int(shift==0):
            raise Fault("ext 超级块签名或块大小不符")
        if flags&~(2|4|64|128|256|512|1024|8192|16384|32768|65536|131072) or ro&512:
            raise Fault("未支持此 ext 不兼容特性、分散描述符或 bigalloc 布局")
        if self.csum and (main[373]!=1 or update(0xffffffff,main[:1020])!=u32(main,1020)):
            raise Fault("ext4 超级块校验失败")
        self.seed = u32(main,624) if flags&8192 else update(0xffffffff,self.uuid)
        self.block = 1024<<shift
        if (not 128<=self.width<=self.block or self.width&(self.width-1)
                or not (64 if wide else 32)<=self.stride<=self.block or self.stride&(self.stride-1)
                or self.count<=self.first or self.count*self.block>self.size
                or not 0<self.per<=self.block*8 or not 0<self.inode_count<=self.block*8
                or self.inodes<2 or self.per%8 or self.inode_count%8):
            raise Fault("ext 组几何参数、inode 宽度或容量不符")
        self.groups = (self.count-self.first+self.per-1)//self.per
        self.table = self.start+(self.first+1)*self.block
        if self.inodes>self.groups*self.inode_count or self.table+self.groups*self.stride>self.start+self.size:
            raise Fault("ext 描述符表或 inode 数越界")
        self.clean = u16(main,58)==1 and not flags&4
        if not self.clean:
            self.index.issue("ext 提示存在未提交日志或文件系统错误，仅读取盘面版本",state=u16(main,58))
        self.index.volume.update(block_bytes=self.block,blocks=self.count,groups=self.groups,inodes=self.inodes,
                                 inode_bytes=self.width,journal=bool(compat&4),clean=self.clean)
        self.group = lru_cache(64)(self._group)
        self.bitmap = lru_cache(64)(self._bitmap)
        self.reads = 0

    def pos(self,block,length=1):
        if not self.first<=block<self.count or not 1<=length<=self.count-block:
            raise Fault("ext 块号越过卷边界")
        return self.start+block*self.block

    def _group(self,index):
        if not 0<=index<self.groups:
            raise Fault("ext 块组索引无效")
        raw = self.image.at(self.table+index*self.stride,self.stride)
        key = struct.pack("<I",index)
        if self.csum:
            actual = update(update(self.seed,key),raw[:30]+bytes(2)+raw[32:])&0xffff
        elif self.gdt:
            actual = crc16(self.uuid+key+raw[:30]+raw[32:])
        else:
            actual = None
        if actual is not None and actual!=u16(raw,30):
            raise Fault(f"ext 块组 {index} 描述符校验失败")
        tables = tuple(u32(raw,k)+((u32(raw,k+32)<<32) if self.stride>=64 else 0) for k in (0,4,8))
        if len(set(tables))!=3 or not all(tables):
            raise Fault("ext 块组位图和 inode 表位置冲突")
        self.pos(tables[2],(self.width*self.inode_count+self.block-1)//self.block)
        return raw,tables

    def _bitmap(self,index,inode):
        raw,tables = self.group(index)
        if (self.csum or self.gdt) and u16(raw,18)&(1 if inode else 2):
            raise Fault(f"ext 块组 {index} 位图未初始化")
        size = (self.inode_count if inode else self.per)//8
        data = self.image.at(self.pos(tables[int(inode)]),size)
        if self.csum:
            actual = update(self.seed,data)
            expected = u16(raw,24+2*inode)
            if self.stride>=64:
                expected|=u16(raw,56+2*inode)<<16
            else:
                actual&=65535
            if actual!=expected:
                raise Fault(f"ext 组 {index} 分配位图校验失败")
        return data

    def used(self,n,inode=False):
        self.reads+=1
        if self.reads>max(self.count*32,self.inodes*32):
            raise Fault("ext 映射反复引用的范围超出核对预算")
        if not self.reads%4096:
            self.check()
        k = n-1 if inode else n-self.first
        i,b = divmod(k,self.inode_count if inode else self.per)
        raw = self.bitmap(i,inode)
        return bool(raw[b//8]&(1<<(b%8)))

    def inode(self,n,deleted=False):
        if not 0<n<=self.inodes or self.used(n,True)==deleted:
            raise Fault("ext inode 编号或分配状态无效")
        group,local = divmod(n-1,self.inode_count)
        pos = self.pos(self.group(group)[1][2])+local*self.width
        body = self.image.at(pos,self.width)
        mode,links = u16(body,0),u16(body,26)
        extra = u16(body,128) if self.width>128 else 0
        generation = u32(body,100)
        seed = update(self.seed,struct.pack("<II",n,generation))
        if extra+128>len(body) or extra%4:
            raise Fault("ext inode 扩展区长度无效")
        if self.csum:
            value = bytearray(body)
            expected = u16(value,124)
            value[124:126]=bytes(2)
            if extra>=4:
                expected|=u16(value,130)<<16
                value[130:132]=bytes(2)
            if (update(seed,value)&(0xffffffff if extra>=4 else 65535))!=expected:
                raise Fault("ext inode 校验失败")
        if (not deleted and not links) or deleted and (links or not u32(body,20)):
            raise Fault("ext 链接计数或删除时间与分配状态不符")
        size = u32(body,4)+(u32(body,108)<<32 if stat.S_ISREG(mode) or stat.S_ISDIR(mode) else 0)
        ts = dict(atime=u32(body,8),ctime=u32(body,12),mtime=u32(body,16),dtime=u32(body,20))
        for key,offset in (("ctime_extra",132),("mtime_extra",136),("atime_extra",140),
                           ("crtime",144),("crtime_extra",148)):
            if offset+4<=128+extra:
                ts[key]=u32(body,offset)
        data = dict(inode=n,inode_offset=pos,mode=mode,links=links,generation=generation,bytes=size,
                    flags=u32(body,32),uid=u16(body,2)+(u16(body,120)<<16),gid=u16(body,24)+(u16(body,122)<<16),
                    times_raw=ts,block_data_hex=body[40:100].hex(),directory=stat.S_ISDIR(mode),
                    checksum_verified=self.csum,allocated=not deleted)
        return data,seed

    def allocate(self,block,n,owner,node):
        pos = self.pos(block,n)
        # Never use inode tables or bitmaps as data blocks, even if their allocation bit is set.
        g = (block-self.first)//self.per
        while g<self.groups and self.first+g*self.per<block+n:
            _,(bm,im,it) = self.group(g)
            table_end = it+(self.inode_count*self.width+self.block-1)//self.block
            if (block<=bm<block+n or block<=im<block+n or block<table_end and it<block+n or
                    block<self.first+1+(self.groups*self.stride+self.block-1)//self.block):
                raise Fault("ext 文件运行与元数据重叠")
            g+=1
        if node["allocated"]:
            self.index.claim(pos,n*self.block,owner,str(node["inode"]))
            for k in range(block,block+n):
                if not self.used(k):
                    raise Fault(f"ext 块 {k} 未被分配")
        else:
            for k in range(block,block+n):
                if self.used(k) or self.index.occupied(self.pos(k),self.block):
                    raise Fault("ext 历史数据块已被重新分配")
        return pos

    def indirect(self,block,depth,logical,needed,node,owner,ancestors):
        if not block or logical>=needed:
            return
        if not depth:
            yield logical,block,1,False
            return
        if block in ancestors:
            raise Fault("ext 间接块有环")
        pos = self.allocate(block,1,owner,node)
        raw = self.image.at(pos,self.block)
        span = (self.block//4)**(depth-1)
        for k,(child,) in enumerate(struct.iter_unpack("<I",raw)):
            if logical+k*span>=needed:
                break
            if child:
                yield from self.indirect(child,depth-1,logical+k*span,needed,node,owner,ancestors|{block})

    def extents(self,buf,node,seed,owner,low=0,high=1<<32,level=None):
        magic,count,limit,depth = struct.unpack_from("<4H",buf)
        if (magic!=0xf30a or not count<=limit<=(len(buf)-12)//12 or not limit
                or depth>5 or level is not None and level!=depth or depth and not count):
            raise Fault("ext4 extent 节点范围或层数错误")
        if self.csum and level is not None:
            end = 12+limit*12
            if end+4>len(buf) or update(seed,buf[:end])!=u32(buf,end):
                raise Fault("ext4 extent 索引块校验失败")
        for j in range(count):
            self.check()
            k = 12+j*12
            logical = u32(buf,k)
            if not low<=logical<high:
                raise Fault("ext4 extent 逻辑区间重叠或越界")
            if depth:
                end = u32(buf,k+12) if j+1<count else high
                if not logical<end<=high:
                    raise Fault("ext4 extent 子树范围冲突")
                block = u32(buf,k+4)+(u16(buf,k+8)<<32)
                pos = self.allocate(block,1,owner,node)
                yield from self.extents(self.image.at(pos,self.block),node,seed,owner,logical,end,depth-1)
                low = end
            else:
                length = u16(buf,k+4)
                empty = length>32768
                n = length-32768 if empty else length
                if not n or logical+n>high:
                    raise Fault("ext4 extent 长度异常")
                block = u32(buf,k+8)+(u16(buf,k+6)<<32)
                yield logical,block,n,empty
                low = logical+n

    def ranges(self,node,seed,owner):
        body = bytes.fromhex(node["block_data_hex"])
        if node["flags"]&(4|0x800|0x100000|0x10000000):
            raise Fault("ext 压缩、加密、verity 或内联 inode 尚未解释")
        if node["flags"]&0x80000:
            yield from self.extents(body,node,seed,owner)
            return
        needed = (node["bytes"]+self.block-1)//self.block
        start = 0
        for i,(block,) in enumerate(struct.iter_unpack("<I",body)):
            depth = max(0,i-11)
            yield from self.indirect(block,depth,start,needed,node,owner,set())
            start+=(self.block//4)**depth
        if start<needed:
            raise Fault("ext 直接与多级间接块不能覆盖文件长度")

    def stream(self,node,seed,owner):
        current,size = 0,node["bytes"]
        if size>max(256*1024**2,self.size*8):
            raise Fault("ext 稀疏文件逻辑展开量超出卷读取预算")
        for logical,block,n,empty in self.ranges(node,seed,owner):
            self.check()
            start = logical*self.block
            if start<current:
                raise Fault("ext 文件块重叠")
            pos = self.allocate(block,n,owner,node)
            if start>current and current<size:
                yield None,min(start,size)-current
            if start<size:
                take = min(n*self.block,size-start)
                if empty:
                    self.index.record("history",dict(state="UNINITIALIZED",offset=pos,bytes=take,
                                       inode=node["inode"],partition=self.part,entry=owner))
                yield None if empty else pos,take
            current = start+n*self.block
        if current<size:
            yield None,size-current

    def block_data(self,node,seed,owner):
        if not node["bytes"] or node["bytes"]%self.block:
            raise Fault("ext 目录长度无效")
        i = 0
        for at,n in self.stream(node,seed,owner):
            if at is None:
                raise Fault("ext 目录引用未分配范围")
            for start in range(at,at+n,self.block):
                self.check()
                yield i,start,self.image.at(start,self.block)
                i+=1

    def directory_size(self,buf,number,node,seed):
        if node["flags"]&4096 and (not number or u32(buf,0)==0 and u16(buf,4) in (0,65535,self.block)):
            header = 32 if not number else 8
            if not number and (u32(buf,24) or buf[29]!=8 or buf[30]>3):
                raise Fault("ext 哈希目录根布局无效")
            limit,count = struct.unpack_from("<HH",buf,header)
            end = header+limit*8
            if not 0<count<=limit or end+8*int(self.csum)>self.block:
                raise Fault("ext 哈希目录索引超出范围")
            if self.csum:
                checksum = update(update(seed,buf[:header+count*8]),buf[end:end+4]+bytes(4))
                if u32(buf,end+4)!=checksum:
                    raise Fault("ext 哈希目录索引校验失败")
            # Walking allocated leaf blocks preserves the on-disk name and avoids hash collation.
            return 0
        if self.csum:
            if buf[-12:-4]!=b"\0\0\0\0\x0c\0\0\xde" or update(seed,buf[:-12])!=u32(buf,self.block-4):
                raise Fault("ext 目录数据块校验失败")
            return self.block-12
        return self.block

    def slot(self,buf,k,end):
        if k+8>end:
            raise Fault("ext 目录头截断")
        inode,size = struct.unpack_from("<IH",buf,k)
        chars,code = (buf[k+6],buf[k+7]) if self.filetype else (u16(buf,k+6),0)
        if size in (0,65535) and self.block==65536:
            size = self.block
        if (size<8 or size%4 or k+size>end or chars>min(255,size-8)
                or inode>self.inodes or code>7):
            raise Fault("ext 目录长度、inode 或名称范围无效")
        return inode,size,code,buf[k+8:k+8+chars]

    def slack(self,buf,k,end,pos,parent):
        while k+8<=end:
            self.check()
            try:
                inode,size,code,raw = self.slot(buf,k,end)
                if not inode or not raw or raw in (b".",b".."):
                    return
                name,ok = name_of(raw)
            except Fault:
                # Padding is not itself a directory. Only a structurally plausible old slot is a lead.
                return
            ref = dict(inode=inode,offset=pos+k,dirent_bytes=size,type_code=code,partition=self.part,
                       path=parent+"/"+name,raw_name=raw.hex(),utf8=ok,state="DIRECTORY_SLACK")
            self.index.record("history",ref)
            self.index.pending(ref)
            k+=size

    def walk(self,node,seed,owner,parent,seen):
        if node["inode"] in seen or len(seen)>=64:
            raise Fault("ext 目录回环或超过遍历深度")
        for i,pos,buf in self.block_data(node,seed,owner):
            k = 0
            try:
                end = self.directory_size(buf,i,node,seed)
                while k<end:
                    self.check()
                    inode,size,code,raw = self.slot(buf,k,end)
                    at = pos+k
                    k+=size
                    if not inode:
                        self.index.record("history",dict(state="UNUSED",partition=self.part,offset=at,
                                          dirent_bytes=size,parent=parent,raw_name=raw.hex()))
                        continue
                    self.slack(buf,k-size+((len(raw)+11)//4*4),k,pos,parent)
                    if raw in (b".",b".."):
                        continue
                    name,ok = name_of(raw)
                    path = parent+"/"+name
                    base = dict(offset=at,dirent_bytes=size,type_code=code,raw_name=raw.hex(),utf8=ok,path=path,
                                inode=inode,deleted=False)
                    if not ok:
                        base.update(derived_alias_required=True)
                    try:
                        child,child_seed = self.inode(inode)
                        if (code==1 and not stat.S_ISREG(child["mode"]) or code==2 and not child["directory"]
                                or code==7 and not stat.S_ISLNK(child["mode"])):
                            raise Fault("ext 目录类型与 inode 模式不符")
                    except Fault as exc:
                        self.index.issue(str(exc),offset=at,inode=inode)
                        self.index.entry(dict(base,state="UNREADABLE",reason=str(exc),bytes=0,directory=code==2),
                                         case_sensitive=True)
                        continue
                    info = dict(base,**child)
                    if child["directory"]:
                        row = self.index.entry(dict(info,state="DIRECTORY"),case_sensitive=True)
                        try:
                            self.walk(child,child_seed,row["entry"],path,seen|{node["inode"]})
                        except Fault as exc:
                            self.index.issue(str(exc),offset=at,inode=inode,path=path)
                    elif stat.S_ISREG(child["mode"]):
                        self.index.entry(dict(info,state="FILE"),
                                         self.stream(child,child_seed,self.index.seq.get("entries",0)+1),
                                         case_sensitive=True)
                    else:
                        if stat.S_ISLNK(child["mode"]) and child["bytes"]<=60:
                            info["inline_target_hex"]=child["block_data_hex"][:child["bytes"]*2]
                        self.index.entry(dict(info,state="SYMLINK" if stat.S_ISLNK(child["mode"]) else "SPECIAL"),
                                         case_sensitive=True)
            except Fault as exc:
                self.index.issue(str(exc),offset=pos+k,block=pos,path=parent)

    def deleted(self,ref):
        try:
            node,seed = self.inode(ref["inode"],True)
        except Fault:
            # Old name bytes alone cannot bind an allocated/reused or unvalidated inode to that name.
            return
        info = dict(ref,**node)
        info.update(state="DELETED_ENTRY",deleted=True,
                    basis="ext 目录空隙中的名称槽、未分配 inode、删除时间和零链接数",
                    assumption="historical_dirent_to_free_inode",content_verified=False)
        spans = []
        available = 0
        if self.clean and stat.S_ISREG(node["mode"]) and node["bytes"]:
            try:
                for block in self.ranges(node,seed,0):
                    logical,first,count,empty = block
                    if empty or logical*self.block!=available:
                        raise Fault("历史映射含间隙或未初始化块")
                    if len(spans)>=self.block*8:
                        raise Fault("历史文件片段超出本次映射窗口")
                    for i in range(count):
                        if available==node["bytes"]:
                            break
                        pos = self.allocate(first+i,1,0,node)
                        size = min(node["bytes"]-available,self.block)
                        if spans and spans[-1][0]+spans[-1][1]==pos:
                            spans[-1][1]+=size
                        else:
                            spans.append([pos,size])
                        available+=size
            except Fault as exc:
                info["reason"]=str(exc)
        if available:
            info.update(available_bytes=available,state="CANDIDATE" if available==info["bytes"] else "FRAGMENT")
        self.index.entry(info,spans if spans else None,case_sensitive=True)

    def scan(self,root_prefix=None):
        root,seed = self.inode(2)
        if not root["directory"]:
            raise Fault("ext 根 inode 不是目录")
        self.walk(root,seed,0,root_prefix or f"p{self.part}",set())
        for ref in self.index.deferred():
            self.deleted(ref)
