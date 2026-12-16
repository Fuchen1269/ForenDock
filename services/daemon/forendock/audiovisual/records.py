"""Published media units, source validity and append-only judgements. No in-place text edits."""
from __future__ import annotations

import json
import tempfile

from ..entities import CURRENT_ENTITY
from ..field_proof import identity
from ..mobile.paging import indexed_page
from ..protocol import Fault,encode,result
from ..workspace import key,now,reader
from . import comparison,profile

PROFILE_REVISION = 2
SCHEMA = """
CREATE TABLE IF NOT EXISTS media_headers(uri TEXT PRIMARY KEY,stamp TEXT,rev INTEGER,body TEXT);
CREATE TABLE IF NOT EXISTS media_tags(uri TEXT,seq INTEGER,body TEXT,PRIMARY KEY(uri,seq));
CREATE TABLE IF NOT EXISTS media_batches(
    id TEXT PRIMARY KEY,uri TEXT,stamp TEXT,source TEXT,source_stamp TEXT,output TEXT,output_stamp TEXT,
    body TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS media_batch_target ON media_batches(uri,id);
CREATE TABLE IF NOT EXISTS media_units(
    id TEXT PRIMARY KEY,batch TEXT,ordinal INTEGER,origin TEXT,kind TEXT,state TEXT,version INTEGER,
    body TEXT NOT NULL, target TEXT NOT NULL, UNIQUE(batch,ordinal));
CREATE INDEX IF NOT EXISTS media_state ON media_units(origin,state);
CREATE TABLE IF NOT EXISTS media_reviews(id TEXT,version INTEGER,body TEXT NOT NULL,PRIMARY KEY(id,version));
"""
PARENTS = """
    JOIN nodes n ON b.uri=n.uri AND b.stamp=n.stamp AND n.is_current=1
    JOIN nodes s ON b.source=s.uri AND b.source_stamp=s.stamp AND s.is_current=1
    JOIN nodes p ON b.output=p.uri AND b.output_stamp=p.stamp AND p.is_current=1"""
CURRENT = " FROM media_batches b"+PARENTS
UNITS = CURRENT+" JOIN media_units u ON u.batch=b.id"
# Keep rowid as the implicit second key. A batch-first join sorts all remaining
# subtitles into a temporary tree for each RPC, even if only one row is needed.
BY_TARGET = (" FROM media_units u INDEXED BY media_unit_target CROSS JOIN media_batches b"
             " ON b.id=u.batch AND b.uri=u.target"+PARENTS)
BY_ROW = " FROM media_units u NOT INDEXED CROSS JOIN media_batches b ON b.id=u.batch"+PARENTS
REVIEW = """ LEFT JOIN media_reviews r ON r.id=u.id AND r.version=u.version"""
ORIGINAL = ("exif","png_text","xmp","iptc","audio","media_times","c2pa")
STATES = {"UNREVIEWED","CONFIRMED","CORRECTED","DISMISSED"}
ORIGINS = {"MACHINE","IMPORTED","MANUAL","ORIGINAL"}


def required(value,title):
    if not isinstance(value,str) or not value.strip():
        raise Fault(title+"不能为空")
    return value


def rows_page(title,items,cursor,**meta):
    def rows(n):
        for i in range(n,len(items)):
            yield i,encode(items[i]).decode()
    return indexed_page(title,rows,cursor,**meta)


def assert_live(ws,node):
    ws.resolve(node["uri"])
    if any(ws.node(node["uri"])[k]!=node[k] for k in ("stamp","sha256","size")):
        raise Fault("媒体来源已变化，请重新导入")


