"""Replayable, typed evidence references. Match a source value without asserting its truth."""
from __future__ import annotations

import hashlib
import json
from pathlib import PurePosixPath

from .gate import beijing
from .mobile.store import CURRENT
from .protocol import Fault, encode
from .sqlite_view import record
from .text_evidence import line_range
from .workspace import digest

LABELS = {"REVIEW_MATCH": "与指定版本的媒体人工复核文字相符", "FORMAT_ONLY": "仅格式校验", "LOCATION_ONLY": "已核对位置，内容由人工判断",
          "SOURCE_MATCH": "与所引来源字段逐值相符", "CALCULATED": "确定性复算相符"}
KINDS = {"media": {"id", "version"}, "line": set(), "cell": {"column"}, "entity": {"path"},
         "mobile": {"run_id", "obs_id", "path"}}


def identity(value):
    return hashlib.sha256(encode(value)).hexdigest()


def descend(root, path):
    if not isinstance(path, list) or not path or len(path) > 64:
        raise Fault("证据路径应为非空键名或序号数组")
    for key in path:
        if isinstance(root, dict) and isinstance(key, str) and key in root:
            root = root[key]
        elif isinstance(root, list) and type(key) is int and 0 <= key < len(root):
            root = root[key]
        else:
            raise Fault("引用的字段或数组位置不存在")
    return root


def _convert(raw, conversion):
    if conversion == "hex" and isinstance(raw, dict):
        for key in ("hex", "text_hex"):
            if isinstance(raw.get(key), str):
                return raw[key]
    if conversion == "verbatim" and type(raw) in (str, int, bool):
        return raw if isinstance(raw, str) else encode(raw).decode()
    if conversion == "beijing" and type(raw) in (str, int):
        return beijing(str(raw))
    if conversion == "basename" and isinstance(raw, str):
        return PurePosixPath(raw.replace("\\", "/")).name
    raise Fault("证据字段类型与指定转换不兼容")


