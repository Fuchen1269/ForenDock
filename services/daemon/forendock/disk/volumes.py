"""Partition discovery on the logical image, without treating a container header as a partition."""
from __future__ import annotations

import struct

from ..native import fat,headers
from ..protocol import Fault
from . import volume_managers
from .fat import Directory
from .source import WINDOW


def layout(image):
    head = image.at(0,min(65536,image.size))
    if (not headers.partition_table(head,image.size)
            and (head[3:11] in (b"NTFS    ",b"EXFAT   ",b"-FVE-FS-") or head[32:36]==b"NXSB")):
        doc = dict(scheme="superfloppy",partitions=[],sector_size=512)
    else:
        doc = headers.disk_summary("raw",head,b"",image.size)
    if doc.get("scheme")=="GPT":
        sector = doc["sector_size"]
        start,count,width = struct.unpack_from("<QII",head,sector+72)
        if (not count or not 128<=width<=4096 or width%8 or start<2 or count*width>16*WINDOW
                or start*sector+count*width>image.size):
            raise Fault("GPT 表大小、位置或条目宽度未通过核对")
        first,last = struct.unpack_from("<QQ",head,sector+40)
        if first*sector<start*sector+count*width or last>=image.size//sector:
            raise Fault("GPT 可用范围与分区表重叠或越界")
        if doc.get("warning"):
            doc = headers.disk_summary("raw",head,b"",image.size,gpt_table=image.at(start*sector,count*width))
    parts = list(fat.partitions(image,image.size,doc,image.source.check))
    if not parts:
        raise Fault("未发现有效分区或完整卷")
    if parts[0][0]==0 and (match:=volume_managers.probe(image,parts[0],head)):
        doc.update(scheme="superfloppy",volume_signature=match[0])
    return doc,parts


def discover(catalog,doc,parts):
    image = catalog.image
    catalog.record("summary",dict(image.meta,scheme=doc.get("scheme","whole_image"),
                                  partition_sector_bytes=doc.get("sector_size",512)))
    for issue in image.issues:
        catalog.issue(**issue)
    if image.meta.get("last_part_proven") is False:
        catalog.issue("按已登记的编号读取，缺少整体长度或摘要，无法证明末段完整")
    if doc.get("partitions"):
        for part in doc["partitions"]+doc.get("logical_partitions",[]):
            catalog.record("partitions",dict(part,bytes=(part["end"]-part["start"]+1)*doc["sector_size"]))
    else:
        for idx,at,n in parts:
            catalog.record("partitions",dict(index=idx,offset=at,bytes=n,type="whole_image"))
    catalog.checkpoint()


def _filesystem(image,part,catalog,root_prefix,data):
    idx,at,length = part
    if data[32:36]==b"NXSB":
        from .apfs import APFS
        catalog.volume.update(format="APFS")
        reader = APFS
    elif data[3:11]==b"EXFAT   ":
        from .exfat import ExFAT
        catalog.volume.update(format="exFAT")
        reader = ExFAT
    elif data[3:11]==b"NTFS    ":
        from . import vss
        from .ntfs import NTFS
        catalog.volume.update(format="NTFS")
        vss.scan(image,part,catalog,root_prefix)
        reader = NTFS
    elif data.startswith(b"XFSB"):
        from .xfs import XFS
        catalog.volume.update(format="XFS")
        reader = XFS
    elif data.startswith(b"hsqs") or data[1024:1028] in (b"\xe2\xe1\xf5\xe0",b"\x10\x20\xf5\xf2"):
        from .readonly_fs import EROFS,F2FS,SquashFS
        reader = SquashFS if data.startswith(b"hsqs") else EROFS if data[1024]==0xe2 else F2FS
        catalog.volume.update(format=reader.__name__)
    elif data[1080:1082]==b"\x53\xef" and length>=2048 and not headers.is_fat(data):
        from .ext import Ext
        catalog.volume.update(format="ext")
        reader = Ext
    elif headers.is_fat(data):
        reader = Directory
    else:
        catalog.issue("当前未解释该卷的目录，保留可重读的逻辑范围",format="unknown",partition=idx,offset=at)
        return None
    fs = reader(image,part,catalog)
    fs.scan(root_prefix=root_prefix)
    return fs


def scan_inner(image,part,catalog,root_prefix,*,depth=1):
    if depth!=1:
        raise Fault("仅支持一层线性子卷")
    with catalog.subvolume(part,root_prefix) as child:
        try:
            scan(image,part,child,root_prefix,depth=depth)
        except Fault as exc:
            child.issue(str(exc),scope="subvolume",path=root_prefix,offset=part[1])
        return child.volume


def scan(image,part,catalog,root_prefix=None,*,depth=0):
    idx,at,length = part
    root_prefix = root_prefix or f"p{idx}"
    data = image.at(at,min(length,8192))
    if data[3:11]==b"-FVE-FS-" or data.startswith(b"LUKS\xba\xbe"):
        label = "BitLocker" if data[3:11]==b"-FVE-FS-" else "LUKS"
        catalog.volume.update(format=label)
        catalog.issue("加密卷仅保留逻辑范围",format=label,offset=at)
        return
    if match:=volume_managers.probe(image,part,data):
        catalog.volume.update(format=match[0])
        if depth or getattr(catalog,"preflight",False):
            catalog.issue("嵌套卷管理器或引导预检不展开子卷",offset=at,path=root_prefix)
            return
        return volume_managers.scan(image,part,catalog,match,root_prefix)
    fs = _filesystem(image,part,catalog,root_prefix,data)
    if not depth and not getattr(catalog,"preflight",False):
        from . import carve
        if carve.eligible(catalog.volume):
            carve.scan(image,catalog,fs,root_prefix)
