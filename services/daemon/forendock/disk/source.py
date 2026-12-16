"""One pinned set of registered case files. No path from a descriptor is opened on the host."""
from __future__ import annotations

import hashlib
import os
import re
import sys
from bisect import bisect_right
from collections import OrderedDict
from contextlib import ExitStack,contextmanager
from pathlib import PurePosixPath

from ..protocol import Fault,encode
from ..workspace import reader

WINDOW = 1024**2
LIMIT = 32*WINDOW
FORMATS = {"ewf","qcow2","vhd","vhdx","vmdk","dmg","android_sparse"}
NUMBER = re.compile(r"^(.*)\.(\d{3,8})$",re.ASCII)
EVIDENCE = re.compile(r"^(.*)\.([e-z][xyz]?)([0-9]{2}|[A-Z]{2})$",re.I|re.ASCII)


def parent(node):
    return PurePosixPath(node["relative"] if node["source"] else node["path"]).parent


def family(node):
    """Automatic grouping is based on registered siblings only. EWF headers are verified independently."""
    name = PurePosixPath(node["relative"]).name
    match = EVIDENCE.fullmatch(name)
    if match and (node["kind"]=="ewf" or match[2].lower() in ("e","ex") and match[3].isdecimal()):
        base,token,n = match.groups()
        token,n = token.lower(),n.upper()
        if len(token)==1:
            number = int(n) if n.isdecimal() else 100+(ord(token)-101)*676+(ord(n[0])-65)*26+ord(n[1])-65
            kind = "ewf"
        elif token[0]=="e":
            number = int(n) if n.isdecimal() else 100+(ord(token[1])-120)*676+(ord(n[0])-65)*26+ord(n[1])-65
            kind = "ewf2"
        else:
            return None
        return (kind,base),number
    if match:=NUMBER.fullmatch(name):
        return ("raw",match[1]),int(match[2])


def group_id(node):
    if match:=family(node):
        return hashlib.sha256(encode([node["source"],str(parent(node)),match[0]])).hexdigest()


def _registered(ws,node,segments):
    anchor = group_id(node)
    if segments is not None:
        if not isinstance(segments,list) or not segments or any(not isinstance(v,str) for v in segments):
            raise Fault("显式分段须为完整、有序的本案 URI 列表")
        parts = [ws.node(v) for v in segments]
        if node["uri"] not in {r["uri"] for r in parts}:
            raise Fault("分段列表不含指定镜像")
        if any((r["source"],parent(r))!=(node["source"],parent(node)) for r in parts):
            raise Fault("分段必须属于同一登记来源与目录")
        if len({r["uri"] for r in parts})!=len(parts):
            raise Fault("同一分段不能重复使用")
    elif anchor:
        parts = []
        for row in ws.db.execute("SELECT * FROM nodes WHERE is_current=1 AND source IS ?",(node["source"],)):
            r = dict(row)
            if group_id(r)==anchor:
                parts.append(r)
        parts.sort(key=lambda r:family(r)[1])
    else:
        parts = [node]
    if anchor and all(group_id(r)==anchor for r in parts):
        indices = [family(r)[1] for r in parts]
        if (not indices or indices[0] not in ((0,1) if family(node)[0][0]=="raw" else (1,))
                or any(a+1!=b for a,b in zip(indices,indices[1:]))):
            raise Fault("镜像段号缺失、重复或次序无效")
    if not parts or any(not p["size"] for p in parts):
        raise Fault("镜像数据为空或不可用")
    return parts


