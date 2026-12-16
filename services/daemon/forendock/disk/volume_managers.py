"""Read volume-manager metadata in the partition's coordinate space. Never assemble an array."""
from __future__ import annotations

import re
import struct
import zlib
from datetime import UTC,datetime,timedelta

from ..protocol import Fault

MDA_MAGIC = b" LVM2 x[5A%r0N*>"
MD_MAGIC = struct.pack("<II",0xa92b4efc,1)
MAX_TEXT = 2*1024**2
MAX_INNER = 16
MAX_OBJECTS = 1024


def _tails(size):
    if size>=8192:
        yield (size-8192)&~4095,"mdadm","1.0"
    if size>=1024**2:
        for sector in (0,1856,2047):
            yield size-1024**2+sector*512,"LDM",None


def _ldm_version(raw):
    if raw[:8]==b"PRIVHEAD" and raw[12:16] in (b"\0\2\0\x0b",b"\0\2\0\x0c"):
        return f"2.{raw[15]}"


def signature(head,tail=b"",size=None):
    """Return format, partition-relative header position and revision. Full checks follow in scan."""
    for sector in range(4):
        pos = sector*512
        if (head[pos:pos+8]==b"LABELONE" and head[pos+8:pos+16]==struct.pack("<Q",sector)
                and head[pos+24:pos+32]==b"LVM2 001"):
            return "LVM2",pos,"2"
    for pos,version in ((4096,"1.2"),(0,"1.1")):
        if head[pos:pos+8]==MD_MAGIC:
            return "mdadm",pos,version
    if version:=_ldm_version(head[3072:3088]):
        return "LDM",3072,version
    if size is not None:
        for pos,kind,version in _tails(size):
            i = pos-(size-len(tail))
            raw = tail[i:i+16] if i>=0 else head[pos:pos+16]
            if kind=="mdadm" and raw[:8]==MD_MAGIC:
                return kind,pos,version
            if kind=="LDM" and (version:=_ldm_version(raw)):
                return kind,pos,version
    elif tail:
        # Header-only triage has no absolute length. The scan rechecks 4 KiB alignment.
        k = tail.find(MD_MAGIC,max(0,len(tail)-12287),max(0,len(tail)-8192+8))
        if k>=0:
            return "mdadm",k-len(tail),"1.0"
        if version:=_ldm_version(tail[-512:]):
            return "LDM",-512,version


def probe(image,part,head):
    _,base,size = part
    if match:=signature(head,size=size):
        return match
    for pos,kind,version in _tails(size):
        if pos+16<=len(head):
            continue
        raw = image.at(base+pos,16)
        if kind=="mdadm" and raw[:8]==MD_MAGIC:
            return kind,pos,version
        if kind=="LDM" and (version:=_ldm_version(raw)):
            return kind,pos,version


def _safe(name):
    value = re.sub(r'[/\\:\x00-\x1f\x7f]',"_",name)
    return value if value not in ("",".","..") else "_"


def _text(raw):
    return raw.split(b"\0",1)[0].decode("utf-8","replace")


def _utc(raw):
    seconds,micros = raw&((1<<40)-1),raw>>40
    if not raw or micros>=10**6 or seconds>=253402300800:
        return None
    return (datetime(1970,1,1,tzinfo=UTC)+timedelta(seconds=seconds,microseconds=micros)).isoformat().replace("+00:00","Z")


def _crc(raw):
    # LVM uses the running reflected CRC state, without zlib's final complement.
    return zlib.crc32(raw,0xf597a6cf^0xffffffff)^0xffffffff


TOKEN = re.compile(r'\s+|#[^\n]*|"(?:[^"\\]|\\.){0,4094}"|[A-Za-z0-9_+./-]+|[={}\[\],]')


