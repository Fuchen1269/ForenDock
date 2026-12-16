"""Case-local work orders. Launch, operator attestation and accepted evidence are distinct."""
from __future__ import annotations

import json

from .board import clean_note
from .field_proof import identity
from .mobile.paging import indexed_page
from .protocol import Fault, encode, page, result
from .workspace import digest, fingerprint, key, now


def reference(node, role):
    return dict(uri=node["uri"],sha256=node["sha256"],size=node["size"],stamp=node["stamp"],role=role)


def _seal(order):
    return identity({k:v for k,v in order.items() if k!="seal"})


def transition(ws,order,state,**fields):
    with ws.transaction():
        saved = ws.get("tool_order",order["id"])
        if saved and (saved["seal"]!=order.get("seal") or saved["seal"]!=_seal(saved)):
            raise Fault("工单已发生变化，请刷新")
        instant = now()
        order.update(fields,state=state,updated=instant)
        order["history"].append(dict(state=state,ts=instant,previous=order.get("seal")))
        order["seal"] = _seal(order)
        ws.put("tool_order",order["id"],order)
        ws.emit("TOOL_ORDER",dict(id=order["id"],tool=order["tool"],state=state,seal=order["seal"]))


def begin(ws,node,tool,mode,product,job=None):
    order = dict(id=key(),case=ws.identity,created=now(),tool=tool,mode=mode,job=job,product=product,
                 source=reference(node,"input"),outputs=[],history=[],issues=[],partial=False)
    transition(ws,order,"PREPARING")
    return order


def verified(ws,ref,*,physical=True):
    path = ws.resolve(ref["uri"])
    node = ws.node(ref["uri"])
    if (any(node[k]!=ref[k] for k in ("sha256","stamp","size"))
            or physical and digest(path)!=ref["sha256"]):
        raise Fault("工单来源或输出与登记时不符")
    ws.resolve(ref["uri"])


def copy_ref(ws,path):
    return dict(relative=path.relative_to(ws.derived).as_posix(),stamp=fingerprint(path.lstat()),sha256=digest(path))


def check(ws,order,*,physical=True):
    if order["case"]!=ws.identity or _seal(order)!=order["seal"]:
        raise Fault("工单摘要或所属案件不符")
    verified(ws,order["source"],physical=physical)
    for ref in order.get("copies",()):
        path = ws.derived/ref["relative"]
        if (not path.is_relative_to(ws.derived) or path.resolve()!=path or not path.is_file()
                or path.lstat().st_nlink!=1 or fingerprint(path.lstat())!=ref["stamp"]
                or physical and digest(path)!=ref["sha256"]):
            raise Fault("工单工作副本或投递单已变化，拒绝采纳")
    for ref in order["outputs"]:
        verified(ws,ref,physical=physical)


def _status(ws,order):
    if order.get("handoff"):
        if ws.get("handoff_revert",order["handoff"]):
            return "REVERTED"
        for item in order["reports"]:
            if not ws.db.execute("SELECT 1 FROM mobile_runs WHERE run_id=? AND active=1",(item["run_id"],)).fetchone():
                return "STALE"
    return order["state"]


def header(ws,order):
    return dict(id=order["id"],tool=order["tool"],state=_status(ws,order),mode=order["mode"],
                created=order["created"],outputs=len(order["outputs"]),partial=order["partial"],
                issues=len(order["issues"]),handoff=order.get("handoff"),seal=order["seal"])


def _manifest_sources(ws,order,plan,product,build):
    if not plan.ready:
        raise Fault("交接清单尚有未核对的报告、格式或摘要")
    origin = plan.doc["upstream"].get("source_group_sha256")
    if not origin or origin.lower()!=order["source"]["sha256"]:
        raise Fault("交接清单的上游摘要与投递原件不符")
    producer = plan.doc["product"]
    if producer["name"]!=product or producer["build"]!=build:
        raise Fault("交接清单与工单的产品或构建不一致")
    yield reference(plan.node,"manifest")
    for entry in plan.items:
        if entry["status"]=="READY":
            yield reference(ws.node(entry["uri"]),entry["entry"].get("role","report"))
            for side in entry.get("companions",()):
                yield reference(ws.node(side["uri"]),"companion")


