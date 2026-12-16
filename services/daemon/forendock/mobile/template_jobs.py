"""Case-owned template audits and atomic publications. Staging rows are never active evidence."""
from __future__ import annotations

import hashlib

from ..dependencies import sqlite_companions, wal_companion
from ..protocol import Fault, encode
from ..resumable import Resumable
from ..workspace import key, now
from . import custom_rules
from .observations import Batch
from .paging import indexed_page


def revision_for(store,action,name,expected,rollback_version=None):
    if type(expected) is not int or store.version()!=expected:
        raise Fault("移动研判版本已更新，请重新核对")
    if not name:
        raise Fault("请指定已保存的模板名称")
    versions=store.templates(name,history=True)
    if not versions:
        raise Fault("未找到模板")
    if action=="apply":
        return versions[-1]
    if action!="rollback":
        raise Fault("请指定应用或回滚")
    if rollback_version is None and len(versions)>1:
        rollback_version=versions[-2]["version"]
    original=next((r for r in versions if r["version"]==rollback_version),None)
    if not original:
        raise Fault("找不到可恢复的模板版本")
    return dict(original,version=expected+1,rollback_from=original["version"])


def activate(store,revision,expected,staged):
    """The version check, rollback append and every affected source switch share one commit."""
    with store.ws.transaction():
        if store.version()!=expected:
            raise Fault("重算期间研判版本已变化，未发布结果")
        if "rollback_from" in revision:
            current=custom_rules.rollback_template(store,revision["name"],revision["rollback_from"],expected)
        else:
            current=store.templates(revision["name"])[0]
        if any(current[k]!=revision[k] for k in ("version","active","name","rule")):
            raise Fault("重算期间模板已变更")
        return [custom_rules.publish(store,item) for item in staged]


class _Stopped(Exception):
    pass