def describe(ws,uri,segments=None):
    with ws.lock:
        node = ws.node(uri)
        ws.resolve(uri)
        nodes = _registered(ws,node,segments)
        parts = []
        for i,row in enumerate(nodes):
            ws.resolve(row["uri"])
            parts.append(dict(index=i+1,**{k:row[k] for k in ("uri","relative","stamp","size","sha256","kind")}))
        head = nodes[0]
        mode = head["kind"] if head["kind"] in FORMATS else "raw"
        if mode not in ("ewf","raw","vmdk") and len(parts)>1:
            raise Fault("此虚拟盘布局尚不支持跨文件块映射")
        if mode=="raw" and any(p["kind"]=="ewf" for p in parts):
            raise Fault("原始分段中混入 EWF 容器")
        if sum(r["size"] for r in parts)>=2**63:
            raise Fault("镜像总长度超出当前文件偏移范围")
        return dict(parts=parts,mode=mode,group=group_id(head) if segments is None else None,
                    order="provided" if segments is not None else "numbered" if family(head) else "single")


def valid(ws,spec):
    with ws.lock:
        for ref in spec["parts"]:
            ws.resolve(ref["uri"])
            row = ws.node(ref["uri"])
            if any(row[k]!=ref[k] for k in ("stamp","size","sha256","relative","kind")):
                raise Fault("分段登记版本有变化，请重新扫描")
        if spec.get("group"):
            current = _registered(ws,ws.node(spec["parts"][0]["uri"]),None)
            if [r["uri"] for r in current]!=[r["uri"] for r in spec["parts"]]:
                raise Fault("已登记的分段集合发生变化，请重新扫描")


def withdraw(ws,node):
    group = group_id(node)
    if not group or not ws.db.execute("SELECT 1 FROM sqlite_master WHERE name='disk_outputs'").fetchone():
        return False
    changed = False
    for out,scan in ws.db.execute("""SELECT d.uri,d.scan FROM disk_outputs d JOIN nodes n ON n.uri=d.uri
                                  WHERE n.is_current=1 AND d.batch=?""",(group,)).fetchall():
        spec = ws.require("disk_spec",scan)
        if not any(p["uri"]==node["uri"] and p["stamp"]==node["stamp"] for p in spec["parts"]):
            ws.retire(out)
            changed = True
    return changed


class Sources:
    """Hash all parts on each side of a read; cap simultaneously open descriptors."""
    def __init__(self,ws,spec,check):
        self.ws,self.spec,self.check = ws,spec,check
        self.parts = spec["parts"]
        self.opened = OrderedDict()
        self.resources = ExitStack()

    def verify(self):
        self.close()
        valid(self.ws,self.spec)
        for ref in self.parts:
            self.check()
            h = hashlib.sha256()
            with reader(self.ws.resolve(ref["uri"])) as src:
                while buf:=src.read(WINDOW):
                    self.check()
                    h.update(buf)
            if h.hexdigest()!=ref["sha256"]:
                raise Fault(f"第 {ref['index']} 段 SHA-256 与登记值不同")
        valid(self.ws,self.spec)

    def read(self,i,offset,length):
        if i<0 or i>=len(self.parts) or min(offset,length)<0 or length>LIMIT or offset+length>self.parts[i]["size"]:
            raise Fault("单次分段读取越过文件边界或内存窗口")
        if i not in self.opened:
            if len(self.opened)>=8:
                manager,_ = self.opened.popitem(last=False)[1]
                manager.__exit__(None,None,None)
            manager = reader(self.ws.resolve(self.parts[i]["uri"]))
            self.opened[i] = manager,manager.__enter__()
        self.opened.move_to_end(i)
        stream = self.opened[i][1]
        stream.seek(offset)
        data = stream.read(length)
        if len(data)!=length:
            raise Fault("分段发生截断")
        return data

    def close(self):
        while self.opened:
            manager,_ = self.opened.popitem()[1]
            try:
                manager.__exit__(None,None,None)
            except BaseException:
                for remaining,_ in self.opened.values():
                    remaining.__exit__(*sys.exc_info())
                self.opened.clear()
                raise