def _mobile(ws, node, spec):
    run, obs = spec["run_id"], spec["obs_id"]
    if not all(isinstance(name, str) and name for name in (run, obs)):
        raise Fault("需提供明确的移动运行与观察编号")
    result = ws.db.execute(f"""SELECT o.body,r.parser_version,r.inputs_sha256,r.body FROM mobile_observations o
        JOIN mobile_runs r USING(run_id) JOIN nodes n ON n.uri=r.source_uri
        WHERE r.run_id=? AND o.obs_id=? AND r.source_uri=? AND {CURRENT}""", (run, obs, node["uri"])).fetchone()
    if not result:
        raise Fault("找不到当前来源下的移动观察，可能已过期")
    row, meta = json.loads(result[0]), json.loads(result[3])
    if row.get("source_kind") in {"page_residual", "wal_history"} or row.get("record_status") in {"historical", "candidate"}:
        raise Fault("候选或历史证据不可作为当前字段核对")
    path = spec["path"]
    raw = descend(row, path)
    if path[0] in {"obs_id", "namespace", "locator", "source_fields", "source_kind", "record_status", "version_tag"}:
        raise Fault("运行元数据不可当作原始字段")
    loc = row.get("locator") or {}
    field = None
    for (body,) in ws.db.execute("SELECT body FROM mobile_field_values WHERE run_id=? AND obs_id=?", (run, obs)):
        candidate = json.loads(body)
        p = candidate.get("path") or []
        if p and path[:len(p)] == p or not p and candidate.get("field") == path[0]:
            field = candidate
            loc = candidate.get("locator") or loc
            if "value" in candidate and candidate["value"] != descend(row, p or path[:1]):
                raise Fault("字段投影与索引明细不一致")
            break
    lexeme = None
    record = row["locator"]
    if record.get("coordinates") in ("html_row","html_block","html_attribute"):
        from .mobile import matches
        from .mobile.report_html import verify
        from .mobile.exports import embedded
        if len(path)==1:
            loc = {**record,**row.get("source_fields",{}).get(path[0],{})}
        elif path[:2]==["fields","extra_positions"]:
            raise Fault("HTML 坐标不可当作原始取值")
        elif len(path)>=3 and path[0]=="fields" and path[1] in ("values","extra_fields"):
            loc = matches.where(row,path,matches.field_positions(ws.db,run,obs),"value")
        if loc.get("coordinates") in ("html_cell","html_text","html_attribute"):
            col = loc.get("column",loc.get("attribute"))
            if path[0]=="raw_fields" and path[1]!=col:
                raise Fault("HTML 原字段与列名不一致")
            if loc.get("nested_path"):
                text = row["raw_fields"][col]
                if descend(embedded(text),loc["nested_path"])!=raw:
                    raise Fault("HTML 内嵌值与原始列不一致")
                lexeme = verify(ws,node,record,loc,text)
            else:
                lexeme = verify(ws,node,record,loc,raw)
    if record.get("coordinates")=="xlsx_row":
        from .mobile.sheets import verify
        from .mobile import matches
        from .mobile.exports import embedded
        aspect = "display"
        if len(path)==1:
            loc = {**record, **row.get("source_fields",{}).get(path[0],{})}
        elif len(path)>=3 and path[0]=="fields" and path[1] in ("cells","extra_fields"):
            loc = matches.where(row,path,{},"value")
            if path[1]=="cells":
                if len(path)!=4 or path[3] not in ("formula","cached","raw","display","type"):
                    raise Fault("请指定原值、类型、公式、缓存或显示值")
                aspect = path[3]
        if loc.get("coordinates")=="xlsx_cell":
            column = loc.get("column_label")
            if path[0]=="raw_fields" and column!=path[1]:
                raise Fault("工作表字段与列名不一致")
            if loc.get("nested_path"):
                text = row["raw_fields"][column]
                if descend(embedded(text),loc["nested_path"])!=raw:
                    raise Fault("工作表嵌入值与原列不一致")
                lexeme = verify(ws,node,record,loc,text,column)
            else:
                lexeme = verify(ws,node,record,loc,raw,column,aspect)
    if "logical_row" in record:
        from .mobile import matches
        from .mobile.delimited import verify
        from .mobile.exports import embedded
        if path[:2]==["fields","extra_positions"]:
            raise Fault("分隔表坐标不是原始取值")
        if len(path)>=3 and path[0]=="fields" and path[1] in ("values","extra_fields"):
            positions = matches.field_positions(ws.db,run,obs)
            loc = matches.where(row,path,positions,"value")
        elif len(path)==1:
            loc = {**record, **row.get("source_fields",{}).get(path[0],{})}
        if loc.get("coordinates")=="delimited_value":
            col = loc.get("column")
            if path[0]=="raw_fields" and path[1]!=col:
                raise Fault("分隔表字段与列名不一致")
            if loc.get("nested_path"):
                text = row["raw_fields"][col]
                if descend(embedded(text), loc["nested_path"])!=raw:
                    raise Fault("分隔表嵌入值与原始列不一致")
                lexeme = verify(ws,node,record,loc,col,text)
            else:
                lexeme = verify(ws,node,record,loc,col,raw)
    if "json_pointer" in record and "byte_range" in record:
        from .mobile.json_ranges import verify
        if field and path[0]=="raw_fields" and len(path)>=2 and loc.get("coordinates")=="json_value":
            if loc.get("deferred"):
                raise Fault("尚未解释的 JSON 原始区间不可作为已复读字段")
            lexeme = verify(ws, node, record, loc, path[1], path[2:], raw)
        else:
            key = path[1] if path[0]=="fields" and len(path)==2 else path[0] if len(path)==1 else None
            direct = row.get("source_fields", {}).get(key) or {}
            if direct.get("coordinates")=="json_value":
                loc = {**record, **direct}
                lexeme = verify(ws, node, record, loc, direct["column"], [], raw)
    for ref in meta["inputs"]:
        ws.resolve(ref["uri"])
    proof = {"locator": loc, "run_id": run, "obs_id": obs, "inputs_sha256": result[2],
             "parser_version": result[1], "observation_sha256": identity(row),
             "snapshot": meta["context"].get("wal_snapshot"), "app_family": row.get("app_family")}
    if lexeme is not None:
        proof["source_lexeme"] = lexeme
    if field:
        proof.update({k: field[k] for k in ("unit", "semantics", "raw_value") if k in field})
    return raw, proof


