"""Allowlisted offline server configuration facts. Never execute shell or server directives."""
from __future__ import annotations

import ipaddress
import json
import re
from collections import Counter
from pathlib import PurePosixPath

from ..board import SENSITIVE
from ..protocol import Fault

LIMIT = 512 * 1024
ALLOWED_VERBS = frozenset(("cd ls pwd cat grep find tar cp mv rm echo docker nginx systemctl crontab "
                           "date whoami tail head df du uname uptime stat").split())
SERVICE_KEYS = {"HOST", "PORT", "MODEL", "MODEL_NAME", "VECTOR_STORE", "EMBEDDING_MODEL",
                "SERVED_MODEL_NAME", "OLLAMA_HOST", "OLLAMA_MODELS", "OLLAMA_BASE_URL",
                "QDRANT_URL", "CHROMA_HOST", "CHROMA_PORT", "VLLM_ENDPOINT", "API_BASE_URL",
                "DB_HOST", "DB_PORT", "REDIS_HOST", "REDIS_PORT", "DIFY_PORT", "FASTGPT_PORT",
                "APP_HOST", "APP_PORT", "SERVER_HOST", "SERVER_PORT", "HTTP_PORT", "HTTPS_PORT"}
RUNTIME_KEYS = SERVICE_KEYS | {"TZ", "LANG", "LC_ALL", "PATH", "MODE", "APP_ENV", "APP_NAME", "VERSION",
                               "NODE_ENV", "LOG_LEVEL", "WORKERS", "DEBUG", "BIND_ADDRESS", "DATA_DIR",
                               "VECTOR_DIM", "MAX_TOKENS", "CUDA_VISIBLE_DEVICES", "REGION", "PYTHONPATH",
                               "APP_VERSION", "MODEL_PATH", "MAX_MODEL_LEN", "WEB_CONCURRENCY", "DB_NAME",
                               "OLLAMA_NUM_PARALLEL", "COMPOSE_PROJECT_NAME", "COMPOSE_PROFILES"}
MAX_RECORDS = 512


def environment(rows, *, docker=False):
    """Keep source ordering, duplicate assignments and quoted values, without expanding variables."""
    entries, review = [], []
    count = 0
    for line, raw in enumerate(rows, 1):
        k, sep, v = raw.partition("=") if isinstance(raw, str) else ("", "", "")
        if not docker:
            k = re.sub(r"^export[ \t]+", "", k.strip())
            if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
                continue
        count += 1
        if (not sep or k not in RUNTIME_KEYS or len(entries) >= MAX_RECORDS or len(v) > 2048
                or not re.fullmatch(r"[\w.\-+=/: ,#'\"\[\]$\\{};\t]*", v) or SENSITIVE.search(v)):
            if len(review) < MAX_RECORDS:
                review.append(line)
            continue
        entries.append({"line": line, "key": k, "value": v})
    return {"environment": entries, "environment_count": count, "unindexed": count-len(entries),
            "unindexed_lines": review, "environment_partial": count > len(entries)+len(review)}


def config_type(name):
    name = "/" + name.lower().lstrip("/")
    if name.endswith(".env") or PurePosixPath(name).name.startswith(".env."):
        return "environment"
    if name.endswith("/etc/timezone"):
        return "timezone"
    if name.endswith(("/.bash_history", "/.zsh_history", "/.ash_history")):
        return "history"
    if name.endswith("/crontab") or "/etc/cron.d/" in name or "/spool/cron/" in name:
        return "cron"
    if "/panel/data/" in name and name.endswith(("/port.pl", "/domain.conf", "/path.pl", "/panel.pl", "/ssl.pl")):
        return "panel"
    if name.endswith(("/config.v2.json", "/hostconfig.json")):
        return "docker"
    if name.endswith(("/nginx.conf", "/httpd.conf", "/apache2.conf")) or (
            ("/nginx/" in name or "/apache" in name or "/httpd/" in name or "/vhost/" in name)
            and (name.endswith(".conf") or "/sites-enabled/" in name or "/sites-available/" in name)):
        return "web"
    return None


def safe_name(value, pattern=r"[\w./@:-]{1,160}"):
    return value if isinstance(value, str) and re.fullmatch(pattern, value) else None


def port(value):
    return int(value) if str(value).isascii() and str(value).isdigit() and len(str(value)) <= 5 and 0 < int(value) <= 65535 else None


def object_of(v):
    return v if isinstance(v, dict) else {}


