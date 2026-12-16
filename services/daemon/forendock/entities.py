"""Bounded searchable facts backed by the per-case index. Large details stay in the manifest."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

from .evidence import lineage
from .protocol import SPEC, Fault, encode, page, result
from .reports import preview
from .timeline import Timeline
from .text_evidence import insert_blocks
from .workspace import now

TRACKS = tuple(SPEC["tracks"])
MAX_FACTS = 8192
# An old index may remain on disk for audit while the replacement is pending.
CURRENT_ENTITY = """NOT EXISTS (SELECT 1 FROM docs a WHERE a.topic='analysis' AND a.id=n.uri
                    AND json_extract(a.body,'$.stale_reason') IS NOT NULL)"""


class AnalysisContext:
    def __init__(self, ws, node, files, check):
        self.ws, self.node, self.files, self.check = ws, node, files, check
        self.path = ws.resolve(node["uri"])
        self.facts, self.flags, self.members = [], [], []
        self.on_publish = []
        self.generation = ws.get("mobile_generation", node["uri"], 0)

    def read(self, limit):
        from .workspace import reader
        with reader(self.path) as f:
            return f.read(limit)

    def add(self, track, kind, data, *, offset=0, line=None):
        self.check()
        if track not in TRACKS or not isinstance(data, dict):
            raise ValueError("invalid entity")
        # The engine can always record the terminal warning when a parser hits its budget.
        if len(self.facts) >= MAX_FACTS + int(kind == "warning"):
            raise Fault("单文件结果数量超出限制")
        fact = {"track": track, "type": kind, "data": data, "offset": offset}
        if line is not None:
            fact["line"] = line
        self.facts.append(fact)

    def flag(self, reason):
        self.flags.append(reason)
        self.add("computer", "review", {"reason": reason})


def compact(data):
    if len(encode(data)) <= 2150:
        return data
    out = {}
    for k, value in data.items():
        if len(encode(value)) > 700:
            if isinstance(value, list):
                # Never replace an analyzer's total with its shorter sample length.
                if k + "_count" not in data and len(encode(out)) < 1950:
                    out[k + "_count"] = len(value)
                value = value[:2]
            if isinstance(value, str) and k == "text":
                value = value[:100]
            if len(encode(value)) > 700:
                continue
        if len(encode({**out, k: value})) <= 2100:
            out[k] = value
    return {**out, "partial": True, "detail_paged": True}


def _boundary(previous, body, term):
    if not previous or len(term) < 2:
        return 0
    needle = term.casefold()
    left = json.loads(previous)["data"]["text"][-len(needle):].casefold()
    right = json.loads(body)["data"]["text"][:len(needle)].casefold()
    start = (left + right).find(needle, max(0, len(left)-len(needle)+1))
    return int(0 <= start < len(left))


def _contains(body, term):
    # Match literal characters, including quotes and backslashes escaped in the JSON envelope.
    needle = term.casefold()
    if needle in body.casefold():
        return 1
    if "\\" not in body:
        return 0

    def contains(item):
        if isinstance(item, dict):
            return any(needle in key.casefold() or contains(value) for key, value in item.items())
        if isinstance(item, list):
            return any(contains(value) for value in item)
        return isinstance(item, str) and needle in item.casefold()
    return int(contains(json.loads(body)))


class EntityIndex:
    def __init__(self, ws, settings):
        self.ws = ws
        self.path = ws.root / "case_manifest.json"
        self.ws.db.executescript("""
            CREATE TABLE IF NOT EXISTS entities (
                id TEXT PRIMARY KEY, uri TEXT NOT NULL, track TEXT, kind TEXT, body TEXT);
            CREATE INDEX IF NOT EXISTS entity_uri ON entities(uri);
            CREATE INDEX IF NOT EXISTS entity_track ON entities(track);
            CREATE INDEX IF NOT EXISTS entity_topology ON entities(kind,uri)
                WHERE kind='k8s_resource' OR kind='k8s_service_target';
        """)
        self.timeline = Timeline(ws, settings)
        self.ws.db.create_function("fd_match", 2, _contains, deterministic=True)
        self.ws.db.create_function("fd_boundary", 3, _boundary, deterministic=True)

    def publish(self, node, doc, *, text_index=None):
        uri = node["uri"]
        rows = []
        for i, fact in enumerate(doc["facts"]):
            id = hashlib.sha256(encode([uri, i, fact])).hexdigest()[:20]
            rows.append((id, uri, fact["track"], fact["type"], encode(fact).decode()))
        with self.ws.transaction():
            self.ws.put("search_meta", "entities", self.ws.get("search_meta", "entities", 0)+1)
            # Replacing a DBC invalidates the old timeline even if the log is unchanged.
            timeline = self.ws.db.execute(
                "SELECT json_extract(body,'$.data.derived') FROM entities WHERE uri=? AND kind='can_summary'",
                (uri,)).fetchone()
            if timeline and not any(f["type"] == "can_summary" and f["data"]["derived"] == timeline[0]
                                    for f in doc["facts"]):
                self.ws.retire(timeline[0])
            self.ws.db.execute("DELETE FROM entities WHERE uri=?", (uri,))
            self.ws.db.executemany("INSERT INTO entities VALUES(?,?,?,?,?)", rows)
            text_count = insert_blocks(self.ws.db, node, text_index)
            self.timeline.replace(uri, ((r[0], fact) for r, fact in zip(rows, doc["facts"], strict=True)))
            badges = sorted({f["type"] for f in doc["facts"] if f["type"] in
                             {"repair", "extension_mismatch", "warning", "review", "trailing_data"}})
            self.ws.put("analysis", uri, {"badges": badges, "name": node["name"], "kind": node["kind"],
                                         "uri": uri, "sha256": node["sha256"], "size": node["size"],
                                         "facts": len(rows)+text_count, "flags": doc["flags"], "revision": doc.get("revision"),
                                         "text_index": text_index[1] if text_index else doc.get("text_index"),
                                         "tracks": sorted({r[2] for r in rows})})

    def link_member(self, node, offset, child):
        """Add the result of a manual extraction to the parent inventory and its cache."""
        uri = node["uri"]
        with self.ws.transaction():
            self.ws.resolve(uri)
            self.ws.resolve(child["uri"])
            doc = self.ws.require("analysis", uri)
            facts = [json.loads(row[0]) for row in self.ws.db.execute(
                "SELECT body FROM entities WHERE uri=? ORDER BY rowid", (uri,))]
            for fact in facts:
                if fact["type"] != "disk_entry" or fact["offset"] != offset:
                    continue
                data = fact["data"]
                if data["path"] != child["relative"] or child["source"] != uri:
                    raise Fault("镜像目录项与派生成员不一致")
                if data.get("derived") == child["uri"]:
                    return
                data.pop("on_demand", None)
                data.pop("reason", None)
                data.update(derived=child["uri"], sha256=child["sha256"])
                self.publish(node, dict(doc, facts=facts))
                if doc.get("revision") and (cache := self.ws.get("cache", doc["revision"])):
                    cache["outputs"] = self.ws.outputs(uri)
                    self.ws.put("cache", doc["revision"], cache)
                return
            raise Fault("未找到对应的镜像目录项")

    def search(self, track=None, filter="", uri=None, cursor=0, kind=None):
        if track and track not in TRACKS:
            raise Fault("未知赛道")
        if uri:
            uri = self.ws.node(uri)["uri"]
        sql = f"""SELECT e.id,e.uri,e.body,n.name,n.relative FROM entities e JOIN nodes n USING(uri)
                 WHERE n.is_current=1 AND {CURRENT_ENTITY} AND (? IS NULL OR e.track=?) AND (? IS NULL OR e.uri=?) AND (? IS NULL OR e.kind=?)
                   AND (?='' OR fd_match(e.body,?) OR instr(lower(n.relative),lower(?))
                   OR (e.kind='source_text' AND fd_boundary((SELECT p.body FROM entities p
                       WHERE p.rowid=e.rowid-1 AND p.uri=e.uri AND p.kind='source_text'),e.body,?)))
                 ORDER BY e.rowid LIMIT 51 OFFSET ?"""
        def expose(row):
            fact = json.loads(row["body"])
            return dict(fact, id=row["id"], uri=row["uri"], name=row["name"][:120], relative=row["relative"][-120:],
                        data=compact(fact["data"]))

        with self.ws.lock:
            rows = self.ws.db.execute(sql, (track, track, uri, uri, kind, kind, filter, filter, filter, filter, cursor))
            summary = page(map(expose, rows), cursor)
        return result("赛道解析结果", summary, self.path if self.path.exists() else None)

    def detail(self, id, cursor=0):
        """Page a single indexed fact by Unicode character, checking the source on every page."""
        with self.ws.lock:
            row = self.ws.db.execute(
                f"""SELECT e.uri, length(e.body), substr(e.body,?,3450)
                   FROM entities e JOIN nodes n USING(uri) WHERE e.id=? AND n.is_current=1 AND {CURRENT_ENTITY}""",
                (cursor+1, id)).fetchone()
            if not row:
                raise Fault("本案索引记录已失效或不存在")
            lineage(self.ws, row[0])
            if cursor > row[1]:
                raise Fault("记录游标越界")
            text = preview(row[2])["text"]
            end = cursor+len(text)
        return result("索引记录详情", {"id": id, "text": text, "total": row[1],
                      "next": end if end < row[1] else None}, self.path if self.path.exists() else None,
                      hints=["按返回的 next 游标读取后续内容，拼接所有 text 后得到单条完整 JSON 记录。"])

    def stats(self):
        with self.ws.lock:
            counts = dict(self.ws.db.execute("SELECT track,count(*) FROM entities JOIN nodes n USING(uri) "
                                             f"WHERE is_current=1 AND {CURRENT_ENTITY} GROUP BY track"))
            files = dict(self.ws.db.execute("SELECT area,count(*) FROM nodes WHERE is_current=1 GROUP BY area"))
        return result("案件全景", {"tracks": {k: counts.get(k, 0) for k in TRACKS},
                                "files": files, "total": sum(counts.values())})

    def manifest(self, uri=None, cursor=0):
        if uri:
            return self.search(uri=uri, cursor=cursor)
        return result("全景索引", self.ws.listing("analysis", cursor), self.path if self.path.exists() else None)

    @staticmethod
    def write_manifest(db, out):
        out.write(encode({"version": 2, "generated": now()})[:-1] + b',"items":[')
        for idx, (uri, summary) in enumerate(db.execute(
                "SELECT id,body FROM docs JOIN nodes ON docs.id=nodes.uri "
                "WHERE topic='analysis' AND is_current=1 AND json_extract(body,'$.stale_reason') IS NULL ORDER BY id")):
            if idx:
                out.write(b",")
            out.write(summary.encode()[:-1] + b',"entities":[')
            for i, (body,) in enumerate(db.execute(
                    "SELECT body FROM entities WHERE uri=? ORDER BY rowid", (uri,))):
                if i:
                    out.write(b",")
                out.write(body.encode())
            out.write(b"]}")
        out.write(b"]}\n")

    def refresh(self):
        """Stream a complete, consistent snapshot via a second read-only connection."""
        import sqlite3
        from .native.containers_weblogs import reconcile_services
        reconcile_services(self.ws, CURRENT_ENTITY)
        db = sqlite3.connect((self.ws.root / "case.db").as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            db.execute("BEGIN")
            with tempfile.NamedTemporaryFile(dir=self.ws.root, delete=False) as out:
                temp = Path(out.name)
                try:
                    self.write_manifest(db, out)
                    out.flush()
                    os.fsync(out.fileno())
                    out.close()
                    os.replace(temp, self.path)
                finally:
                    temp.unlink(missing_ok=True)
        finally:
            db.close()
        self.ws.emit("INDEX_UPDATED", self.stats()["data"])
