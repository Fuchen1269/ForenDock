"""Read-only structural views. All source ranges are half-open and relative to the selected byte source."""
from __future__ import annotations

import math
import struct

from ..protocol import Fault
from .nested import Layers, signature

MAX_BYTES = 8*1024**2
MAX_NODES = 32768
MAX_DEPTH = 32
CODECS = ("protobuf","msgpack","cbor","bson","axml","java","layout","plist","json")


class Invalid(Exception):
    def __init__(self,reason,pos):
        self.pos = pos
        super().__init__(reason)


def number(value):
    if isinstance(value,float) and not math.isfinite(value):
        return repr(value)
    return value


class Tree:
    def __init__(self,data,base):
        self.data,self.base,self.end = data,base,len(data)
        self.p = self.unknown = 0
        self.nodes = []
        self.issue = None

    def need(self,n):
        if n<0 or self.p+n>self.end:
            raise Invalid("声明长度越过当前容器边界",self.p)

    def take(self,n):
        self.need(n)
        pos = self.p
        self.p += n
        return self.data[pos:self.p]

    def num(self,n,order="big",signed=False):
        return int.from_bytes(self.take(n),order,signed=signed)

    def floating(self,n,endian=">"):
        value, = struct.unpack(endian+{2:"e",4:"f",8:"d"}[n],self.take(n))
        return dict(value=number(value),ieee754=value.hex())

    def start(self,kind,at,parent,**attrs):
        depth = 0 if parent is None else parent["depth"]+1
        if depth>MAX_DEPTH or len(self.nodes)>=MAX_NODES:
            raise Invalid("结构深度或本次节点数超过预算",at)
        item = dict(id=len(self.nodes),parent=None if parent is None else parent["id"],depth=depth,
                    type=kind,offset=self.base+at,**attrs)
        self.nodes.append(item)
        return item

    def finish(self,item,end=None,**attrs):
        finish = self.p if end is None else end
        start = item["offset"]-self.base
        if not 0<=start<=finish<=len(self.data):
            raise Invalid("节点范围无效",max(start,0))
        item.update(end=self.base+finish,size=finish-start,**attrs)
        if finish>start:
            item["head_hex"]=self.data[start:min(start+16,finish)].hex()
        return item

    def mark(self,item,reason):
        if "issue" not in item:
            self.unknown += 1
            item["issue"] = reason
        else:
            item["issue"] += "，" + reason

    def text(self,item,raw,encoding="utf-8"):
        try:
            value = raw.decode(encoding)
        except UnicodeError as exc:
            self.mark(item,f"无法完整解释 {encoding} 字符，字段内偏移 {exc.start}")
            return
        item.update(text=value[:256],characters=len(value),text_complete=len(value)<=256,encoding=encoding)

    def payload(self,item,n,*,text=False):
        start = self.p
        raw = self.take(n)
        item.update(payload_range=[self.base+start,self.base+self.p])
        if text:
            self.text(item,raw)
        elif n<=96:
            item["hex"] = raw.hex()

    def wire(self):
        # Reuse the same varint and wire validation as mobile decoders. A failed nested
        # candidate remains opaque. Only the root is allowed to report a partial prefix.
        from ..mobile.formats import _wire_iter, _WireError
        def project(entries,parent):
            for field,wire,start,stop,value in entries:
                self.p = stop
                kind = {0:"varint",1:"fixed64",2:"length_delimited",5:"fixed32"}[wire]
                item = self.start(kind,start,parent,field_number=field,wire_type=wire,candidate=parent is not None)
                if wire==2:
                    item["payload_range"] = [self.base+value,self.base+stop]
                    raw = self.data[value:stop]
                    if len(raw)<=96:
                        item["hex"] = raw.hex()
                    if len(raw)<=1024**2:
                        try:
                            text = raw.decode("utf-8")
                        except UnicodeError:
                            pass
                        else:
                            item.update(text=text[:256],text_complete=len(text)<=256,characters=len(text),
                                        encoding="utf-8 candidate")
                    self.finish(item)
                    if raw and not signature(raw):
                        nested = []
                        try:
                            for entry in _wire_iter(self.data,value,stop):
                                if len(nested)+len(self.nodes)>=MAX_NODES:
                                    raise Fault("嵌套字段数量超过预算")
                                nested.append(entry)
                        except _WireError as exc:
                            if "text" not in item or not item["text"].isprintable():
                                unread = nested[-1][3] if nested else value
                                item["rejected_wire"] = dict(reason=str(exc),byte_range=item["payload_range"],
                                                             unread_range=[self.base+unread,self.base+stop])
                            continue
                        except Fault:
                            self.mark(item,"嵌套候选超出预算，保留字节范围")
                            continue
                        if item["depth"]>=MAX_DEPTH:
                            self.mark(item,"嵌套候选超过预算，保留字节范围")
                            continue
                        project(nested,item)
                        self.p = stop
                else:
                    self.finish(item,value=value)
        try:
            project(_wire_iter(self.data,0,len(self.data)),None)
        except Fault as exc:
            raise Invalid(str(exc),self.p) from exc

    def msgpack(self,parent=None):
        pos = self.p
        tag = self.num(1)
        item = self.start("msgpack",pos,parent,tag=tag)
        if tag<=0x7f or tag>=0xe0:
            item.update(type="integer",value=tag if tag<128 else tag-256)
        elif tag in {0xc0,0xc2,0xc3}:
            item.update(type="null" if tag==0xc0 else "boolean",value={0xc0:None,0xc2:False,0xc3:True}[tag])
        elif 0xcc<=tag<=0xd3:
            width = 1<<((tag-0xcc)%4)
            item.update(type="integer",value=self.num(width,signed=tag>=0xd0),width=width)
        elif tag in (0xca,0xcb):
            item.update(type="real",**self.floating(4 if tag==0xca else 8))
        elif 0x80<=tag<=0x9f or 0xdc<=tag<=0xdf:
            count = tag&15 if tag<0xa0 else self.num(2 if tag%2==0 else 4)
            mapping = tag<0x90 or tag>=0xde
            item.update(type="map" if mapping else "array",count=count)
            for index in range(count):
                if mapping:
                    self.msgpack(item).update(role="key",index=index)
                self.msgpack(item).update(role="value",index=index)
        elif 0xa0<=tag<=0xbf or tag in (0xc4,0xc5,0xc6,0xd9,0xda,0xdb):
            text = tag<=0xbf or tag>=0xd9
            width = tag-0xd9 if tag>=0xd9 else tag-0xc4
            count = tag&31 if tag<=0xbf else self.num(1<<width)
            item.update(type="string" if text else "bytes")
            self.payload(item,count,text=text)
        elif tag in (0xc7,0xc8,0xc9) or 0xd4<=tag<=0xd8:
            count = 1<<(tag-0xd4) if tag>=0xd4 else self.num(1<<(tag-0xc7))
            ext = self.num(1,signed=True)
            item.update(type="extension",extension=ext)
            self.payload(item,count)
            self.mark(item,"保留扩展号及载荷，未赋予应用语义")
        else:
            raise Invalid("MessagePack 保留标记",pos)
        return self.finish(item)

    def cbor(self,parent=None):
        pos = self.p
        tag = self.num(1)
        major,info = tag>>5,tag&31
        item = self.start("cbor",pos,parent,tag=tag)
        if info in (28,29,30) or info==31 and major not in (2,3,4,5):
            raise Invalid("CBOR 保留附加值或未配对的终止符",pos)
        if major==7 and info in (25,26,27):
            return self.finish(item,type="real",**self.floating(1<<(info-24)))
        n = info if info<24 else None if info==31 else self.num(1<<(info-24))
        if major<2:
            item.update(type="integer",value=n if major==0 else -1-n)
        elif major in (2,3) and n is not None:
            item.update(type="bytes" if major==2 else "string")
            self.payload(item,n,text=major==3)
        elif major in (2,3,4,5):
            item.update(type={2:"bytes_chunks",3:"text_chunks",4:"array",5:"map"}[major],
                        count=n,indefinite=n is None)
            index = 0
            while n is None or index<n:
                self.need(1)
                byte = self.data[self.p]
                if n is None and byte==255:
                    self.p += 1
                    break
                if major in (2,3) and (byte>>5!=major or byte&31==31):
                    raise Invalid("不定长字节或文本分块的类别不符",self.p)
                if major==5:
                    self.cbor(item).update(role="key",index=index)
                self.cbor(item).update(role="value",index=index)
                index += 1
            item["count"]=index
        elif major==6:
            item.update(type="tag",value=n)
            self.cbor(item)
        else:
            item.update(type="simple",value=n)
            if n in (20,21):
                item.update(type="boolean",value=n==21)
            elif n==22:
                item.update(type="null",value=None)
            elif n==23:
                item.update(type="undefined")
            else:
                self.mark(item,"未知简单值，仅解释编码")
        return self.finish(item)

    def bson(self,parent=None,*,array=False):
        at = self.p
        size = self.num(4,"little",True)
        if size<5 or at+size>self.end:
            raise Invalid("BSON 文档长度无效",at)
        doc = self.start("array" if array else "document",at,parent)
        previous,self.end = self.end,at+size
        index = 0
        while self.p<self.end-1:
            begin = self.p
            tag = self.num(1)
            marker = self.data.find(b"\0",self.p,self.end-1)
            if marker<0 or not tag:
                raise Invalid("BSON 元素类型或名称结尾无效",begin)
            item = self.start("element",begin,doc,tag=tag,index=index,
                              key_range=[self.base+self.p,self.base+marker])
            key = self.take(marker-self.p)
            self.p += 1
            try:
                text = key.decode("utf-8")
                item.update(key=text[:160],key_characters=len(text))
            except UnicodeError:
                self.mark(item,"键名不是合法 UTF-8")
            if array and key!=str(index).encode():
                self.mark(item,"数组编号不连续，未重排")
            start = self.p
            if tag in (3,4):
                self.bson(item,array=tag==4)
                item["type"]="array_member" if tag==4 else "document_member"
            elif tag==1:
                item.update(type="double",**self.floating(8,"<"))
            elif tag in (2,13,14):
                n = self.num(4,"little",True)
                if n<=0:
                    raise Invalid("BSON 字符串长度无效",self.p-4)
                item.update(type={2:"string",13:"code_string",14:"symbol"}[tag])
                self.payload(item,n-1,text=True)
                if self.num(1)!=0:
                    raise Invalid("BSON 字符串未终止",self.p-1)
            elif tag==5:
                n = self.num(4,"little",True)
                item.update(type="binary",subtype=self.num(1))
                self.payload(item,n)
                if item["subtype"] not in (0,1,2,3,4,5,6,7,8,9):
                    self.mark(item,"未知二进制子类型，保留值区间")
            elif tag in (6,10,127,255):
                item["type"]={6:"undefined",10:"null",127:"max_key",255:"min_key"}[tag]
            elif tag in (7,19):
                item["type"]="object_id" if tag==7 else "decimal128_bytes"
                self.payload(item,12 if tag==7 else 16)
            elif tag==8:
                bit = self.num(1)
                if bit not in (0,1):
                    raise Invalid("BSON 布尔字段非 0 或 1",start)
                item.update(type="boolean",value=bool(bit))
            elif tag in (9,16,17,18):
                item.update(type={9:"utc_ms",16:"int32",17:"timestamp",18:"int64"}[tag],
                            value=self.num(4 if tag==16 else 8,"little",tag!=17))
            elif tag==11:
                item["type"]="regex_data"
                for role in ("pattern","options"):
                    stop = self.data.find(b"\0",self.p,self.end)
                    if stop<0:
                        raise Invalid("BSON 正则表达式字段未终止",self.p)
                    child = self.start(role,self.p,item)
                    self.payload(child,stop-self.p,text=True)
                    self.p += 1
                    self.finish(child)
            else:
                raise Invalid(f"未支持 BSON 类型 {tag}",begin)
            self.finish(item,value_range=[self.base+start,self.base+self.p])
            index += 1
        if self.num(1)!=0:
            raise Invalid("BSON 根对象未完整终止",self.p-1)
        self.end = previous
        return self.finish(doc,count=index)

    def layout(self,layout):
        if (not isinstance(layout,dict) or set(layout)-{"version","order","fields"} or
                type(layout.get("version")) is not int or layout["version"]!=1 or
                layout.get("order") not in ("big","little") or not isinstance(layout.get("fields"),list)
                or not layout["fields"]):
            raise Fault("布局需提供 version=1、order 和非空字段列表")
        prior = {}
        for spec in layout["fields"]:
            if not isinstance(spec,dict) or set(spec)-{"name","type","length","length_from","order"}:
                raise Fault("无效的布局字段参数")
            name,kind = spec.get("name"),spec.get("type")
            order = spec.get("order",layout["order"])
            if (not isinstance(name,str) or not name or name in prior or not isinstance(kind,str)
                    or order not in ("little","big")):
                raise Fault("字段名必须唯一且需指定类型与有效字节序")
            row = self.start(kind,self.p,None,key=name,order=order)
            if kind in ("bytes","utf8"):
                if ("length" in spec)==("length_from" in spec):
                    raise Fault("每个变长字段只能采用一个长度依据")
                key = spec.get("length_from")
                if "length_from" in spec and (not isinstance(key,str) or key not in prior):
                    raise Fault("长度依据需要引用已读整数列")
                length = prior[key] if key is not None else spec.get("length")
                if type(length) is not int or length<0:
                    raise Invalid("字段长度非有效整数",self.p)
                self.payload(row,length,text=kind=="utf8")
            elif kind in ("u8","i8","u16","i16","u32","i32","u64","i64","f32","f64"):
                if "length" in spec or "length_from" in spec:
                    raise Fault("定宽字段无需指定长度")
                width = int(kind[1:])//8
                if kind[0]=="f":
                    row.update(self.floating(width,"<" if order=="little" else ">"))
                else:
                    row["value"]=self.num(width,order,kind[0]=="i")
            else:
                raise Fault("布局只支持整数、浮点、字节和 UTF-8 字段")
            self.finish(row)
            prior[name]=row.get("value")


