"""A byte reader for a subset of Object Serialization stream v5. No classes are loaded or instantiated."""
from .objects import Invalid, MAX_DEPTH

SIZES = {"B":1,"Z":1,"C":2,"S":2,"I":4,"J":8,"F":4,"D":8}
LABELS = {0x70:"null",0x71:"reference",0x72:"class_descriptor",0x73:"object",0x74:"string",0x75:"array",
          0x76:"class",0x77:"block_data",0x78:"end_block",0x79:"reset",0x7a:"long_block_data",
          0x7c:"long_string",0x7e:"enum"}


def parse(t):
    if t.take(4)!=b"\xac\xed\x00\x05":
        raise Invalid("不支持的 Java 序列化头或版本",0)
    root = t.start("java_serialization",0,None,version=5)
    handles = {}

    def reserve(item):
        n = 0x7e0000+len(handles)
        handles[n]=item
        item["handle"]=n

    def utf(item,width=2):
        length = t.num(width)
        start = t.p
        data = t.take(length)
        item.update(payload_range=[t.base+start,t.base+t.p],encoding="modified UTF-8")
        try:
            if b"\0" in data or any(c>=240 for c in data):
                raise UnicodeError
            text = data.replace(b"\xc0\x80",b"\0").decode("utf-8","surrogatepass")
            text = text.encode("utf-16le","surrogatepass").decode("utf-16le")
        except UnicodeError:
            t.mark(item,"修改版 UTF-8 无法解码，保留字节")
            return
        item.update(text=text[:256],characters=len(text),text_complete=len(text)<=256)
        return text

    def name(parent,role):
        item = t.start(role,t.p,parent)
        result = utf(item)
        t.finish(item)
        return result

    def primitive(kind,parent,**attrs):
        marker = t.start("primitive",t.p,parent,code=kind,**attrs)
        width = SIZES[kind]
        if kind in "FD":
            marker.update(t.floating(width))
        else:
            value = t.num(width,signed=kind not in "CZ")
            marker["value"]=value
            if kind=="Z":
                if value in (0,1):
                    marker["value"]=bool(value)
                else:
                    t.mark(marker,"布尔编码非 0 或 1")
        t.finish(marker)

    descriptors = {}
    def descriptor(parent):
        item = content(parent)
        if item["type"]=="null":
            return None
        ref = item.get("target",item["id"])
        if ref not in descriptors:
            raise Invalid("无法解析类描述引用",t.p)
        return ref

    def annotations(parent):
        while True:
            t.need(1)
            if t.data[t.p]==0x78:
                t.p += 1
                return
            content(parent)

    def class_data(ref,item):
        refs = []
        while ref is not None:
            if ref in refs or len(refs)>MAX_DEPTH:
                raise Invalid("类层次过深或存在循环",t.p)
            refs.append(ref)
            ref = descriptors[ref]["base"]
        for ref in reversed(refs):
            desc = descriptors[ref]
            flags = desc["flags"]
            if not flags&2 or flags & ~3:
                raise Invalid("未支持的自定义类序列化规则",t.p)
            for kind,field in desc["fields"]:
                if kind in SIZES:
                    primitive(kind,item,field_node=field)
                else:
                    content(item)["field_node"]=field
            if flags&1:
                annotations(item)

    def content(parent):
        pos = t.p
        tag = t.num(1)
        kind = LABELS.get(tag)
        if kind is None or tag==0x78:
            raise Invalid(f"未知或不在此处支持的 Java 标记 {tag}",pos)
        item = t.start(kind,pos,parent,tag=tag)
        if tag==0x71:
            ref = t.num(4)
            if ref not in handles:
                raise Invalid("Java 引用句柄尚未定义或已重置",pos)
            item.update(reference=ref,target=handles[ref]["id"])
        elif tag in (0x74,0x7c):
            reserve(item)
            utf(item,2 if tag==0x74 else 8)
        elif tag in (0x77,0x7a):
            t.payload(item,t.num(1 if tag==0x77 else 4))
        elif tag==0x79:
            if parent is not root:
                raise Invalid("对象内部不能重置句柄",pos)
            handles.clear()
        elif tag==0x72:
            cls = name(item,"class_name")
            item["serial_version_uid"]=t.num(8,signed=True)
            reserve(item)
            flags = item["flags"]=t.num(1)
            fields = []
            count = item["field_count"]=t.num(2)
            for _ in range(count):
                field = t.start("field_descriptor",t.p,item)
                typ = chr(t.num(1))
                field["code"]=typ
                name(field,"field_name")
                if typ in ("L","["):
                    content(field)
                elif typ not in SIZES:
                    raise Invalid("未知 Java 字段类型",t.p)
                t.finish(field)
                fields.append((typ,field["id"]))
            annotations(item)
            base = descriptor(item)
            descriptors[item["id"]]=dict(fields=fields,flags=flags,name=cls,base=base)
        elif tag in (0x73,0x75,0x76,0x7e):
            ref = descriptor(item)
            if ref is None:
                raise Invalid("对象缺少类描述",pos)
            item["descriptor"]=ref
            reserve(item)
            if tag==0x73:
                class_data(ref,item)
            elif tag==0x7e:
                content(item)
            elif tag==0x75:
                n = item["count"]=t.num(4,signed=True)
                cls = descriptors[ref]["name"]
                if n<0 or not cls or len(cls)<2 or cls[0]!="[":
                    raise Invalid("数组长度或类名无效",t.p)
                kind = cls[1]
                if kind=="B":
                    t.payload(item,n)
                elif kind in SIZES:
                    t.need(n*SIZES[kind])
                    for i in range(n):
                        primitive(kind,item,index=i)
                elif kind in ("L","["):
                    for i in range(n):
                        content(item)["index"]=i
                else:
                    raise Invalid("未支持的数组元素类型",t.p)
        return t.finish(item)

    while t.p<t.end:
        content(root)
    t.finish(root)
