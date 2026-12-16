"""NTFS 3.x, a read-only MFT catalogue. Reparse points and on-disk paths are never followed."""
from __future__ import annotations

import json
import struct
from bisect import bisect_right
from functools import lru_cache

from ..native import usnjrnl
from ..protocol import Fault,encode
from .catalog import location,safe_name

MASK = (1<<48)-1


def number(raw,at,width):
    if at<0 or at+width>len(raw):
        raise Fault("NTFS 字段越过记录边界")
    return int.from_bytes(raw[at:at+width],"little")


def restore(raw,magic=b"FILE"):
    """Validate every 512-byte trailer before using any restored attribute."""
    if len(raw)<512 or len(raw)%512 or raw[:4]!=magic:
        raise Fault("NTFS 记录标志或长度无效")
    start,count = struct.unpack_from("<HH",raw,4)
    if start<(42 if magic==b"FILE" else 24) or start%2 or start+count*2>510 or count<1+len(raw)//512:
        raise Fault("NTFS 扇区尾替换表越界")
    tag = raw[start:start+2]
    fixed = bytearray(raw)
    for i in range(1,1+len(raw)//512):
        end = i*512
        if raw[end-2:end]!=tag:
            raise Fault(f"NTFS 第 {i} 个扇区尾标志不符")
        fixed[end-2:end]=raw[start+i*2:start+i*2+2]
    return bytes(fixed),start


def resident_map(start,length,usa):
    """Map reconstructed resident values back to the actual USA bytes in the original MFT."""
    while length:
        block = start//512
        pos = start%512
        n = min(length,512-pos if pos>=510 else 510-pos)
        yield (usa+2*(block+1)+pos-510 if pos>=510 else start),n
        start+=n
        length-=n


def runlist(buf,begin,last,clusters):
    current = seen = 0
    while begin<len(buf):
        descriptor = buf[begin]
        if not descriptor:
            if seen!=last+1:
                raise Fault("NTFS 数据段簇数与 VCN 不符")
            return
        begin+=1
        low,high = descriptor&15,descriptor>>4
        end = begin+low+high
        if not 1<=low<=8 or high>8 or end>len(buf):
            raise Fault("NTFS 数据段描述越界")
        n = number(buf,begin,low)
        if not n or seen+n>last+1:
            raise Fault("NTFS 运行长度无效")
        if high:
            current+=int.from_bytes(buf[begin+low:end],"little",signed=True)
            if current<0 or current+n>clusters:
                raise Fault("NTFS 物理簇越界")
        yield current if high else None,n
        begin = end
        seen+=n
    raise Fault("NTFS 数据段缺终止符")


def text(raw):
    try:
        return raw.decode("utf-16le")
    except UnicodeError as exc:
        raise Fault("NTFS 属性名或文件名编码无效") from exc


def clocks(data):
    if len(data)<32:
        raise Fault("NTFS 时间戳截断")
    return dict(zip(("birth","modified","mft_changed","accessed"),map(str,struct.unpack_from("<4Q",data))))


def filename(raw):
    if len(raw)<66 or not raw[64] or raw[64]*2+66>len(raw) or raw[65]>3:
        raise Fault("NTFS 文件名属性截断")
    parent = number(raw,0,8)
    value = raw[66:66+raw[64]*2]
    return dict(parent=parent&MASK,parent_sequence=parent>>48,name=text(value),namespace=raw[65],
                raw_name=value.hex(),clocks=clocks(raw[8:40]),nominal_bytes=number(raw,48,8),
                flags=number(raw,56,4))


class Map:
    def __init__(self,parts):
        self.parts,self.keys = [],[]
        size = 0
        for at,length in parts:
            if length<=0 or at is None:
                raise Fault("NTFS 内部元数据流有未分配区域")
            self.parts.append((at,length))
            self.keys.append(size)
            size+=length
        self.size = size

    def span(self,at,n):
        if at<0 or n<0 or at+n>self.size:
            raise Fault("NTFS 内部流访问越界")
        i = bisect_right(self.keys,at)-1
        while n:
            base,length = self.parts[i]
            delta = at-self.keys[i]
            take = min(length-delta,n)
            yield base+delta,take
            n-=take
            at+=take
            i+=1

    def read(self,image,offset,n):
        return b"".join(image.at(pos,count) for pos,count in self.span(offset,n))


def attributes(buf,start,end):
    i = start
    while i+4<=end:
        kind = number(buf,i,4)
        if kind==0xffffffff:
            return
        if not kind or i+16>end:
            raise Fault("NTFS 属性头截断")
        length,nonres,chars,name_at,flags,ident = struct.unpack_from("<IBBHHH",buf,i+4)
        base = 64 if nonres else 24
        if (nonres>1 or length%8 or length<base or i+length>end
                or chars and (name_at<base or name_at+2*chars>length)):
            raise Fault("NTFS 属性长度或名称偏移无效")
        name = text(buf[i+name_at:i+name_at+chars*2]) if chars else ""
        data = dict(kind=kind,id=ident,offset=i,length=length,name=name,flags=flags,resident=not nonres)
        lower = max(base,name_at+2*chars if chars else base)
        if not nonres:
            size,offset = struct.unpack_from("<IH",buf,i+16)
            if offset<lower or offset+size>length:
                raise Fault("NTFS 驻留属性值越界")
            data.update(bytes=size,valid=size,payload=i+offset)
        else:
            first,last,offset,compression = struct.unpack_from("<QqHH",buf,i+16)
            allocated,size,valid = struct.unpack_from("<QQQ",buf,i+40)
            if offset<lower or offset>=length or last< -1 or not first and valid>size:
                raise Fault("NTFS 非驻留属性边界无效")
            data.update(bytes=size,valid=valid,allocated=allocated,compression=compression,first=first,last=last,
                        mapping=buf[i+offset:i+length].hex())
        yield data
        i+=length
    raise Fault("NTFS 属性缺少结束标记")


def record(raw,index):
    buf,usa = restore(raw)
    sequence,links,at,flags,used,total,base = struct.unpack_from("<4HIIQ",buf,16)
    if (at<usa+number(raw,6,2)*2 or at%8 or used>total or total!=len(buf)
            or at+4>used or usa>=48 and number(buf,44,4) not in (0,index)):
        raise Fault("NTFS 文件记录号、属性位置或使用长度不符")
    attrs = list(attributes(buf,at,used))
    names,created = [],{}
    for a in attrs:
        if a["resident"] and a["kind"] in (16,48):
            value = buf[a["payload"]:a["payload"]+a["bytes"]]
            if a["kind"]==16:
                created = clocks(value)
            else:
                names.append(dict(filename(value),attribute=a["id"]))
    return dict(id=index,sequence=sequence,flags=flags,active=bool(flags&1),directory=bool(flags&2),links=links,
                base_record=base&MASK,base_sequence=base>>48,attrs=attrs,usa=usa,names=names,
                standard_filetime=created,lsn=str(number(raw,8,8)),used=used)


def single(rec,kind,name=""):
    found = [a for a in rec["attrs"] if a["kind"]==kind and a["name"]==name]
    if len(found)!=1:
        raise Fault("NTFS 所需属性缺失或有多个区段")
    return found[0]


class NTFS:
    def __init__(self,image,part,catalog):
        self.image,self.index,self.db,self.check = image,catalog,catalog.db,catalog.check
        self.part,self.start,self.length = part
        boot = image.at(self.start,512)
        sector,spc = struct.unpack_from("<HB",boot,11)
        total,self.first,mirror = struct.unpack_from("<3Q",boot,40)
        width = struct.unpack_from("b",boot,64)[0]
        if (boot[510:512]!=b"\x55\xaa" or sector not in (512,1024,2048,4096)
                or spc not in (1,2,4,8,16,32,64,128) or total*sector>self.length
                or not -16<=width<=127 or not width):
            raise Fault("NTFS 引导参数无效")
        self.cluster,self.clusters = sector*spc,total//spc
        self.width = self.cluster*width if width>0 else 1<<-width
        if (not 512<=self.width<=65536 or self.width&(self.width-1)
                or not 0<self.first<self.clusters or not 0<mirror<self.clusters):
            raise Fault("NTFS 文件记录大小或 MFT 位置不符")
        catalog.volume.update(format="NTFS",sector_bytes=sector,cluster_size=self.cluster,clusters=self.clusters,
                              serial=boot[72:80].hex(),mft_cluster=self.first,mirror_cluster=mirror,
                              record_size=self.width,view="MFT_FILE_NAME",clock_basis="FILETIME 100 ns UTC")
        self.db.execute("CREATE TABLE IF NOT EXISTS nt_records(id INTEGER PRIMARY KEY,active,directory,body)")
        self.db.execute("""CREATE TABLE IF NOT EXISTS nt_links(
                            parent,child,seq,name,data,PRIMARY KEY(parent,child,seq,name)) WITHOUT ROWID""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS nt_todo(vcn INTEGER PRIMARY KEY,depth,done)""")
        self.db.execute("DELETE FROM nt_records")
        self.db.execute("DELETE FROM nt_links")
        self.get = lru_cache(64)(self._get)
        self.bitmap = self.mft_bitmap = None
        self.allocation_reads = 0
        self.journal = None

    def blocks(self,a,*,journal=False):
        sparse_unit = journal and a["flags"]&0x8000 and a["compression"]==4
        if a["flags"]&0x40ff or a["compression"] and not sparse_unit:
            raise Fault("未解释 NTFS 压缩或加密流")
        if a["first"] or a["bytes"]>(a["last"]+1)*self.cluster:
            raise Fault("NTFS 运行表不涵盖完整数据流")
        runs = bytes.fromhex(a["mapping"])
        for cluster,n in runlist(runs,0,a["last"],self.clusters):
            if cluster is None and not a["flags"]&0x8000:
                raise Fault("NTFS 非稀疏属性有未分配运行")
            yield None if cluster is None else self.start+cluster*self.cluster,n*self.cluster

    def resident(self,node,a):
        for start,n in resident_map(a["payload"],a["bytes"],node["usa"]):
            yield from self.mft.span(node["id"]*self.width+start,n)

    def internal(self,node,a):
        size = a["valid"]
        if a["resident"]:
            return Map(self.resident(node,a))
        parts = []
        for at,n in self.blocks(a):
            if size:
                parts.append((at,min(size,n)))
                size-=min(size,n)
        if size:
            raise Fault("NTFS 元数据长度大于可访问的范围")
        return Map(parts)

    def bits(self,rec,a,minimum):
        stream = self.internal(rec,a)
        if stream.size*8<minimum:
            raise Fault("NTFS 分配位图短于声明记录或簇数")

        @lru_cache(64)
        def page(at):
            return stream.read(self.image,at,min(4096,stream.size-at))

        def used(n):
            if n<0 or n>=stream.size*8:
                raise Fault("NTFS 位图下标越界")
            return bool(page((n//8)//4096*4096)[n//8%4096]&(1<<(n%8)))
        return used

    def _get(self,idx):
        row = self.db.execute("SELECT body FROM nt_records WHERE id=?",(idx,)).fetchone()
        if not row:
            raise Fault(f"未取得 NTFS 文件记录 {idx}")
        return json.loads(row[0])

    def load(self):
        initial = self.start+self.first*self.cluster
        if initial+self.width>self.start+self.length:
            raise Fault("NTFS 引导指向分区之外的 MFT")
        boot = self.image.at(initial,self.width)
        main = record(boot,0)
        if not main["active"] or not main["names"] or main["names"][0]["name"]!="$MFT":
            raise Fault("NTFS 首记录不是活动 $MFT")
        stream = single(main,128)
        if stream["resident"] or stream["flags"] or stream["valid"]>self.length:
            raise Fault("NTFS $MFT 数据流无效")
        self.mft = self.internal(main,stream)
        if (self.mft.size%self.width or not self.mft.parts or self.mft.parts[0][0]!=initial
                or self.mft.read(self.image,0,self.width)!=boot):
            raise Fault("NTFS 引导记录与 $MFT 自映射不同")
        total = self.mft.size//self.width
        self.index.volume["mft_records"]=total
        try:
            self.mft_bitmap = self.bits(main,single(main,176),total)
        except Fault as exc:
            self.index.issue(str(exc),scope="$MFT::$BITMAP")
        for j in range(total):
            self.check()
            start = j*self.width
            raw = self.mft.read(self.image,start,self.width)
            if not any(raw) and (not self.mft_bitmap or not self.mft_bitmap(j)):
                continue
            refs = list(self.mft.span(start,self.width))
            try:
                node = record(raw,j)
            except Fault as exc:
                self.index.issue(str(exc),record=j,offset=refs[0][0],record_map=refs)
                continue
            node.update(offset=refs[0][0],record_map=refs)
            match = self.mft_bitmap(j)==node["active"] if self.mft_bitmap else None
            if match is False:
                self.index.issue("NTFS MFT 分配位与文件记录标志冲突",record=j,offset=refs[0][0])
            node["mft_bit_verified"]=match
            self.db.execute("INSERT INTO nt_records VALUES(?,?,?,?)",
                            (j,node["active"],node["directory"],encode(node).decode()))
            self.index.record("history",dict(state="MFT",partition=self.part,
                              **{k:node[k] for k in ("id","sequence","offset","flags","base_record","base_sequence",
                                   "record_map","links","lsn","standard_filetime","mft_bit_verified","used")}))
            for a in node["attrs"]:
                self.index.record("history",dict(state="ATTRIBUTE",partition=self.part,record=j,**a))
        if not (self.get(5)["directory"] and self.get(5)["active"]):
            raise Fault("NTFS 根目录 MFT 记录缺失")
        try:
            bitmap = self.get(6)
            if (not bitmap["active"] or bitmap["mft_bit_verified"] is False
                    or not any(f["name"]=="$Bitmap" for f in bitmap["names"])):
                raise Fault("NTFS 活动簇位图记录不符")
            self.bitmap = self.bits(bitmap,single(bitmap,128),self.clusters)
        except Fault as exc:
            self.index.issue(str(exc),scope="$Bitmap")
        self.index.volume.update(cluster_bitmap=bool(self.bitmap),mft_bitmap=bool(self.mft_bitmap))

    def index_node(self,idx,data,at,depth):
        if len(data)<at+16 or depth>=32:
            raise Fault("NTFS 索引目录层数或节点边界无效")
        first,used,allocated,flags = struct.unpack_from("<4I",data,at)
        if not 16<=first<=used<=allocated<=len(data)-at or first%8 or flags&~1:
            raise Fault("NTFS 索引头范围或标记无效")
        off = at+first
        while off+16<=at+used:
            self.check()
            reference,n,key,mode = struct.unpack_from("<QHHI",data,off)
            branch = bool(mode&1)
            if mode&~3 or not 16+key+8*branch<=n<=at+used-off or n%8:
                raise Fault("NTFS 文件名索引项越界")
            if branch:
                vcn = number(data,off+n-8,8)
                if vcn>self.length//512:
                    raise Fault("NTFS 子索引序号超出分区")
                changed = self.db.execute("INSERT OR IGNORE INTO nt_todo VALUES(?,?,0)",(vcn,depth+1))
                if not changed.rowcount:
                    raise Fault("NTFS 目录索引回环或交叉引用")
            if mode&2:
                return
            fn = filename(data[off+16:off+16+key])
            if fn["parent"]!=idx or fn["parent_sequence"]!=self.get(idx)["sequence"]:
                raise Fault("NTFS 索引键的父目录引用不符")
            self.db.execute("INSERT OR IGNORE INTO nt_links VALUES(?,?,?,?,?)",
                            (idx,reference&MASK,reference>>48,fn["raw_name"],encode(fn).decode()))
            self.index.record("history",dict(state="INDEX",partition=self.part,record=idx,
                              child=reference&MASK,sequence=reference>>48,key=fn,index_offset=off,depth=depth))
            off+=n
        raise Fault("NTFS 文件名索引缺结束项")

    def directory(self,node):
        idx = node["id"]
        root = self.internal(node,single(node,144,"$I30"))
        if root.size<32 or root.size>self.width:
            raise Fault("NTFS 文件名索引根长度无效")
        data = root.read(self.image,0,root.size)
        kind,order,size = struct.unpack_from("<III",data)
        if kind!=48 or order!=1 or not 512<=size<=65536 or size&(size-1):
            raise Fault("无法解释 NTFS 索引种类或记录尺寸")
        self.db.execute("DELETE FROM nt_todo")
        self.index_node(idx,data,16,0)
        alloc = None
        while row:=self.db.execute("SELECT vcn,depth FROM nt_todo WHERE done=0 LIMIT 1").fetchone():
            self.check()
            vcn,depth = row
            if alloc is None:
                alloc = self.internal(node,single(node,160,"$I30"))
                if alloc.size>self.length:
                    raise Fault("NTFS 索引总长超出卷")
                active = self.bits(node,single(node,176,"$I30"),alloc.size//size)
            location = vcn*(self.cluster if self.cluster<=size else 512)
            if location%size or not active(location//size):
                raise Fault("NTFS 子索引位置或活动位异常")
            raw = alloc.read(self.image,location,size)
            data,_ = restore(raw,b"INDX")
            if number(data,16,8)!=vcn:
                raise Fault("NTFS 子索引 VCN 不一致")
            self.db.execute("UPDATE nt_todo SET done=1 WHERE vcn=?",(vcn,))
            self.index_node(idx,data,24,depth)

    def path(self,node,name):
        seen = {node["id"]}
        parts = [name["name"]]
        links = []
        rec = node
        while True:
            self.check()
            if len(seen)>128 or name["parent"] in seen or not safe_name(parts[-1]):
                raise Fault("NTFS 父目录环、过深的路径或无效层级名称")
            target = self.get(name["parent"])
            if (not target["directory"] or not target["active"] or target["mft_bit_verified"] is False
                    or target["sequence"]!=name["parent_sequence"]):
                raise Fault("NTFS 上级目录已替换或父引用无效")
            if rec["active"]:
                found = self.db.execute("""SELECT 1 FROM nt_links WHERE parent=? AND child=?
                            AND seq=? AND name=?""",(target["id"],rec["id"],rec["sequence"],name["raw_name"])).fetchone()
                links.append(bool(found))
            if name["parent"]==5:
                return self.root_prefix+"/"+"/".join(reversed(parts)),bool(links) and all(links)
            seen.add(target["id"])
            choices = [f for f in target["names"] if f["namespace"]!=2] or target["names"]
            if len(choices)!=1:
                raise Fault("NTFS 父目录无唯一可核对的主名称")
            name,rec = choices[0],target
            parts.append(name["name"])

    def verify_allocation(self,pos,length,active):
        if not self.bitmap:
            raise Fault("缺少 NTFS 簇分配位图")
        first = (pos-self.start)//self.cluster
        for n in range(first,first+length//self.cluster):
            if not n%4096:
                self.check()
            self.allocation_reads+=1
            if self.allocation_reads>16*self.clusters:
                raise Fault("重复核对的 NTFS 分配范围超过本次预算")
            if self.bitmap(n)!=active:
                raise Fault(f"NTFS 簇 {n} 的位图与记录状态不符")
            if not active and self.index.occupied(self.start+n*self.cluster,self.cluster):
                raise Fault(f"NTFS 簇 {n} 仍由其他记录引用")
            yield n

    def stream(self,rec,a,owner,*,journal=False):
        if a["resident"]:
            yield from self.resident(rec,a)
            return
        remaining,valid = a["bytes"],a["valid"]
        for pos,n in self.blocks(a,journal=journal):
            if pos is not None:
                self.index.claim(pos,n,owner,f'{rec["id"]}/{a["id"]}')
                for _ in self.verify_allocation(pos,n,True):
                    pass
            size = min(remaining,n)
            written = min(valid,size)
            if written:
                yield pos,written
            if size>written:
                if pos is not None:
                    self.index.record("history",dict(entry=owner,partition=self.part,state="UNINITIALIZED",
                                                      offset=pos+written,bytes=size-written))
                yield None,size-written
            valid-=written
            remaining-=size

    def deleted(self,rec,a,item):
        item.update(state="DELETED_ENTRY",basis="MFT 文件记录未使用，原文件名和属性仍存在")
        if (not rec["mft_bit_verified"] or not a or not a["valid"] or rec["directory"]
                or any(t["kind"] in (32,192) for t in rec["attrs"])):
            item["reason"]="分配状态不确定、可读字节为空或需解释扩展属性"
            self.index.entry(item)
            return
        spans = []
        if a["resident"]:
            spans = list(self.resident(rec,a))
            item["assumption"]="unused_resident_attribute"
        else:
            item["assumption"]="free_ntfs_runlist"
            remaining = a["valid"]
            try:
                for at,n in self.blocks(a):
                    if not remaining:
                        continue
                    if at is None:
                        raise Fault("历史文件稀疏区域不推断内容")
                    count = 0
                    try:
                        for _ in self.verify_allocation(at,n,False):
                            count+=min(remaining,self.cluster)
                            remaining-=min(self.cluster,remaining)
                            if not remaining:
                                break
                    finally:
                        if count:
                            spans.append((at,count))
            except Fault as exc:
                item["reason"]=str(exc)
        length = sum(n for _,n in spans)
        if length:
            item.update(state="CANDIDATE" if length==item["bytes"] else "FRAGMENT",
                        available_bytes=length,content_verified=False)
            self.index.entry(item,spans)
        else:
            self.index.entry(item)

    def journal_entry(self,node,a,item):
        if getattr(self.index,"preflight",False):
            return
        entry = self.index.seq.get("entries",0)+1
        try:
            # Complete allocation checks even if the journal parser later stops at its budget.
            if a["bytes"]>=2**63:
                raise Fault("USN 日志流长度超过可表示范围")
            parts = list(self.stream(node,a,entry,journal=True))
        except Fault as exc:
            self.index.issue(str(exc),entry=entry,path=item["path"])
            self.index.entry(dict(item,state="UNREADABLE",reason=str(exc)))
            return
        if sum(n for pos,n in parts if pos is None)>1024**2:
            # Never feed a multi-GiB leading hole to Catalog._map for a synthetic file hash.
            # Retain the run list for review, without promising whole-file materialization.
            data = self.index.entry(dict(item,state="USN_STREAM",reason="仅解析已分配范围，未展开稀疏流"))
            offset = 0
            for pos,n in parts:
                self.index.record("history",dict(state="USN_RUN",entry=entry,partition=self.part,
                                  logical_offset=offset,image_offset=pos,length=n))
                offset+=n
        else:
            data = self.index.entry(dict(item,state="FILE"),parts)
        if self.journal is not None:
            self.journal = False
            self.index.issue("多个活动 USN 日志流，不能确定唯一来源",entry=entry,path=item["path"])
        elif data["state"]!="UNREADABLE":
            self.journal = data,parts

    def journal_rows(self):
        if not self.journal:
            return
        item,parts = self.journal
        entry = item["entry"]
        # A later MFT record may contest an earlier allocation, including a hard link.
        if self.db.execute("""SELECT 1 FROM disputed WHERE entry IN (0,?)
                OR entry IN (SELECT first FROM aliases WHERE other=?)""",(entry,entry)).fetchone():
            return
        context = dict(entry=entry,partition=self.part,path=item["path"],record=item["record"],
                       attribute=item["attribute"])
        summary,rows = usnjrnl.scan(self.image.at,parts,item["bytes"],self.check,
                                    locate=lambda at,n:location(self.image,at,n))
        for issue in summary.pop("issues"):
            self.index.issue(**context,scope="$UsnJrnl:$J",**issue)
        self.index.record("history",dict(state="USN_SUMMARY",**context,**summary))
        for _,body,_ in rows:
            self.index.record("history",dict(state="USN_RECORD",**context,**body))

    def emit(self,node):
        idx = node["id"]
        if idx==5 or node["base_record"] or node["base_sequence"]:
            if node["base_record"] or node["base_sequence"]:
                self.index.issue("NTFS 扩展记录单独保留，未拼接跨记录流",record=idx)
            return
        attrs = node["attrs"]
        names = node["names"]
        if not names:
            if idx>=16:
                self.index.issue("NTFS 缺少文件名，不推断路径",record=idx)
            return
        visible = [n for n in names if n["namespace"]!=2] or names
        aliases = [n for n in names if n not in visible]
        streams = [a for a in attrs if a["kind"]==128]
        if node["directory"] or not streams:
            streams.insert(0,None)
        if len(streams)*len(visible)>max(32,self.width//32):
            self.index.issue("NTFS 名称和数据流的组合超出单记录展开预算",record=idx)
            return
        for name in visible:
            try:
                path,linked = self.path(node,name)
                good = True
            except Fault as exc:
                self.index.issue(str(exc),record=idx)
                path,linked,good = f'{self.root_prefix}/[unresolved]/{idx}/'+name["name"],False,False
            for a in streams:
                label = a["name"] if a else ""
                item = dict(path=path+(":"+label if label else ""),offset=node["offset"],record=idx,
                            sequence=node["sequence"],name=name,record_map=node["record_map"],aliases=aliases,
                            bytes=a["bytes"] if a else 0,stream=label,directory=node["directory"] and a is None,
                            deleted=not node["active"],standard_filetime=node["standard_filetime"],
                            link_count=node["links"],index_linked=linked,system=idx<16,flags=node["flags"],
                            mft_bit_verified=node["mft_bit_verified"],attribute=a["id"] if a else None)
                if a:
                    item.update(resident=a["resident"],valid_data_length=a["valid"],attribute_flags=a["flags"])
                if not node["active"]:
                    self.deleted(node,a,item)
                elif (not good or not linked or not node["mft_bit_verified"]
                      or not item["directory"] and (not a or any(t["kind"] in (32,192) for t in attrs))):
                    reason = ("NTFS 活动路径缺少完整索引或位图佐证" if not linked or not node["mft_bit_verified"]
                              else "NTFS 流缺失、跨记录或重解析点，未作普通文件处理")
                    self.index.issue(reason,record=idx,path=path)
                    self.index.entry(dict(item,state="UNREADABLE",reason=reason))
                elif item["directory"]:
                    self.index.entry(dict(item,state="DIRECTORY"))
                elif path.casefold()==self.root_prefix.casefold()+"/$extend/$usnjrnl" and label.casefold()=="$j":
                    self.journal_entry(node,a,item)
                else:
                    self.index.entry(dict(item,state="FILE"),self.stream(node,a,self.index.seq.get("entries",0)+1))

    def scan(self,root_prefix=None):
        self.root_prefix = root_prefix or f"p{self.part}"
        self.load()
        for idx, in self.db.execute("SELECT id FROM nt_records WHERE directory=1 AND active=1 ORDER BY id"):
            self.check()
            try:
                self.directory(self.get(idx))
            except Fault as exc:
                self.db.execute("DELETE FROM nt_links WHERE parent=?",(idx,))
                self.index.issue(str(exc),record=idx,scope="$I30")
        for parent,child,seq,raw in self.db.execute("SELECT parent,child,seq,name FROM nt_links"):
            self.check()
            try:
                node = self.get(child)
                if (not node["active"] or node["sequence"]!=seq
                        or not any(n["parent"]==parent and n["raw_name"]==raw for n in node["names"])):
                    raise Fault("NTFS 目录索引没有对应的当前文件名")
            except Fault as exc:
                self.index.issue(str(exc),parent=parent,child=child)
        for active in ((1,) if getattr(self.index,"preflight",False) else (1,0)):
            for idx, in self.db.execute("SELECT id FROM nt_records WHERE active=? ORDER BY id",(active,)):
                self.check()
                self.emit(self.get(idx))
        self.journal_rows()
