"""Disk-backed physical extents. A volume checkpoint becomes public only after all source hashes match."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing,contextmanager
from pathlib import PurePosixPath

from ..protocol import Fault,encode
from .source import WINDOW

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS disk_rows(
            scan TEXT,unit INTEGER,section TEXT,seq INTEGER,entry INTEGER,state TEXT,path TEXT,sha TEXT,body TEXT,
            PRIMARY KEY(scan,section,seq)) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS disk_paths(
           scan TEXT,parent TEXT,seq INTEGER,PRIMARY KEY(scan,parent,seq)) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS disk_row_entry ON disk_rows(scan,section,entry,seq)",
    "CREATE INDEX IF NOT EXISTS disk_row_state ON disk_rows(scan,section,state,seq)",
    """CREATE TABLE IF NOT EXISTS disk_outputs(
           scan TEXT, job TEXT, entry INTEGER, uri TEXT, batch TEXT, body TEXT, PRIMARY KEY(job,uri)) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS disk_output_batch ON disk_outputs(batch)",
    "CREATE INDEX IF NOT EXISTS disk_output_uris ON disk_outputs(scan,entry)",
)
READABLE = ("FILE","CANDIDATE","FRAGMENT")
ZERO = bytes(WINDOW)


def safe_name(value):
    return bool(isinstance(value,str) and value not in ("",".","..") and not any(
        c in "/\\:" or ord(c)<32 for c in value))


def location(image,start,size):
    if start is None:
        return dict(length=size,codec="hole")
    loc = image.locate(start,size)
    return dict(loc,uri=image.source.parts[loc["segment"]-1]["uri"])


def ranges(image,start,size):
    if start is None:
        while size>0:
            n = min(size,WINDOW)
            image.source.check()
            yield ZERO[:n]
            size -= n
    else:
        yield from image.blocks(start,size)


def contiguous(extents):
    """Coalesce adjacent file runs, preserving holes, reverse map order and extent lengths."""
    prior = None
    for at,n in extents:
        if n<=0:
            raise Fault("文件映射包含非正长度")
        if prior:
            begin,size = prior
            if (begin is None and at is None) or (begin is not None and begin+size==at):
                prior = (begin,size+n)
                continue
            yield prior
        prior = (at,n)
    if prior:
        yield prior


