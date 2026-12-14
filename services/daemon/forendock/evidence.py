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