def bind_handoff(ws,id,plan):
    order = ws.require("tool_order",id)
    if order["state"]!="MANAGED" or order.get("manifest")!=plan.node["uri"] or order.get("handoff"):
        raise Fault("请先在对应工单确认结束并登记本次清单")
    signed = order["attestation"]
    saved = {(r["uri"],r["role"]):r for r in order["outputs"]}
    for ref in _manifest_sources(ws,order,plan,signed["product"],signed["build"]):
        if saved.get((ref["uri"],ref["role"]))!=ref:
            raise Fault("清单交接成员与结束记录不一致")
    check(ws,order)
    return order


def accepted(ws,order,receipt):
    check(ws,order,physical=False)
    comparable = bool(receipt.get("rows_mapped") and receipt["aligned"])
    reports = [dict(run_id=r["run_id"],uri=r["source_uri"]) for r in receipt["reports"]]
    issues = order["issues"][:]
    if not comparable:
        issues.append("尚无可对齐的映射字段")
    transition(ws,order,"COMPARABLE" if comparable else "MANAGED",handoff=receipt["id"],
               reports=reports,issues=issues,version=receipt["version"],partial=receipt["partial"])


class Orders:
    def __init__(self,ws):
        self.ws = ws

    def list(self,cursor=0,tool=None):
        with self.ws.lock:
            rows = self.ws.db.execute("""SELECT body FROM docs WHERE topic='tool_order'
                 AND (? IS NULL OR json_extract(body,'$.tool')=?) ORDER BY seq DESC LIMIT 51 OFFSET ?""",
                                      (tool,tool,cursor))
            return result("外部工具工单",page((header(self.ws,json.loads(raw)) for raw, in rows),cursor))

    def get(self,id,cursor=0):
        with self.ws.lock:
            doc = self.ws.require("tool_order",id)
            meta = header(self.ws,doc)
            try:
                check(self.ws,doc,physical=False)
            except (OSError,Fault) as exc:
                meta.update(state="STALE",reason=str(exc)[:130])

            def rows(begin):
                groups = ("copies","outputs","history","issues","reports")
                records = [dict(section="details",value={k:v for k,v in doc.items() if k not in groups})]
                for group in groups:
                    records.extend(dict(section=group,value=v) for v in doc.get(group,()))
                for i in range(begin,len(records)):
                    yield i,encode(records[i]).decode()

            return indexed_page("工单、输入、产物及可复查性",rows,cursor,order=meta)

    def finish(self,id,reviewer,reason,product,build,outputs=None,manifest=None):
        from .mobile.report_manifest import Plan
        ws = self.ws
        doc = ws.require("tool_order",id)
        if doc["mode"]!="gui" or doc["state"] not in ("PREPARED","STARTED"):
            raise Fault("仅可确认待结束的桌面工单")
        check(ws,doc)
        product,build = (clean_note(v,240,multiline=False) for v in (product,build))
        info = doc["product"]
        if doc["state"]=="STARTED" and (product!=info["name"] or info["build"] and build!=info["build"]):
            raise Fault("产品或构建与已启动工具不一致")
        attested = dict(product=product,build=build,reason=clean_note(reason,1200),
                        reviewer=clean_note(reviewer,120,multiline=False),ts=now(),
                        method="operator",external=doc["state"]=="PREPARED")
        refs = [reference(ws.node(uri),"output") for uri in outputs or ()]
        issues = []
        if manifest:
            plan = Plan(ws,manifest)
            refs.extend(_manifest_sources(ws,doc,plan,product,build))
            issues.extend(plan.issues)
        distinct = {}
        for ref in refs:
            if ref["uri"]==doc["source"]["uri"]:
                raise Fault("投递原件不能登记为输出")
            distinct[ref["uri"],ref["role"]] = ref
        refs = list(distinct.values())
        if not refs:
            issues.append("人工确认已结束，未提供输出文件")
        for ref in refs:
            verified(ws,ref)
        with ws.transaction():
            check(ws,doc,physical=False)
            for ref in refs:
                verified(ws,ref,physical=False)
            transition(ws,doc,"ENDED",attestation=attested,issues=issues,partial=bool(issues))
            if refs:
                transition(ws,doc,"MANAGED",outputs=refs,manifest=manifest)
            return result("已登记人工结束说明和核对结果",header(ws,doc))
