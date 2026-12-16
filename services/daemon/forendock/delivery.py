"""Replay a named export against its case receipt. Never extract ZIP entries into the workspace."""
from __future__ import annotations

import hashlib
import json
import re
import zipfile

from .mobile.paging import indexed_page
from .protocol import Fault, encode, page, result
from .workspace import digest, key, now, reader


def _package_path(root,record,package):
    if not re.fullmatch(r"[a-f0-9]{16}",package):
        raise Fault("需要本项目的交付包编号")
    path = root/"exports"/f"{record['id']}-{package}.zip"
    if not path.is_file() or path.resolve()!=path or path.lstat().st_nlink!=1:
        raise Fault("未找到本案原始交付包或文件位置已变化")
    return path


def packages(root,service,record,cursor=0):
    ws = service.ws
    with ws.lock:
        rows = ws.db.execute("SELECT body FROM docs WHERE topic='case_package' ORDER BY seq DESC LIMIT 51 OFFSET ?",
                             (cursor,))
        return result("本案交付记录",page((json.loads(r[0]) for r in rows),cursor))


def _check_members(z,doc):
    names = set(z.namelist())
    if len(names)!=len(z.filelist) or len(names)!=doc["members"] or "SHA256SUMS" not in names:
        raise Fault("案件包成员总数或名称不符")
    entries = {}
    with z.open("SHA256SUMS") as f:
        for line in f:
            sha,sep,name = line.decode().rstrip("\n").partition("  ")
            if (not sep or name in entries or name=="SHA256SUMS" or name not in names
                    or not re.fullmatch("[a-f0-9]{64}",sha)):
                raise Fault("案件包成员摘要清单无效")
            entries[name] = sha
    if set(entries)!=names-{"SHA256SUMS"}:
        raise Fault("案件包缺少成员摘要")
    for name,sha in entries.items():
        with z.open(name) as f:
            if hashlib.file_digest(f,"sha256").hexdigest()!=sha:
                raise Fault("案件包成员摘要不符")
    return entries


def _audit(z):
    previous = "0"*64
    count = 0
    with z.open("audit.jsonl") as f:
        for count,line in enumerate(f,1):
            entry = json.loads(line)
            fields = [entry[k] for k in ("seq","ts","kind","payload_sha256","previous")]
            if (entry["seq"]!=count or entry["previous"]!=previous or
                    hashlib.sha256(encode(fields)).hexdigest()!=entry["checksum"]):
                raise Fault("包内审计链不连续")
            previous = entry["checksum"]
    return count


def _array(z,name):
    # Exported question and answer records are independently framed, including embedded newlines.
    with z.open(name) as f:
        if f.readline()!=b"[\n":
            raise Fault("交付记录格式不匹配")
        for line in f:
            if line==b"]\n":
                return
            if line.strip():
                yield json.loads(line.rstrip(b",\n"))
    raise Fault("交付记录不完整")


def _rebuild(z,service,doc):
    if not doc["reports"]:
        if any(name.startswith(("answers.","writeup.")) for name in z.namelist()):
            raise Fault("未复核的案件包包含正式答案")
        return False
    questions = list(_array(z,"question.json"))
    needed = {q["answer_id"] for q in questions if q.get("answer_id")}
    answers = {a["id"]:a for a in _array(z,"answer.json") if a["id"] in needed}
    if needed!=answers.keys():
        raise Fault("包内缺少赛题所引用的答案")
    pairs = [(q,answers.get(q.get("answer_id"))) for q in questions]
    if any(a and (a["qid"]!=q["qid"] or a["value"]!=q.get("value")) for q,a in pairs):
        raise Fault("随包题目与答案版本不符")
    for fmt in ("json","txt","csv"):
        name,raw,_ = service.reports.render(pairs,fmt)
        if raw!=z.read(name):
            raise Fault("包内机评文件无法从提交记录重建")
    return True


def _live(ws,item):
    path = ws.resolve(item["uri"])
    node = ws.node(item["uri"])
    if (any(node[k]!=item[k] for k in ("source","sha256","size","stamp","relative"))
            or digest(path)!=item["sha256"]):
        raise Fault("来源版本、路径或摘要已变化")
    ws.resolve(item["uri"])