def _read(data,codec,base,layout,*,expand=True):
    tree = Tree(data,base)
    try:
        if not data:
            raise Invalid("没有可读对象字节",0)
        if codec=="protobuf":
            tree.wire()
        elif codec in ("plist","json"):
            try:
                Layers(tree).document(data,codec,None,(0,len(data)),1)
            except Fault as exc:
                raise Invalid(str(exc),0) from exc
            tree.p = len(data)
        elif codec in ("msgpack","bson","cbor"):
            getattr(tree,codec)()
        elif codec=="java":
            from .object_java import parse
            parse(tree)
        elif codec=="axml":
            from .object_axml import parse
            parse(tree)
        elif codec=="layout":
            tree.layout(layout)
        if tree.p!=len(data):
            raise Invalid("字段结束后仍有未解释字节",tree.p)
    except Invalid as exc:
        start = max(0,min(len(data),exc.pos))
        tree.issue = dict(offset=base+start,reason=str(exc),unread_range=[base+start,base+len(data)])
        for item in tree.nodes:
            if "end" not in item:
                tree.finish(item,max(item["offset"]-base,min(len(data),tree.p)),incomplete=True)
    if expand and codec not in ("plist","json"):
        Layers(tree).payloads()
    state = "UNPARSED" if not any(not item.get("incomplete") for item in tree.nodes) else (
        "PARTIAL" if tree.issue or tree.unknown else "PARSED")
    return dict(nodes=tree.nodes,codec=codec,state=state,issue=tree.issue,unknown=tree.unknown,
                range=[base,base+len(data)],node_count=len(tree.nodes))


