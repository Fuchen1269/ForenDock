"""Offline physical log and block-table readers. No database engine, replay or current-value inference."""
from __future__ import annotations

import struct
from pathlib import PurePosixPath

from .crc32c import crc32c

BLOCK = 32768
BUDGET = 8*1024**2
MAX_ITEMS = 131072
MAX_SEQUENCE = (1<<56)-1
MASK = (1<<32)-1
LEVEL_MAGIC = bytes.fromhex("57fb808b247547db")
ROCKS_MAGIC = bytes.fromhex("f7cff485b741e288")


class Problem(Exception):
    def __init__(self,reason,offset=0):
        self.offset = offset
        super().__init__(reason)


def masked(data):
    value = crc32c(data)
    return (((value>>15)|(value<<17))+0xa282ead8)&MASK


def detect(head,tail,path):
    if tail.endswith((LEVEL_MAGIC,ROCKS_MAGIC)):
        return "sst"
    path = PurePosixPath(path.lower())
    dirs = set(path.parent.parts)
    hinted = bool(dirs&{"leveldb","rocksdb","kvstore","kv_store","indexeddb"} or
                  any(d.endswith((".leveldb",".rocksdb")) for d in dirs))
    if len(head)>=7:
        crc,size,tag = struct.unpack_from("<IHB",head)
        if 0<size<=BLOCK-7 and tag in (1,2) and len(head)>=7+size and masked(head[6:7+size])==crc:
            return "log"
    if hinted and path.suffix in {".sst",".ldb"}:
        return "sst"
    if hinted and (path.name.startswith("manifest-") or path.suffix==".log" and path.stem.isdigit()):
        return "log"


def varint(buf,p,end,bits=32):
    start = p
    value = 0
    for shift in range(0,bits,7):
        if p>=end:
            raise Problem("varint 截断",start)
        n = buf[p]
        p += 1
        value |= (n&127)<<shift
        if not n&128:
            if value>=1<<bits:
                break
            return value,p
    raise Problem("varint 溢出",start)


def _field(data,pos):
    length,p = varint(data,pos,len(data))
    end = p+length
    if end>len(data):
        raise Problem("长度字段越过写入批次边界",pos)
    return p,end


def _ranges(parts,begin,end):
    """Project a logical byte interval through the fragments of one physical log record."""
    ranges = []
    for a,b,offset in parts:
        if b>begin and a<end:
            ranges.append([offset+max(a,begin)-a,offset+min(b,end)-a])
    return ranges


def _problem(reason,start,end,**kwargs):
    return dict(issue=reason,loc=dict(offset=start,byte_range=[start,end],**kwargs))


def _batch(data,parts,check):
    start,end = parts[0][2]-7,parts[-1][2]+parts[-1][1]-parts[-1][0]
    if len(data)<12:
        yield _problem("写入批次头不完整或不是 WriteBatch",start,end)
        return
    seq,count = struct.unpack_from("<QI",data)
    if seq>MAX_SEQUENCE or count>MAX_ITEMS or (count and seq+count-1>MAX_SEQUENCE):
        yield _problem("序号、批内条数超过可用范围，未解释批次",start,end,sequence=seq,count=count)
        return
    entries = []
    pos = 12
    try:
        for _ in range(count):
            check()
            if pos>=len(data):
                raise Problem("写入批次缺少声明的条目",pos)
            begin,kind = pos,data[pos]
            if kind not in (0,1):
                raise Problem(f"未支持的写入标签 {kind}",pos)
            k,pos = _field(data,pos+1)
            ke = pos
            v = None
            if kind==1:
                v,pos = _field(data,pos)
            entries.append((begin,k,ke,v,pos))
        if pos!=len(data):
            raise Problem("写入条目后仍有未解释字节",pos)
    except Problem as exc:
        pos = exc.offset
        issue = str(exc)
    else:
        issue = None
    for i,(begin,k,ke,v,p) in enumerate(entries):
        ranges = _ranges(parts,begin,p)
        loc = dict(offset=ranges[0][0],byte_ranges=ranges,batch_range=[start,end],batch_index=i,
                   key_ranges=_ranges(parts,k,ke),value_ranges=[] if v is None else _ranges(parts,v,p))
        yield dict(loc=loc,key=data[k:ke],value=None if v is None else data[v:p],
                   fields=dict(sequence=seq+i,batch_sequence=seq,batch_count=count,batch_complete=not issue,
                               operation="delete" if v is None else "put",checksum="CRC32C",fragments=len(parts)))
    if issue:
        remaining = _ranges(parts,pos,len(data))
        yield _problem(issue,remaining[0][0] if remaining else end,end,batch_range=[start,end],
                       byte_ranges=remaining,unread_offset=pos,complete_entries=len(entries))
    elif count==0:
        yield dict(loc=dict(offset=start,byte_range=[start,end]),fields=dict(operation="empty_batch",
                   sequence=seq,batch_count=0,batch_complete=True,checksum="CRC32C"))


