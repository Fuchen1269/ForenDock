"""Read-only exFAT 1.0. File sets, allocation bitmap and valid length are separate evidence."""
from __future__ import annotations

import struct
from functools import lru_cache

from ..protocol import Fault
from .catalog import safe_name
from .source import WINDOW


def checksum(buf,bits,skip=()):
    value,mask = 0,(1<<bits)-1
    for i,b in enumerate(buf):
        if i not in skip:
            value = (((value&1)<<(bits-1))+(value>>1)+b)&mask
    return value


def boot_region(data,sector):
    if (data[:3]!=b"\xeb\x76\x90" or data[3:11]!=b"EXFAT   " or any(data[11:64])
            or data[510:512]!=b"\x55\xaa" or any(
                data[j*sector-4:j*sector]!=b"\0\0\x55\xaa" for j in range(2,10))):
        raise Fault("exFAT 引导区签名或保留区不符")
    code = checksum(data[:11*sector],32,(106,107,112))
    if data[11*sector:]!=struct.pack("<I",code)*(sector//4):
        raise Fault("exFAT 引导区校验和不符")
    return code


def upper_map(buf,expected):
    if len(buf)%2 or checksum(buf,32)!=expected:
        raise Fault("exFAT 大写表校验不符")
    mapping = []
    it = iter(v for v, in struct.iter_unpack("<H",buf))
    for value in it:
        if value==65535 and len(mapping)!=65535:
            n = next(it,0)
            if not n or len(mapping)+n>65536:
                raise Fault("exFAT 大写表压缩范围无效")
            mapping.extend(range(len(mapping),len(mapping)+n))
        else:
            mapping.append(value)
    if len(mapping)!=65536 or mapping[:128]!=list(bytes(range(128)).upper()):
        raise Fault("exFAT 大写表映射缺失")
    return mapping


class ExFAT:
    def __init__(self,image,part,catalog):
        self.image,self.index = image,catalog
        self.number,self.start,size = part
        self.check = catalog.check
        head = image.at(self.start,512)
        shift,power,copies = head[108:111]
        if not 9<=shift<=12 or shift+power>25 or copies not in (1,2):
            raise Fault("exFAT 扇区、簇或 FAT 数量无效")
        sector = 1<<shift
        if size<sector*24:
            raise Fault("exFAT 主备引导区不完整")
        self.cluster = sector<<power
        main = image.at(self.start,sector*12)
        valid = boot_region(main,sector)
        relative,total,fat,width,heap,count,root,serial,version,flags = struct.unpack_from("<QQIIIIIIHH",head,64)
        active = flags&1
        if (version!=0x100 or flags&~15 or active>=copies or total*sector>size or fat<24
                or width*sector<(count+2)*4 or heap<fat+copies*width
                or not 1<=count<=0xfffffff5 or (total-heap)>>power!=count):
            raise Fault("exFAT 版本、卷长度或簇堆范围无效")
        self.limit,self.root,self.active = count+1,root,active
        self.heap,self.fat = self.start+heap*sector,self.start+(fat+active*width)*sector
        self.next_data = lru_cache(64)(lambda block:image.at(self.fat+block,min(4096,width*sector-block)))
        self.index.volume.update(format="exFAT",revision=version,cluster_size=self.cluster,clusters=count,
                                 sector_bytes=sector,partition_lba=relative,serial=serial,active_fat=active,
                                 flags=flags,boot_checksum=valid,root_cluster=root,volume_length=total*sector)
        backup = image.at(self.start+12*sector,sector*12)
        try:
            if boot_region(backup,sector)!=valid or backup[:106]!=main[:106] or backup[108:112]!=main[108:112]:
                raise Fault("exFAT 主备引导区布局不同")
        except Fault as exc:
            catalog.issue(str(exc),offset=self.start+12*sector)
        if flags&14:
            catalog.issue("exFAT 卷带有脏标志、介质错误或清理标志",flags=flags)
        if relative and relative*sector!=self.start:
            catalog.issue("分区相对位置与 exFAT 声明不同",declared=relative*sector,actual=self.start)
        self.db = catalog.db
        self.db.execute("CREATE TABLE IF NOT EXISTS exfat_meta(id,pos,at,n,PRIMARY KEY(id,pos)) WITHOUT ROWID")
        self.db.execute("DELETE FROM exfat_meta")
        self.proposals = 0

    def at(self,n):
        if not 2<=n<=self.limit:
            raise Fault("exFAT 簇号越界")
        return self.heap+(n-2)*self.cluster

    def runs(self,first,length,linear,owner):
        if not first and length==0 and not linear:
            return
        need = (length+self.cluster-1)//self.cluster if length is not None else None
        n = first
        while True:
            begin,count = self.at(n),1
            if linear:
                count = need
                self.at(n+count-1)
                following = 0xffffffff
            else:
                while True:
                    self.check()
                    pos = n*4
                    following = struct.unpack_from("<I",self.next_data(pos//4096*4096),pos%4096)[0]
                    if following!=n+1 or following==0xffffffff:
                        break
                    self.at(following)
                    count+=1
                    n = following
            if need is not None:
                need-=count
                if need<0:
                    raise Fault("exFAT 分配链长于数据长度")
            self.index.claim(begin,count*self.cluster,owner)
            if owner:
                self.allocated(begin,count)
            yield begin,count*self.cluster
            if following==0xffffffff:
                break
            n = following
        if need:
            raise Fault("exFAT 分配链提前结束")

    def register(self,i,first,length):
        pos = 0
        for at,n in self.runs(first,length,False,0):
            self.db.execute("INSERT INTO exfat_meta VALUES(?,?,?,?)",(i,pos,at,n))
            pos+=n
            if not i and pos>256*WINDOW:
                raise Fault("exFAT 根目录超过格式可表示长度")
        return pos

    def meta(self,i):
        yield from self.db.execute("SELECT at,n FROM exfat_meta WHERE id=? ORDER BY pos",(i,))

    def bitmap_page(self,k):
        start = k*4096
        block = bytearray()
        while len(block)<4096 and start<self.bitmap_bytes:
            self.check()
            row = self.db.execute("""SELECT pos,at,n FROM exfat_meta WHERE id=1 AND pos<=?
                                     ORDER BY pos DESC LIMIT 1""",(start,)).fetchone()
            if not row or row[0]+row[2]<=start:
                raise Fault("exFAT 位图未覆盖指定簇")
            pos,at,n = row
            length = min(4096-len(block),pos+n-start,self.bitmap_bytes-start)
            block.extend(self.image.at(at+start-pos,length))
            start+=length
        return block

    def used(self,number):
        bit = number-2
        return bool(self.bitmap(bit//32768)[bit//8%4096]&(1<<(bit%8)))

    def allocated(self,at,count):
        first = 2+(at-self.heap)//self.cluster
        for i in range(first,first+count):
            if not i%4096:
                self.check()
            if not self.used(i):
                raise Fault(f"exFAT 位图不承认当前文件占用的簇 {i}")

    def slots(self,runs):
        end = False
        for at,n in runs:
            for size in range(0,n,65536):
                self.check()
                if end:
                    break
                buf = self.image.at(at+size,min(65536,n-size))
                for k in range(0,len(buf),32):
                    if buf[k]==0:
                        end = True
                        break
                    yield at+size+k,buf[k:k+32]

    def system(self):
        self.register(0,self.root,None)
        systems = {}
        for offset,slot in self.slots(self.meta(0)):
            kind = slot[0]
            if kind in (129,130,131,160):
                self.index.record("history",dict(state="SYSTEM",partition=self.number,offset=offset,
                                                 entry_type=kind,raw_hex=slot.hex()))
                if kind==131 and slot[1]<=11:
                    self.index.volume.update(label=slot[2:2+slot[1]*2].decode("utf-16le","replace"))
            if kind==130 or kind==129 and slot[1]==self.active:
                if kind in systems:
                    raise Fault("exFAT 活动位图或大写表重复")
                systems[kind]=slot
        if 129 not in systems:
            raise Fault("exFAT 缺少活动分配位图")
        first,self.bitmap_bytes = struct.unpack_from("<IQ",systems[129],20)
        if self.bitmap_bytes!=(self.limit-1+7)//8:
            raise Fault("exFAT 位图长度与簇数不符")
        self.register(1,first,self.bitmap_bytes)
        self.bitmap = lru_cache(64)(self.bitmap_page)
        self.upper = None
        try:
            if 130 not in systems:
                raise Fault("exFAT 缺少大写表，名称哈希无法验证")
            upper = systems[130]
            first,length = struct.unpack_from("<IQ",upper,20)
            if not 0<length<=131072:
                raise Fault("exFAT 大写表过长或为空")
            self.register(2,first,length)
            data = b"".join(self.image.at(at,min(length,n)) for at,n in self.meta(2))[:length]
            self.upper = upper_map(data,struct.unpack_from("<I",upper,4)[0])
        except Fault as exc:
            self.index.issue(str(exc))
        for i in (0,1,2):
            for at,n in self.meta(i):
                self.allocated(at,n//self.cluster)
        self.index.volume.update(bitmap_bytes=self.bitmap_bytes,uppercase_verified=self.upper is not None)

    def parse(self,parent,group):
        offset,primary = group[0]
        raw = b"".join(s for _,s in group)
        removed = primary[0]==5
        normalized = bytearray(raw)
        if removed:
            for n in range(0,len(raw),32):
                normalized[n]|=128
        verified = checksum(normalized,16,(2,3))==struct.unpack_from("<H",primary,2)[0]
        stream = group[1][1]
        flag = 0 if removed else 128
        if stream[0]!=flag+64 or stream[1] not in (1,3) or not stream[3]:
            raise Fault("exFAT 缺少有效流扩展")
        chars = stream[3]
        slots = (chars+14)//15
        records = group[2:2+slots]
        if len(records)!=slots or any(r[0]!=flag+65 for _,r in records):
            raise Fault("exFAT 名称槽不完整或标志不一致")
        name_bytes = b"".join(r[2:] for _,r in records)[:chars*2]
        try:
            name = name_bytes.decode("utf-16le")
        except UnicodeError as exc:
            raise Fault("exFAT 文件名编码无效，保留原槽") from exc
        first,size = struct.unpack_from("<IQ",stream,20)
        valid = int.from_bytes(stream[8:16],"little")
        attr = int.from_bytes(primary[4:6],"little")
        folder = bool(attr&16)
        linear = bool(stream[1]&2)
        hash_match = None
        if self.upper is not None:
            caps = b"".join(struct.pack("<H",self.upper[c]) for c, in struct.iter_unpack("<H",name_bytes))
            hash_match = checksum(caps,16)==int.from_bytes(stream[4:6],"little")
        item = dict(offset=offset,slot_offsets=[p for p,_ in group],raw_entry_hex=raw.hex(),
                    path=parent+"/"+name,name_utf16le_hex=name_bytes.hex(),attributes=attr,
                    state="DIRECTORY" if folder else "FILE",directory=folder,deleted=removed,cluster=first,
                    bytes=size,valid_data_length=valid,contiguous=linear,set_checksum_verified=verified,
                    name_hash_verified=hash_match,create_raw=primary[8:12].hex(),modify_raw=primary[12:16].hex(),
                    access_raw=primary[16:20].hex(),increments_10ms=list(primary[20:22]),
                    utc_offsets_raw=list(primary[22:25]))
        issue = None
        if not verified or hash_match is False:
            issue = "exFAT 文件集校验和或名称哈希不符"
        elif (not safe_name(name) or any(c in name for c in '*?"<>|') or valid>size
                or size>(self.limit-1)*self.cluster or bool(first)!=bool(size) or not size and linear
                or folder and (valid!=size or size%self.cluster or size>256*WINDOW)):
            issue = "exFAT 文件名、有效数据长度或首簇无效"
        elif len(group)>slots+2:
            self.index.issue("exFAT 含附加扩展，已保留原槽",offset=offset)
            if any(not r[0]&32 for _,r in group[2+slots:]):
                issue = "目录中含未知关键扩展，无法确认数据流"
        if issue:
            self.index.issue(issue,offset=offset)
            item.update(state="DELETED_ENTRY" if removed else "UNREADABLE",reason=issue)
        return item

    def content(self,item,owner):
        valid,length = item["valid_data_length"],item["bytes"]
        for pos,size in self.runs(item["cluster"],length,item["contiguous"],owner):
            written = min(valid,size)
            if written:
                yield pos,written
            valid-=written
            take = min(length,size)
            if take>written:
                self.index.record("history",dict(entry=owner,offset=pos+written,bytes=take-written,
                                                 state="UNINITIALIZED",partition=self.number))
                yield None,take-written
            length-=take

    def deleted(self,item):
        item.update(state="DELETED_ENTRY",basis="exFAT 文件集 InUse 位已清除，恢复标志后校验")
        if (self.index.volume["partial"] or item["directory"] or not item["valid_data_length"]
                or not item["contiguous"] and item["bytes"]>self.cluster):
            item["reason"]="分配状态、有效长度或连续性不足，保留历史元数据"
            self.index.entry(item)
            return
        available = 0
        n = item["cluster"]
        try:
            while available<item["valid_data_length"]:
                self.check()
                pos = self.at(n)
                self.proposals+=1
                if self.proposals>self.limit*4:
                    raise Fault("exFAT 历史重叠簇超过本次核对预算")
                if self.used(n) or self.index.occupied(pos,self.cluster):
                    raise Fault("原簇已重用")
                available+=min(self.cluster,item["valid_data_length"]-available)
                n+=1
        except Fault as exc:
            item["reason"]=str(exc)
        if available:
            item.update(state="CANDIDATE" if available==item["bytes"] else "FRAGMENT",
                        available_bytes=available,content_verified=False,assumption="exfat_free_contiguous")
            self.index.entry(item,[(self.at(item["cluster"]),available)])
        else:
            self.index.entry(item)

    def handle(self,parent,group,depth):
        try:
            if len(group)!=1+group[0][1][1] or len(group)<3:
                raise Fault("exFAT 主目录项与伴随槽数量不符")
            item = self.parse(parent,group)
        except Fault as exc:
            self.index.issue(str(exc),offset=group[0][0],parent=parent,
                             slots=[(p,r.hex()) for p,r in group])
            return
        if "reason" in item:
            self.index.entry(item)
        elif item["deleted"]:
            self.index.pending(item)
        elif item["directory"]:
            row = self.index.entry(item)
            try:
                self.walk(row["path"],self.runs(row["cluster"],row["bytes"],row["contiguous"],row["entry"]),depth+1)
            except Fault as exc:
                self.index.issue(str(exc),offset=item["offset"],path=item["path"])
        else:
            self.index.entry(item,self.content(item,self.index.seq.get("entries",0)+1))

    def walk(self,parent,runs,depth=0):
        if depth>=64:
            raise Fault("exFAT 目录深度超过读取预算")
        group = []
        for at,slot in self.slots(runs):
            if group and (not slot[0]&64 or len(group)>group[0][1][1]):
                self.handle(parent,group,depth)
                group = []
            if slot[0] in (5,133):
                group = [(at,slot)]
            elif group:
                group.append((at,slot))
            elif depth or slot[0] not in (129,130,131,160):
                self.index.record("history",dict(parent=parent,offset=at,partition=self.number,
                                                 raw_hex=slot.hex(),state="OTHER_SLOT"))
                if slot[0]&128 and not slot[0]&32:
                    self.index.issue("exFAT 未识别的活动关键目录项",offset=at)
        if group:
            self.handle(parent,group,depth)

    def scan(self,root_prefix=None):
        self.system()
        self.walk(root_prefix or f"p{self.number}",self.meta(0))
        for item in self.index.deferred():
            self.deleted(item)