def decode(data,codec="auto",*,base=0,layout=None):
    if not isinstance(data,bytes) or len(data)>MAX_BYTES or type(base) is not int or base<0:
        raise Fault("单次结构检视应选择不超过 8 MiB 的连续字节范围")
    if layout is not None and codec!="layout":
        raise Fault("仅自定义解码可提供字段布局")
    if codec in CODECS:
        return _read(data,codec,base,layout)
    if codec!="auto":
        raise Fault("未支持的结构解码格式")
    if data[:4] in (b"\x03\x00\x08\x00",b"\xac\xed\x00\x05"):
        return _read(data,"axml" if data[0]==3 else "java",base,None)
    if kind := signature(data):
        return dict(_read(data,kind,base,None),inferred=True)
    candidates = []
    for kind in ("bson","protobuf","msgpack","cbor"):
        doc = _read(data,kind,base,None,expand=False)
        if doc["state"]=="PARSED":
            candidates.append(kind)
    if len(candidates)==1:
        return dict(_read(data,candidates[0],base,None),candidates=candidates,inferred=True)
    return dict(codec="auto",state="REVIEW" if candidates else "UNPARSED",candidates=candidates,nodes=[],
                node_count=0,range=[base,base+len(data)],unknown=1,
                issue=dict(offset=base,unread_range=[base,base+len(data)],
                           reason="有多种结构解释，请选择格式" if candidates else "未找到完整匹配，选择格式可检查部分字段"))