class TemplateJobs(Resumable):
    topic="mapping_spec"

    def __init__(self,mobile):
        super().__init__(mobile.engine)
        self.mobile=mobile
        self.store=mobile.store
        with self.ws.transaction():
            self.ws.db.execute("""CREATE TABLE IF NOT EXISTS mapping_preview(
                id TEXT, seq INTEGER, body TEXT NOT NULL, PRIMARY KEY(id,seq)) WITHOUT ROWID""")
        self.engine.resumable["mapping"]=self

    def _sources(self,uri,attachments):
        node,files=self.mobile._group(uri)
        sides=sqlite_companions(self.ws,node)
        refs=files if attachments else sides
        digest=hashlib.sha256(encode([uri,node["sha256"],sorted((r["uri"],r["sha256"]) for r in refs)])).hexdigest()
        for ref in sides:
            self.ws.resolve(ref["uri"])
        return digest,node,files

    def _valid(self,spec):
        with self.ws.lock:
            if spec["expected"]!=self.store.version():
                raise Fault("研判版本已改变，请重新核对模板")
            digest,node,files=self._sources(spec["uri"],spec["attachments"])
            if digest!=spec["sources"]:
                raise Fault("重算输入集已改变，请重新核对")
            return node,files

    def start(self,action,uri,name,rule,expected,rollback_version,wait):
        if action not in ("discover","preview","apply","rollback") or not uri:
            raise Fault("后台模板任务需要指定数据库和发现、预览、应用或回滚操作")
        with self.engine.lock,self.ws.transaction():
            if action in ("preview","discover"):
                if expected is None:
                    expected=self.store.version()
                if expected!=self.store.version():
                    raise Fault("移动研判版本已更新，请重新核对")
                if action=="discover":
                    revision={}
                else:
                    if rule is None and name:
                        versions=self.store.templates(name)
                        rule=versions[0]["rule"] if versions else None
                    revision=dict(rule=custom_rules.validate_template(rule))
            else:
                revision=revision_for(self.store,action,name,expected,rollback_version)
            attachments=action!="discover" and "attachment_path" in revision["rule"]["columns"]
            sources,node,_=self._sources(uri,attachments)
            spec=dict(action=action,uri=uri,expected=expected,revision=revision,
                      sources=sources,attachments=attachments)
            action_name={"discover":"发现","preview":"预览","apply":"重算","rollback":"回滚"}[action]
            doc=dict(id=key(),operation=action,name="模板"+action_name+" · "+node["name"][:80],uri=uri,
                     origin="mapping",stage="snapshot",created=now(),files=1,done=0,progress=0,inspected=0,
                     warnings=0,cached=0,attempts=1,stages={},verified=False)
            self.ws.put(self.topic,doc["id"],spec)
            future=self._submit(doc)
        return self._reply(doc["id"],wait,future)

    def repeat(self,id):
        spec=self.ws.require(self.topic,id)
        self._valid(spec)
        if spec["action"] not in ("preview","discover"):
            raise Fault("该修订已经发布，如需更改请从当前版本重新核对")
        return self.start(spec["action"],spec["uri"],None,spec["revision"].get("rule"),spec["expected"],None,False)

    def _preview(self,node,files,rule,check,progress):
        wal=wal_companion(node,files)
        path=self.ws.resolve(node["uri"])
        wal_path=self.ws.resolve(wal["uri"]) if wal else None
        expected=node["sha256"], wal["sha256"] if wal else None
        with custom_rules._snapshot(path,wal_path,expected=expected,check=check) as db:
            if rule is None:
                return custom_rules.discover_candidate_tables(db,check=check,progress=progress)
            return custom_rules._run(db,rule,Batch(node,files,check),True,progress)

    def _worker(self,doc,flag):
        ident=doc["id"]
        update=self._progress(doc)
        def check():
            if flag.is_set() or self.engine.shutdown.is_set() or ident in self.pausing:
                raise _Stopped

        def progress(n,total,stage):
            check()
            percent=99*n//max(1,total)
            if stage in {"sample","profile"}:
                percent=(0 if stage=="sample" else 50)+percent//2
            update(stage=stage,inspected=n,units=total,progress=min(99,percent))

        completed=False
        error=None
        try:
            spec=self.ws.require(self.topic,ident)
            check()
            node,files=self._valid(spec)
            revision=spec["revision"]
            update(state="RUNNING",stage="snapshot",started=now(),progress=0,inspected=0)
            discover=spec["action"]=="discover"
            preview=spec["action"]=="preview"
            if preview or discover:
                output=self._preview(node,files,revision.get("rule"),check,progress)
            else:
                staged=custom_rules.prepare(self.store,node,revision,files,check,progress)
            with self.engine.lock,self.ws.transaction():
                check()
                update(stage="review" if preview or discover else "published")
                self._valid(spec)
                if discover:
                    self.ws.db.executemany("INSERT INTO mapping_preview VALUES(?,?,?)",
                        ((ident,i,encode(item).decode()) for i,item in enumerate(output)))
                    changes=dict(warnings=sum(t["partial"] or t["join_search_partial"] for t in output),
                                 counts=dict(tables=len(output),sampled=sum(t["sample_count"] for t in output)))
                elif preview:
                    rows=output.pop("rows")
                    output["rule"]=revision["rule"]
                    self.ws.db.executemany("INSERT INTO mapping_preview VALUES(?,?,?)",
                        ((ident,i,encode(item).decode()) for i,item in enumerate(
                            [dict(section="metadata",value=output),*rows])))
                    changes=dict(can_apply=output["can_apply"],warnings=int(not output["can_apply"]),
                                 counts={k:output[k] for k in ("base_count","joined_count","projected_count","orphan_count")})
                else:
                    run,=activate(self.store,revision,spec["expected"],[staged])
                    changes=dict(run_id=run["run_id"],counts=run["counts"],cached=staged[0].resumed,
                                 warnings=int(bool(run["summary"].get("semantic_partial"))))
                update(state="SUCCEEDED",stage="review" if preview or discover else "published",progress=100,done=1,
                       verified=True,version=self.store.version(),**changes)
                completed=True
        except _Stopped:
            pass
        except Exception as exc:
            self.engine._log(ident)
            error=str(exc)[:220] if isinstance(exc,Fault) else "映射处理失败，保留已落盘分段"
        finally:
            with self.engine.lock:
                if not completed:
                    state=("FAILED" if error else "CANCELLED" if flag.is_set() or self.engine.shutdown.is_set()
                           else "PAUSED")
                    update(state=state,verified=False,**(dict(error=error) if error else {}))
                self.pausing.discard(ident)
                self.engine.cancel_flags.pop(ident,None)
            self.ws.emit("PIPELINE_DONE",dict(id=ident,state=doc["state"]))

    def preview_rows(self,id,cursor):
        with self.ws.lock:
            spec=self.ws.require(self.topic,id)
            job=self.ws.require("job",id)
            if not job["verified"] or spec["action"] not in ("discover","preview"):
                raise Fault("没有可用的完整预览")
            self._valid(spec)
            def rows(n):
                return self.ws.db.execute("SELECT seq,body FROM mapping_preview WHERE id=? AND seq>=? ORDER BY seq",(id,n))
            if spec["action"]=="discover":
                return indexed_page("候选映射表",rows,cursor,state_version=spec["expected"])
            return indexed_page("模板映射预览及反例",rows,cursor,paged_metadata=True,state_version=spec["expected"])