class Image:
    def __init__(self,source,size,fmt):
        if size<=0 or size>=2**63:
            raise Fault("逻辑容量超出可读范围")
        self.source,self.size,self.pos = source,size,0
        self.meta = dict(format=fmt,capacity=size)
        self.hashes = {}
        self.issues = []

    def seek(self,offset,whence=os.SEEK_SET):
        if whence not in (0,1,2):
            raise Fault("无效定位基准")
        offset += (0,self.pos,self.size)[whence]
        if not 0<=offset<=self.size:
            raise Fault("定位超过逻辑磁盘")
        self.pos = offset
        return offset

    def tell(self):
        return self.pos

    def read(self,length):
        size = min(length,self.size-self.pos)
        data = self.at(self.pos,size)
        self.pos += size
        return data

    def at(self,offset,length):
        if min(offset,length)<0 or offset+length>self.size or length>LIMIT:
            raise Fault("读取超过逻辑边界或单次内存窗口")
        chunks = []
        while length:
            self.source.check()
            data = self.piece(offset,length)
            if not 0<len(data)<=length:
                raise Fault("逻辑块未完整映射")
            chunks.append(data)
            offset += len(data)
            length -= len(data)
        return b"".join(chunks)

    def blocks(self,offset,size):
        if min(offset,size)<0 or offset+size>self.size:
            raise Fault("逻辑读取区间无效")
        while size:
            n = min(WINDOW,size)
            yield self.at(offset,n)
            size -= n
            offset += n

    def _verify_blocks(self):
        return self.blocks(0,self.size)

    def verify(self,progress):
        digests = {name:hashlib.new(name,usedforsecurity=False) for name in {"sha256",*self.hashes}}
        consumed = 0
        for block in self._verify_blocks():
            for digest in digests.values():
                digest.update(block)
            consumed += len(block)
            progress(consumed,self.size)
        actual = {k:d.hexdigest() for k,d in sorted(digests.items())}
        for k,declared in self.hashes.items():
            if actual[k]!=declared:
                raise Fault(f"逻辑扇区 {k} 与容器声明不一致")
        self.meta.update(digests=actual,declared_hashes=self.hashes)
        return actual["sha256"]


class Raw(Image):
    def __init__(self,source):
        ends = self.ends = []
        total = 0
        for part in source.parts:
            total += part["size"]
            ends.append(total)
        super().__init__(source,total,"RAW")
        self.meta.update(segments=len(ends),last_part_proven=source.spec["order"]=="single")

    def locate(self,offset,length):
        i = bisect_right(self.ends,offset)
        pos = offset-(self.ends[i-1] if i else 0)
        return dict(segment=i+1,physical=pos,length=min(length,self.ends[i]-offset),codec="raw")

    def piece(self,offset,length):
        loc = self.locate(offset,length)
        return self.source.read(loc["segment"]-1,loc["physical"],loc["length"])


@contextmanager
def open_image(ws,spec,check):
    sources = Sources(ws,spec,check)
    try:
        sources.verify()
        if spec["mode"]=="ewf":
            from .ewf import EWF
            image = EWF(sources)
        elif spec["mode"]=="android_sparse":
            from .sparse import AndroidSparse
            image = AndroidSparse(sources)
        elif spec["mode"]=="vmdk":
            from .vmdk import VMDK
            image = VMDK(sources)
        elif spec["mode"]=="qcow2":
            from .qcow import QCOW
            image = QCOW(sources)
        elif spec["mode"]=="dmg":
            from .dmg import DMG
            image = DMG(sources)
        elif spec["mode"]=="vhdx":
            from .vhdx import VHDX
            image = VHDX(sources)
        elif spec["mode"]=="vhd":
            from .virtual import VHD
            image = VHD(sources)
        elif spec["mode"]=="raw":
            image = Raw(sources)
        else:
            raise Fault("该容器目前只有元信息，未实现可核验的逻辑映射")
        if spec.get("expected_bytes") is not None and image.size!=spec["expected_bytes"]:
            raise Fault("逻辑容量与提供的总长不一致")
        yield image
        sources.verify()
    finally:
        try:
            sources.close()
        finally:
            sources.resources.close()
