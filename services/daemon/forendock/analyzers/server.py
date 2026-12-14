"""Service inventory, deployment relationships and document-backed vector data."""
from __future__ import annotations

import json
import re
import sqlite3
import struct
from urllib.parse import urlsplit

from ..board import SENSITIVE
from ..native.configs import port, safe_name
from ..native.database import database
from ..protocol import encode

TRACK = "server"
MODELS = ("ollama", "vllm", "dify", "fastgpt", "open-webui", "openwebui")
STORES = ("chroma", "faiss", "qdrant", "milvus")
DB_NAMES = {"dm.ini": "DM", "kingbase.conf": "KingbaseES", "postgresql.conf": "PostgreSQL",
            "my.ini": "MySQL", "my.cnf": "MySQL", "mssql.conf": "SQL Server",
            "observer.conf": "OceanBase", "oceanbase.conf": "OceanBase"}
KEYS = {"port", "port_num", "mysql_port", "rpc_port", "tcpport", "db_name", "instance_name",
        "listen_addresses", "bind-address", "data_directory", "datadir", "path",
        "max_connections", "cluster", "zone", "server_id", "character-set-server"}
SERVICE_KEYS = {"HOST", "PORT", "MODEL", "MODEL_NAME", "VECTOR_STORE", "EMBEDDING_MODEL",
                "SERVED_MODEL_NAME", "OLLAMA_HOST", "OLLAMA_MODELS", "OLLAMA_BASE_URL",
                "QDRANT_URL", "CHROMA_HOST", "CHROMA_PORT", "VLLM_ENDPOINT", "API_BASE_URL",
                "DB_HOST", "DB_PORT", "REDIS_HOST", "REDIS_PORT", "DIFY_PORT", "FASTGPT_PORT"}


def assignments(text):
    for line in text.splitlines():
        key, sep, value = line.strip().removeprefix("export ").partition("=")
        if sep and len(key) <= 80:
            yield key.strip(), value.split("#", 1)[0].strip().strip("\"'")[:320]


def db_config(name, text):
    out = {}
    for k, v in assignments(text):
        k = k.lower()
        if k in KEYS:
            val = port(v) if "port" in k else safe_name(v, r"[\w ./,\\:*+-]{1,180}")
            if val is not None:
                out[k] = val
    return {"engine": DB_NAMES[name], "properties": out}


def host_value(value):
    if "://" in value:
        url = urlsplit(value)
        if url.scheme not in {"http", "https", "grpc"} or not url.hostname:
            return None
        return {"scheme": url.scheme, "host": url.hostname, "port": url.port}
    return safe_name(value, r"[\w.:\-/]{1,180}")


def service_env(text, path):
    output = {}
    for k, v in assignments(text):
        if k in SERVICE_KEYS:
            val = port(v) if k.endswith("PORT") else host_value(v)
            if val is not None:
                output[k] = val
    services = [name for name in MODELS+STORES if name in (path+" "+json.dumps(output)).lower()]
    return {"services": services, "endpoints": output}


def compose(text):
    """Read the services/image/ports/networks subset. Never expand host environment variables."""
    entries = []
    active, block, entry = False, "", None
    for line in text.splitlines()[:10000]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        depth = len(line) - len(line.lstrip())
        value = line.strip().split("#", 1)[0].strip()
        if depth == 0:
            active = value == "services:"
            continue
        if not active:
            continue
        if depth == 2 and re.fullmatch(r"[\w.-]{1,100}:", value):
            entry = {"name": value[:-1], "ports": [], "networks": [], "depends_on": []}
            entries.append(entry)
            if len(entries) >= 100:
                break
        elif entry is not None and depth == 4:
            block, _, data = value.partition(":")
            if block == "image" and (image := safe_name(data.strip().strip("\"'"))):
                entry["image"] = image
            elif block in ("networks", "depends_on"):
                entry[block] = [item for v in data.strip().strip("[]").split(",")
                                if (item := safe_name(v.strip().strip("'\"")))][:20]
        elif entry is not None and block in ("ports", "networks", "depends_on") and value.startswith("- "):
            item = safe_name(value[2:].strip().strip("'\""))
            if item and len(entry[block]) < 20:
                entry[block].append(item)
    return entries


def document_rows(name, raw):
    if name.endswith(".jsonl"):
        entries = (json.loads(line) for line in raw.splitlines() if line.strip())
    else:
        doc = json.loads(raw)
        if isinstance(doc, dict):
            doc = doc.get("points", doc.get("documents", doc))
        if isinstance(doc, dict):
            entries = (dict(id=k, payload=v) for k, v in doc.items())
        else:
            entries = doc
    for i, item in enumerate(entries):
        if not isinstance(item, dict):
            continue
        fields = item.get("payload", item)
        if isinstance(fields, str):
            yield str(item.get("id", i)), fields
        if not isinstance(fields, dict):
            continue
        for k in ("page_content", "text", "document", "content"):
            if isinstance(fields.get(k), str):
                yield str(item.get("id", i)), fields[k]
                break


