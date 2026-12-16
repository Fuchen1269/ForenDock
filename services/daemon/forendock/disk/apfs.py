"""APFS container checkpoint, object maps and live unencrypted file-system trees."""
from __future__ import annotations

import json
import sqlite3
import stat
import struct

from ..protocol import Fault,encode
from .virtual import aligned

MASK = 0xffffffff


def u16(buf,at):
    return struct.unpack_from("<H",buf,at)[0]


def u32(buf,at):
    return struct.unpack_from("<I",buf,at)[0]


def u64(buf,at):
    return struct.unpack_from("<Q",buf,at)[0]


def positive(value):
    if not 0<value<2**63:
        raise Fault("APFS 对象编号或事务无效")
    return value


def checked(buf):
    a = b = 0
    for value, in struct.iter_unpack("<I",memoryview(buf)[8:]):
        a+=value
        b+=a
    low = MASK-(a+b)%MASK
    high = MASK-(a+low)%MASK
    if u64(buf,0)!=low+(high<<32):
        raise Fault("APFS 对象 Fletcher-64 校验不符")


def entries(buf,root,params,level):
    flags,depth,count,offset,size = struct.unpack_from("<HHIHH",buf,32)
    if (flags&~0x8007 or bool(flags&1)!=root or bool(flags&2)!=(depth==0)
            or depth>16 or level is not None and level!=depth):
        raise Fault("APFS B 树节点深度或标志无效")
    end = len(buf)-40*root
    if root:
        options,width,key,value = struct.unpack_from("<4I",buf,end)
        if width!=len(buf) or options&0x308:
            raise Fault("APFS B 树使用未支持的区块布局")
        params.update(keys=key,values=value,flags=options,
                      declared_entries=u64(buf,end+24),declared_nodes=u64(buf,end+32))
    fixed = bool(flags&4)
    stride = 4 if fixed else 8
    table = 56+offset
    base = table+size
    if base>end or count*stride>size or fixed and (not params["keys"] or not params["values"]):
        raise Fault("APFS B 树目录越界")
    spans,items = [],[]
    for j in range(count):
        cursor = table+j*stride
        if fixed:
            k,v = struct.unpack_from("<HH",buf,cursor)
            kl,vl = params["keys"],8 if depth else params["values"]
        else:
            k,kl,v,vl = struct.unpack_from("<4H",buf,cursor)
        key,value = base+k,end-v
        if (not kl or key+kl>end or not vl or value<base or value+vl>end or depth and vl!=8):
            raise Fault("APFS B 树键值越界或引用被省略")
        spans.extend(((key,key+kl),(value,value+vl)))
        items.append((key,kl,value,vl))
    spans.sort()
    if any(a[1]>b[0] for a,b in zip(spans,spans[1:])):
        raise Fault("APFS B 树目录存在重叠内容")
    return depth,items


def fields(raw):
    if not raw:
        return
    if len(raw)<4:
        raise Fault("APFS 扩展字段头截断")
    n,used = struct.unpack_from("<HH",raw)
    cursor = 4+4*n
    if cursor+used>len(raw):
        raise Fault("APFS 扩展字段区越界")
    for i in range(n):
        tag,flags,size = struct.unpack_from("<BBH",raw,4+i*4)
        if cursor+size>len(raw):
            raise Fault("APFS 扩展值截断")
        yield tag,flags,raw[cursor:cursor+size]
        cursor+=aligned(size,8)


def inode(raw):
    if len(raw)<92:
        raise Fault("APFS inode 截断")
    parent,stream,birth,modify,change,access,flags,count = struct.unpack_from("<7Qi",raw)
    result = dict(inode_parent=parent,stream_id=positive(stream),internal_flags=str(flags),children_or_links=count,
                  times_ns=dict(birth=str(birth),modify=str(modify),change=str(change),access=str(access)),
                  mode=u16(raw,80),uid=u32(raw,72),gid=u32(raw,76),bsd_flags=u32(raw,68),
                  uncompressed_size=u64(raw,84))
    for tag,fl,data in fields(raw[92:]):
        if tag==8:
            if len(data)!=40 or "bytes" in result:
                raise Fault("APFS 数据流字段长度或数量无效")
            size,allocated,crypto,written,read = struct.unpack("<5Q",data)
            result.update(bytes=size,allocated_bytes=allocated,crypto_id=crypto,
                          bytes_written=str(written),bytes_read=str(read))
    return result


