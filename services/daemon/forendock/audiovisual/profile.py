"""Static media structure. All external positions are byte ranges in the registered file."""
from __future__ import annotations

import base64
import hashlib
import re
import struct
import zlib
from contextlib import contextmanager
from fractions import Fraction

from ..protocol import Fault
from ..workspace import reader

PPM = 1_000_000
IMAGES = {"png","jpeg","bmp","tiff","gif"}
# Value sampling applies only to the in-memory interpretation. Every tag retains its exact range.
VALUE_BYTES = 512 * 1024
MAX_IFDS = 128
SIZES = {1:1,2:1,3:2,4:4,5:8,6:1,7:1,8:2,9:4,10:8,11:4,12:8,13:4}
NAMES = {256:"ImageWidth",257:"ImageLength",270:"ImageDescription",271:"Make",272:"Model",
         274:"Orientation",305:"Software",306:"DateTime",315:"Artist",330:"SubIFDs",
         33432:"Copyright",34665:"ExifIFD",34853:"GPSInfo",36867:"DateTimeOriginal",
         36868:"DateTimeDigitized",36880:"OffsetTime",36881:"OffsetTimeOriginal",
         36882:"OffsetTimeDigitized",37510:"UserComment",37521:"SubSecTimeOriginal",
         40962:"PixelXDimension",40963:"PixelYDimension",40965:"InteroperabilityIFD"}
GPS = {0:"GPSVersionID",1:"GPSLatitudeRef",2:"GPSLatitude",3:"GPSLongitudeRef",4:"GPSLongitude",
       5:"GPSAltitudeRef",6:"GPSAltitude",7:"GPSTimeStamp",18:"GPSMapDatum",29:"GPSDateStamp"}


def verified(ws,node,check=lambda:None):
    path = ws.resolve(node["uri"])
    if ws.node(node["uri"])["stamp"]!=node["stamp"]:
        raise Fault("媒体输入版本已变化")
    h = hashlib.sha256()
    with reader(path) as source:
        while block:=source.read(1024*1024):
            check()
            h.update(block)
    if h.hexdigest()!=node["sha256"]:
        raise Fault("媒体摘要已变化，请重新导入")
    return ws.resolve(node["uri"])


@contextmanager
def checked(ws,node,check=lambda:None):
    with reader(verified(ws,node,check)) as stream:
        yield stream
    verified(ws,node,check)


def read(f,at,n,size):
    if not 0<=at<=at+n<=size or n>VALUE_BYTES:
        raise Fault(f"媒体字段范围越界或超过单次解释预算 @{at}")
    f.seek(at)
    value = f.read(n)
    if len(value)!=n:
        raise Fault(f"媒体字段截断 @{at}")
    return value


def text_value(row,raw,codec):
    row["encoding"]=codec
    try:
        row["text"]=raw.decode(codec)
    except UnicodeError:
        row.update(raw_base64=base64.b64encode(raw).decode(),issue="文本编码异常，已保留完整原字节和位置")


