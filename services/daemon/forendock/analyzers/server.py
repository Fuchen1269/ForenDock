"""Service inventory, deployment relationships and document-backed vector data."""
from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import struct
from urllib.parse import urlsplit

from ..board import SENSITIVE
from ..native.configs import LIMIT, SERVICE_KEYS, config_type, environment, port, safe_name
from ..native.database import database, minor_units, money
from ..protocol import Fault, encode

TRACK = "server"
MODELS = ("ollama", "vllm", "dify", "fastgpt", "open-webui", "openwebui")
STORES = ("chroma", "faiss", "qdrant", "milvus")
DB_NAMES = {"dm.ini": "DM", "kingbase.conf": "KingbaseES", "postgresql.conf": "PostgreSQL",
            "my.ini": "MySQL", "my.cnf": "MySQL", "mssql.conf": "SQL Server",
            "observer.conf": "OceanBase", "oceanbase.conf": "OceanBase"}
KEYS = {"port", "port_num", "mysql_port", "rpc_port", "tcpport", "db_name", "instance_name",
        "listen_addresses", "bind-address", "data_directory", "datadir", "path",
        "max_connections", "cluster", "zone", "server_id", "character-set-server"}


def assignments(text):
    for line in text.splitlines():
        key, sep, value = re.sub(r"^export[ \t]+", "", line.strip()).partition("=")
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
        try:
            url = urlsplit(value)
            if url.scheme not in {"http", "https", "grpc"} or not url.hostname:
                return None
            return {"scheme": url.scheme, "host": url.hostname, "port": url.port}
        except ValueError:
            return None
    return safe_name(value, r"[\w.:\-/]{1,180}")


def service_env(text, path):
    output = {}
    for k, v in assignments(text):
        if k in SERVICE_KEYS:
            val = port(v) if k.endswith("PORT") else host_value(v)
            if val is not None:
                output[k] = val
    services = [name for name in MODELS+STORES if name in (path+" "+json.dumps(output)).lower()]
    return {"services": services, "endpoints": output, **environment(text.splitlines())}