def log_records(stream,check,*,version_edits=False):
    data,parts = bytearray(),[]
    if not (block:=stream.read(BLOCK)):
        yield _problem("空日志，没有可验证的物理记录",0,0)
        return
    offset = 0
    while block:
        check()
        pos = 0
        while pos<len(block):
            check()
            start = offset+pos
            if len(block)-pos<7 or block[pos:pos+7]==bytes(7):
                if any(block[pos:]):
                    yield _problem("非零块尾部或截断的日志头",start,offset+len(block))
                    data,parts = bytearray(),[]
                break
            crc,length,tag = struct.unpack_from("<IHB",block,pos)
            pos += 7
            end = pos+length
            if end>len(block):
                yield _problem("物理日志片段跨越块边界或被截断",start,offset+len(block))
                data,parts = bytearray(),[]
                break
            chunk = block[pos:end]
            pos = end
            if masked(bytes((tag,))+chunk)!=crc or tag not in (1,2,3,4):
                reason = "未知日志类型" if tag not in (1,2,3,4) else "CRC32C 不一致"
                yield _problem(reason,parts[0][2]-7 if parts else start,offset+end,tag=tag)
                data,parts = bytearray(),[]
                continue
            if tag in (1,2) and parts:
                yield _problem("前一分片链缺少结束片段",parts[0][2]-7,start)
                data,parts = bytearray(),[]
            if tag in (3,4) and not parts:
                yield _problem("中间或末尾片段缺少起始项",start,offset+end)
                continue
            if len(data)+len(chunk)>BUDGET or len(parts)>=1024:
                yield _problem("日志单批或片段数超过内存预算",parts[0][2]-7 if parts else start,offset+end)
                data,parts = bytearray(),[]
                continue
            parts.append((len(data),len(data)+length,start+7))
            data.extend(chunk)
            if tag in (1,4):
                yield from (_version_edit if version_edits else _batch)(bytes(data),parts,check)
                data,parts = bytearray(),[]
        offset += len(block)
        block = stream.read(BLOCK)
    if parts:
        yield _problem("分片日志在末尾不完整",parts[0][2]-7,offset)


