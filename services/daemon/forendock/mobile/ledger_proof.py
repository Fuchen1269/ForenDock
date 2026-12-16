"""Source-bound, reproducible settlement calculations. Hand-entered projections stay separate."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing

from ..evidence import lineage
from ..protocol import BUDGET, Fault, encode, result
from ..sqlite_view import view
from ..workspace import digest, now, reader
from .stream_json import Records, read_json
from .history import _catalog, records
from .ledger import _CONFIRMED, _UNITS, _VOUCHERS, _digest, _display, _entry, _identify
from .paging import indexed_page
from .store import CURRENT

POLICY = dict(version="settlement-1", perspective="payer", identity=["channel", "account", "tx_id"],
              confirmed=list(_CONFIRMED), vouchers=list(_VOUCHERS), duplicate="first identical statement",
              conflict="defer all", reversal="only if not already reflected",
              formulas={"agreed":"agreement", "paid":"payment", "refund":"refund", "reversal":"reversal",
                        "net_paid":"payment - refund - reversal",
                        "outstanding":"agreement - payment + refund + reversal"})
REQUIRED = {"agreed":{"agreement"}, "paid":{"payment"}, "refund":{"refund"}, "reversal":{"reversal"},
            "net_paid":{"payment"}, "outstanding":{"agreement","payment"}}
KEYS = ("kind", "project", "currency", "amount", "unit", "channel", "account", "tx_id", "status", "direction",
        "source_kind", "source", "tx_id_reliable", "already_reflected_in_net", "agreement_id", "counterparty")
EXCLUDED = {"out_of_scope", "already_reflected_in_net", "duplicate_transaction", "duplicate_voucher",
            "failed", "duplicate_agreement"}


def _pin(ws, uri):
    links = []
    for node in lineage(ws, uri):
        if digest(ws.resolve(node["uri"])) != node["sha256"]:
            raise Fault("资金来源摘要已变化")
        ws.resolve(node["uri"])
        links.append({k:node[k] for k in ("uri","sha256","stamp","relative")})
    return links


def _raw_rows(ws, ref):
    """A single selected report need not have a vendor filename or directory layout."""
    uri = ref["uri"]
    try:
        with reader(ws.resolve(uri)) as source, read_json(source,lambda:None) as doc:
            ref.update(encoding=doc["encoding"],format=doc["format"],revision=ws.get("mobile_generation",uri,0))
            total = 0
            for entry in doc["records"]:
                raw = entry.get("value")
                loc = {k:v for k,v in entry.items() if k not in ("value", "positions")}
                arrays = [k for k,v in raw.items() if isinstance(v,Records)] if isinstance(raw,dict) else []
                if arrays:
                    if "kind" in raw or "chats" in raw:
                        raise Fault("账本与其他层嵌套，请先明确账目所在范围")
                    for name in arrays:
                        for pos,(row,where,_) in enumerate(raw[name].located()):
                            yield uri,dict(where,json_pointer=f"/{name}/{pos}"),row
                            total += 1
                else:
                    if isinstance(raw,dict) and "chats" in raw:
                        raise Fault("会话容器须先转为带有明确账目类型的记录")
                    yield uri,loc,raw
                    total += 1
            if doc.get("issue"):
                yield uri,doc["issue"],None
            elif total == 0:
                yield uri,dict(reason="missing_rows"),None
    except Fault:
        raise
    except (ValueError,UnicodeError,RecursionError) as exc:
        raise Fault("账本格式无法确认，请选取已登记的静态报告或指定 SQLite 表") from exc


def _inputs(ws, spec, refs, problems):
    for uri in spec["uris"]:
        node = ws.node(uri)
        ref = dict(uri=uri, lineage=_pin(ws, uri))
        refs.append(ref)
        table = spec.get("table")
        if table:
            ref["revision"] = ws.get("mobile_revision",uri,0)
            with view(ws, node) as (group, info), group.connection() as db:
                ref["snapshot"] = info
                catalog, complete = _catalog(db)
                if table not in catalog:
                    raise Fault("当前快照未找到指定的普通表" if complete else "表清单未完全读取，无法确认所选表")
                rows = records(db, table, catalog[table], info["commit_index"])
                while True:
                    try:
                        item = next(rows)
                    except StopIteration as stop:
                        if stop.value:
                            problems.append(dict(uri=uri, reason=stop.value))
                        break
                    loc = dict(table=table, line=item.line, rowid=item.rowid, key=item.key, commit=info["commit_index"])
                    yield uri, loc, item.values
        else:
            run = ws.db.execute(f"""SELECT r.run_id,r.inputs_sha256,r.parser_version,r.summary,r.body
                FROM mobile_runs r JOIN nodes n ON n.uri=r.source_uri WHERE r.source_uri=? AND {CURRENT}""",
                                (uri,)).fetchone()
            if not run:
                for origin,locator,raw in _raw_rows(ws,ref):
                    yield origin,dict(locator=locator),raw
                if _pin(ws,uri)!=ref["lineage"]:
                    raise Fault("核算期间来源已改变")
                continue
            ref.update(run_id=run[0], inputs_sha256=run[1], parser_version=run[2],
                       inputs=json.loads(run[4])["inputs"], revision=ws.get("mobile_revision",uri,0))
            summary = json.loads(run[3])
            if any(summary.get(k) for k in ("partial","truncated","snapshot_error","unverified_frames")):
                problems.append(dict(uri=uri, reason="incomplete_run", summary=summary))
            start = 0
            if any(summary.get("queues",{}).get(k) for k in ("unknown","unknowns","unsupported","failed")):
                problems.append(dict(uri=uri, reason="unresolved_inputs", queues=summary["queues"]))
            for obs_id, body in ws.db.execute("""SELECT obs_id,body FROM mobile_observations
                    WHERE run_id=? ORDER BY ordinal""", (run[0],)):
                item = json.loads(body)
                loc = dict(run_id=run[0], obs_id=obs_id, locator=item.get("locator"))
                if item.get("tier") or item.get("version_tag","current") != "current":
                    loc.update(historical=True, tier=item.get("tier"), version=item.get("version_tag"))
                yield uri, loc, item.get("raw_fields")
                start += 1
            if not start:
                problems.append(dict(uri=uri, reason="missing_rows"))
        if _pin(ws, uri) != ref["lineage"]:
            raise Fault("核算期间来源已改变")


def _decision(seq, raw, spec):
    project, account = spec.get("project"), spec.get("account")
    if not isinstance(raw, dict):
        return {"exclusion_reason":"missing_raw_fields"}, None
    keys = {k:spec["mapping"].get(k,k) for k in KEYS}
    data = {name:raw[key] for name,key in keys.items() if key in raw}
    if spec.get("table"):
        # SQLite stores boolean flags as integers. Only interpret 0 and 1, and keep the original row.
        for flag in ("tx_id_reliable", "already_reflected_in_net"):
            if type(data.get(flag)) is int and data[flag] in (0,1):
                data[flag] = bool(data[flag])
        data = {k:v for k,v in data.items() if v is not None}
    kind = data.get("kind")
    decision = {"mapped":data, "kind":kind}
    filters = [("currency",spec["currency"]), ("project",project)]
    if kind != "agreement":
        filters.append(("account",account))
    for key, expected in filters:
        if expected is None:
            continue
        if type(data.get(key)) not in (int,str) or not str(data[key]).strip():
            return dict(decision,exclusion_reason="missing_"+key), None
        if str(data[key]) != expected:
            return dict(decision,exclusion_reason="out_of_scope"), None
    if "unit" not in data and (kind != "voucher" or "amount" in data):
        return dict(decision,exclusion_reason="missing_unit"), None
    try:
        item = _entry(seq,data)
    except Fault as exc:
        return dict(decision,exclusion_reason="invalid_input",detail=str(exc)), None
    decision["amount_cents"] = str(item["amount_cents"]) if item["amount_cents"] is not None else None
    transactions = defaultdict(lambda:([], []))
    _identify(item,transactions)
    if error := item["exclusion_reason"]:
        if error == "unconfirmed_status" and data.get("status") in ("failed","cancelled","rejected","void"):
            error = "failed"
        return dict(decision,exclusion_reason=error), None
    if kind == "agreement":
        # The agreement itself can be documented in a conversation. It is never an outgoing transfer.
        ident = data.get("agreement_id")
        if ident is not None and (type(ident) not in (int,str) or not str(ident).strip()):
            return dict(decision,exclusion_reason="unreliable_agreement"), None
        return dict(decision,role="agreement"), ["agreement",ident]
    ident, (_, vouchers) = next(iter(transactions.items()))
    if not vouchers:
        if data.get("direction") is None:
            return dict(decision,exclusion_reason="missing_direction"), None
        if data.get("source_kind") not in ("statement","bank_statement","payment_record","transaction"):
            return dict(decision,exclusion_reason="unverified_source_kind"), None
    return dict(decision,role="voucher" if vouchers else "statement"), ["transaction",*ident]


def _stage(ws, spec, db, refs, problems):
    db.executescript("""CREATE TABLE inputs(seq INTEGER PRIMARY KEY, ident TEXT, body TEXT);
        CREATE TABLE facts(ident TEXT PRIMARY KEY, first_seq INTEGER, fact TEXT, conflicted INTEGER);
        CREATE TABLE receipts(seq INTEGER PRIMARY KEY, section TEXT, body TEXT);""")
    inputs = hashlib.sha256()
    projects = set()
    for seq, (uri, loc, raw) in enumerate(_inputs(ws,spec,refs,problems)):
        row = dict(index=seq, uri=uri, location=loc, raw=raw)
        inputs.update(encode(row)+b"\n")
        if loc.get("historical"):
            decision, identity = {"exclusion_reason":"out_of_scope"},None
        else:
            decision, identity = _decision(seq,raw,spec)
        row.update(decision)
        ident = _digest(identity) if identity else None
        if identity:
            if len(projects) < 2:
                projects.add(decision["mapped"].get("project"))
            if decision["role"] != "voucher":
                mapped = decision["mapped"]
                fact = encode([row["kind"],row["amount_cents"],mapped.get("already_reflected_in_net",False),
                               mapped.get("project"),mapped.get("counterparty")]).decode()
                db.execute("""INSERT INTO facts VALUES(?,?,?,0) ON CONFLICT(ident) DO UPDATE SET
                    conflicted=conflicted OR fact<>excluded.fact OR ?""",
                           (ident,seq,fact,int(identity==["agreement",None])))
        db.execute("INSERT INTO inputs VALUES(?,?,?)",(seq,ident,encode(row).decode()))
    if len(projects)>1:
        problems.append(dict(reason="mixed_projects"))
    return inputs.hexdigest(),spec.get("project") or (next(iter(projects)) if len(projects)==1 else None)


def _settle(db, field, unit, problems):
    amounts, counts, seen = Counter(), Counter(), set()
    decisions = hashlib.sha256()
    for seq, text, first, fact, conflict in db.execute("""SELECT i.seq,i.body,f.first_seq,f.fact,f.conflicted
            FROM inputs i LEFT JOIN facts f ON i.ident=f.ident ORDER BY i.seq"""):
        row = json.loads(text)
        reason = row.get("exclusion_reason")
        if not reason:
            if conflict:
                reason = "conflicting_agreement" if row["role"]=="agreement" else "conflicting_transaction"
            elif first is None:
                reason = "missing_statement"
            elif row["role"] == "voucher":
                row["attached_to"] = first
                reason = "duplicate_voucher" if row["amount_cents"] in (None,json.loads(fact)[1]) else "conflicting_voucher"
            elif seq != first:
                row["attached_to"] = first
                reason = "duplicate_agreement" if row["role"]=="agreement" else "duplicate_transaction"
            elif row["kind"]=="reversal" and row["mapped"].get("already_reflected_in_net",False):
                reason = "already_reflected_in_net"
        if reason is None:
            amounts[row["kind"]] += int(row["amount_cents"])
            seen.add(row["kind"])
        section = "included" if not reason else "excluded" if reason in EXCLUDED else "pending_review"
        counts[section] += 1
        row.update(included=not reason, exclusion_reason=reason, section=section)
        encoded = encode(row)
        decisions.update(encoded+b"\n")
        db.execute("INSERT INTO receipts VALUES(?,?,?)", (seq,section,encoded.decode()))
    if missing := REQUIRED[field]-seen:
        problems.append(dict(reason="missing_evidence", kinds=sorted(missing)))
    if counts["pending_review"]:
        problems.append(dict(reason="unresolved_rows",count=counts["pending_review"]))
    net = amounts["payment"]-amounts["refund"]-amounts["reversal"]
    if net < 0 and field in ("net_paid","outstanding"):
        problems.append(dict(reason="refund_exceeds_payment"))
    values = dict(agreed=amounts["agreement"], paid=amounts["payment"], refund=amounts["refund"],
                  reversal=amounts["reversal"], net_paid=net, outstanding=amounts["agreement"]-net)
    value = values[field]
    return dict(counts={k:counts[k] for k in ("included","excluded","pending_review")},
                totals_cents={k:str(v) for k,v in values.items()}, decision_digest=decisions.hexdigest(),
                status="pending_evidence" if problems else "computed", issues=problems,
                cents=None if problems else str(value), amount=None if problems else _display(value,unit))


def calculate(ws, spec, db):
    refs, problems = [], []
    inputs, project = _stage(ws,spec,db,refs,problems)
    result = _settle(db,spec["field"],spec["unit"],problems)
    result.update(input_digest=inputs,project=project,**{k:spec.get(k) for k in ("field","currency","unit","account","table")})
    uri = spec["uris"][0]
    return dict(method="ledger",uri=uri,sha256=ws.node(uri)["sha256"],args=spec,
                policy=POLICY,refs=refs,result=result)


def replay(ws, proof):
    with ws.lock, closing(sqlite3.connect("")) as db:
        current = calculate(ws,proof["args"],db)
        if _digest(current) != proof["id"] or current != {k:v for k,v in proof.items() if k not in ("id","ts")}:
            raise Fault("账目、来源版本或核算规则发生变化，请重新核对")
        receipts = ws.db.execute("SELECT seq,section,body FROM ledger_rows WHERE proof=? ORDER BY seq",(proof["id"],))
        rows = db.execute("SELECT seq,section,body FROM receipts ORDER BY seq")
        for entry in rows:
            if tuple(next(receipts,())) != entry:
                raise Fault("逐笔核算回执与来源不一致")
        if next(receipts,None):
            raise Fault("逐笔核算回执包含额外记录")


class LedgerProof:
    def __init__(self,ws,store):
        self.ws, self.store = ws, store
        with ws.transaction():
            ws.db.execute("""CREATE TABLE IF NOT EXISTS ledger_rows(
                proof TEXT, seq INTEGER, section TEXT, body TEXT, PRIMARY KEY(proof,seq)) WITHOUT ROWID""")

    def certify(self,uris,field,currency,unit,reason,project=None,account=None,table=None,mapping=None,expected_version=None):
        if not uris or field not in REQUIRED or unit not in _UNITS:
            raise Fault("请选取已登记来源、核算题型和输出单位")
        if any(v is not None and not v.strip() for v in (currency,reason,project,account,table)):
            raise Fault("币种、理由和指定的范围不能为空")
        mapping = mapping or {}
        if (set(mapping)-set(KEYS) or any(not isinstance(v,str) or not v for v in mapping.values())
                or len({mapping.get(k,k) for k in KEYS})!=len(KEYS)):
            raise Fault("请用不同的来源列名映射账目字段")
        with self.store.read(), closing(sqlite3.connect("")) as db:
            if expected_version is not None and expected_version!=self.store.version():
                raise Fault("移动来源版本已更新")
            uris = [self.ws.node(uri)["uri"] for uri in uris]
            if len(set(uris))!=len(uris):
                raise Fault("不能重复选取同一份账本")
            spec = dict(uris=uris,field=field,currency=currency,unit=unit,reason=reason,project=project,
                        account=account,table=table,mapping=mapping)
            doc = calculate(self.ws,spec,db)
            ident = _digest(doc)
            values = doc["result"]
            data = {k:v for k,v in values.items() if k not in ("issues","totals_cents")}
            data.update(proof=ident,uri=doc["uri"],issues=len(values["issues"]),version=POLICY["version"])
            if len(encode(data))>BUDGET:
                data = {k:data[k] for k in ("proof","status","amount","field","cents","issues","counts","version")}
                data["paged_metadata"]=True
            with self.ws.transaction():
                if not self.ws.get("calculation",ident):
                    self.ws.db.executemany("INSERT INTO ledger_rows VALUES(?,?,?,?)",
                                          db.execute("SELECT ?,seq,section,body FROM receipts",(ident,)))
                    self.ws.put("calculation",ident,dict(doc,id=ident,ts=now()))
            return result("资金凭证已复算" if not values["issues"] else "资金证据待复核",data)

    def inspect(self,proof,section="rows",cursor=0):
        with self.ws.lock:
            doc = self.ws.require("calculation",proof)
            if doc["method"] != "ledger" or section not in ("rows","included","excluded","pending_review","receipt"):
                raise Fault("请选择账本凭证和有效的核算分区")

            def rows(begin):
                if section=="receipt":
                    if not begin:
                        yield 0,encode(doc).decode()
                    return
                yield from self.ws.db.execute("""SELECT seq,body FROM ledger_rows WHERE proof=? AND seq>=?
                    AND (?='rows' OR section=?) ORDER BY seq LIMIT 51""", (proof,begin,section,section))

            return indexed_page("资金核算原始回执",rows,cursor,proof=proof,status=doc["result"]["status"])