def _attributes(ws, node, entity):
    rec = ws.db.execute("SELECT body FROM entities WHERE id=? AND uri=?", (entity, node["uri"])).fetchone()
    if not rec or ws.get("analysis", node["uri"], {}).get("stale_reason"):
        raise Fault("解析实体已失效")
    return json.loads(rec[0])


def _check_spec(spec):
    if not isinstance(spec, dict) or not isinstance(spec.get("kind"), str) or spec["kind"] not in KINDS:
        raise Fault("字段引用须指明 line、cell、entity、media 或 mobile")
    required = KINDS[spec["kind"]]
    if "commit" in spec and (spec["kind"] != "cell" or type(spec["commit"]) is not int or spec["commit"] < 0):
        raise Fault("提交编号仅用于指定单元格的非负整数版本")
    if set(spec) - {"kind", "conversion", "commit"} != required:
        raise Fault("字段引用参数与类型不匹配")
    if "column" in spec and not isinstance(spec["column"], str):
        raise Fault("请指定原始列名")


def inspect(ws, node, location, entity, spec, value, rule):
    """Return the complete supporting receipt. Only a small typed digest belongs on the control plane."""
    if spec is not None:
        _check_spec(spec)
    spec = spec or {}
    kind = spec.get("kind")
    table, line = location.get("table"), location.get("line")
    proof = {"source_uri": node["uri"], "source_sha256": node["sha256"], "relative": node["relative"],
             "location": location, "evidence": spec or None, "case": ws.root.name}
    if rule.get("kind") == "ledger":
        if spec or entity or location != {"offset":0}:
            raise Fault("多行结算凭证应直接引用核算明细，不能改绑单个位置")
        receipt = ws.require("calculation",rule["proof"])
        if (receipt["method"]!="ledger" or receipt["uri"]!=node["uri"]
                or receipt["result"]["field"]!=rule["field"] or receipt["result"]["status"]!="computed"):
            raise Fault("核算回执与题型或来源不符")
        for ref in receipt["refs"]:
            lineage = ref["lineage"]
            for item in lineage:
                ws.resolve(item["uri"])
                if ws.node(item["uri"])["stamp"]!=item["stamp"]:
                    raise Fault("账本来源已变化")
        proof.update(level="CALCULATED", calculation=receipt["id"], inputs=receipt["refs"],
                     rules=receipt["policy"], filters=receipt["args"], result=receipt["result"])
        return proof
    raw = None
    if kind == "media":
        if entity or table or line is not None or spec.get("conversion","verbatim")!="verbatim":
            raise Fault("媒体复核引用只接受对应区域或时间区间的原文")
        from .audiovisual.records import evidence
        raw, extra = evidence(ws,node,spec,location.get("offset",0))
        proof.update(extra)
    elif kind == "mobile":
        if entity:
            raise Fault("移动引用不能同时引用另一解析实体")
        raw, extra = _mobile(ws, node, spec)
        proof.update(extra)
        bound = extra.get("source_lexeme", extra["locator"])
        for key in ("table", "line", "offset"):
            if key in location and not (key == "offset" and location == {"offset": 0}):
                expected = bound.get(key, bound.get("start_line") if key == "line" else None)
                if expected != location[key]:
                    raise Fault("所选移动字段与提供的定位不一致")
        if not table and not line and bound.get("table"):
            table, line = bound["table"], bound.get("line")
        if bound.get("table") and bound.get("line"):
            if bound.get("storage_table"):
                proof["storage_table"] = bound["storage_table"]
            else:
                current, values = record(ws, node, bound["table"], bound["line"])
                proof["physical_row"] = current
                if bound.get("rowid") is not None and current["rowid"] != bound["rowid"]:
                    raise Fault("原始行标识与移动投影不一致")
                if bound.get("key") and current.get("key") and bound["key"] != current["key"]:
                    raise Fault("原始主键与移动投影不一致")
                if spec["path"][0] == "raw_fields":
                    if descend(values, spec["path"][1:]) != raw:
                        raise Fault("当前原始字段与观察值不一致")
    elif kind == "entity":
        if not entity or table:
            raise Fault("需明确绑定一个解析实体")
        fact = _attributes(ws, node, entity)
        raw = descend(fact["data"], spec["path"])
        proof.update(entity=entity, entity_sha256=identity(fact), revision=ws.get("analysis", node["uri"], {}).get("revision"))
    elif kind == "cell" or table:
        if not table or entity or kind == "line":
            raise Fault("请指定数据库表及对应列")
        commit = spec.get("commit")
        if rule.get("proof"):
            version = ws.require("calculation", rule["proof"]).get("snapshot", {}).get("commit_index")
            if commit is not None and version is not None and commit != version:
                raise Fault("核算凭证与引用提交版本不符")
            commit = version
        current, values = record(ws, node, table, line, spec.get("column"), commit=commit)
        proof["physical_row"] = current
        if kind == "cell":
            raw = values[spec["column"]]
    elif entity:
        if kind:
            raise Fault("实体与字段引用类型不一致")
        fact = _attributes(ws, node, entity)
        proof.update(entity=entity, entity_sha256=identity(fact))
    elif line is not None:
        if node["kind"] == "sqlite":
            raise Fault("数据库行号必须同时指定表名")
        span, raw = line_range(ws.resolve(node["uri"]), line)
        if "offset" in location and not span["offset"] <= location["offset"] <= span["end"]:
            raise Fault("所选偏移不属于指定行")
        proof["text_range"] = span
    elif kind:
        raise Fault("文本字段引用必须提供行号")
    if (kind or line is not None or table) and "source_lexeme" not in proof:
        # A physical JSON reread already matched the entire file hash before and after the seek.
        if digest(ws.resolve(node["uri"])) != node["sha256"]:
            raise Fault("复核证据的原件摘要已改变")
        ws.resolve(node["uri"])
    if kind:
        actual = _convert(raw, spec.get("conversion", "verbatim"))
        if actual != value:
            raise Fault("提交值与绑定的来源字段不一致")
        proof.update(raw=raw, raw_sha256=identity(raw), computed=actual, level="REVIEW_MATCH" if kind=="media" else "SOURCE_MATCH")
    elif rule.get("kind") in {"finance", "sha256", "md5", "sha1", "sha512", "crc32", "crc64"} or rule.get("packet_time"):
        proof["level"] = "CALCULATED"
    else:
        proof["level"] = "LOCATION_ONLY"
    return proof


def summary(proof):
    level = proof["level"]
    stamp = {"level": level, "label": LABELS[level], "sha256": identity(proof)}
    if level=="REVIEW_MATCH":
        stamp["media"]={"id":proof["evidence"]["id"],"version":proof["evidence"]["version"]}
    snapshot = proof.get("physical_row", {}).get("snapshot")
    if snapshot and snapshot["verified_commits"]:
        stamp["commit"] = snapshot["commit_index"]
    return stamp


def replay(ws, answer):
    """Rebuild the receipt instead of trusting an earlier accepted or verified flag."""
    saved = answer.get("verification")
    node = ws.node(answer["uri"])
    if not saved:
        # Pre-migration submissions did not validate physical line/table existence.
        inspect(ws, node, answer["location"], answer["entity"], None, answer["value"], answer["rule"])
        return
    proof = ws.require("answer_evidence", answer["id"])
    if summary(proof) != saved:
        raise Fault("证据回执与提交摘要不符")
    checked = inspect(ws, node, answer["location"], answer["entity"], proof["evidence"],
                      answer["value"], answer["rule"])
    if checked != proof:
        raise Fault("引用字段或其解析版本已改变，请复核后重新提交")
    return checked