def _snappy(data,check):
    """One raw Snappy block, no external command or framed-stream assumption."""
    limit,pos = varint(data,0,len(data))
    if limit>BUDGET or limit>max(65536,len(data)*200):
        raise Problem("Snappy 声明展开量超过单块预算")
    out = bytearray()
    steps = 0
    while pos<len(data):
        steps += 1
        if steps%1024==0:
            check()
        if steps>2**20:
            raise Problem("Snappy 指令数量超过单块预算",pos)
        tag = data[pos]
        pos += 1
        code,n = tag&3,tag>>2
        if code==0:
            count = n+1
            if n>=60:
                width = n-59
                if pos+width>len(data):
                    raise Problem("Snappy 字面量长度被截断",pos)
                count = 1+int.from_bytes(data[pos:pos+width],"little")
                pos += width
            if pos+count>len(data) or len(out)+count>limit:
                raise Problem("Snappy 字面量超出边界",pos)
            out.extend(data[pos:pos+count])
            pos += count
        else:
            width = (0,1,2,4)[code]
            if pos+width>len(data):
                raise Problem("Snappy 复制距离不完整",pos)
            distance = int.from_bytes(data[pos:pos+width],"little")
            pos += width
            count = 1+n
            if code==1:
                distance += (tag&224)<<3
                count = 4+(n&7)
            if distance==0 or distance>len(out) or len(out)+count>limit:
                raise Problem("Snappy 复制距离或目标范围无效",pos)
            begin = len(out)-distance
            pattern = out[begin:begin+min(count,distance)]
            out.extend((pattern*((count+distance-1)//distance))[:count])
    if len(out)!=limit:
        raise Problem("Snappy 声明长度与实际展开结果不符",pos)
    return bytes(out)


def _handle(buf,p,end):
    offset,p = varint(buf,p,end,64)
    length,p = varint(buf,p,end,64)
    return (offset,length),p


def _block(stream,handle,boundary,check,checksum):
    offset,length = handle
    if not length or offset+length+5>boundary or length>BUDGET:
        raise Problem("块范围无效、侵入目录或超过单块预算")
    stream.seek(offset)
    raw = stream.read(length+5)
    if len(raw)!=length+5:
        raise Problem("块尾校验数据不完整")
    if checksum==1 and masked(raw[:-4])!=int.from_bytes(raw[-4:],"little"):
        raise Problem("表块 CRC32C 校验失败")
    compression = raw[-5]
    if compression==0:
        return raw[:-5],"none"
    if compression==1:
        return _snappy(raw[:-5],check),"snappy"
    raise Problem(f"未支持的块压缩类型 {compression}")


def _items(data,check):
    if len(data)<8:
        raise Problem("重启点表不完整")
    count = int.from_bytes(data[-4:],"little")
    end = len(data)-4*(count+1)
    if end<0 or not 1<=count<=MAX_ITEMS:
        raise Problem("重启点数量或位置无效")
    starts = struct.unpack_from(f"<{count}I",data,end)
    if starts[0]!=0 or starts[-1]>=max(1,end) or any(a>=b for a,b in zip(starts,starts[1:])):
        raise Problem("重启点不递增或越界")
    previous = b""
    pos = index = restart = expansion = 0
    while pos<end:
        check()
        start = pos
        if index>=MAX_ITEMS:
            raise Problem("块内条目超过单次预算",pos)
        common,pos = varint(data,pos,end)
        copied,pos = varint(data,pos,end)
        length,pos = varint(data,pos,end)
        if restart<count and start>=starts[restart]:
            if start!=starts[restart] or common!=0:
                raise Problem("重启点未指向无共享前缀的条目",start)
            restart += 1
        if common>len(previous) or pos+copied+length>end:
            raise Problem("键前缀或值长度越界",start)
        expansion += common+copied
        if expansion>4*BUDGET:
            raise Problem("共享前缀累计展开超过块预算",start)
        key = previous[:common]+data[pos:pos+copied]
        prev_pos = pos
        pos += copied
        value = data[pos:pos+length]
        yield key,value,dict(index=index,entry_range=[start,pos+length],key_suffix_range=[prev_pos,pos],
                             shared_prefix=common,value_range=[pos,pos+length],restart_offset=starts[restart-1])
        pos += length
        previous = key
        index += 1
    if end and restart!=count:
        raise Problem("存在无法复核的重启点",starts[restart])


def _footer(stream,size):
    stream.seek(max(0,size-53))
    tail = stream.read(53)
    if tail.endswith(LEVEL_MAGIC):
        name,version,length,checksum = "leveldb",0,48,1
    elif tail.endswith(ROCKS_MAGIC) and len(tail)==53:
        name,version,length,checksum = "rocksdb",int.from_bytes(tail[-12:-8],"little"),53,tail[0]
        if version not in (1,2):
            raise Problem(f"未支持的 RocksDB 表版本 {version}")
        if checksum!=1:
            raise Problem(f"未支持的 RocksDB 校验类型 {checksum}")
    else:
        raise Problem("未知或截断的块表页脚")
    if size<length:
        raise Problem("块表页脚不完整")
    buf = tail[-length:]
    pos = 0 if version==0 else 1
    meta,pos = _handle(buf,pos,40+pos)
    index,pos = _handle(buf,pos,40+int(version!=0))
    if any(buf[pos:40+int(version!=0)]):
        raise Problem("页脚含未解释的非零保留位")
    bound = size-length
    if meta[0]+meta[1]+5>bound or index[0]+index[1]+5>bound:
        raise Problem("块表页脚描述符越界")
    if max(meta[0],index[0])<min(meta[0]+meta[1]+5,index[0]+index[1]+5):
        raise Problem("元数据与索引块重叠")
    return name,version,bound,meta,index,checksum


def table_records(stream,size,check):
    try:
        name,version,bound,meta,index,checksum = _footer(stream,size)
    except Problem as exc:
        yield _problem(str(exc),0,size,footer_offset=max(0,size-53))
        return
    footer = dict(format=name,version=version,operation="table_footer",checksum="CRC32C",
                  meta_handle=meta,index_handle=index)
    yield dict(loc=dict(offset=bound,byte_range=[bound,size]),fields=footer)
    try:
        payload,codec = _block(stream,meta,bound,check,checksum)
        for key,value,position in _items(payload,check):
            yield dict(loc=dict(offset=meta[0],block_range=[meta[0],sum(meta)+5],**position),key=key,value=value,
                       fields=dict(operation="meta_index",compression=codec,format=name,version=version))
    except Problem as exc:
        yield _problem(str(exc),meta[0],sum(meta)+5,role="meta",inner_offset=exc.offset)
    data_end = min(index[0],meta[0])
    try:
        payload,index_codec = _block(stream,index,bound,check,checksum)
        last = 0
        for key,descriptor,position in _items(payload,check):
            handle,p = _handle(descriptor,0,len(descriptor))
            if p!=len(descriptor):
                raise Problem("索引描述符包含未知尾部",position["entry_range"][0])
            start,length = handle
            stop = start+length+5
            if start<last or stop>data_end:
                raise Problem("数据块发生重叠、逆序或越界",position["entry_range"][0])
            last = stop
            base = dict(block_range=[start,stop],index_range=[index[0],sum(index)+5],
                        index_entry=position["index"],index_codec=index_codec)
            try:
                data,codec = _block(stream,handle,data_end,check,checksum)
                for internal,value,where in _items(data,check):
                    offset = start+where["entry_range"][0] if codec=="none" else start
                    loc = dict(base,offset=offset,coordinates="decoded_block",**where)
                    if codec=="none":
                        loc["byte_range"] = [start+n for n in where["entry_range"]]
                        loc["value_ranges"] = [[start+n for n in where["value_range"]]]
                    if len(internal)<8:
                        yield dict(loc=loc,issue="未发现完整的内部序号和类型",key=internal,value=value)
                        continue
                    trailer = int.from_bytes(internal[-8:],"little")
                    tag,sequence = trailer&255,trailer>>8
                    fields = dict(format=name,version=version,sequence=sequence,tag=tag,compression=codec,
                                  checksum="CRC32C",operation={0:"delete",1:"put"}.get(tag,"uninterpreted"))
                    item = dict(loc=loc,key=internal[:-8],value=value,fields=fields)
                    if tag not in (0,1):
                        item["issue"]=f"未解释的内部键类型 {tag}"
                    if tag==0 and value:
                        item["issue"]="删除标记伴有非空值，未按正常删除认定"
                    yield item
            except Problem as exc:
                yield _problem(str(exc),start,stop,inner_offset=exc.offset,index_entry=position["index"])
    except Problem as exc:
        yield _problem(str(exc),index[0],sum(index)+5,role="index",inner_offset=exc.offset,
                       affected_data_range=[0,data_end])


def _version_edit(data,parts,check):
    """Legacy LevelDB descriptors only. An edit is a statement, not proof the file still exists."""
    pos = 0
    while pos<len(data):
        check()
        start = pos
        try:
            tag,pos = varint(data,pos,len(data))
            fields = dict(operation="version_edit",tag=tag)
            if tag==1:
                begin,pos = _field(data,pos)
                fields["comparator"] = data[begin:pos].hex()
            elif tag in (2,3,4,9):
                n,pos = varint(data,pos,len(data),64)
                fields[{2:"log_number",3:"next_file",4:"last_sequence",9:"previous_log"}[tag]]=n
            elif tag in (5,6,7):
                fields["level"],pos = varint(data,pos,len(data))
                if tag in (6,7):
                    fields["file_number"],pos = varint(data,pos,len(data),64)
                if tag==5:
                    begin,pos = _field(data,pos)
                    fields["compact_pointer"]=data[begin:pos].hex()
                elif tag==6:
                    fields["operation"]="file_removed"
                else:
                    fields["operation"]="file_added"
                    fields["file_size"],pos = varint(data,pos,len(data),64)
                    for k in ("smallest","largest"):
                        begin,pos = _field(data,pos)
                        fields[k]=data[begin:pos].hex()
            else:
                raise Problem(f"未知 VersionEdit 标记 {tag}",start)
        except Problem as exc:
            intervals = _ranges(parts,start,len(data))
            yield _problem(str(exc),intervals[0][0],intervals[-1][1],byte_ranges=intervals)
            return
        intervals = _ranges(parts,start,pos)
        yield dict(loc=dict(offset=intervals[0][0],byte_ranges=intervals),fields=fields)