def mount_rows(doc):
    """Project declared mappings without following any device, source path or volume driver."""
    for obj in (doc, object_of(doc.get("HostConfig"))):
        mounts = obj.get("Mounts")
        if isinstance(mounts, list):
            for mount in mounts:
                yield None, mount
        for dest, mount in object_of(obj.get("MountPoints")).items():
            yield dest, mount
        if isinstance(obj.get("Binds"), list):
            for bind in obj["Binds"]:
                if not isinstance(bind, str):
                    continue
                # A Windows drive letter is part of the path, not a field separator.
                start = 2 if re.match(r"^[A-Za-z]:[/\\]", bind) else 0
                split = bind.find(":", start)
                if split > 0:
                    target = bind[split+1:]
                    start = 2 if re.match(r"^[A-Za-z]:[/\\]", target) else 0
                    end = target.find(":", start)
                    yield None, {"Type": "bind", "Source": bind[:split],
                                 "Destination": target if end == -1 else target[:end],
                                 "Mode": "" if end == -1 else target[end+1:]}


def docker(raw):
    doc = object_of(json.loads(raw))
    cfg = object_of(doc.get("Config"))
    env = cfg["Env"] if isinstance(cfg.get("Env"), list) else []
    data = {"name": safe_name(doc.get("Name")), "image": safe_name(cfg.get("Image")),
            "hostname": safe_name(cfg.get("Hostname")), "working_dir": safe_name(cfg.get("WorkingDir")),
            **environment(env, docker=True)}
    mounts = []
    mount_count = 0
    for dest, mount in mount_rows(doc):
        mount_count += 1
        if not isinstance(mount, dict) or len(mounts) >= MAX_RECORDS:
            continue
        mapping = {"Destination": dest, **object_of(mount.get("Spec")), **mount}
        row = {k: v for k, v in mapping.items()
               if k in {"Type", "Source", "Destination", "Target", "Name", "Driver", "Mode", "Propagation",
                        "RW", "ReadOnly"} and (type(v) is bool or (k == "Mode" and v == "") or
                                              safe_name(v, r"[\w .:/\\,\-()]{1,1024}"))}
        if row:
            mounts.append(row)
    data.update(mounts=mounts, mount_count=mount_count, mounts_partial=len(mounts) != mount_count)
    settings = object_of(doc.get("NetworkSettings"))
    networks = {}
    for name, item in list(object_of(settings.get("Networks")).items())[:24]:
        if not safe_name(name):
            continue
        try:
            networks[name] = str(ipaddress.ip_address(str(object_of(item).get("IPAddress"))))
        except ValueError:
            networks[name] = None
    binds = []
    bindings = doc.get("PortBindings") or object_of(doc.get("HostConfig")).get("PortBindings") or settings.get("Ports")
    for service, entries in object_of(bindings).items():
        if not re.fullmatch(r"\d{1,5}/(?:tcp|udp)", service) or not isinstance(entries, list):
            continue
        for entry in entries[:8]:
            p = port(object_of(entry).get("HostPort"))
            if p:
                binds.append({"service": service, "host_port": p, "host_ip": safe_name(object_of(entry).get("HostIp"))})
        if len(binds) >= 24:
            break
    return {**data, "networks": networks, "ports": binds[:24]}


def command_entry(line, number, *, scheduled=False):
    """Never interpret shell text. Unrecognized forms retain their source line for review."""
    words = line.split()
    verb = words[0].rsplit("/", 1)[-1] if words else ""
    entry = {"line": number, "verb": verb if verb in ALLOWED_VERBS else "other"}
    ordinary = (verb in ("ls", "pwd", "date", "cd", "whoami", "head", "tail", "df", "du", "uname", "uptime", "stat") or
                words[:2] in (["docker", "ps"], ["docker", "images"], ["systemctl", "status"]) or
                (scheduled and words and words[0].startswith("/") and
                 all(w in ("--daily", "--weekly", "--monthly", "--quiet", "--verbose") for w in words[1:])))
    if ordinary and re.fullmatch(r"[\w .:/,+\t\-]{1,2048}", line) and not SENSITIVE.search(line):
        entry["command"] = line
    else:
        entry["review"] = True
    return entry


