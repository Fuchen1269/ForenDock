"""Bounded searchable facts backed by the per-case index. Large details stay in the manifest."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

from .protocol import SPEC, Fault, encode, page, result
from .workspace import now

TRACKS = tuple(SPEC["tracks"])


class AnalysisContext:
    def __init__(self, ws, node, files, check):
        self.ws, self.node, self.files, self.check = ws, node, files, check
        self.path = ws.resolve(node["uri"])
        self.facts, self.flags = [], []

    def read(self, limit):
        from .workspace import reader
        with reader(self.path) as f:
            return f.read(limit)

    def add(self, track, kind, data, *, offset=0, line=None):
        self.check()
        if track not in TRACKS or not isinstance(data, dict):
            raise ValueError("invalid entity")
        if len(self.facts) >= 8192:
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
    out = {"partial": True}
    for k, value in data.items():
        if len(encode(value)) > 700:
            if isinstance(value, list):
                out[k + "_count"] = len(value)
                value = value[:2]
            if len(encode(value)) > 700:
                continue
        if len(encode({**out, k: value})) <= 2100:
            out[k] = value
    return out


class EntityIndex:
    def __init__(self, ws):
        self.ws = ws
        self.path = ws.root / "case_manifest.json"
        self.ws.db.executescript("""
            CREATE TABLE IF NOT EXISTS entities (
                id TEXT PRIMARY KEY, uri TEXT NOT NULL, track TEXT, kind TEXT, body TEXT);
            CREATE INDEX IF NOT EXISTS entity_uri ON entities(uri);
            CREATE INDEX IF NOT EXISTS entity_track ON entities(track);
        """)

    def publish(self, node, doc):
        uri = node["uri"]
        rows = []
        for i, fact in enumerate(doc["facts"]):
            id = hashlib.sha256(encode([uri, fact["track"], fact["type"], i])).hexdigest()[:20]
            rows.append((id, uri, fact["track"], fact["type"], encode(fact).decode()))
        with self.ws.transaction():
            self.ws.db.execute("DELETE FROM entities WHERE uri=?", (uri,))
            self.ws.db.executemany("INSERT INTO entities VALUES(?,?,?,?,?)", rows)
            badges = sorted({f["type"] for f in doc["facts"] if f["type"] in
                             {"repair", "extension_mismatch", "warning", "review", "trailing_data"}})
            self.ws.put("analysis", uri, {"badges": badges, "name": node["name"], "kind": node["kind"],
                                         "uri": uri, "sha256": node["sha256"], "size": node["size"],
                                         "facts": len(rows), "flags": doc["flags"],
                                         "tracks": sorted({r[2] for r in rows})})

    def search(self, track=None, filter="", uri=None, cursor=0, kind=None):
        if track and track not in TRACKS:
            raise Fault("未知赛道")
        if uri:
            uri = self.ws.node(uri)["uri"]
        sql = """SELECT e.id,e.uri,e.body,n.name FROM entities e JOIN nodes n USING(uri)
                 WHERE (? IS NULL OR e.track=?) AND (? IS NULL OR e.uri=?) AND (? IS NULL OR e.kind=?)
                   AND (?='' OR instr(lower(e.body),lower(?)) OR instr(lower(n.name),lower(?)))
                 ORDER BY e.rowid LIMIT 51 OFFSET ?"""
        with self.ws.lock:
            rows = self.ws.db.execute(sql, (track, track, uri, uri, kind, kind, filter, filter, filter, cursor)).fetchall()

        def expose(row):
            fact = json.loads(row["body"])
            return dict(fact, id=row["id"], uri=row["uri"], name=row["name"][:120],
                        data=compact(fact["data"]))

        return result("赛道解析结果", page((expose(row) for row in rows), cursor),
                      self.path if self.path.exists() else None)

    def stats(self):
        with self.ws.lock:
            counts = dict(self.ws.db.execute("SELECT track,count(*) FROM entities GROUP BY track"))
            files = dict(self.ws.db.execute("SELECT area,count(*) FROM nodes GROUP BY area"))
        return result("案件全景", {"tracks": {k: counts.get(k, 0) for k in TRACKS},
                                "files": files, "total": sum(counts.values())})

    def manifest(self, uri=None, cursor=0):
        if uri:
            return self.search(uri=uri, cursor=cursor)
        return result("全景索引", self.ws.listing("analysis", cursor), self.path if self.path.exists() else None)

    def refresh(self):
        """Stream a complete, consistent snapshot via a second read-only connection."""
        import sqlite3
        db = sqlite3.connect((self.ws.root / "case.db").as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            db.execute("BEGIN")
            with tempfile.NamedTemporaryFile(dir=self.ws.root, delete=False) as out:
                temp = Path(out.name)
                try:
                    out.write(encode({"version": 2, "generated": now()})[:-1] + b',"items":[')
                    for idx, (uri, summary) in enumerate(db.execute(
                            "SELECT id,body FROM docs WHERE topic='analysis' ORDER BY id")):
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
                    out.flush()
                    os.fsync(out.fileno())
                    out.close()
                    os.replace(temp, self.path)
                finally:
                    temp.unlink(missing_ok=True)
        finally:
            db.close()
        self.ws.emit("INDEX_UPDATED", self.stats()["data"])