def documents(ctx, engine, rows):
    """Keep long original document text on the data plane, only a short preview in the index."""
    data, length, excluded = [], 0, 0
    for ident, text in rows:
        if not isinstance(text, str) or SENSITIVE.search(text):
            excluded += 1
            continue
        length += len(text.encode())
        if length > 4*1024**2 or len(data) >= 512:
            break
        data.append({"id": str(ident)[:128], "text": text})
    if not data:
        ctx.add(TRACK, "vector_store", {"engine": engine, "documents": 0, "excluded": excluded})
        return

    def write(out):
        for record in data:
            out.write(encode(record) + b"\n")
    item = ctx.ws.derive(ctx.node["uri"], f"{engine.lower()}-documents.jsonl", write, "jsonl")
    ctx.add(TRACK, "vector_store", {"engine": engine, "documents": len(data),
                                    "derived": item["uri"], "excluded": excluded,
                                    "partial": len(data) >= 512 or length > 4*1024**2})
    for i, entry in enumerate(data, 1):
        ctx.add(TRACK, "document", {"engine": engine, "id": entry["id"], "text": entry["text"][:400],
                                    "derived": item["uri"], "derived_line": i}, line=i)


def sqlite_analysis(ctx, name):
    with database(ctx.path) as (db, tables, _):
        if "embedding_metadata" in tables and "chroma" in name:
            rows = db.execute("SELECT id,string_value FROM embedding_metadata "
                              "WHERE key='chroma:document' AND string_value IS NOT NULL ORDER BY id LIMIT 513")
            documents(ctx, "ChromaDB", rows)
        elif "documents" in tables and "docstore" in name:
            documents(ctx, "FAISS", db.execute("SELECT id, page_content FROM documents LIMIT 513"))
        if name == "default.db" and "sites" in tables:
            for line, (id, domain, path) in enumerate(
                    db.execute("SELECT id,name,path FROM sites ORDER BY id LIMIT 200"), 1):
                ctx.add(TRACK, "panel_site", {"id": id, "domain": safe_name(domain),
                                             "root": safe_name(path)}, line=line)
        if "transfers" in tables:
            summary = {"table": "transfers", "rows": db.execute("SELECT count(*) FROM transfers").fetchone()[0]}
            try:
                # An absent optional column must not turn an otherwise valid inventory into an error.
                first, last = db.execute(
                    "SELECT min(booked_utc),max(booked_utc) FROM transfers WHERE typeof(booked_utc)='integer'"
                ).fetchone()
            except sqlite3.OperationalError as exc:
                if "no such column" not in str(exc):
                    raise
            else:
                if first is not None:
                    summary.update(first_booked=first, last_booked=last)
            ctx.add(TRACK, "ledger", summary)


def analyze(ctx):
    name = ctx.node["name"].lower()
    rel = ctx.node["relative"].lower()
    if ctx.node["kind"] == "sqlite":
        sqlite_analysis(ctx, name)
        return
    text = ctx.head.decode("utf8", "replace")
    if name in DB_NAMES:
        ctx.add(TRACK, "rdbms", db_config(name, text))
    if name == ".env" or name.endswith(".env"):
        ctx.add(TRACK, "llm_service", service_env(text, rel))
    if name in ("compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml"):
        for item in compose(ctx.read(2**20).decode("utf8", "replace")):
            ctx.add(TRACK, "compose_service", item)
    if name in ("prompt.txt", "system_prompt.txt", "prompt.md") and not SENSITIVE.search(text):
        ctx.add(TRACK, "prompt", {"text": text[:600], "partial": ctx.node["size"] > len(text[:600].encode())})
    if name.endswith((".service", ".timer")):
        directives = dict(assignments(text))
        executable = directives.get("ExecStart", "").split()
        ctx.add(TRACK, "startup", {"unit": name, "executable": safe_name(executable[0]) if executable else None,
                                   "restart": safe_name(directives.get("Restart")),
                                   "wanted_by": safe_name(directives.get("WantedBy"))})
    if name.endswith(".sql"):
        dialect = ("PostgreSQL" if "PostgreSQL" in text else "MySQL" if "MySQL" in text else
                   "SQL Server" if "SET ANSI_NULLS" in text else "SQL")
        names = re.findall(r'(?i)\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?["\x60\[]?([\w.]+)', text)
        ctx.add(TRACK, "sql_dump", {"engine": dialect, "tables": names[:50],
                                    "insert_statements": len(re.findall(r"(?i)\binsert\s+into\b", text))})
    if name.endswith(".faiss") and len(ctx.head) >= 16:
        fmt, dims, count = struct.unpack_from("<4siq", ctx.head)
        if dims > 0 and count >= 0:
            ctx.add(TRACK, "vector_index", {"engine": "FAISS", "type": fmt.decode("ascii", "replace"),
                                            "dimensions": dims, "vectors": count,
                                            "note": "原文须来自文档映射，不能从嵌入向量推回"})
    if name in ("docstore.json", "docstore.jsonl", "payload.jsonl", "points.json", "documents.jsonl"):
        engine = next((k.upper() for k in STORES if k in rel), "JSON")
        if ctx.node["size"] <= 4*1024**2:
            documents(ctx, engine, document_rows(name, ctx.read(4*1024**2)))
        else:
            ctx.add(TRACK, "vector_store", {"engine": engine, "partial": True, "reason": "超过自动采样预算"})
    if name.endswith(".conf") and ("nginx" in rel or "vhost" in rel):
        for match in list(re.finditer(r"(?si)location\s+(/[^\s{]{0,120})\s*\{([^{}]{1,4096})\}", text))[:30]:
            if proxy := re.search(r"proxy_pass\s+([^;\s]{1,220})", match[2]):
                ctx.add(TRACK, "proxy", {"route": match[1], "upstream": host_value(proxy[1])},
                        line=text.count("\n", 0, match.start())+1)