class Catalog:
    def __init__(self,ws,job,image,check):
        self.ws,self.job,self.image,self.check = ws,job,image,check
        self.unit = self.read_bytes = 0
        self.volume = None
        self.low,self.high = 0,image.size
        self.db = sqlite3.connect("")
        self.db.execute("CREATE TABLE stage(section,seq,entry,state,path,sha,body)")
        self.db.execute("CREATE INDEX stage_entry ON stage(section,entry)")
        self.db.execute("CREATE TABLE names(folded TEXT PRIMARY KEY,entry INTEGER) WITHOUT ROWID")
        self.db.execute("CREATE TABLE pending(seq INTEGER PRIMARY KEY,body TEXT)")
        self.db.execute("CREATE TABLE allocations(begin INTEGER PRIMARY KEY,end,entry,identity)")
        self.db.execute("CREATE TABLE disputed(entry INTEGER PRIMARY KEY,reason)")
        self.db.execute("CREATE TABLE aliases(first,other,PRIMARY KEY(first,other)) WITHOUT ROWID")
        self.seq = {}
        if job is not None:
            with ws.lock:
                self.seq = dict(ws.db.execute("SELECT section,max(seq) FROM disk_rows WHERE scan=? GROUP BY section",(job,)))

    def close(self):
        self.db.close()

    def start(self,unit,part):
        self.unit = unit
        idx,self.low,length = part
        self.high = self.low+length
        self.read_bytes = 0
        self.volume = dict(partition=idx,offset=self.low,bytes=length,format="unknown",partial=False)
        self.db.execute("DELETE FROM names")
        self.db.execute("DELETE FROM pending")
        self.db.execute("DELETE FROM allocations")
        self.db.execute("DELETE FROM disputed")
        self.db.execute("DELETE FROM aliases")

    def _overlap(self,offset,size):
        # Disjoint allocated intervals, not one in-memory object per cluster.
        return self.db.execute("""SELECT begin,end,entry,identity FROM allocations WHERE begin<?
                              ORDER BY begin DESC LIMIT 1""",(offset+size,)).fetchone()

    @contextmanager
    def subvolume(self,part,root_prefix):
        """Isolate allocation disputes and pending names, keeping one atomic partition checkpoint."""
        _,low,size = part
        if size<=0 or low<self.low or low+size>self.high or self.volume.get("depth"):
            raise Fault("子卷范围越界或存在嵌套卷管理器")
        with closing(Catalog(None,None,self.image,self.check)) as child:
            child.start(self.unit,part)
            child.volume.update(depth=1,root_prefix=root_prefix,manager=self.volume["format"])
            child.seq = self.seq
            yield child
            child._resolve_disputes()
            self.db.executemany("INSERT INTO stage VALUES(?,?,?,?,?,?,?)",
                                child.db.execute("SELECT * FROM stage ORDER BY rowid"))
            self.volume.setdefault("inner_volumes",[]).append(child.volume)
            self.volume["partial"] |= child.volume["partial"]

    def occupied(self,offset,size):
        hit = self._overlap(offset,size)
        return bool(hit and hit[1]>offset)

    def claim(self,offset,size,entry,identity=None):
        self.check()
        if offset<self.low or size<=0 or offset+size>self.high:
            raise Fault("分配范围越过分区")
        hit = self._overlap(offset,size)
        if hit and hit[1]>offset:
            start,end,prior,link = hit
            if (identity is not None and identity==link and prior!=entry
                    and start==offset and end==offset+size):
                self.db.execute("INSERT OR IGNORE INTO aliases VALUES(?,?)",(prior,entry))
                return
            reason = "分配链循环或出现交叉引用"
            self.db.execute("INSERT OR REPLACE INTO disputed VALUES(?,?)",(entry,reason))
            for unit, in self.db.execute("""SELECT entry FROM allocations WHERE begin<? AND end>?""",
                                         (offset+size,offset)):
                self.db.execute("INSERT OR REPLACE INTO disputed VALUES(?,?)",(unit,reason))
            self.issue(reason,offset=offset,length=size,entry=entry,prior=prior)
            raise Fault(reason)
        self.db.execute("INSERT INTO allocations VALUES(?,?,?,?)",(offset,offset+size,entry,identity))

    def _resolve_disputes(self):
        self.db.execute("""INSERT OR IGNORE INTO disputed SELECT a.other,d.reason
                           FROM aliases a JOIN disputed d ON d.entry=a.first""")
        for number,reason in self.db.execute("SELECT * FROM disputed"):
            self.check()
            if not number:
                query,args = "SELECT rowid,body FROM stage WHERE section='entries'",()
            else:
                row = self.db.execute("SELECT body FROM stage WHERE section='entries' AND entry=?",
                                      (number,)).fetchone()
                if not row:
                    continue
                item = json.loads(row[0])
                query,args = "SELECT rowid,body FROM stage WHERE section='entries' AND entry=?",(number,)
                if item.get("directory"):
                    query = "SELECT rowid,body FROM stage WHERE section='entries' AND (entry=? OR instr(path,?)=1)"
                    args = (number,item["path"]+"/")
            for rowid,body in self.db.execute(query,args):
                self.check()
                data = json.loads(body)
                if data["state"]=="UNREADABLE":
                    continue
                if "sha256" in data:
                    data["disputed_sha256"]=data.pop("sha256")
                data.update(state="UNREADABLE",reason=reason)
                self.db.execute("UPDATE stage SET state=?,sha=NULL,body=? WHERE rowid=?",
                                (data["state"],encode(data).decode(),rowid))

    def record(self,section,data):
        self.check()
        number = self.seq.get(section,0)+1
        self.seq[section] = number
        self.db.execute("INSERT INTO stage VALUES(?,?,?,?,?,?,?)",(section,number,data.get("entry"),
                data.get("state"),data.get("path"),data.get("sha256"),encode(data).decode()))
        return number

    def issue(self,reason,**data):
        if self.volume:
            self.volume["partial"]=True
            data.setdefault("partition",self.volume["partition"])
        self.record("issues",dict(reason=reason,**data))

    def pending(self,data):
        self.db.execute("INSERT INTO pending(body) VALUES(?)",(encode(data).decode(),))

    def deferred(self):
        for value, in self.db.execute("SELECT body FROM pending ORDER BY seq"):
            self.check()
            yield json.loads(value)

    def entry(self,data,extents=None,*,case_sensitive=False):
        """Hash data in logical file order. A failed run never becomes a complete file."""
        self.check()
        number = self.seq.get("entries",0)+1
        data = dict(data,entry=number,format=self.volume["format"],partition=self.volume["partition"])
        if data.get("offset") is not None and self.low<=data["offset"]<self.high:
            data["locator"]=location(self.image,data["offset"],1)
        path = data["path"]
        if data["state"] in ("FILE","DIRECTORY"):
            folded = path if case_sensitive else path.casefold()
            try:
                self.db.execute("INSERT INTO names VALUES(?,?)",(folded,number))
            except sqlite3.IntegrityError:
                self.issue("目录项重名，按物理编号区分",entry=number,path=path)
                prior = self.db.execute("SELECT entry FROM names WHERE folded=?",(folded,)).fetchone()[0]
                self.db.execute("""UPDATE stage SET body=json_set(body,'$.duplicate_path',json('true'))
                                  WHERE section='entries' AND entry=?""",(prior,))
                data["duplicate_path"]=True
        parts = PurePosixPath(path).parts
        if (not parts or path.startswith("/") or any(not safe_name(k) for k in parts)
                or path!=str(PurePosixPath(path)) or len(path)>1024):
            data["derived_alias_required"]=True
        self._content(data,extents)
        self.record("entries",data)
        return data

    def _content(self,data,extents):
        if extents is not None:
            try:
                self._map(data,extents)
            except Fault as exc:
                self.issue(str(exc),entry=data["entry"],path=data["path"],offset=data.get("offset"))
                data.update(state="UNREADABLE",reason=str(exc))
        if data["state"] in READABLE and not data.get("sha256"):
            raise Fault("可读目录项缺失逻辑文件摘要")

    def _map(self,item,extents):
        written = maps = 0
        h = hashlib.sha256()
        expected = item.get("available_bytes",item["bytes"])
        if not 0<=expected<2**63:
            raise Fault("目录项长度不在可表示范围")
        # Avoid expanding an unbounded sparse or multiply aliased image. Keep the physical record on failure.
        if self.read_bytes+expected>max(256*WINDOW,8*(self.high-self.low)):
            raise Fault("逻辑展开量超出卷读取预算，保留目录项与长度")
        for start,n in contiguous(extents):
            if (written+n>expected or start is not None and (start<self.low or start+n>self.high)):
                raise Fault("文件数据越过卷边界或目录声明长度")
            for buf in ranges(self.image,start,n):
                h.update(buf)
                self.read_bytes += len(buf)
            remaining = n
            while remaining:
                self.check()
                loc = location(self.image,start,remaining)
                length = loc["length"]
                if not 0<length<=remaining:
                    raise Fault("镜像映射不连续")
                self.record("extents",dict(entry=item["entry"],file_offset=written,logical=start,**loc))
                if start is not None:
                    start += length
                maps += 1
                written += length
                remaining -= length
        if written!=expected:
            raise Fault("可读范围短于目录声明长度")
        item.update(sha256=h.hexdigest(),available_bytes=written,extents=maps)

    def checkpoint(self):
        """No active scan can see staging rows. Save one complete volume for retry or reopening."""
        if self.volume:
            self._resolve_disputes()
            self.record("volumes",self.volume)
        with self.ws.transaction():
            def rows():
                for row in self.db.execute("SELECT * FROM stage ORDER BY rowid"):
                    self.check()
                    yield (self.job,self.unit,*row)
            self.ws.db.executemany("INSERT INTO disk_rows VALUES(?,?,?,?,?,?,?,?,?)",rows())
            def paths():
                for seq,path in self.db.execute("SELECT seq,path FROM stage WHERE section='entries'"):
                    self.check()
                    yield self.job,path.rpartition("/")[0],seq
            self.ws.db.executemany("INSERT INTO disk_paths VALUES(?,?,?)",paths())
            self.ws.put("disk_checkpoint",self.job,dict(unit=self.unit,capacity=self.image.size,
                                                        sha256=self.image.meta["digests"]["sha256"]))
        self.db.execute("DELETE FROM stage")


def statistics(ws,scan):
    with ws.lock:
        counts = dict(ws.db.execute("""SELECT state,count(*) FROM disk_rows
            WHERE scan=? AND section='entries' GROUP BY state""",(scan,)))
        unique = ws.db.execute("""SELECT count(DISTINCT sha) FROM disk_rows
            WHERE scan=? AND section='entries' AND state='FILE'""",(scan,)).fetchone()[0]
        errors = ws.db.execute("SELECT count(*) FROM disk_rows WHERE scan=? AND section='issues'",(scan,)).fetchone()[0]
        total = ws.db.execute("SELECT count(*) FROM disk_rows WHERE scan=? AND section='volumes'",(scan,)).fetchone()[0]
    return dict(visible_entries=sum(counts.values()),states=counts,distinct_file_hashes=unique,
                volumes=total,issues=errors,partial=bool(errors),directory_complete=bool(total) and not errors)
