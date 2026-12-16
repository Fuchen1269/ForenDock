"""Canonical evidence locations shared by answers, annotations, focus and host tasks."""
from .native.database import quote_name
from .protocol import Fault


def location(node, offset=None, line=None, table=None):
    where = {}
    if offset is not None:
        if offset < 0 or offset >= max(1, node["size"]):
            raise Fault("偏移超出文件")
        where["offset"] = offset
    if line is not None:
        if line < 1:
            raise Fault("行号从 1 开始")
        where["line"] = line
    if table:
        if node["kind"] != "sqlite":
            raise Fault("只有 SQLite 文件能指定表")
        quote_name(table)
        where["table"] = table
    return where or {"offset": 0}


def lineage(ws, uri):
    chain = []
    while uri:
        if len(chain) >= 32:
            raise Fault("派生链过深")
        ws.resolve(uri)
        node = ws.node(uri)
        chain.append(node)
        uri = node["source"]
    return chain


def entity_location(ws, node, entity, offset, line, required_kind=None):
    with ws.lock:
        fact = ws.db.execute(
            "SELECT json_extract(body,'$.offset'),json_extract(body,'$.line'),kind FROM entities "
            "WHERE id=? AND uri=?", (entity, node["uri"])).fetchone()
    if not fact or (required_kind and fact[2] != required_kind):
        raise Fault("实体与证据不匹配")
    if (offset is not None and offset != fact[0]) or (line is not None and line != fact[1]):
        raise Fault("定位与所选实体不符")
    return fact[0], fact[1]


def companions(ws, node, entity, receipt=None):
    """Freeze the specific inputs of an observation, not every file in its directory."""
    refs = []

    def link(role, uri):
        item = lineage(ws, uri)[0]
        if role == "派生结果" and item["source"] != node["uri"]:
            raise Fault("派生结果与所选原件不匹配")
        refs.append({"role": role, "uri": item["uri"], "sha256": item["sha256"]})

    with ws.lock:
        fact = None
        if entity:
            fact = ws.db.execute(
                """SELECT kind,json_extract(body,'$.data.mapped_uri'),json_extract(body,'$.data.derived'),
                          json_extract(body,'$.data.payload_uri')
                   FROM entities WHERE id=? AND uri=?""", (entity, node["uri"])).fetchone()
            if not fact:
                raise Fault("证据实体已更新，请重新绑定")
            if fact[0] == "ios_file" and fact[1]:
                link("iOS 映射文件", fact[1])
            if fact[0] == "recycle_bin_entry" and fact[3]:
                link("回收站载荷", fact[3])
            if fact[0] in ("http_file", "repair", "abx", "arkdata", "document", "vector_store", "disk_entry",
                           "prefetch_entry", "recycle_bin_entry", "shortcut") and fact[2]:
                link("派生结果", fact[2])
        vehicle = fact and fact[0] in ("can_summary", "can_review", "can_frame", "edr")
        if vehicle or node["source"]:
            log = node["uri"] if vehicle else node["source"]
            summary = ws.db.execute(
                """SELECT json_extract(body,'$.data.matrix'),json_extract(body,'$.data.derived')
                   FROM entities WHERE kind='can_summary' AND uri=?""", (log,)).fetchone()
            if vehicle and not summary:
                raise Fault("缺少对应车辆信号矩阵，请重新解析")
            if summary and (vehicle or summary[1] == node["uri"]):
                link("DBC 信号矩阵", summary[0])
        if receipt and receipt.get("level")=="REVIEW_MATCH":
            batch=receipt["media"]
            for prop,role in (("source","识读原始输出"),("output_uri","识读定位明细")):
                if not any(part["uri"]==batch[prop] for part in refs):
                    link(role,batch[prop])
    return refs


def reference(ws, uri, *, qid=None, entity=None, offset=None, line=None, table=None):
    """Construct a durable, case-bound pointer without copying evidence contents."""
    fields = {}
    if qid is not None:
        fields["qid"] = ws.require("question", qid)["qid"]
    if not uri:
        if any(v is not None for v in (entity, offset, line, table)):
            raise Fault("指定证据位置时必须附上本案文件")
        return fields
    node = lineage(ws, uri)[0]
    fields.update(uri=node["uri"], sha256=node["sha256"])
    if entity:
        offset, line = entity_location(ws, node, entity, offset, line)
        fields["entity"] = entity
    if any(v is not None for v in (offset, line, table)):
        fields["location"] = location(node, offset, line, table)
    return fields