def ifds(f,base,length,info):
    end = base+length
    prefix = read(f,base,8,end)
    order = {b"II*\0":"<",b"MM\0*":">"}.get(prefix[:4])
    if not order:
        raise Fault(f"TIFF 类型或字节序错误 @{base}")
    def u32(v):
        return int.from_bytes(v,"little" if order=="<" else "big")
    todo = [(u32(prefix[4:]),"IFD0",0)]
    seen = set()
    directories = []
    # Multiple tags may share a physical payload. Limit repeated materialization,
    # not the number of source fields. Still expose every entry and value range.
    remaining = 4*length
    while todo:
        current,group,depth = todo.pop(0)
        if not current:
            continue
        address = base+current
        if current in seen or depth>16 or len(seen)>=MAX_IFDS or current<8:
            yield dict(group=group,offset=address,bytes=0,issue="IFD 引用循环、偏移或深度异常",base=base)
            continue
        seen.add(current)
        try:
            count = u32(read(f,address,2,end))
            tail=address+2+count*12
            if tail>end:
                raise Fault(f"IFD 表截断 @{address}")
            if any(start<tail and address<stop for start,stop in directories):
                raise Fault(f"IFD 表范围重叠 @{address}")
            directories.append((address,tail))
        except Fault as exc:
            yield dict(group=group,offset=address,bytes=0,issue=str(exc),base=base)
            continue
        for i in range(count):
            at = address+2+i*12
            tag,typ,n,pointer = struct.unpack(order+"HHII",read(f,at,12,end))
            labels = GPS if group=="GPS" else NAMES
            row = dict(group=group,entry=at,base=base,tag=tag,key=labels.get(tag,f"0x{tag:04X}"),
                       type=typ,count=n,order=order,offset=at,bytes=12)
            if typ not in SIZES or not n:
                yield dict(row,issue="不支持的 TIFF 类型或空值",pointer=pointer)
                continue
            size = SIZES[typ]*n
            pos = at+8 if size<=4 else base+pointer
            if pos<base or pos+size>end:
                yield dict(row,issue="TIFF 值超出所属段",declared_offset=pos,declared_bytes=size)
                continue
            row.update(offset=pos,bytes=size)
            if size>VALUE_BYTES or (typ!=2 and n>8192):
                yield dict(row,raw_reference=True,issue="值按原始区间引用，未整体转译")
                continue
            if size>4 and size>remaining:
                yield dict(row,issue="IFD 多次引用重叠内容，按原始区间复核",raw_reference=True)
                continue
            if size>4:
                remaining-=size
            data = read(f,pos,size,end)
            if typ==2:
                text_value(row,data,"ascii")
            elif typ in (5,10):
                fmt = "II" if typ==5 else "ii"
                pairs = list(struct.iter_unpack(order+fmt,data))
                row["rationals"]=pairs
                if any(not b for a,b in pairs):
                    row["issue"]="有理数分母为零"
            elif typ in (1,3,4,6,8,9,13):
                values = struct.unpack(order+str(n)+{1:"B",3:"H",4:"I",6:"b",8:"h",9:"i",13:"I"}[typ],data)
                row["value"]=values[0] if n==1 else values
                if group=="IFD0" and tag in (256,257,274) and n==1 and typ in (3,4):
                    name = {256:"width",257:"height",274:"orientation"}[tag]
                    if name=="orientation" or info["format"]=="tiff":
                        info.setdefault(name,values[0])
                target = {34665:"Exif",34853:"GPS",40965:"Interop",330:"SubIFD"}.get(tag)
                if target and typ in (4,13):
                    if len(todo)+len(values)>MAX_IFDS:
                        row["issue"]="IFD 数量超过遍历预算"
                    else:
                        todo.extend((v,target,depth+1) for v in values)
            else:
                row["raw_base64"]=base64.b64encode(data).decode()
            yield row
        tail = address+2+count*12
        if tail+4<=end:
            link = u32(read(f,tail,4,end))
            if link:
                todo.append((link,"IFD-next",depth+1))
        else:
            yield dict(group=group,offset=tail,bytes=end-tail,issue="IFD 后继指针截断")


def png(f,size,info):
    from ..analyzers.ai_forensics import png_annotation
    at = 8
    while at+12<=size:
        n,tag = struct.unpack(">I4s",read(f,at,8,size))
        pos = at+8
        if at+12+n>size:
            raise Fault(f"PNG 声明长度超过文件 @{at}")
        row = dict(group="PNG",key=tag.decode("latin1"),offset=pos,bytes=n,entry=at)
        if tag in (b"IHDR",b"tEXt",b"zTXt",b"iTXt",b"eXIf",b"tIME"):
            crc = zlib.crc32(tag)
            for i in range(0,n,VALUE_BYTES):
                crc = zlib.crc32(read(f,pos+i,min(n-i,VALUE_BYTES),size),crc)
            if crc!=int.from_bytes(read(f,pos+n,4,size),"big"):
                row["issue"]="PNG 元数据块 CRC 不匹配"
            elif tag==b"IHDR" and n==13:
                info["width"],info["height"]=struct.unpack(">II",read(f,pos,8,size))
            elif tag==b"eXIf":
                try:
                    yield from ifds(f,pos,n,info)
                except Fault as exc:
                    row["issue"]=str(exc)
            elif tag==b"tIME" and n==7:
                row["utc_fields"]=struct.unpack(">H5B",read(f,pos,n,size))
            elif tag in (b"tEXt",b"iTXt",b"zTXt"):
                try:
                    value = png_annotation(tag,read(f,pos,n,size))
                    row.update(value,bytes=n,decoded_bytes=value["bytes"])
                except Fault as exc:
                    row.update(issue=str(exc),raw_reference=True)
        yield row
        at+=n+12
        if tag==b"IEND":
            if at!=size:
                yield dict(group="PNG",key="trailer",offset=at,bytes=size-at)
            return
    raise Fault(f"PNG 缺失 IEND @{at}")