class Metadata:
    """The text format has named sections, assignments, strings, decimal integers and arrays."""
    def __init__(self,raw):
        try:
            self.text = raw.rstrip(b"\0").decode("utf-8")
        except UnicodeError as exc:
            raise Fault("LVM2 文本元数据编码无效") from exc
        self.pos = self.count = 0
        self.advance()

    def advance(self):
        while self.pos<len(self.text):
            match = TOKEN.match(self.text,self.pos)
            if not match or self.count>=65536:
                raise Fault("LVM2 词法无效或超过词元上限")
            self.count+=1
            token = match[0]
            self.pos = match.end()
            if token[0]=="#" or token[0].isspace():
                continue
            if len(token)>4096:
                raise Fault("LVM2 单个词元过长")
            self.token = token
            return
        self.token = None

    def take(self):
        value = self.token
        if value is None:
            raise Fault("LVM2 文本元数据提前结束")
        self.advance()
        return value

    def value(self,depth):
        if depth>16:
            raise Fault("LVM2 数组嵌套过深")
        value = self.take()
        if value=="[":
            items = []
            while self.token!="]":
                if len(items)>=2048:
                    raise Fault("LVM2 数组过长")
                items.append(self.value(depth+1))
                if self.token=="]":
                    break
                if self.take()!=",":
                    raise Fault("LVM2 数组分隔符无效")
            self.advance()
            return items
        if value.startswith('"'):
            return re.sub(r'\\(["\\])',r'\1',value[1:-1])
        if re.fullmatch(r"-?[0-9]{1,20}",value):
            return int(value)
        raise Fault("LVM2 元数据值无效")

    def section(self,depth=0):
        if depth>16:
            raise Fault("LVM2 元数据嵌套过深")
        out = {}
        while self.token is not None and self.token!="}":
            name,op = self.take(),self.take()
            if name in out or not re.fullmatch(r"[A-Za-z0-9_+.-]{1,128}",name):
                raise Fault("LVM2 字段名重复或无效")
            if op=="{":
                out[name] = self.section(depth+1)
            elif op=="=":
                out[name] = self.value(depth)
            else:
                raise Fault("LVM2 节结构错误")
        if depth:
            self.take()
        elif self.token is not None:
            raise Fault("LVM2 存在多余的节结束符")
        return out


def _uint(data,name,minimum=0):
    n = data.get(name)
    if type(n) is not int or not minimum<=n<2**63:
        raise Fault(f"LVM2 {name} 无效")
    return n


def _pv_id(value):
    if not isinstance(value,str):
        raise Fault("LVM2 PV UUID 缺失")
    raw = value.replace("-","")
    if not re.fullmatch("[A-Za-z0-9]{32}",raw):
        raise Fault("LVM2 PV UUID 格式无效")
    return "-".join(raw[i:j] for i,j in zip((0,6,10,14,18,22,26),(6,10,14,18,22,26,32)))


def _areas(label,pos,size):
    areas = []
    while pos+16<=512:
        begin,n = struct.unpack_from("<QQ",label,pos)
        pos+=16
        if not begin:
            if n:
                raise Fault("LVM2 区域终止项异常")
            return areas,pos
        if begin%512 or begin>=size or begin+n>size:
            raise Fault("LVM2 PV 区域越界")
        areas.append((begin,n))
    raise Fault("LVM2 PV 区域表未结束")