class APFS:
    def __init__(self,image,part,catalog):
        self.image,self.index,self.db,self.check = image,catalog,catalog.db,catalog.check
        self.part,self.start,self.length = part
        header = image.at(self.start,72)
        self.block,self.count = u32(header,36),u64(header,40)
        if (self.block not in (4096,8192,16384,32768,65536) or not self.count
                or self.block*self.count>self.length or u64(header,64)&~2):
            raise Fault("APFS 容量或不兼容特性不受支持")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS ap_map(scope,id,xid,flags,block,size,PRIMARY KEY(scope,id)) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS ap_nodes(block INTEGER PRIMARY KEY,kind);
            CREATE TABLE IF NOT EXISTS ap_inode(id INTEGER PRIMARY KEY,body);
            CREATE TABLE IF NOT EXISTS ap_dir(parent,id,key_at INTEGER PRIMARY KEY,name,body,seen);
            CREATE INDEX IF NOT EXISTS ap_children ON ap_dir(parent,key_at);
            CREATE TABLE IF NOT EXISTS ap_run(id,logical,block,length,flags,crypt,pos,PRIMARY KEY(id,logical)) WITHOUT ROWID;
            DELETE FROM ap_map;
            DELETE FROM ap_nodes;
        """)
        self.read = 0
        self.index.volume.update(format="APFS",block_bytes=self.block,blocks=self.count,volumes=0,
                                 scope="checkpoint_catalog",allocation_verification="file_tree_only")

    def pos(self,block,count=1):
        if block<0 or count<1 or block+count>self.count:
            raise Fault("APFS 物理块越过容器")
        return self.start+block*self.block

    def load(self,block,kind,*,oid=None,sub=None,xid=None,optional=False):
        self.check()
        buf = self.image.at(self.pos(block),self.block)
        checked(buf)
        object_id,transaction,tag,role = struct.unpack_from("<QQII",buf,8)
        if (tag&0xffff!=kind or tag&0x30000000 or oid is not None and oid!=object_id
                or sub is not None and role&0xffff!=sub or xid is not None and transaction>xid):
            raise Fault("APFS 对象标志、编号或事务与引用不符")
        if not optional:
            if not self.db.execute("INSERT OR IGNORE INTO ap_nodes VALUES(?,?)",(block,kind)).rowcount:
                raise Fault("APFS 树节点循环或重复映射")
        return buf

    def checkpoint(self):
        initial = self.load(0,1,oid=1)
        if initial[32:36]!=b"NXSB" or u64(initial,64)!=2:
            raise Fault("仅支持 APFS v2 单存储容器")
        xid,chosen,position = positive(u64(initial,16)),initial,0
        count,base = u32(initial,104),u64(initial,112)
        if count&0x80000000 or not count or not base:
            raise Fault("APFS 检查点描述符分散或缺失")
        self.pos(base,count)
        for j in range(count):
            self.check()
            block = base+j
            probe = self.image.at(self.pos(block),40)
            if probe[32:36]!=b"NXSB" or u32(probe,24)&0xffff!=1:
                continue
            try:
                nxt = self.load(block,1,oid=1)
                if (nxt[32:48]!=initial[32:48] or nxt[56:88]!=initial[56:88]
                        or u32(nxt,104)!=count or u64(nxt,112)!=base):
                    raise Fault("APFS 检查点不属于同一容器")
                current = positive(u64(nxt,16))
            except Fault as exc:
                self.index.issue(str(exc),offset=self.pos(block))
                continue
            self.index.record("history",dict(state="CHECKPOINT",partition=self.part,offset=self.pos(block),
                                              xid=str(current),omap=u64(nxt,160)))
            if current>xid or current==xid and not position:
                chosen,position,xid = nxt,block,current
            elif current==xid and chosen!=nxt:
                raise Fault("APFS 同一事务有冲突的检查点声明")
        if not position:
            self.index.issue("检查点描述符缺少可复核的新版本，仅读取容器首块")
        self.index.volume.update(checkpoint=str(xid),checkpoint_offset=self.pos(position),
                                 container_uuid=chosen[72:88].hex())
        self.xid = xid
        return chosen

    def resolve(self,scope,oid,xid):
        row = self.db.execute("SELECT xid,flags,block,size FROM ap_map WHERE scope=? AND id=?",
                              (scope,positive(oid))).fetchone()
        if not row or row[0]>xid or row[1]&13 or row[3]!=self.block:
            raise Fault("APFS 对象映射缺失、已删除、加密或长度异常")
        return row[2],row[0]

    def tree(self,scope,root,sub,xid):
        params = dict(total=0,nodes=0)
        def visit(oid,level=None):
            physical = scope is None
            at,expected = (oid,xid) if physical else self.resolve(scope,oid,xid)
            buf = self.load(at,2 if level is None else 3,oid=oid,sub=sub,xid=xid)
            if (not physical and u64(buf,16)!=expected or bool(u32(buf,24)&0x40000000)!=physical):
                raise Fault("APFS B 树节点类型与对象映射版本不一致")
            depth,items = entries(buf,level is None,params,level)
            params["nodes"]+=1
            for k,n,v,m in items:
                self.check()
                if depth:
                    yield from visit(positive(u64(buf,v)),depth-1)
                else:
                    params["total"]+=1
                    yield self.pos(at)+k,buf[k:k+n],self.pos(at)+v,buf[v:v+m]
        yield from visit(root)
        if params["total"]!=params["declared_entries"] or params["nodes"]!=params["declared_nodes"]:
            raise Fault("APFS B 树声明的键数或节点数不同")

    def omap(self,scope,block,xid):
        header = self.load(block,11,oid=block,xid=xid)
        if not u32(header,40)&0x40000000:
            raise Fault("APFS 对象映射需要物理索引树")
        prior = (0,0)
        for key_at,key,at,val in self.tree(None,u64(header,48),11,xid):
            if len(key)!=16 or len(val)!=16:
                raise Fault("APFS 对象映射键值长度不同")
            obj,ver = struct.unpack("<QQ",key)
            flags,width,addr = struct.unpack("<IIq",val)
            if (obj,ver)<=prior:
                raise Fault("APFS 映射树键顺序错误")
            prior = obj,ver
            if ver<=xid:
                self.db.execute("INSERT OR REPLACE INTO ap_map VALUES(?,?,?,?,?,?)",
                                (scope,positive(obj),positive(ver),flags,addr,width))

    def read_record(self,key_at,key,at,value):
        if len(key)<8:
            raise Fault("APFS 文件系统键过短")
        header = u64(key,0)
        obj,kind = header&((1<<60)-1),header>>60
        ref = dict(partition=self.part,volume=self.slot,object_id=obj,key_type=kind,offset=key_at,
                   key_bytes=len(key),value_offset=at,value_bytes=len(value))
        if kind==3:
            info = dict(inode(value),inode=obj,inode_offset=at,inode_key=key_at)
            self.db.execute("INSERT INTO ap_inode VALUES(?,?)",(obj,encode(info).decode()))
        elif kind==9:
            start = 12 if self.hashed else 10
            if len(key)<start or len(value)<18:
                raise Fault("APFS 目录项截断")
            length = u32(key,8)&1023 if self.hashed else u16(key,8)
            if length+start!=len(key) or length<2 or key[-1] or b"\0" in key[start:-1] or b"/" in key[start:-1]:
                raise Fault("APFS 目录名称长度不符")
            raw = key[start:-1]
            try:
                name = raw.decode()
            except UnicodeError as exc:
                raise Fault("APFS 文件名不是有效 UTF-8") from exc
            if name in (".",".."):
                raise Fault("APFS 名称指向父路径")
            target = positive(u64(value,0))
            item = dict(ref,raw_name=raw.hex(),parent=obj,child=target,added_ns=str(u64(value,8)),
                        name_hash=u32(key,8)>>10 if self.hashed else None,drec_flags=u16(value,16))
            self.db.execute("INSERT INTO ap_dir VALUES(?,?,?,?,?,0)",(obj,target,key_at,name,encode(item).decode()))
            self.index.record("history",dict(item,state="APFS_DREC",name=name))
        elif kind==8:
            if len(key)!=16 or len(value)!=24:
                raise Fault("APFS 文件数据范围截断")
            logical = u64(key,8)
            size,block,crypto = struct.unpack_from("<3Q",value)
            flags,length = size>>56,size&((1<<56)-1)
            if not length or length%self.block or logical%self.block or logical>=2**63 or block>=self.count:
                raise Fault("APFS 文件范围长度、偏移或块号异常")
            self.db.execute("INSERT INTO ap_run VALUES(?,?,?,?,?,?,?)",
                            (obj,logical,block,length,flags,str(crypto),at))
            self.index.record("history",dict(ref,state="APFS_EXTENT",logical=logical,block=block,
                                              bytes=length,flags=flags,crypto_id=str(crypto)))
        else:
            self.index.record("history",dict(ref,state="APFS_OTHER_KEY"))

    def content(self,node,owner):
        if node["bsd_flags"]&32 or node.get("crypto_id"):
            raise Fault("APFS 文件带压缩标志或有非零加密标识")
        end = 0
        size = node["bytes"]
        rows = self.db.execute("SELECT logical,block,length,flags,crypt,pos FROM ap_run WHERE id=? ORDER BY logical",
                               (node["stream_id"],))
        for logical,block,length,flags,crypt,where in rows:
            self.check()
            if logical!=end or flags or int(crypt):
                raise Fault("APFS 数据范围不连续、标志未知或需解密")
            at = None
            if block:
                count = length//self.block
                at = self.pos(block,count)
                if self.db.execute("SELECT 1 FROM ap_nodes WHERE block>=? AND block<? LIMIT 1",
                                   (block,block+count)).fetchone():
                    raise Fault("APFS 文件范围包含正在读取的元数据")
                # Clones can share the same physical extent. Sharing does not imply deletion.
                self.index.claim(at,length,owner,f"apfs:{block}:{count}")
            if logical<size:
                yield at,min(length,size-logical)
            end+=length
        if end<size:
            raise Fault("APFS 文件数据范围不足")

    def walk(self,parent,folder,seen):
        if folder in seen or len(seen)>128:
            raise Fault("APFS 目录回环或深度超过预算")
        for child,at,name,body,visited in self.db.execute("""SELECT id,key_at,name,body,seen FROM ap_dir
                    WHERE parent=? ORDER BY key_at""",(folder,)):
            self.check()
            if visited:
                raise Fault("APFS 目录有多个上级或回路")
            self.db.execute("UPDATE ap_dir SET seen=1 WHERE key_at=?",(at,))
            info = json.loads(body)
            path = parent+"/"+name
            node = self.db.execute("SELECT body FROM ap_inode WHERE id=?",(child,)).fetchone()
            if not node:
                self.index.issue("APFS 目录引用的 inode 缺失",offset=at,path=path)
                self.index.entry(dict(info,state="UNREADABLE",path=path,directory=False,bytes=0,deleted=False))
                continue
            item = dict(info,**json.loads(node[0]))
            item.update(path=path,directory=stat.S_ISDIR(item["mode"]),deleted=False)
            item.setdefault("bytes",0)
            kind = (item["mode"]>>12)&15
            if item["drec_flags"]&15 not in (0,kind):
                self.index.issue("APFS 目录类型与 inode 不同",path=path,offset=at)
                self.index.entry(dict(item,state="UNREADABLE"))
            elif item["directory"]:
                self.index.entry(dict(item,state="DIRECTORY"),case_sensitive=self.sensitive)
                try:
                    self.walk(path,child,seen|{folder})
                except Fault as exc:
                    self.index.issue(str(exc),offset=at,path=path)
            elif stat.S_ISREG(item["mode"]):
                if "allocated_bytes" not in item and (item["uncompressed_size"] or
                        self.db.execute("SELECT 1 FROM ap_run WHERE id=?",(item["stream_id"],)).fetchone()):
                    self.index.issue("APFS 文件缺少数据流长度",offset=at,path=path)
                    self.index.entry(dict(item,state="UNREADABLE"))
                    continue
                self.index.entry(dict(item,state="FILE"),self.content(item,self.index.seq.get("entries",0)+1),
                                 case_sensitive=self.sensitive)
            else:
                self.index.entry(dict(item,state="SYMLINK" if stat.S_ISLNK(item["mode"]) else "SPECIAL"),
                                 case_sensitive=self.sensitive)

    def volume(self,oid):
        block,transaction = self.resolve(0,oid,self.xid)
        head = self.load(block,13,oid=oid,xid=self.xid)
        if head[32:36]!=b"APSB" or u32(head,36)!=self.slot or u64(head,16)!=transaction:
            raise Fault("APFS 卷标志、槽序或版本不一致")
        flags,features = u64(head,264),u64(head,56)
        label = head[704:960].split(b"\0",1)[0]
        self.index.record("history",dict(state="APFS_VOLUME",partition=self.part,volume=self.slot,
                    offset=self.pos(block),oid=oid,txid=str(transaction),uuid=head[240:256].hex(),
                    label=label.decode("utf-8","replace"),raw_label=label.hex(),snapshots=u64(head,216),
                    flags=flags,incompat=features,files=u64(head,184),directories=u64(head,192)))
        if (not flags&1 or features&~11 or u64(head,160) or u32(head,116)&0xf0000000):
            raise Fault("APFS 加密、封印、回滚中或未支持的卷特性")
        if u64(head,216):
            self.index.issue("仅读取该卷活动文件树，未展开 APFS 快照",volume=self.slot)
        self.hashed = bool(features&9)
        self.sensitive = not bool(features&1)
        self.db.execute("DELETE FROM ap_dir")
        self.db.execute("DELETE FROM ap_inode")
        self.db.execute("DELETE FROM ap_run")
        scope = self.slot+1
        self.omap(scope,u64(head,128),self.xid)
        for key_at,key,at,val in self.tree(scope,u64(head,136),14,self.xid):
            try:
                self.read_record(key_at,key,at,val)
            except sqlite3.IntegrityError as exc:
                raise Fault("APFS 文件树重复的对象或块映射") from exc
            except Fault as exc:
                self.index.issue(str(exc),offset=key_at,value_offset=at,volume=self.slot)
        root = self.db.execute("SELECT body FROM ap_inode WHERE id=2").fetchone()
        if not root or not stat.S_ISDIR(json.loads(root[0])["mode"]):
            raise Fault("APFS 根目录缺失")
        self.walk(f"{self.root_prefix}/volume-{self.slot}",2,set())
        for at,name in self.db.execute("SELECT key_at,name FROM ap_dir WHERE seen=0"):
            self.index.issue("APFS 目录未能从当前根节点到达",offset=at,name=name,volume=self.slot)

    def scan(self,root_prefix=None):
        self.root_prefix = root_prefix or f"p{self.part}"
        head = self.checkpoint()
        maximum = u32(head,180)
        if not 0<maximum<=100:
            raise Fault("APFS 卷槽数量异常")
        self.omap(0,u64(head,160),self.xid)
        for slot in range(maximum):
            oid = u64(head,184+slot*8)
            if oid:
                self.slot = slot
                try:
                    self.volume(oid)
                    self.index.volume["volumes"]+=1
                except Fault as exc:
                    self.index.issue(str(exc),volume=slot,oid=oid)
        if not self.index.volume["volumes"]:
            self.index.issue("APFS 未取得可核验的活动卷")