def history(text):
    verbs, stamps, entries = Counter(), [], []
    pending = None
    for number, line in enumerate(text.splitlines(), 1):
        if re.fullmatch(r"#\d{9,11}", line):
            pending = (int(line[1:]), number, line)
            continue
        if not line.strip():
            continue
        extended = re.fullmatch(r": (\d{1,11}):(\d{1,10});(.*)", line)
        if extended:
            pending = (int(extended[1]), number, line[:extended.start(3)])
            line = extended[3]
        item = command_entry(line, number)
        if pending is not None:
            item["epoch"], item["timestamp_line"], item["timestamp_text"] = pending
            stamps.append(item["epoch"])
            pending = None
        if extended:
            item["duration_seconds"] = int(extended[2])
        verbs[item["verb"]] += 1
        if len(entries) < MAX_RECORDS:
            entries.append(item)
    out = {"verbs": dict(verbs), "count": verbs.total(), "commands": entries, "partial": verbs.total() > len(entries)}
    if stamps:
        out.update(first_utc=min(stamps), last_utc=max(stamps))
    return out


def cron(name, text):
    system = ("/"+name).endswith("/crontab") or "/etc/cron.d/" in "/"+name
    rows = []
    count = 0
    for number, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields or fields[0].startswith("#"):
            continue
        if re.fullmatch(r"@(reboot|yearly|annually|monthly|weekly|daily|midnight|hourly)", fields[0]):
            n = 1
        elif len(fields) >= 6 and all(re.fullmatch(r"[A-Za-z0-9*/,\-]{1,32}", s) for s in fields[:5]):
            n = 5
        else:
            continue
        start = n+int(system)
        if len(fields) <= start:
            continue
        count += 1
        if len(rows) >= MAX_RECORDS:
            continue
        command = line.split(None, start)[start]
        entry = command_entry(command, number, scheduled=True)
        entry["schedule"] = " ".join(fields[:n])
        if system:
            entry["user"] = safe_name(fields[n])
        if "command" in entry and (not system or entry["user"]):
            entry["source_line"] = line
        rows.append(entry)
    return {"count": count, "schedules": [row["schedule"] for row in rows], "entries": rows,
            "partial": count > len(rows)}


def config(name, raw):
    kind = config_type(name)
    if not kind:
        return None
    if len(raw) > LIMIT:
        raise Fault("配置超过自动读取上限")
    text = raw.decode("utf-8-sig", "replace")
    value = text.strip()
    info = {"file": str(PurePosixPath(name)), "type": kind}
    if kind == "environment":
        info.update(environment(text.splitlines()))
    elif kind == "timezone":
        info["zone"] = safe_name(value, r"[A-Za-z0-9_+/-]{1,80}")
    elif kind == "panel":
        if name.lower().endswith("port.pl"):
            info["port"] = port(value)
        elif name.lower().endswith("path.pl"):
            info["site_path"] = safe_name(value, r"/[\w./ \-]{1,320}")
        elif name.lower().endswith(("ssl.pl", "panel.pl")):
            info["setting"] = PurePosixPath(name).name
            info["state"] = safe_name(value, r"(?i)0|1|on|off|true|false")
        else:
            info["domain"] = safe_name(value, r"[a-zA-Z0-9.-]{1,180}")
    elif kind == "docker":
        info.update(docker(value))
    elif kind == "web":
        hosts, roots, ports = set(), set(), set()
        settings = []
        for number, line in enumerate(text.splitlines(), 1):
            for directive in line.split("#", 1)[0].replace("{", ";").split(";"):
                fields = directive.strip().split()
                if len(fields) < 2:
                    continue
                k, v = fields[0].lower(), fields[1].strip('"')
                if k in ("listen", "server_name", "servername", "serveralias", "root", "documentroot", "index",
                         "directoryindex", "access_log", "error_log", "errorlog", "client_max_body_size",
                         "try_files", "proxy_pass", "fastcgi_pass", "charset", "include", "ssl_protocols",
                         "ssl_certificate", "rewriteengine", "allowoverride"):
                    setting = directive.strip().split(None, 1)[1]
                    if (len(settings) < MAX_RECORDS and not SENSITIVE.search(setting)
                            and safe_name(setting, r'[\w ./\-$:*"\[\],=+]{1,1024}')):
                        settings.append({"key": fields[0], "value": setting, "line": number})
                if k in ("server_name", "servername", "serveralias"):
                    hosts.update(h for h in fields[1:17] if safe_name(h, r"[\w.*-]{1,180}"))
                if k in ("root", "documentroot") and safe_name(v, r"/[\w./-]{1,220}"):
                    roots.add(v)
                if k in ("listen", "<virtualhost"):
                    if p := port(v.rstrip(">").rsplit(":", 1)[-1]):
                        ports.add(p)
        info.update(hosts=sorted(hosts), roots=sorted(roots), ports=sorted(ports), directives=settings,
                    partial=len(settings) == MAX_RECORDS)
    elif kind == "history":
        info.update(history(text))
    elif kind == "cron":
        info.update(cron(name.lower(), text))
    return info