class MediaRecords:
    def __init__(self,ws):
        self.ws=ws
        self.anchors={}
        ws.db.executescript(SCHEMA)
        with ws.transaction():
            if not any(row[1]=="target" for row in ws.db.execute("PRAGMA table_info(media_units)")):
                ws.db.execute("ALTER TABLE media_units ADD COLUMN target TEXT")
                ws.db.execute("UPDATE media_units SET target=(SELECT uri FROM media_batches WHERE id=media_units.batch)")
            ws.db.execute("CREATE INDEX IF NOT EXISTS media_unit_target ON media_units(target)")
        ws.db.create_function("fd_visual_distance",2,comparison.distance,deterministic=True)

    def similar(self,uri,distance=8,cursor=0):
        return comparison.similar(self.ws,self.node(uri),distance,cursor)

    def node(self,uri):
        node=self.ws.node(uri)
        self.ws.resolve(node["uri"])
        return node

    def header(self,node,check=lambda:None):
        ws=self.ws
        uri=node["uri"]
        with ws.lock:
            assert_live(ws,node)
            row=ws.db.execute("SELECT body FROM media_headers WHERE uri=? AND stamp=? AND rev=?",
                              (uri,node["stamp"],PROFILE_REVISION)).fetchone()
            if row:
                return json.loads(row[0])
        with tempfile.TemporaryFile(dir=ws.root) as spool:
            def emit(row):
                check()
                spool.write(encode(row)+b"\n")
            with profile.checked(ws,node,check) as f:
                info=profile.describe(f,node["size"],emit)
            with ws.transaction():
                assert_live(ws,node)
                ws.db.execute("DELETE FROM media_tags WHERE uri=?",(uri,))
                spool.seek(0)
                def entries():
                    for seq,data in enumerate(spool):
                        check()
                        yield uri,seq,data.decode()
                ws.db.executemany("INSERT INTO media_tags VALUES(?,?,?)",entries())
                ws.db.execute("INSERT OR REPLACE INTO media_headers VALUES(?,?,?,?)",
                              (uri,node["stamp"],PROFILE_REVISION,encode(info).decode()))
        return info

    def inspect(self,uri,section="summary",cursor=0):
        node=self.node(uri)
        uri=node["uri"]
        if section=="events":
            return comparison.events(self.ws,node,cursor)
        info=self.header(node)
        with self.ws.lock:
            assert_live(self.ws,node)
            if section=="summary":
                counts=dict(self.ws.db.execute("SELECT u.origin,count(*)"+UNITS+
                    " WHERE u.kind='caption' AND b.uri=? GROUP BY u.origin",(uri,)))
                return rows_page("媒体位置与时基",[dict(info,uri=uri,sha256=node["sha256"],
                                 name=node["name"],captions=counts)],cursor)
            queries={
                "tags":"SELECT seq,body FROM media_tags WHERE uri=? AND seq>=? ORDER BY seq LIMIT 51",
                "reviews":"SELECT r.rowid,r.body"+UNITS+
                          " JOIN media_reviews r ON r.id=u.id WHERE b.uri=? AND r.rowid>=? ORDER BY r.rowid LIMIT 51",
                "batches":"SELECT b.rowid,b.body"+CURRENT+" WHERE b.uri=? AND b.rowid>=? ORDER BY b.rowid LIMIT 51",
                "issues":"SELECT u.rowid,u.body"+UNITS+
                         " WHERE b.uri=? AND u.rowid>=? AND json_extract(u.body,'$.issue') IS NOT NULL"
                         " ORDER BY u.rowid LIMIT 51",
                "details":"SELECT u.rowid,u.body"+UNITS+
                          " WHERE b.uri=? AND u.rowid>=? AND u.kind!='caption' ORDER BY u.rowid LIMIT 51",
            }
            if section not in queries:
                raise Fault("未知媒体详情分区")
            def rows(start):
                for seq,body in self.ws.db.execute(queries[section],(uri,start)):
                    if section!="tags":
                        row=json.loads(body)
                        for k in ("source","output_uri"):
                            if row.get(k):
                                self.ws.resolve(row[k])
                    yield seq,body
            return indexed_page("媒体详情",rows,cursor,section=section)

    def publish(self,batch,source,output,rows,check):
        ws=self.ws
        b=batch
        b.update(source=source["uri"],source_sha256=source["sha256"],output_uri=output["uri"],
                 output_sha256=output["sha256"])
        for ref in (source,output):
            assert_live(ws,ref)
        def items():
            offset=0
            for i,row in enumerate(rows):
                check()
                kind=row["type"]
                uid=identity([b["id"],i,row])
                item=dict(row,id=uid,batch=b["id"],origin=b["origin"],engine=b["engine"],
                          uri=b["uri"],sha256=b["sha256"],source=b["source"],source_sha256=b["source_sha256"],
                          output_uri=b["output_uri"],ordinal=i)
                length=row["bytes"] if b["origin"]=="MANUAL" else len(encode(row))+1
                item["published_span"]=[offset,length]
                offset+=length
                yield uid,b["id"],i,b["origin"],kind,"UNREVIEWED",0,encode(item).decode(),b["uri"]
            if offset!=output["size"]:
                raise Fault("定位明细与输出文件长度不一致")
        ws.db.executemany("INSERT INTO media_units VALUES(?,?,?,?,?,?,?,?,?)",items())
        ws.db.execute("INSERT INTO media_batches VALUES(?,?,?,?,?,?,?,?)",(b["id"],b["uri"],b["stamp"],
                      b["source"],source["stamp"],b["output_uri"],output["stamp"],encode(b).decode()))
        ws.put("media_meta","revision",ws.get("media_meta","revision",0)+1)
        ws.emit("INDEX_UPDATED",dict(uri=b["uri"],media=b["id"],captions=b["captions"]))

    def record(self,uri,text,operator,location):
        required(operator,"记录人")
        required(text,"人工识读")
        node=self.node(uri)
        point=profile.location(self.header(node),location)
        profile.verified(self.ws,node)
        batch=dict(id=key(),uri=node["uri"],stamp=node["stamp"],sha256=node["sha256"],origin="MANUAL",
                   engine="manual",operator=operator,created=now(),captions=1,issues=0)
        line=dict(type="caption",text=text,operator=operator,location=point)
        raw=encode(line)+b"\n"
        with self.ws.transaction():
            assert_live(self.ws,node)
            output=self.ws.derive(node["uri"],"manual-"+batch["id"]+".jsonl",lambda f:f.write(raw),"jsonl",
                                  metadata=dict(operation="media-note",record=batch["id"],operator=operator))
            line.update(offset=0,bytes=len(raw))
            self.publish(batch,output,output,[line],lambda:None)
        return result("人工识读已单独保存",dict(id=identity([batch["id"],0,line]),version=0,
                                         output_uri=output["uri"],state="UNREVIEWED"))

    def review(self,id,version,operator,decision,reason,correction=None):
        required(operator,"复核人")
        required(reason,"复核依据")
        if decision not in STATES-{"UNREVIEWED"}:
            raise Fault("复核结论应为 CONFIRMED、CORRECTED 或 DISMISSED")
        if decision=="CORRECTED":
            required(correction,"更正内容")
        elif correction is not None:
            raise Fault("只有更正可以填写另一份文本")
        ws=self.ws
        def current():
            row=ws.db.execute("SELECT u.version,u.kind,u.body,u.state,b.body"+UNITS+" WHERE u.id=?",(id,)).fetchone()
            if not row or row[1]!="caption":
                raise Fault("没有有效的文字或来源已经过期")
            if version!=row[0]:
                raise Fault("复核版本已变化，请核对最新记录")
            return row
        with ws.lock:
            row=current()
        original=json.loads(row[2])
        sources=[self.node(uri) for uri in dict.fromkeys(original[k] for k in ("uri","source","output_uri"))]
        for source in sources:
            profile.verified(ws,source)
        with ws.transaction():
            if tuple(current())!=tuple(row):
                raise Fault("识读来源或历史已发生变化")
            for source in sources:
                assert_live(ws,source)
            last=verify_history(ws,original,json.loads(row[4]),id,version,row[3])
            previous=last["seal"] if last else identity(original)
            review=dict(id=id,version=version+1,operator=operator,decision=decision,reason=reason,created=now(),
                        previous=previous,correction=correction,uri=original["uri"],sha256=original["sha256"],
                        source=original["source"],output_uri=original["output_uri"])
            review["seal"]=identity(review)
            ws.db.execute("INSERT INTO media_reviews VALUES(?,?,?)",(id,version+1,encode(review).decode()))
            ws.db.execute("UPDATE media_units SET version=?,state=? WHERE id=?",(version+1,decision,id))
            from ..mobile.invalidation import invalidate_stale_questions
            invalidate_stale_questions(ws,changed_targets=["media:"+id],reason="引用的媒体识读已有新复核版本")
            ws.put("media_meta","revision",ws.get("media_meta","revision",0)+1)
            ws.emit("REVIEW_UPDATED",dict(media=id,uri=original["uri"],version=version+1,state=decision))
        return result("复核已追加，保留原记录",dict(id=id,version=version+1,state=decision,seal=review["seal"]))

    def search(self,uri=None,filter="",origin=None,state=None,id=None,cursor=0):
        if origin and origin not in ORIGINS or state and state not in STATES:
            raise Fault("未知文字来源或复核状态")
        if uri:
            uri=self.node(uri)["uri"]
        sources,params=[],[]
        if (not origin or origin=="ORIGINAL") and not state:
            query="""SELECT e.rowid AS seq,e.id,e.uri,n.sha256,e.body,NULL AS state,0 AS version,NULL AS review,
                     n.relative,0 AS bucket FROM entities e JOIN nodes n ON e.uri=n.uri
                     WHERE n.is_current=1 AND """+CURRENT_ENTITY+" AND e.kind IN ("+",".join("?" for k in ORIGINAL)+")"
            params.extend(ORIGINAL)
            if uri:
                query+=" AND e.uri=?"
                params.append(uri)
            if id:
                query+=" AND e.id=?"
                params.append(id)
            if filter:
                query+=" AND fd_match(e.body,?)"
                params.append(filter.casefold())
            sources.append((0,query,params,"e.rowid"))
            params=[]
        if origin!="ORIGINAL":
            source=UNITS if id else BY_TARGET if uri else BY_ROW
            query="""SELECT u.rowid AS seq,u.id,b.uri,n.sha256,u.body,u.state,u.version,r.body AS review,
                     n.relative,1 AS bucket"""+source+REVIEW+" WHERE u.kind='caption'"
            for col,value in (("u.target",uri),("u.origin",origin),("u.state",state),("u.id",id)):
                if value:
                    query+=" AND "+col+"=?"
                    params.append(value)
            if filter:
                query+=" AND (fd_match(u.body,?) OR (r.body IS NOT NULL AND fd_match(r.body,?)))"
                params.extend([filter.casefold()]*2)
            sources.append((1,query,params,"u.rowid"))
        if not sources:
            raise Fault("原始字段没有人工复核状态")
        def ordered(start):
            # Only stable physical rowids are cached. A resumed client can replay
            # the same logical cursor on a cold cache, including a split record.
            cache=self.anchors
            anchor=cache.get((signature,start))
            i=start if anchor else 0
            for bucket,sql,args,field in sources:
                if anchor and bucket<anchor[0]:
                    continue
                begin=anchor[1] if anchor and bucket==anchor[0] else 0
                statement=sql+" AND "+field+">=? ORDER BY "+field
                for row in self.ws.db.execute(statement,[*args,begin]):
                    if i>=start:
                        cache[signature,i]=(bucket,row["seq"])
                        if len(cache)>512:
                            cache.pop(next(iter(cache)))
                        yield i,row
                    i+=1

        def rows(start):
            for i,row in ordered(start):
                data=json.loads(row["body"])
                self.ws.resolve(row["uri"])
                if row["bucket"]:
                    self.ws.resolve(data["source"])
                    self.ws.resolve(data["output_uri"])
                    item=dict(data,state=row["state"],version=row["version"],
                              review=json.loads(row["review"]) if row["review"] else None)
                else:
                    item=dict(id=row["id"],origin="ORIGINAL",uri=row["uri"],sha256=row["sha256"],
                              type=data["type"],data=data["data"],offset=data.get("offset",0))
                item["relative"]=row["relative"]
                yield i,encode(item).decode()
        with self.ws.lock:
            version=sum(self.ws.get(group,key,0) for group,key in (
                ("coverage_meta","version"),("search_meta","entities"),("media_meta","revision")))
            signature=identity([uri,filter,origin,state,id,version])
            return indexed_page("媒体原始字段、文字与复核",rows,cursor,state_version=version)