class Manager:
    def __init__(self,image,part,catalog,match,root):
        self.image,self.catalog,self.root = image,catalog,root
        self.idx,self.base,self.size = part
        self.kind,self.pos,self.version = match
        self.volume = catalog.volume
        self.common = dict(manager=self.kind,partition=self.idx,volume_offset=self.base,
                           offset=self.base+self.pos,version=self.version)
        self.volume.update(manager=self.kind,version=self.version,header_offset=self.base+self.pos)
        self.rows = []
        self.scanned = 0

    def read(self,pos,n):
        if pos<0 or n<0 or pos+n>self.size or n>MAX_TEXT:
            raise Fault(f"{self.kind} 元数据超出分区或读取上限")
        return self.image.at(self.base+pos,n)

    def issue(self,reason,**details):
        self.catalog.issue(reason,manager=self.kind,offset=self.base+self.pos,**details)

    def inner(self,row,start,length,path):
        from .volumes import scan_inner
        if start<0 or length<512 or start+length>self.size:
            self.issue("线性数据范围越过分区",path=path)
            return
        if self.scanned>=MAX_INNER:
            self.issue("单分区直扫子卷达到 16 个上限",path=path)
            return
        self.scanned+=1
        spec = self.idx,self.base+start,length
        child = scan_inner(self.image,spec,self.catalog,path)
        row.update(root_prefix=path,inner_format=child["format"],inner_offset=spec[1],
                   inner_bytes=length,inner_partial=child["partial"],depth=1)

    def md(self):
        raw = self.read(self.pos,min(4096,self.size-self.pos))
        if len(raw)<256 or raw[:8]!=MD_MAGIC:
            raise Fault("mdadm 超块截断")
        checksum,max_dev = struct.unpack_from("<II",raw,216)
        end = 256+2*max_dev
        if not max_dev or end>len(raw):
            raise Fault("mdadm 设备角色表越界")
        total = sum(v for v, in struct.iter_unpack("<I",raw[:end&~3]))-checksum
        if end%4:
            total+=int.from_bytes(raw[end-2:end],"little")
        if ((total&0xffffffff)+(total>>32))&0xffffffff!=checksum:
            raise Fault("mdadm sb_csum 校验失败")
        created,level,layout,component,chunk,disks = struct.unpack_from("<QiIQII",raw,64)
        first,n,super_sector = struct.unpack_from("<QQQ",raw,128)
        dev, = struct.unpack_from("<I",raw,160)
        updated,events = struct.unpack_from("<QQ",raw,192)
        start,length = first*512,n*512
        name = _text(raw[32:64])
        role = struct.unpack_from("<H",raw,256+2*dev)[0] if dev<max_dev else None
        features, = struct.unpack_from("<I",raw,8)
        row = dict(set_uuid=raw[16:32].hex(),set_name=name,ctime=created,utime=updated,
                   created_utc=_utc(created),updated_utc=_utc(updated),level=level,layout=layout,
                   raid_disks=disks,dev_number=dev,role=role,events=events,component_bytes=component*512,
                   chunk_sectors=chunk,data_offset=start,data_size=length,super_offset=super_sector*512,
                   sb_csum=checksum,checksum_verified=True,feature_map=features)
        self.rows.append(row)
        if (not disks or level!=1 and not (level==-1 and disks==1)
                or role is None or role>=min(disks,0xff00) or features&(2|4|64|256|512)):
            row["multi_device_incomplete"] = True
            self.issue("mdadm 成员不足、角色非活动、重建中或阵列布局不支持单盘直扫",level=level)
        elif (super_sector*512!=self.pos or not n or start+length>self.size
              or start<self.pos+((end+511)//512)*512 and start+length>self.pos):
            self.issue("mdadm 数据区越界、超块位置不符或与超块重叠")
        else:
            self.inner(row,start,length,f"{self.root}/md/{_safe(name)}")
        self.volume.update(row)

    def ldm(self):
        raw = self.read(self.pos,512)
        logical,count,private,n = struct.unpack_from(">4Q",raw,0x11b)
        row = dict(disk_id=_text(raw[48:112]),disk_group_id=_text(raw[176:240]),
                   disk_group_name=_text(raw[240:272]),logical_start=logical,logical_end=logical+count,
                   private_start=private,private_end=private+n,logical_offset=logical*512,
                   logical_bytes=count*512,private_offset=private*512,private_bytes=n*512,
                   sector_bytes=512,topology_only=True,partial=True)
        self.rows.append(row)
        self.issue("LDM 仅输出拓扑，未拼接跨盘 VBLK 动态卷")
        if not n or (private+n)*512>self.size or not count or logical+count>private:
            self.issue("LDM 逻辑区或私有区边界异常")
        else:
            candidates = {17}
            for block in (1,2,n-3,n-2):
                if not 0<=block<n:
                    continue
                at = (private+block)*512
                toc = self.read(at,512)
                if toc[:8]==b"TOCBLOCK":
                    begin,size = struct.unpack_from(">QQ",toc,46)
                    row["tocblock"] = dict(offset=self.base+at,config_start=begin,config_size=size,
                                           name=_text(toc[36:44]))
                    if 0<begin<begin+size<=n:
                        candidates.add(begin)
                    break
            for block in sorted(candidates):
                if block>=n:
                    continue
                at = (private+block)*512
                db = self.read(at,512)
                if db[:4]==b"VMDB":
                    seq,width,offset,status,major,minor = struct.unpack_from(">IIIHHH",db,4)
                    row["vmdb"] = dict(offset=self.base+at,last_vblk_seq=seq,vblk_size=width,
                                       vblk_offset=offset,update_status=status,version=f"{major}.{minor}")
                    break
        self.volume.update(row)

    def mda(self,at,n):
        header = self.read(at,512)
        crc,magic,version,begin,length = struct.unpack_from("<I16sIQQ",header)
        if (magic!=MDA_MAGIC or version!=1 or begin!=at or n!=length or n<=512
                or crc and _crc(header[4:])!=crc):
            raise Fault("LVM2 MDA0 头部、位置、长度或 CRC 无效")
        rel,count,checksum,flags = struct.unpack_from("<QQII",header,40)
        if not 512<=rel<n or not 0<count<=min(MAX_TEXT,n-512) or flags&1:
            raise Fault("LVM2 活动 MDA 文本被忽略、越界或超过 2 MiB")
        take = min(n-rel,count)
        text = self.read(at+rel,take)
        if count>take:
            text+=self.read(at+512,count-take)
        if checksum and _crc(text)!=checksum:
            raise Fault("LVM2 元数据文本 CRC 不符")
        self.volume.update(mda_offset=self.base+at,mda_bytes=n,metadata_bytes=count,wrapped=count>take,
                           mda_crc_verified=bool(crc),text_crc_verified=bool(checksum))
        return Metadata(text).section()

    def lvm(self):
        raw = self.read(self.pos,512)
        checksum,pv = struct.unpack_from("<II",raw,16)
        if _crc(raw[20:])!=checksum or not 32<=pv<=440:
            raise Fault("LVM2 LABELONE CRC 或 PV 头位置无效")
        ident = _pv_id(raw[pv:pv+32].decode("ascii","replace"))
        device_size, = struct.unpack_from("<Q",raw,pv+32)
        data,pos = _areas(raw,pv+40,self.size)
        metadata,_ = _areas(raw,pos,self.size)
        self.volume.update(pv_uuid=ident,device_size=device_size,label_crc_verified=True)
        if not metadata:
            raise Fault("LVM2 未发现 MDA0，无法确定线性范围")
        doc = self.mda(*metadata[0])
        groups = [(name,g) for name,g in doc.items() if isinstance(g,dict) and "physical_volumes" in g]
        if len(groups)!=1:
            raise Fault("LVM2 MDA0 未给出唯一 VG")
        vg,g = groups[0]
        extent = _uint(g,"extent_size",1)
        pvs,lvs = g["physical_volumes"],g.get("logical_volumes",{})
        if (not isinstance(pvs,dict) or not isinstance(lvs,dict) or len(pvs)+len(lvs)>MAX_OBJECTS
                or not isinstance(g.get("id"),str)):
            raise Fault("LVM2 VG 标识、PV/LV 表或数量无效")
        common = dict(vg_name=vg,vg_id=g["id"],seqno=_uint(g,"seqno"),extent_size=extent,pv_uuid=ident)
        self.volume.update(common,pv_count=len(pvs),lv_count=len(lvs))
        self.rows.append(dict(common,role="VG",pv_count=len(pvs),lv_count=len(lvs)))
        local = []
        for name,p in pvs.items():
            if not isinstance(p,dict):
                raise Fault("LVM2 PV 信息无效")
            current = _pv_id(p.get("id"))==ident
            info = dict(role="PV",vg_name=vg,pv_name=name,id=p["id"],pe_start=_uint(p,"pe_start"),
                        pe_count=_uint(p,"pe_count"),current=current)
            self.rows.append(info)
            if current:
                local.append(info)
        if len(local)!=1:
            self.volume.update(multi_device_incomplete=True)
            raise Fault("LVM2 当前 PV UUID 无唯一匹配")
        if len(pvs)>1:
            self.volume["multi_device_incomplete"] = self.rows[0]["multi_device_incomplete"] = True
            self.issue("LVM2 VG 声明多个 PV，仅核对本分区连续映射",pv_count=len(pvs))
        self.logical(vg,local[0],extent,lvs,data,metadata,device_size)

    def logical(self,vg,pv,extent,lvs,data,metadata,device_size):
        allocated = []
        plans = []
        limit = min(self.size,device_size or self.size)
        for name,lv in lvs.items():
            self.catalog.check()
            if not isinstance(lv,dict):
                raise Fault("LVM2 LV 表无效")
            segments = []
            for key,s in lv.items():
                if not re.fullmatch(r"segment\d+",key):
                    continue
                if not isinstance(s,dict) or not isinstance(s.get("type"),str):
                    raise Fault("LVM2 段类型无效")
                stripes = s.get("stripes",[])
                if (not isinstance(stripes,list) or len(stripes)%2 or
                        any(not isinstance(a,str) or type(b) is not int or b<0
                            for a,b in zip(stripes[::2],stripes[1::2]))):
                    raise Fault("LVM2 stripes 表无效")
                segments.append(dict(start_extent=_uint(s,"start_extent"),extent_count=_uint(s,"extent_count",1),
                                     type=s["type"],stripe_count=_uint(s,"stripe_count") if "stripe_count" in s else 0,
                                     stripes=stripes))
            segments.sort(key=lambda s:s["start_extent"])
            row = dict(role="LV",vg_name=vg,lv_name=name,lv_id=lv.get("id"),segments=segments,
                       pv_uuid=self.volume["pv_uuid"])
            self.rows.append(row)
            first = None
            expected = 0
            if not segments or lv.get("segment_count",len(segments))!=len(segments):
                row["non_contiguous_segments"] = True
            for s in segments:
                count,refs,width = s["extent_count"],s["stripes"],s["stripe_count"]
                if s["start_extent"]!=expected:
                    row["non_contiguous_segments"] = True
                if s["type"] not in ("striped","linear") or width!=1 or len(refs)!=2:
                    row["multi_device_incomplete"] = True
                for ref,pe in zip(refs[::2],refs[1::2]):
                    if ref!=pv["pv_name"]:
                        row["multi_device_incomplete"] = True
                        continue
                    span = (count+width-1)//width if width and len(refs)==2*width else count
                    begin = (pv["pe_start"]+pe*extent)*512
                    end = begin+span*extent*512
                    if first is None:
                        first = begin
                    if begin!=first+expected*extent*512:
                        row["non_contiguous_segments"] = True
                    if (pe+span>pv["pe_count"] or begin<2048 or end>limit
                            or any(begin<a+n and a<end for a,n in metadata)
                            or data and not any(a<=begin and end<=(a+n if n else limit) for a,n in data)):
                        row["invalid_range"] = True
                    allocated.append((begin,end,len(plans)))
                expected+=count
            row.update(data_offset=first,data_size=expected*extent*512)
            plans.append(row)
        # Inspect every physical proposal before accepting either side of an overlap.
        last,owner = 0,None
        for begin,end,i in sorted(allocated):
            if begin<last:
                plans[i]["overlap"] = plans[owner]["overlap"] = True
            if end>last:
                last,owner = end,i
        for row in plans:
            flags = [flag for flag in ("multi_device_incomplete","non_contiguous_segments","invalid_range","overlap")
                     if row.get(flag)]
            if flags or row["data_offset"] is None:
                self.volume.update({k:True for k in flags})
                self.issue("LVM2 缺片、段不连续或物理范围冲突，仅保留拓扑",lv=row["lv_name"],flags=flags)
                continue
            path = f"{self.root}/lvm/{_safe(vg)}/{_safe(row['lv_name'])}"
            self.inner(row,row["data_offset"],row["data_size"],path)


def scan(image,part,catalog,match,root_prefix):
    manager = Manager(image,part,catalog,match,root_prefix)
    try:
        {"LVM2":manager.lvm,"mdadm":manager.md,"LDM":manager.ldm}[manager.kind]()
    except Fault as exc:
        manager.issue(str(exc))
    manager.volume["inner_count"] = manager.scanned
    summary = dict(manager.common,state="VOLUME_TOPOLOGY_SUMMARY",records=len(manager.rows),
                   path=f"{root_prefix}/volume-topology.jsonl",inner_count=manager.scanned,
                   partial=manager.volume["partial"])
    catalog.record("history",summary)
    for row in manager.rows:
        catalog.record("history",dict(manager.common,state="VOLUME_TOPOLOGY",**row))
