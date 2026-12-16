"""Stream a single case index snapshot, without reading loose report files into the package."""
from contextlib import contextmanager
import hashlib
import json
import shutil
import os
from pathlib import Path
import tempfile
import zipfile

from .protocol import Fault, encode, result
from . import analyzers, tool_order
from .mobile.store import DETAILS
from .workspace import digest, key, now, private_dir, reader


class Member:
    def __init__(self, stream):
        self.stream = stream
        self.sha256 = hashlib.sha256()

    def write(self, data):
        self.sha256.update(data)
        return self.stream.write(data)


class CasePackage:
    def __init__(self, archive):
        self.archive = archive
        self.checksums = {}

    @contextmanager
    def member(self, name):
        with self.archive.open(name, "w", force_zip64=True) as stream:
            writer = Member(stream)
            yield writer
            self.checksums[name] = writer.sha256.hexdigest()

    def add(self, name, data):
        with self.member(name) as target:
            target.write(data)

    def rows(self,name,rows):
        count = 0
        with self.member("review/"+name+".jsonl") as stream:
            for row in rows:
                item = dict(row)
                for field in ("body","summary"):
                    if isinstance(item.get(field),str):
                        item[field] = json.loads(item[field])
                stream.write(encode(item)+b"\n")
                count += 1
        return count

    def evidence(self,ws,include,missing):
        current = objects = retired = 0
        with tempfile.TemporaryFile(dir=ws.root) as listing:
            for row in ws.db.execute("""SELECT uri,name,relative,size,kind,sha256,source,stamp,is_current
                                         FROM nodes ORDER BY rowid"""):
                info = dict(row)
                uri = info["uri"]
                if info["is_current"]:
                    current += 1
                    try:
                        path = ws.resolve(uri)
                    except (OSError,Fault) as exc:
                        if include:
                            raise Fault("完整证据包要求所有当前文件可复读，请先核对来源") from exc
                        missing.write(encode(dict(uri=uri,reason="当前文件或来源不可用"))+b"\n")
                    else:
                        if include:
                            name = "objects/"+info["sha256"]
                            if name not in self.checksums:
                                with reader(path) as src,self.member(name) as out:
                                    shutil.copyfileobj(src,out,1024**2)
                                objects += 1
                                if self.checksums[name]!=info["sha256"]:
                                    raise Fault("检材内容与登记时不同，停止打包")
                            elif digest(path)!=info["sha256"]:
                                raise Fault("相同摘要的副本已变化")
                            info["object"] = name
                            if ws.get("proof_stamp",uri):
                                proof = path.with_name(path.name+".provenance.json")
                                receipt = "provenance/"+hashlib.sha256(uri.encode()).hexdigest()+".json"
                                with reader(proof) as src,self.member(receipt) as out:
                                    shutil.copyfileobj(src,out,1024**2)
                                info["provenance"] = receipt
                            ws.resolve(uri)
                else:
                    retired += 1
                    missing.write(encode(dict(uri=uri,reason="已退出当前版本，仅保留原引用"))+b"\n")
                listing.write(encode(info)+b"\n")
            listing.seek(0)
            with self.member("evidence.jsonl") as out:
                shutil.copyfileobj(listing,out,1024**2)
        return dict(current=current,retired=retired,objects=objects)

    def review(self,ws,include,missing):
        db = ws.db
        counts = {}
        for topic in ("handoff","handoff_revert","answer_runs","human_signature","tool_order",
                      "ios_binding","mobile_problem","investigation","agent","job","recovery"):
            rows = db.execute("SELECT id,body FROM docs WHERE topic=? ORDER BY seq",(topic,))
            counts[topic] = self.rows(topic,rows)
        for name,query in (
            ("dependencies","SELECT * FROM derived_inputs ORDER BY artifact,uri"),
            ("ledger_rows","SELECT * FROM ledger_rows ORDER BY proof,seq"),
            ("mobile_runs","SELECT * FROM mobile_runs ORDER BY rowid"),
            ("mobile_history_catalog","""SELECT c.* FROM mobile_history_catalog c
                JOIN mobile_runs r ON c.slot=json_extract(r.summary,'$.history_catalog.slot')
                ORDER BY c.slot,c.section,c.seq"""),
            ("mobile_sources","SELECT * FROM mobile_sources ORDER BY source_uri"),
            ("mobile_decisions","SELECT * FROM mobile_decisions ORDER BY version"),
            ("mobile_templates","SELECT * FROM mobile_templates ORDER BY version"),
            ("investigation_rows","""SELECT i.* FROM investigation_rows i JOIN docs j ON j.topic='job'
                  AND j.id=i.job WHERE i.unit<json_extract(j.body,'$.done') AND i.section!='hits'
                  ORDER BY i.job,i.section,i.seq"""),
            ("recovery_results","""SELECT r.* FROM recovery_results r JOIN docs j ON j.topic='job'
                  AND j.id=r.job WHERE json_extract(j.body,'$.verified')=1 ORDER BY r.job,r.seq""")):
            counts[name] = self.rows(name,db.execute(query))
        if include:
            for name in ("observations",*DETAILS):
                table = "mobile_"+name
                query = f"""SELECT d.run_id,d.obs_id,d.body FROM {table} d
                       WHERE EXISTS(SELECT 1 FROM mobile_runs r WHERE r.run_id=d.run_id) ORDER BY d.rowid"""
                counts[table] = self.rows(table,db.execute(query))
        else:
            missing.write(encode(dict(reason="索引包不含原件、派生文件字节或全部移动观察明细，复核原始内容需原案"))+b"\n")
        for raw, in db.execute("SELECT body FROM docs WHERE topic='tool_order'"):
            order = json.loads(raw)
            item = tool_order.header(ws,order)
            try:
                tool_order.check(ws,order,physical=False)
            except (Fault,OSError):
                missing.write(encode(dict(order=item["id"],reason="投递来源、副本、清单或产物已变化"))+b"\n")
            for issue in order["issues"]:
                missing.write(encode(dict(order=item["id"],reason=issue))+b"\n")
            if item["state"] not in ("MANAGED","COMPARABLE"):
                missing.write(encode(dict(order=item["id"],state=item["state"],reason="无当前已纳管产物"))+b"\n")
        for raw, in db.execute("SELECT body FROM docs WHERE topic='handoff'"):
            doc = json.loads(raw)
            for issue in doc.get("issues",()):
                missing.write(encode(dict(handoff=doc["id"],reason=issue))+b"\n")
        return counts

    def snapshot(self, service, record, package, include):
        """Each reader uses the same case lock. The caller owns the lock until the final member."""
        ws = service.ws
        from .mobile.validity import reconcile_inputs
        reconcile_inputs(ws)
        self.add("project.json", encode(record))
        with self.member("audit.jsonl") as audit:
            ws.audit_snapshot(audit)
        for topic in ("clue", "review", "question", "answer", "answer_evidence", "human", "calculation"):
            with self.member(topic + ".json") as stream:
                stream.write(b"[\n")
                for i, (body,) in enumerate(ws.db.execute("SELECT body FROM docs WHERE topic=? ORDER BY seq", (topic,))):
                    if i:
                        stream.write(b",\n")
                    stream.write(body.encode())
                stream.write(b"\n]\n")
        with tempfile.TemporaryFile(dir=ws.root) as missing:
            files = self.evidence(ws,include,missing)
            counts = self.review(ws,include,missing)
            missing.seek(0)
            gaps = 0
            with self.member("review/missing.jsonl") as out:
                for line in missing:
                    out.write(line)
                    gaps += 1
        from .sqlite_values import STORAGE_VERSION
        info = dict(format=2,package=package,case=ws.identity,analyzer=analyzers.VERSION,sqlite_reader=STORAGE_VERSION,
                    mobile_version=ws.get("mobile_meta","state_version",0),files=files,review=counts,
                    include_evidence=include,gaps=gaps,case_restorable=False,
                    excluded=["已退役内容","未完成的解析缓存","工具工作副本","会话授权与程序设置","运行数据库"])
        self.add("delivery.json",encode(info))
        with self.member("case_manifest.json") as manifest:
            service.engine.index.write_manifest(ws.db, manifest)

        # Preserve review history even when the originals have gone offline. A package
        # carrying unverified versions must not carry ready-to-submit answers as well.
        status = dict(generated=now(),reports=False,package=package,include_evidence=include,
                      current=files["current"],objects=files["objects"],gaps=gaps,case_restorable=False)
        hints = ["含当前检材和派生件。请按案件要求保存，不包含运行数据库。" if include
                 else "不含原件、会话授权和外部软件配置"]
        try:
            pairs = service.reports.snapshot(strict=True)
        except (Fault, OSError):
            status["reason"] = "答题关联的证据需要复核，已保留历史，未打包机评答案或解题记录"
            hints.append(status["reason"])
        else:
            if pairs:
                status.update(reports=True, total=len(pairs), pending=sum(a is None for _, a in pairs))
                for fmt in ("md", "json", "txt", "csv"):
                    name, data, notices = service.reports.render(pairs, fmt)
                    self.add(name, data)
                    hints.extend(line for line in notices if line not in hints)
            else:
                status["reason"] = "本案尚无赛题"
        self.add("report_status.json", encode(status))
        sums = "".join(f"{digest}  {name}\n" for name, digest in sorted(self.checksums.items()))
        self.archive.writestr("SHA256SUMS", sums)
        return status, hints


def export_case(root, service, record, include_evidence=False):
    folder = private_dir(root / "exports")
    package = key()
    path = folder / f"{record['id']}-{package}.zip"
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as f:
        tmp = Path(f.name)
        try:
            with service.ws.lock:
                with zipfile.ZipFile(f, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                    writer = CasePackage(archive)
                    status,hints = writer.snapshot(service,record,package,include_evidence)
                f.flush()
                os.fsync(f.fileno())
                f.close()
                if status["reports"]:
                    service.reports.snapshot(strict=True)
                status.update(sha256=digest(tmp),members=len(writer.checksums)+1,size=tmp.stat().st_size)
                if include_evidence:
                    for uri, in service.ws.db.execute("SELECT uri FROM nodes WHERE is_current=1"):
                        service.ws.resolve(uri)
                os.link(tmp,path)
                try:
                    service.ws.put("case_package",package,dict(status,id=record["id"],case=service.ws.identity))
                except BaseException:
                    path.unlink(missing_ok=True)
                    raise
        finally:
            tmp.unlink(missing_ok=True)
    return result("当前证据及复核材料已导出" if include_evidence else "案件索引包已导出", {"id": record["id"], **status}, path, hints)