def compose(text):
    """Read a bounded Compose subset without executing YAML tags or expanding variables."""
    entries = []
    active, block, entry, dependency = False, "", None, None
    service_depth = prop_depth = item_depth = None

    def add(value, number):
        pattern = r"[\w.:-]{1,160}(?:/(?:tcp|udp))?" if block == "ports" else r"[\w.-]{1,100}"
        item = safe_name(value.strip().strip("'\""), pattern)
        if not item or len(entry[block]) >= 20:
            entry["partial"] = True
            return None
        if item not in entry[block]:
            entry[block].append(item)
            if block == "depends_on":
                entry["dependency_lines"][item] = number
        return item

    for number, line in enumerate(text.splitlines()[:10000], 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        depth = len(line) - len(line.lstrip())
        value = line.strip().split("#", 1)[0].strip()
        if depth == 0:
            active = value == "services:"
            service_depth, entry = None, None
            continue
        if not active:
            continue
        if service_depth is None:
            service_depth = depth
        if depth == service_depth:
            if len(entries) >= 100:
                entries[-1]["partial"] = True
                break
            prop_depth, entry = None, None
            if not re.fullmatch(r"[\w.-]{1,100}:", value):
                continue
            entry = {"name": value[:-1], "ports": [], "networks": [], "depends_on": [],
                     "line": number, "dependency_lines": {}, "conditions": {}}
            entries.append(entry)
            continue
        if entry is None or depth < service_depth:
            continue
        if prop_depth is None:
            prop_depth = depth
        if depth == prop_depth:
            block, sep, data = value.partition(":")
            item_depth, dependency = None, None
            if not sep:
                block = ""
                continue
            if block == "image" and (image := safe_name(data.strip().strip("\"'"))):
                entry["image"] = image
            elif block in ("networks", "depends_on", "ports") and data.strip():
                if data.strip().startswith("[") and data.strip().endswith("]"):
                    for value in data.strip()[1:-1].split(",")[:21]:
                        if value.strip():
                            add(value, number)
                else:
                    entry["partial"] = True
            continue
        if depth < prop_depth or block not in ("ports", "networks", "depends_on"):
            continue
        if item_depth is None:
            item_depth = depth
        if depth == item_depth:
            dependency = None
            if value.startswith("- "):
                add(value[2:], number)
            elif block in ("depends_on", "networks") and value.endswith(":"):
                dependency = add(value[:-1], number)
            else:
                entry["partial"] = True
        elif block == "depends_on" and dependency and value.startswith("condition:"):
            condition = value.split(":", 1)[1].strip().strip("\"'")
            if condition in ("service_started", "service_healthy", "service_completed_successfully"):
                entry["conditions"][dependency] = condition
            else:
                entry["partial"] = True
    return entries


def service_links(entries):
    """Only resolve explicit dependencies in this file. Equal port numbers prove no relationship."""
    services, duplicates = {}, set()
    for row in entries:
        name = row["name"]
        if name in services:
            duplicates.add(name)
        services[name] = row

    def cyclic(source, target):
        pending, seen = [target], set()
        while pending:
            name = pending.pop()
            if name == source:
                return True
            if name not in seen and name in services and name not in duplicates:
                seen.add(name)
                pending.extend(services[name]["depends_on"])
        return False

    for row in entries:
        name = row["name"]
        for target in row["depends_on"]:
            ref = services.get(target)
            ambiguous = name in duplicates or target in duplicates
            state = ("ambiguous" if ambiguous else "unresolved" if not ref else
                     "cycle" if cyclic(name, target) else "declared")
            link = {"service": name, "dependency": target, "state": state, "image": row.get("image"),
                    "condition": row["conditions"].get(target), "service_line": row["line"]}
            if ref and not ambiguous:
                link.update(dependency_image=ref.get("image"), dependency_line=ref["line"],
                            shared_networks=sorted(set(row["networks"]).intersection(ref["networks"])))
            yield row["dependency_lines"][target], link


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
    """Keep accepted text searchable and derive a line-addressable, same-order copy."""
    data, length, excluded, partial = [], 0, 0, False
    for ident, text in rows:
        ctx.check()
        if not isinstance(text, str) or SENSITIVE.search(text):
            excluded += 1
            continue
        entry = {"id": str(ident), "text": text}
        length += len(encode(entry))+1
        if length > 4*1024**2 or len(data) >= 512:
            partial = True
            break
        data.append(entry)
    if not data:
        ctx.add(TRACK, "vector_store", {"engine": engine, "documents": 0, "excluded": excluded,
                                       "partial": partial})
        return

    def write(out):
        for record in data:
            out.write(encode(record) + b"\n")
    item = ctx.ws.derive(ctx.node["uri"], f"{engine.lower()}-documents.jsonl", write, "jsonl")
    ctx.add(TRACK, "vector_store", {"engine": engine, "documents": len(data),
                                    "derived": item["uri"], "excluded": excluded,
                                    "partial": partial})
    for i, entry in enumerate(data, 1):
        ctx.add(TRACK, "document", {"engine": engine, "id": entry["id"], "text": entry["text"],
                                    "derived": item["uri"], "derived_line": i})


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


def csv_ledger(ctx):
    """Only infer a ledger from explicit column semantics. Never evaluate cell expressions."""
    if ctx.node["size"] > 4*1024**2:
        raise Fault("账单超过 CSV 自动分析上限")
    raw = ctx.read(4*1024**2)
    if raw.count(b"\n") > 50001 or raw.count(b"\r") > 50001:
        raise Fault("账单行数超过预算")
    rows = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    names = rows.fieldnames or []
    if "amount_cents" not in names or len(names) != len(set(names)) or len(names) > 64:
        raise Fault("账单需要唯一的 amount_cents 列和有效列名")
    income = expense = count = posted = 0
    first = last = None
    for item in rows:
        if count >= 50000:
            raise Fault("账单行数超过预算")
        if count % 512 == 0:
            ctx.check()
        if None in item or None in item.values():
            raise Fault("账单行列数不一致")
        count += 1
        if "status" in names and item["status"] != "posted":
            continue
        amount = minor_units(item["amount_cents"], "cents")
        if amount >= 0:
            income += amount
        else:
            expense -= amount
        posted += 1
        when = item.get("booked_utc", "")
        if re.fullmatch(r"-?[0-9]{1,11}", when):
            stamp = int(when)
            first = stamp if first is None else min(first, stamp)
            last = stamp if last is None else max(last, stamp)
    ctx.add(TRACK, "ledger", {"format": "csv", "rows": count, "included": posted,
                              "status": "posted" if "status" in names else None,
                              "income": money(income), "expense": money(expense),
                              "net": money(income-expense), "net_cents": str(income-expense),
                              "first_booked": first, "last_booked": last})


def analyze(ctx):
    name = ctx.node["name"].lower()
    rel = ctx.node["relative"].lower()
    if ctx.node["kind"] == "sqlite":
        sqlite_analysis(ctx, name)
        return
    text = ctx.head.decode("utf8", "replace")
    if name.endswith(".csv") and b"amount_cents" in ctx.head.split(b"\n", 1)[0]:
        csv_ledger(ctx)
    if name in DB_NAMES:
        ctx.add(TRACK, "rdbms", db_config(name, text))
    if config_type(name) == "environment":
        raw = ctx.read(LIMIT+1)
        partial = len(raw) > LIMIT
        if partial:
            raw = raw[:LIMIT].rpartition(b"\n")[0]
        env = service_env(raw.decode("utf-8-sig", "replace"), rel)
        env["partial"] = partial or env["environment_partial"]
        ctx.add(TRACK, "llm_service", env)
        for row in env["environment"]:
            ctx.add(TRACK, "environment_entry", row, line=row["line"])
    if name in ("compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml"):
        entries = compose(ctx.read(2**20).decode("utf-8-sig", "replace"))
        for item in entries:
            ctx.add(TRACK, "compose_service", item, line=item["line"])
        for line, item in service_links(entries):
            ctx.add(TRACK, "service_link", item, line=line)
    if name in ("prompt.txt", "system_prompt.txt", "prompt.md"):
        raw = ctx.read(512*1024)
        prompt = raw.decode("utf8", "replace")
        data = {"source_uri": ctx.node["uri"], "partial": ctx.node["size"] > len(raw)}
        if SENSITIVE.search(prompt):
            data.update(review=True, bytes=ctx.node["size"])
        else:
            data["text"] = prompt
        ctx.add(TRACK, "prompt", data)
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
