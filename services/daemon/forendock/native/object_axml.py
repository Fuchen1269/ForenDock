"""Android binary XML chunk and UTF string pool coordinates, including unrecognized chunks."""
import struct

from ..protocol import Fault
from .objects import Invalid, MAX_BYTES, MAX_NODES


def pool_entries(chunk):
    if len(chunk)<28:
        raise Fault("资源字符串池截断")
    tag,header,size,count,styles,flags,base,style_start = struct.unpack_from("<HH6I",chunk)
    end = style_start or size
    if (tag!=1 or header<28 or not header<=size<=len(chunk) or not base<=end<=size
            or header+4*(count+styles)>base or count>MAX_NODES):
        raise Fault("资源字符串池偏移、计数或长度越界")
    utf8 = bool(flags&256)
    width = 1 if utf8 else 2
    sign = 1<<(width*8-1)
    remaining = MAX_BYTES

    def length(pos):
        if pos+width>end:
            raise Fault("字符串长度被截断")
        n = int.from_bytes(chunk[pos:pos+width],"little")
        pos += width
        if n&sign:
            if pos+width>end:
                raise Fault("字符串双段长度被截断")
            n = ((n^sign)<<(width*8))+int.from_bytes(chunk[pos:pos+width],"little")
            pos += width
        return n,pos

    for i in range(count):
        start = base+struct.unpack_from("<I",chunk,header+4*i)[0]
        units,pos = length(start)
        n,pos = length(pos) if utf8 else (units*2,pos)
        stop = pos+n
        remaining -= n
        if remaining<0 or stop+width>end or any(chunk[stop:stop+width]):
            raise Fault(f"字符串索引 {i} 越界、终止符无效或展开量超出预算")
        encoding = "utf-8" if utf8 else "utf-16le"
        yield start,pos,stop,stop+width,encoding,units


def parse(tree):
    data = tree.data
    if len(data)<8 or data[:4]!=b"\x03\x00\x08\x00":
        raise Invalid("AXML 文件头或版本不匹配",0)
    end = int.from_bytes(data[4:8],"little")
    if not 8<=end<=len(data):
        raise Invalid("AXML 声明长度超出可读范围",4)
    root = tree.start("axml",0,None)
    tree.p = 8
    strings = []
    opens = []
    def lookup(item,key,n,optional=False):
        if optional and n==0xffffffff:
            return
        item[key+"_index"] = n
        if n>=len(strings):
            tree.mark(item,"字符串池引用越界")
        else:
            row = strings[n]
            item[key+"_node"] = row["id"]
            if row.get("text_complete"):
                item[key]=row["text"]
    while tree.p<end:
        pos = tree.p
        if pos+8>end:
            raise Invalid("AXML 块头截断",pos)
        tag,header,size = struct.unpack_from("<HHI",data,pos)
        if not 8<=header<=size or pos+size>end:
            raise Invalid("AXML 块长度或头尺寸无效",pos)
        kind = {1:"string_pool",0x180:"resource_map",0x100:"namespace_start",0x101:"namespace_end",
                0x102:"element_start",0x103:"element_end",0x104:"cdata"}.get(tag,"unknown_chunk")
        row = tree.start(kind,pos,root,tag=tag,header_bytes=header)
        base = pos+header
        if tag==1:
            strings = []
            try:
                for i,(a,b,c,d,codec,units) in enumerate(pool_entries(data[pos:pos+size])):
                    item = tree.start("pool_string",pos+a,row,index=i,utf16_units=units,
                                      payload_range=[tree.base+pos+b,tree.base+pos+c])
                    tree.text(item,data[pos+b:pos+c],codec)
                    if item.get("text_complete") and len(item["text"].encode("utf-16le"))//2!=units:
                        tree.mark(item,"声明字符数与解码结果不符")
                    tree.finish(item,pos+d)
                    strings.append(item)
            except Fault as exc:
                raise Invalid(str(exc),pos) from exc
        elif tag==0x180:
            if (size-header)%4:
                raise Invalid("资源编号表长度不对齐",base)
            for j in range(base,pos+size,4):
                it = tree.start("resource_id",j,row,index=(j-base)//4)
                tree.finish(it,j+4,value=int.from_bytes(data[j:j+4],"little"))
        elif tag in (0x100,0x101,0x102,0x103,0x104):
            minimum = {0x102:20,0x104:12}.get(tag,8)
            if header<16 or header+minimum>size:
                raise Invalid("节点头或扩展被截断",base)
            row["line"] = int.from_bytes(data[pos+8:pos+12],"little")
            ns,name = struct.unpack_from("<II",data,base)
            if tag==0x104:
                lookup(row,"content",ns)
            else:
                lookup(row,"namespace" if tag in (0x102,0x103) else "prefix",ns,True)
                lookup(row,"name",name)
            if tag==0x102:
                opens.append((ns,name))
                start,step,count = struct.unpack_from("<HHH",data,base+8)
                if start<20 or step<20 or base+start+count*step>pos+size:
                    raise Invalid("AXML 属性范围无效",base+8)
                for i in range(count):
                    a = base+start+step*i
                    space,key,raw,n,zero,dtype,value = struct.unpack_from("<IIIHBBI",data,a)
                    item = tree.start("attribute",a,row,index=i,value_type=dtype,value=value)
                    if n!=8 or zero:
                        tree.mark(item,"未识别的 Android 属性值布局")
                    lookup(item,"namespace",space,True)
                    lookup(item,"name",key)
                    lookup(item,"raw_value",raw,True)
                    if dtype==3:
                        lookup(item,"string_value",value)
                    tree.finish(item,a+step)
            elif tag==0x103 and (not opens or opens.pop()!=(ns,name)):
                tree.mark(row,"结束元素缺少匹配的起点")
        else:
            tree.mark(row,"未解释的资源块")
        tree.p = pos+size
        tree.finish(row)
    if opens:
        tree.mark(root,"存在未闭合的元素")
    tree.finish(root)