def verify_history(ws,unit,batch,uid,version,state):
    """Reconcile the published line, batch hashes, all review links and current head."""
    if (unit.get("id")!=uid or unit.get("type")!="caption" or unit.get("batch")!=batch.get("id")
            or any(unit.get(k)!=batch.get(k) for k in ("origin","uri","sha256","engine","source","source_sha256","output_uri"))):
        raise Fault("媒体文字与来源批次不一致")
    for k,expected in (("uri","sha256"),("source","source_sha256"),("output_uri","output_sha256")):
        if ws.node(batch[k])["sha256"]!=batch[expected]:
            raise Fault("媒体文字来源摘要不符")
    raw={k:v for k,v in unit.items() if k not in ("id","batch","origin","engine","uri","sha256","source",
          "source_sha256","output_uri","ordinal","published_span")}
    if uid!=identity([batch["id"],unit["ordinal"],raw]):
        raise Fault("识读单元内容校验失败")
    if batch["origin"]=="MANUAL":
        raw.pop("offset")
        raw.pop("bytes")
    line=encode(raw)+b"\n"
    with reader(ws.resolve(batch["output_uri"])) as stream:
        if "published_span" in unit:
            start,length=unit["published_span"]
            if length!=len(line) or start<0:
                raise Fault("媒体定位区间失效")
            stream.seek(start)
        else:
            # Old receipts predate the line-offset index. Seek one bounded block at a time.
            for _ in range(unit["ordinal"]):
                while True:
                    block=stream.readline(1<<20)
                    if not block:
                        raise Fault("媒体定位明细不完整")
                    if block.endswith(b"\n"):
                        break
        if stream.read(len(line))!=line:
            raise Fault("定位明细与登记识读不同")
    previous=identity(unit)
    current=None
    seen=0
    for i,body in ws.db.execute("SELECT version,body FROM media_reviews WHERE id=? ORDER BY version",(uid,)):
        review=json.loads(body)
        seen+=1
        if (seen!=i or review.get("version")!=i or review.get("id")!=uid or review.get("previous")!=previous
                or review.get("seal")!=identity({k:v for k,v in review.items() if k!="seal"})):
            raise Fault(f"第 {i} 版媒体复核链校验失败")
        previous=review["seal"]
        current=review
    if seen!=version or state!=(current["decision"] if current else "UNREVIEWED"):
        raise Fault("媒体复核状态与历史不一致")
    return current


