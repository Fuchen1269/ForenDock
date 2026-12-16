"""Service inventory, deployment relationships and document-backed vector data."""
from __future__ import annotations

import csv
import io
import json
import math
import re
import sqlite3
import struct
from urllib.parse import urlsplit

from ..native import containers_weblogs, desktop_browser, offline_db
from ..native.configs import LIMIT, SERVICE_KEYS, config_type, environment, port, safe_name
from ..native.database import database, lossless_text, minor_units, money, quote_name
from ..native.members import verified_stream
from ..protocol import Fault, encode
from ..timeline import time_columns
from .computer import local_chats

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
            if url.scheme not in {"http", "https", "grpc", "mqtt", "mqtts", "ws", "wss", "socks5", "socks5h", "tcp"} or not url.hostname:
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
    """Project every text field, including unknown ones, with its line and RFC 6901 address."""
    from ..mobile.observations import pointer

    def entries():
        if name.endswith(".jsonl"):
            for number, line in enumerate(raw.splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except (ValueError, RecursionError, UnicodeError) as exc:
                    yield number, "", None, {"line": number, "reason": type(exc).__name__}
                else:
                    yield number, "", item, None
            return
        doc = json.loads(raw)
        path = ""
        if isinstance(doc, dict):
            for key in ("points", "documents"):
                if isinstance(doc.get(key), (list, dict)):
                    doc, path = doc[key], "/" + key
                    break
        if isinstance(doc, (dict, list)):
            for key, item in (doc.items() if isinstance(doc, dict) else enumerate(doc)):
                yield key, path + "/" + pointer(key), item, None
        else:
            yield 0, "", doc, None

    def walk(value, path):
        if isinstance(value, str):
            yield path, value
        elif isinstance(value, (dict, list)):
            for k, v in (value.items() if isinstance(value, dict) else enumerate(value)):
                yield from walk(v, path + "/" + pointer(k))

    for key, path, item, problem in entries():
        if problem:
            yield key, None, problem
            continue
        loc = {"json_pointer": path}
        if name.endswith(".jsonl"):
            loc["line"] = key
        ident = item.get("id", key) if isinstance(item, dict) else key
        count = 0
        for prop, text in walk(item, path):
            if isinstance(item, dict) and prop == path + "/id":
                continue
            try:
                text.encode("utf8")
                prop.encode("utf8")
                str(ident).encode("utf8")
            except UnicodeError:
                yield key, None, dict(loc, reason="invalid_unicode")
                continue
            yield str(ident), text, dict(loc, json_pointer=prop)
            count += 1
        if not count:
            yield key, None, dict(loc, reason="no_text_field")


def documents(ctx, engine, rows):
    """Publish independent verified fields even when a neighbouring record was malformed."""
    data, length, excluded, reason = [], 0, 0, None
    issues = []
    for ident, text, *locator in rows:
        ctx.check()
        if not isinstance(text, str):
            excluded += 1
            if len(issues) < 128:
                issues.append(locator[0] if locator else {"id": str(ident), "reason": "non_text"})
            continue
        entry = {"id": str(ident), "text": text, **(locator[0] if locator else {})}
        length += len(encode(entry))+1
        if length > 4*1024**2 or len(data) >= 512:
            reason = "文档字段索引预算已用完，剩余字段可在原文索引复查"
            break
        data.append(entry)
    summary = {"engine": engine, "documents": len(data), "text_fields": len(data),
               "records": len({(item["id"], item.get("line")) for item in data}), "excluded": excluded,
               "issues": issues, "issues_partial": len(issues) < excluded, "partial": bool(excluded or reason)}
    if reason:
        summary["reason"] = reason
    if not data:
        ctx.add(TRACK, "vector_store", summary)
        return

    def write(out):
        for record in data:
            out.write(encode({"id": record["id"], "text": record["text"]}) + b"\n")
    item = ctx.ws.derive(ctx.node["uri"], f"{engine.lower()}-documents.jsonl", write, "jsonl",
                         metadata={"operation": "document_text_fields", "engine": engine})
    ctx.add(TRACK, "vector_store", dict(summary, derived=item["uri"]))
    for i, entry in enumerate(data, 1):
        ctx.add(TRACK, "document", dict(entry, engine=engine, derived=item["uri"], derived_line=i),
                line=entry.get("line"))


# Exact table names only. All observed columns live under row, independently of
# the small set used for domain/root aliases, evidence routing and timeline events.
BT_TABLES = {
    "users": "user", "config": "config", "sites": "site", "domain": "domain", "binding": "binding",
    "databases": "database", "ftps": "ftp", "firewall": "firewall", "crontab": "crontab",
    "logs": "log", "backup": "backup", "tasks": "task", "database_servers": "database_server",
    "task_list": "task_list", "connections": "connection", "clients": "client",
    "database_server": "database_server", "tasklist": "task_list", "connect": "connection",
    "client": "client", "login_logs": "login",
}
ONE_TABLES = {
    "settings": "config", "panel_configs": "config", "configs": "config", "config": "config", "users": "user",
    "websites": "site", "website_domains": "domain", "website_proxies": "proxy",
    "website_proxy_configs": "proxy", "proxies": "proxy", "reverse_proxies": "proxy",
    "databases": "database", "database_mysqls": "database", "database_postgresqls": "database",
    "cronjobs": "crontab", "firewalls": "firewall", "firewall_rules": "firewall",
    "hosts": "host", "host_connections": "host", "containers": "container",
    "container_repositories": "container", "container_connections": "container",
    "docker_daemons": "container", "operation_logs": "log", "login_logs": "login",
    "app_installs": "app_install", "backup_accounts": "backup_account", "backup_records": "backup",
    "commands": "command", "ftps": "ftp",
}
PANEL_LIMIT = 200
PANEL_FACTS = 3072
PANEL_BYTES = 8*1024**2
CREATED = ("created_at", "create_time", "created_time", "add_time", "created", "created_at_ms",
           "created_ms", "create_time_ms", "created_epoch", "created_epoch_ms")
AUDIT_TIMES = ("time", "timestamp", "timestamp_ms", "epoch", "epoch_ms", *CREATED)
PANEL_CLOCK = {
    "panel_crontab": CREATED,
    "panel_log": ("operation_time", "operate_time", "log_time", *AUDIT_TIMES),
    "panel_login": ("login_time", "login_at", *AUDIT_TIMES),
}


def _cell(value):
    if isinstance(value, bytes):
        return {"blob_hex": value.hex()}
    if isinstance(value, float) and not math.isfinite(value):
        return {"real": str(value)}
    return value


class _Tables:
    """Only ordinary tables authorized by native.database. Match sql.locate's scan order."""
    def __init__(self, db, tables, ctx):
        self.db, self.check = db, ctx.check
        self.snapshot = getattr(ctx, "coverage", {}).get("snapshot")
        self.names = {t.lower(): t for t in tables}
        self.issues = []
        db.text_factory = lossless_text

    def columns(self, name):
        table = quote_name(self.names[name])
        try:
            return {c[0].lower() for c in self.db.execute(f"SELECT * FROM {table} LIMIT 0").description}
        except sqlite3.Error as exc:
            self.issues.append({"table": self.names[name], "reason": type(exc).__name__})
            return set()

    def count(self, name):
        table = quote_name(self.names[name])
        try:
            return self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        except sqlite3.Error as exc:
            self.issues.append({"table": self.names[name], "reason": type(exc).__name__})
            return None

    def rows(self, name, limit, budget, *, projection="*"):
        table = self.names[name]
        line = 0
        try:
            cursor = self.db.execute(f"SELECT {projection} FROM {quote_name(table)} NOT INDEXED LIMIT ?", (limit+1,))
            keys = [c[0] for c in cursor.description]
            for line, values in enumerate(cursor, 1):
                self.check()
                row = {key: _cell(value) for key, value in zip(keys, values, strict=True)}
                budget -= len(encode(row))
                if line > limit or budget < 0:
                    self.issues.append({"table": table, "next_line": line, "reason": "行数或字节超限"})
                    break
                yield line, row
        except sqlite3.Error as exc:
            self.issues.append({"table": table, "after_line": line, "reason": type(exc).__name__})


def _panel_schema(source, name):
    if name in ("default.db", "system.db", "backup.db"):
        tables = source.names.keys() & BT_TABLES.keys()
        if not tables:
            return None
        if len(tables) == 1:
            table, = tables
            columns = source.columns(table)
            signals = {
                "sites": {"name", "path"}, "config": {"backup_path", "sites_path", "site_path", "webserver"},
                "users": {"username", "user_name", "salt", "email", "phone", "password"},
                "logs": {"log", "uid", "user_id", "addtime", "ip", "detail", "details", "content"},
                "backup": {"pid", "filename", "addtime", "path"}, "tasks": {"execstr", "name", "shell"},
                "databases": {"username", "accept", "db_type"}, "firewall": {"port", "protocol", "ps"},
            }
            if table in signals and not columns.intersection(signals[table]):
                return None
        return "bt", BT_TABLES
    if name in ("1panel.db", "core.db"):
        tables = source.names.keys() & ONE_TABLES.keys()
        # core.db is generic. Require a distinctive table and plausible column(s),
        # never just a users/settings pair from an unrelated application.
        anchors = {
            "cronjobs": {"spec", "script", "command", "script_id", "shell"},
            "websites": {"primary_domain", "site_dir", "alias", "proxy", "domain"},
            "website_proxies": {"website_id", "proxy_address", "proxy_pass"},
            "operation_logs": {"source", "ip", "path", "operation", "detail", "request_method"},
            "login_logs": {"ip", "addr", "address", "agent", "login_time"},
            "database_mysqls": {"mysql_name", "database_id", "name"},
            "database_postgresqls": {"postgresql_name", "database_id", "name"},
            "firewalls": {"port", "strategy", "protocol"}, "hosts": {"addr", "auth_mode", "group_id"},
        }
        if name == "1panel.db":
            common = {"name", "username", "user_name", "key", "value", "host", "address", "domain",
                      "port", "url", "container_name", "protocol", "website_id", "type", "created_at", "status"}
            recognized = any((common | anchors.get(t, set())).intersection(source.columns(t))
                             for t in ONE_TABLES if t in tables)
        else:
            recognized = any(t in tables and keys.intersection(source.columns(t)) for t, keys in anchors.items())
        if not recognized:
            return None
        return "1panel", ONE_TABLES
    return None


def _panel_record(panel, table, kind, row):
    lower = {name.lower(): value for name, value in row.items()}
    data = {"panel": panel, "table": table, "row": row}
    if "id" in lower:
        data["id"] = lower["id"]
    if kind == "panel_site":
        data["domain"] = (lower.get("name") if panel == "bt" else
                          lower.get("primary_domain", lower.get("domain", lower.get("name"))))
        data["root"] = lower.get("path", lower.get("site_dir", lower.get("root")))
    if kind in PANEL_CLOCK:
        data.update(time_columns(row, PANEL_CLOCK[kind]))
    return data


def _panels(name, source):
    schema = _panel_schema(source, name)
    if not schema:
        return []
    panel, supported = schema
    remaining, facts = PANEL_BYTES, []
    for key, suffix in supported.items():
        if key not in source.names:
            continue
        table = source.names[key]
        kind = "panel_"+suffix
        for line, row in source.rows(key, PANEL_LIMIT, PANEL_BYTES):
            data = _panel_record(panel, table, kind, row)
            if source.snapshot:
                data["wal_snapshot"] = source.snapshot
            cost = len(encode(data))
            if cost > remaining or len(facts) >= PANEL_FACTS:
                source.issues.append({"table": table, "next_line": line, "reason": "面板实体预算已用完"})
                break
            remaining -= cost
            facts.append((kind, data, line))
    if source.issues:
        facts.append(("panel_partial", {"panel": panel, "partial": True, "issues": source.issues}, None))
    return facts


def sqlite_analysis(ctx, name):
    with database(ctx.path) as (db, tables, _):
        if name in desktop_browser.SQL_NAMES:
            desktop_browser.sqlite(ctx, _Tables(db, tables, ctx))
        if "embedding_metadata" in tables and "chroma" in name:
            rows = db.execute("SELECT id,string_value FROM embedding_metadata "
                              "WHERE key='chroma:document' AND string_value IS NOT NULL ORDER BY id LIMIT 513")
            documents(ctx, "ChromaDB", rows)
        elif "documents" in tables and "docstore" in name:
            documents(ctx, "FAISS", db.execute("SELECT id, page_content FROM documents LIMIT 513"))
        if name in ("default.db", "system.db", "backup.db", "1panel.db", "core.db"):
            with verified_stream(ctx.ws, ctx.node, ctx.check):
                facts = _panels(name, _Tables(db, tables, ctx))
            for kind, data, line in facts:
                ctx.add(TRACK, kind, data, line=line)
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
        local_chats(ctx, _Tables(db, tables, ctx))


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
    if containers_weblogs.analyze(ctx):
        return
    if ctx.node["kind"] == "sqlite":
        sqlite_analysis(ctx, name)
        return
    if offline_db.analyze(ctx):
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
        data = {"source_uri": ctx.node["uri"], "partial": ctx.node["size"] > len(raw), "text": prompt}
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
