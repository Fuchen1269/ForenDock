"""Streaming FAT catalogue. Deleted names are metadata, proposed data requires a separate free-cluster check."""
from __future__ import annotations

import struct

from ..native import fat
from ..protocol import Fault
from .catalog import safe_name


class Directory(fat.Volume):
    def __init__(self,image,part,catalog):
        super().__init__(image,part,fat.Walk(catalog.check))
        self.catalog = catalog
        self.catalog.volume.update(self.state.volumes[0])
        boot = self.read(0,512)
        self.mirrored = boot[16]==2 and not (self.bits==32 and struct.unpack_from("<H",boot,40)[0]&128)
        self.copy_cache = {}
        self.slots = 0
        self.proposals = 0

    def _next(self,n):
        a = self.next_cluster(n)
        if self.mirrored:
            offset,cache = self.fat,self.cache
            try:
                self.fat,self.cache = offset+self.fat_size,self.copy_cache
                b = self.next_cluster(n)
                if b!=a:
                    raise Fault("FAT 两份分配表的对应记录不一致")
            finally:
                self.fat,self.cache = offset,cache
        return a

    def runs(self,n,owner):
        while True:
            begin = self.cluster_offset(n)
            count = 1
            while True:
                self.state.check()
                following = self._next(n)
                if following!=n+1:
                    break
                self.cluster_offset(following)
                count+=1
                n = following
            self.catalog.claim(self.start+begin,count*self.cluster_size,owner)
            yield begin,count
            if following>=self.mask-7:
                return
            n = following

    def file_map(self,start,length):
        if start or length:
            owner = self.catalog.seq.get("entries",0)+1
            for at,count in self.runs(start,owner):
                if length<=(count-1)*self.cluster_size:
                    raise Fault("FAT 簇链长于目录项声明")
                n = min(length,count*self.cluster_size)
                yield self.start+at,n
                length -= n
        if length:
            raise Fault("FAT 簇链短于目录项声明")

    def blocks(self,cluster,owner):
        if cluster is None:
            yield self.root,self.root_len
        else:
            for begin,count in self.runs(cluster,owner):
                for k in range(count):
                    yield begin+k*self.cluster_size,self.cluster_size

    def deleted(self,item):
        item["state"]="DELETED_ENTRY"
        item["basis"]="目录项首字节 E5，仅余下的原始名称字节可核"
        if item["directory"] or not item["bytes"]:
            return self.catalog.entry(item)
        start = item["cluster"]
        count = (item["bytes"]+self.cluster_size-1)//self.cluster_size
        available = 0
        try:
            if self.catalog.volume["partial"]:
                raise Fault("当前分配关系未全部核对，暂不推定历史内容")
            for n in range(start,start+count):
                self.state.check()
                self.proposals += 1
                if self.proposals>self.end_cluster*4:
                    raise Fault("重复的历史簇提议超过核对预算")
                at = self.start+self.cluster_offset(n)
                if self.catalog.occupied(at,self.cluster_size) or self._next(n)!=0:
                    raise Fault("起点或后续簇仍被占用，或者分配表未清零")
                available += min(self.cluster_size,item["bytes"]-available)
        except Fault as exc:
            item["reason"]=str(exc)
        if not available:
            return self.catalog.entry(item)
        item.update(state="CANDIDATE" if available==item["bytes"] else "FRAGMENT",
                    assumption="contiguous_free_clusters" if count>1 else "single_free_cluster",
                    allocated=False,available_bytes=available,content_verified=False)
        return self.catalog.entry(item,[(self.start+self.cluster_offset(start),available)])

    def walk(self,parent,cluster,depth=0,owner=0):
        if depth>=64:
            raise Fault("FAT 目录深度超出本次读取预算")
        slots,locations = [],[]
        finished = False
        for offset,size in self.blocks(cluster,owner):
            self.state.check()
            if finished:
                continue
            data = self.read(offset,size)
            for i in range(0,len(data),32):
                self.state.check()
                absolute = self.start+offset+i
                raw = data[i:i+32]
                self.slots += 1
                if raw[0]==0:
                    finished=True
                    break
                if raw[11]==15:
                    if raw[0]==229:
                        self.catalog.record("history",dict(offset=absolute,partition=self.number,raw_hex=raw.hex(),
                                                           state="LFN_SLOT",parent=parent))
                        slots,locations = [],[]
                    else:
                        if raw[0]&64:
                            slots,locations = [],[]
                        if len(slots)<21:
                            slots.append(raw)
                            locations.append(absolute)
                    continue
                removed = raw[0]==229
                name = None if removed else fat.long_name(slots,raw[:11])
                display = fat.name_details(raw,locations)
                if slots and not name:
                    display["invalid_long_name"]=True
                    display["long_slots_hex"]=[s.hex() for s in slots]
                    self.catalog.issue("长名序列或校验不匹配，保留短名及原槽",offset=absolute)
                slots,locations = [],[]
                if raw[11]&8:
                    self.catalog.record("history",dict(offset=absolute,partition=self.number,raw_hex=raw.hex(),
                                                       state="LABEL",parent=parent))
                    continue
                short = fat.short_name(b"?"+raw[1:] if removed else raw)
                if not name and short in (".",".."):
                    continue
                name = name or short
                first,length = struct.unpack_from("<HI",raw,26)
                if self.bits==32:
                    first |= (int.from_bytes(raw[20:22],"little")&4095)<<16
                directory = bool(raw[11]&16)
                path = parent+"/"+name
                item = dict(display,path=path,offset=absolute,bytes=length,directory=directory,cluster=first,
                            short_name=short,attributes=raw[11],raw_entry_hex=raw.hex(),deleted=removed,
                            state="DIRECTORY" if directory else "FILE",clock_basis="DOS local, timezone unknown",
                            create_tenths=raw[13],create_raw=raw[14:18].hex(),access_raw=raw[18:20].hex(),
                            write_raw=raw[22:26].hex())
                if not safe_name(name) or raw[11]&192:
                    self.catalog.issue("目录项名称或属性无效，保留原槽",offset=absolute)
                    self.catalog.entry(dict(item,state="UNREADABLE"))
                elif removed:
                    self.catalog.pending(item)
                elif directory:
                    folder = self.catalog.entry(item)
                    try:
                        self.walk(path,first,depth+1,folder["entry"])
                    except Fault as exc:
                        self.catalog.issue(str(exc),offset=absolute,path=path)
                else:
                    self.catalog.entry(item,self.file_map(first,length))
        if slots:
            self.catalog.issue("缺少短名项的长名槽",offsets=locations,slots_hex=[s.hex() for s in slots])

    def scan(self,root_prefix=None):
        self.walk(root_prefix or f"p{self.number}",self.root_cluster if self.bits==32 else None)
        for item in self.catalog.deferred():
            self.deleted(item)
        self.catalog.volume.update(directory_slots=self.slots,mirrored=self.mirrored)