def evidence(ws,node,spec,offset):
    """Bind only a currently reviewed transcription. The receipt does not assert semantic truth."""
    uid,version=spec["id"],spec["version"]
    if not isinstance(uid,str) or type(version)!=int or version<1:
        raise Fault("媒体引用需要人工复核的记录编号和版本")
    with ws.lock:
        row=ws.db.execute("SELECT u.body,u.state,b.body"+UNITS+
             " WHERE u.id=? AND u.version=? AND u.kind='caption' AND b.uri=?",
             (uid,version,node["uri"])).fetchone()
        if not row:
            raise Fault("媒体来源或复核版本已变化")
        unit,batch=json.loads(row[0]),json.loads(row[2])
        review=verify_history(ws,unit,batch,uid,version,row[1])
        if review["decision"] not in ("CONFIRMED","CORRECTED"):
            raise Fault("媒体识读尚未被确认")
        if unit["location"].get("offset",0)!=offset:
            raise Fault("答案偏移与媒体位置不符")
        for uri in dict.fromkeys((batch["source"],batch["output_uri"])):
            profile.verified(ws,ws.node(uri))
    text=review["correction"] if review["decision"]=="CORRECTED" else unit["text"]
    return text,dict(media=batch,review=review,locator=unit["location"],observation=unit,
                     basis="人工识读复核，媒体本身不包含等价原文断言")