def _inspect(z,service,doc,entries,issue):
    ws = service.ws
    delivery = json.loads(z.read("delivery.json"))
    if (delivery["case"]!=ws.identity or delivery["package"]!=doc["package"]
            or delivery["include_evidence"]!=doc["include_evidence"]
            or json.loads(z.read("project.json"))["id"]!=doc["id"]):
        raise Fault("交付包所属案件或登记版本不符")
    current = portable = unavailable = 0
    with z.open("review/missing.jsonl") as f:
        for raw in f:
            issue("export",json.loads(raw))
    with z.open("evidence.jsonl") as f:
        for row in f:
            item = json.loads(row)
            if not item["is_current"]:
                continue
            current += 1
            if doc["include_evidence"]:
                name = item.get("object")
                if (name!="objects/"+item["sha256"] or entries.get(name)!=item["sha256"] or
                        z.getinfo(name).file_size!=item["size"]):
                    raise Fault("交付包中检材的字节引用不完整")
                if item.get("provenance"):
                    proof = json.loads(z.read(item["provenance"]))
                    if proof["source"]!=item["source"] or proof["sha256"]!=item["sha256"]:
                        raise Fault("派生溯源单与交付清单不符")
                portable += 1
            try:
                _live(ws,item)
            except (Fault,OSError):
                issue("current",dict(uri=item["uri"],reason="原案文件、路径或版本已变化"))
                unavailable += 1
    if current!=doc["current"]:
        raise Fault("交付包中当前证据数不符")
    return dict(current=current,contained=portable,unavailable=unavailable,
                answers_rebuilt=_rebuild(z,service,doc),audit_rows=_audit(z))


def verify(root,service,record,package,cursor=0,check=None):
    ws = service.ws
    with ws.lock:
        doc = ws.require("case_package",package)
        if doc["case"]!=ws.identity or doc["id"]!=record["id"]:
            raise Fault("交付包不属于当前案件")
        path = _package_path(root,record,package)
        if not check:
            if cursor:
                raise Fault("查看后续问题时请指定本次核验编号")
            check = key()
            with ws.transaction():
                ws.db.execute("""CREATE TABLE IF NOT EXISTS delivery_issues(
                    id TEXT,seq INTEGER,body TEXT,PRIMARY KEY(id,seq)) WITHOUT ROWID""")
                count = 0

                def issue(stage,data):
                    nonlocal count
                    ws.db.execute("INSERT INTO delivery_issues VALUES(?,?,?)",(check,count,encode(dict(stage=stage,
                                  issue=data)).decode()))
                    count += 1

                try:
                    with reader(path) as src:
                        # Authenticate the exact local export before consulting a central directory.
                        if (path.stat().st_size!=doc["size"] or
                                hashlib.file_digest(src,"sha256").hexdigest()!=doc["sha256"]):
                            raise Fault("交付包与本案导出时的整体摘要不符")
                        src.seek(0)
                        with zipfile.ZipFile(src) as z:
                            detail = _inspect(z,service,doc,_check_members(z,doc),issue)
                except (zipfile.BadZipFile,KeyError,UnicodeError,json.JSONDecodeError) as exc:
                    raise Fault("交付包损坏或记录缺失") from exc
                report = dict(check=check,verified=True,ts=now(),issues=count,package=package,sha256=doc["sha256"],
                              members=doc["members"],include_evidence=doc["include_evidence"],
                              case_restorable=False,**detail)
                ws.put("delivery_check",check,report)
        else:
            report = ws.require("delivery_check",check)
            if report["package"]!=package or report["sha256"]!=doc["sha256"]:
                raise Fault("核验编号与交付包不符")

        def rows(start):
            yield from ws.db.execute("SELECT seq,body FROM delivery_issues WHERE id=? AND seq>=? ORDER BY seq LIMIT 51",
                                     (check,start))
        return indexed_page("交付包字节及引用核验记录",rows,cursor,**report)