def jpeg(f,size,info):
    at = 2
    while at<size:
        start = at
        if read(f,at,1,size)!=b"\xff":
            raise Fault(f"JPEG 标记错误 @{at}")
        at+=1
        while (tag:=read(f,at,1,size)[0])==255:
            at+=1
            if at-start>65536:
                raise Fault(f"JPEG 填充过长 @{start}")
        at+=1
        if tag==217:
            return
        if 208<=tag<=215 or tag==1:
            continue
        length = int.from_bytes(read(f,at,2,size),"big")
        if length<2 or at+length>size:
            raise Fault(f"JPEG 段越界 @{start}")
        pos,n = at+2,length-2
        data = read(f,pos,n,size)
        row = dict(group="JPEG",key=f"FF{tag:02X}",offset=pos,bytes=n,entry=start)
        if tag in (192,193,194,195,197,198,199,201,202,203,205,206,207) and n>=6:
            info["height"],info["width"]=struct.unpack_from(">HH",data,1)
        elif tag==225 and data.startswith(b"Exif\0\0"):
            try:
                yield from ifds(f,pos+6,n-6,info)
            except Fault as exc:
                row["issue"]=str(exc)
        elif tag==225 and data.startswith(b"http://ns.adobe.com/xap/1.0/\0"):
            text_value(row,data.split(b"\0",1)[1],"utf-8")
        elif tag==254:
            row["raw_base64"]=base64.b64encode(data).decode()
        yield row
        if tag==218:
            return
        at+=length


def wave(f,size,info):
    end = int.from_bytes(read(f,4,4,size),"little")+8
    if not 12<=end<=size:
        raise Fault("RIFF 长度与检材不符")
    at = 12
    audio = None
    multiple = False
    while at+8<=end:
        tag,n=struct.unpack("<4sI",read(f,at,8,end))
        pos = at+8
        if pos+n>end:
            raise Fault(f"RIFF 块长度越界 @{at}")
        row = dict(group="WAVE",entry=at,key=tag.decode("latin1"),offset=pos,bytes=n)
        if tag==b"fmt ":
            if n<16 or "codec" in info:
                raise Fault("WAVE 格式块缺失字段或重复")
            codec,channels,rate,byte_rate,align,bits=struct.unpack("<HHIIHH",read(f,pos,16,end))
            info.update(codec=codec,channels=channels,sample_rate=rate,byte_rate=byte_rate,alignment=align,bits=bits)
            if codec==65534 and n>=40:
                ext=read(f,pos+16,24,end)
                row["subformat"]=ext[8:].hex()
                if ext[:2]==b"\x16\0" and ext[8:] in (bytes.fromhex("0100000000001000800000aa00389b71"),
                                                     bytes.fromhex("0300000000001000800000aa00389b71")):
                    info["codec"]=ext[8]
        elif tag==b"data":
            if audio is not None:
                multiple=True
                row["issue"]="录音含多个 data 块，保留各自区间"
            else:
                audio=pos,n
        elif tag==b"LIST" and n>=4 and read(f,pos,4,end)==b"INFO":
            q = pos+4
            while q+8<=pos+n:
                code,width=struct.unpack("<4sI",read(f,q,8,end))
                if q+8+width>pos+n:
                    row["issue"]="RIFF INFO 项越界"
                    break
                part=dict(group="INFO",key=code.decode("latin1"),entry=q,offset=q+8,bytes=width)
                if width<=VALUE_BYTES:
                    text_value(part,read(f,q+8,width,end),"utf-8")
                else:
                    part.update(issue="INFO 项过长，按区间核对",raw_reference=True)
                yield part
                q+=8+width+width%2
            if q!=pos+n and "issue" not in row:
                row["issue"]="RIFF INFO 尾部或填充不完整"
        yield row
        at=pos+n+(n%2 if pos+n<end else 0)
    if at!=end:
        raise Fault(f"RIFF 块头部截断 @{at}")
    if end<size:
        yield dict(group="WAVE",key="trailer",offset=end,bytes=size-end)
    if "codec" not in info or not audio or multiple:
        raise Fault("缺少格式或单一音频数据块，不能定位样本")
    pos,n = audio
    if (info["codec"] not in (1,3) or not n or not channels or not rate or not align or n%align
            or align!=channels*((bits+7)//8) or byte_rate!=rate*align
            or bits not in ((8,16,24,32) if info["codec"]==1 else (32,64))):
        raise Fault("压缩音频或未对齐的 WAVE，未计算采样位置")
    frames = n//align
    info.update(frames=frames,data_offset=pos,data_bytes=n,duration_ms=(frames*1000+rate-1)//rate)


def syncsafe(value):
    if any(c>=128 for c in value):
        raise Fault("ID3 同步安全整数无效")
    return sum(c<<(i*7) for i,c in enumerate(reversed(value)))


def id3(f,size,info):
    h=read(f,0,10,size)
    major,minor,flags=h[3:6]
    info.update(id3=[major,minor],flags=flags)
    end=10+syncsafe(h[6:10])
    at=10
    if not 10<=end<=size or major not in (2,3,4) or flags&0x80:
        raise Fault("ID3 长度、版本或整段去同步标志不支持")
    if flags&0x40:
        if major==2:
            raise Fault("未解压 ID3v2.2 压缩标签")
        block=read(f,at,4,end)
        skip=syncsafe(block) if major==4 else 4+int.from_bytes(block,"big")
        if skip<4 or skip>end-at:
            raise Fault("ID3 扩展头长度异常")
        yield dict(group="ID3",key="extended",offset=at,bytes=skip)
        at+=skip
    width=6 if major==2 else 10
    while at+width<=end:
        header=read(f,at,width,end)
        name=header[:3 if major==2 else 4]
        if name[0]==0:
            break
        if not re.fullmatch(b"[0-9A-Z]{3,4}",name):
            raise Fault(f"ID3 帧标识无效 @{at}")
        n=syncsafe(header[4:8]) if major==4 else int.from_bytes(header[3:6] if major==2 else header[4:8],"big")
        pos=at+width
        if pos+n>end:
            raise Fault(f"ID3 帧越界 @{at}")
        row=dict(group="ID3",key=name.decode(),entry=at,offset=pos,bytes=n)
        if major!=2 and header[9]:
            row.update(frame_flags=header[8:].hex(),issue="帧含额外编码标志，仅保留区间")
        elif n>VALUE_BYTES:
            row.update(raw_reference=True,issue="长帧按区间核对")
        elif n and name.startswith(b"T"):
            value=read(f,pos,n,end)
            codec={0:"latin1",1:"utf-16",2:"utf-16-be",3:"utf-8"}.get(value[0])
            if codec:
                text_value(row,value[1:],codec)
            else:
                row.update(issue="ID3 未知文字编码",raw_reference=True)
        elif name.startswith(b"W"):
            text_value(row,read(f,pos,n,end),"latin1")
        else:
            row["raw_reference"]=True
        yield row
        at=pos+n
    if at<end:
        yield dict(group="ID3",key="padding",offset=at,bytes=end-at)
    info["audio_offset"]=end+(10 if major==4 and flags&0x10 else 0)
    if info["audio_offset"]>size:
        raise Fault("ID3 尾标记截断")


def identify(f,size):
    header=read(f,0,min(size,16),size)
    if header.startswith(b"RIFF") and header[8:12]==b"WAVE":
        return "wav"
    for prefix,kind in ((b"\x89PNG\r\n\x1a\n","png"),(b"\xff\xd8\xff","jpeg"),(b"BM","bmp"),
                        (b"II*\0","tiff"),(b"MM\0*","tiff"),(b"GIF87a","gif"),(b"GIF89a","gif"),
                        (b"ID3","id3"),(b"fLaC","flac"),(b"OggS","ogg")):
        if header.startswith(prefix):
            return kind
    if header[4:8]==b"ftyp":
        return "mov"
    raise Fault("未识别的媒体内容，保留原始文件供手工检查")


def describe(f,size,emit=lambda row:None):
    kind=identify(f,size)
    info=dict(format=kind,bytes=size,category="image" if kind in IMAGES else "audio" if kind=="wav" else "container")
    info.update(tags=0,issues=0)
    def put(row):
        emit(row)
        info["tags"]+=1
        info["issues"]+=int("issue" in row)
    try:
        if kind in ("wav","id3","png","jpeg","tiff"):
            rows = ifds(f,0,size,info) if kind=="tiff" else {"wav":wave,"id3":id3,"png":png,"jpeg":jpeg}[kind](f,size,info)
            for row in rows:
                put(row)
        elif kind=="bmp":
            w,h=struct.unpack("<ii",read(f,18,8,size))
            info.update(width=w,height=abs(h))
        elif kind=="gif":
            w,h=struct.unpack("<HH",read(f,6,4,size))
            info.update(width=w,height=h)
        else:
            info["metadata_only"]=True
        if kind in IMAGES:
            w,h=info.get("width",0),info.get("height",0)
            orient=info.get("orientation",1)
            if not (w>0 and h>0 and orient in range(1,9)):
                raise Fault("没有可复核的图片尺寸或方向")
            x,y=(h,w) if orient>=5 else (w,h)
            info.update(display_width=x,display_height=y)
    except Fault as exc:
        put(dict(group=kind,issue=str(exc),offset=min(size,f.tell()),bytes=0))
        info.update(error=str(exc))
    return info


def location(info,region):
    """Use display-oriented coordinates and half-open rational audio ranges. Never infer a start date."""
    if info.get("error"):
        raise Fault(info["error"])
    if info["category"]=="image":
        rect=region.get("rect_ppm")
        if (set(region)!={"rect_ppm"} or type(rect)!=list or len(rect)!=4 or any(type(v)!=int for v in rect)
                or not 0<=rect[0]<rect[2]<=PPM or not 0<=rect[1]<rect[3]<=PPM):
            raise Fault("请使用左上原点的百万分比矩形 [左,上,右,下]")
        w,h=info["display_width"],info["display_height"]
        pixels=[(v*(w if i%2==0 else h)+(PPM-1 if i>1 else 0))//PPM for i,v in enumerate(rect)]
        return dict(rect_ppm=rect,pixels=pixels,orientation=info.get("orientation",1),frame=0)
    if info["category"]!="audio" or not info.get("frames"):
        raise Fault("当前媒体尚无可复算的音频时基")
    rate=info["sample_rate"]
    if set(region)=={"time"}:
        units=region["time"]
        if (type(units)!=list or len(units)!=4 or any(type(n)!=int for n in units) or units[1]<=0 or units[3]<=0):
            raise Fault("无效录音时间分数")
        start,end=Fraction(*units[:2]),Fraction(*units[2:])
    elif set(region)=={"start_ms","end_ms"} and all(type(t)==int for t in region.values()):
        start,end=Fraction(region["start_ms"],1000),Fraction(region["end_ms"],1000)
    else:
        raise Fault("请明确录音的起止毫秒")
    limit=Fraction(info["frames"],rate)
    if not 0<=start<end or end>limit:
        raise Fault("音频区间超出录音时长")
    a,b=int(start*rate),-(-end*rate//1)
    stride=info["alignment"]
    return dict(start_ms=int(start*1000),end_ms=-(-end*1000//1),first_frame=a,end_frame=b,
                offset=info["data_offset"]+a*stride,bytes=(b-a)*stride,
                time=region.get("time",[region.get("start_ms"),1000,region.get("end_ms"),1000]))
