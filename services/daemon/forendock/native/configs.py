"""Allowlisted offline server configuration facts. Never execute shell or server directives."""
from __future__ import annotations

import ipaddress
import json
import re
from collections import Counter
from pathlib import PurePosixPath

from ..protocol import Fault

LIMIT = 512 * 1024
ALLOWED_VERBS = frozenset("cd ls pwd cat grep find tar cp mv rm echo docker nginx systemctl crontab date whoami tail head".split())


def config_type(name):
    name = "/" + name.lower().lstrip("/")
    if name.endswith("/etc/timezone"):
        return "timezone"
    if name.endswith(("/.bash_history", "/.zsh_history", "/.ash_history")):
        return "history"
    if name.endswith("/etc/crontab") or "/etc/cron.d/" in name or "/spool/cron/" in name:
        return "cron"
    if "/panel/data/" in name and name.endswith(("/port.pl", "/domain.conf")):
        return "panel"
    if name.endswith(("/config.v2.json", "/hostconfig.json")):
        return "docker"
    if ("/nginx/" in name or "/apache" in name or "/httpd/" in name or "/vhost/" in name) and (
            name.endswith(".conf") or "/sites-enabled/" in name):
        return "web"
    return None


def safe_name(value, pattern=r"[\w./@:-]{1,160}"):
    return value if isinstance(value, str) and re.fullmatch(pattern, value) else None


def port(value):
    return int(value) if str(value).isascii() and str(value).isdigit() and len(str(value)) <= 5 and 0 < int(value) <= 65535 else None


def object_of(v):
    return v if isinstance(v, dict) else {}


def docker(raw):
    doc = object_of(json.loads(raw))
    cfg = object_of(doc.get("Config"))
    data = {"name": safe_name(doc.get("Name")), "image": safe_name(cfg.get("Image")),
            "environment_count": len(cfg["Env"]) if isinstance(cfg.get("Env"), list) else 0}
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
    for service, entries in object_of(doc.get("PortBindings")).items():
        if not re.fullmatch(r"\d{1,5}/(?:tcp|udp)", service) or not isinstance(entries, list):
            continue
        for entry in entries[:8]:
            p = port(object_of(entry).get("HostPort"))
            if p:
                binds.append({"service": service, "host_port": p})
        if len(binds) >= 24:
            break
    return {**data, "networks": networks, "ports": binds[:24]}


def config(name, raw):
    kind = config_type(name)
    if not kind:
        return None
    if len(raw) > LIMIT:
        raise Fault("配置超过自动读取上限")
    value = raw.decode("utf8", "replace").strip()
    info = {"file": str(PurePosixPath(name))[-256:], "type": kind}
    if kind == "timezone":
        info["zone"] = safe_name(value, r"[A-Za-z0-9_+/-]{1,80}")
    elif kind == "panel":
        if name.endswith("port.pl"):
            info["port"] = port(value)
        else:
            info["domain"] = safe_name(value, r"[a-zA-Z0-9.-]{1,180}")
    elif kind == "docker":
        info.update(docker(value))
    elif kind == "web":
        hosts, roots, ports = set(), set(), set()
        for line in value.splitlines():
            for directive in line.split("#", 1)[0].replace("{", ";").split(";"):
                fields = directive.strip().split()
                if len(fields) < 2:
                    continue
                k, v = fields[0].lower(), fields[1].strip('"')
                if k in ("server_name", "servername", "serveralias"):
                    hosts.update(h for h in fields[1:17] if safe_name(h, r"[\w.*-]{1,180}"))
                if k in ("root", "documentroot") and safe_name(v, r"/[\w./-]{1,220}"):
                    roots.add(v)
                if k in ("listen", "<virtualhost"):
                    if p := port(v.rstrip(">").rsplit(":", 1)[-1]):
                        ports.add(p)
        info.update(hosts=sorted(hosts)[:32], roots=sorted(roots)[:32], ports=sorted(ports)[:32])
    elif kind == "history":
        verbs, stamps = Counter(), []
        for line in value.splitlines():
            if re.fullmatch(r"#\d{9,11}", line):
                stamps.append(int(line[1:]))
                continue
            if line.startswith(": ") and ";" in line:
                line = line.split(";", 1)[1]
            words = line.strip().split(None, 1)
            if words:
                verb = words[0].rsplit("/", 1)[-1]
                verbs[verb if verb in ALLOWED_VERBS else "other"] += 1
        info.update(verbs=dict(verbs), count=sum(verbs.values()))
        if stamps:
            info.update(first_utc=min(stamps), last_utc=max(stamps))
    elif kind == "cron":
        schedules = []
        for line in value.splitlines():
            fields = line.split()
            if len(fields) >= 6 and all(re.fullmatch(r"[\d*/,-]{1,32}", s) for s in fields[:5]):
                schedules.append(" ".join(fields[:5]))
            elif fields and re.fullmatch(r"@(reboot|yearly|monthly|weekly|daily|hourly)", fields[0]):
                schedules.append(fields[0])
        info.update(count=len(schedules), schedules=schedules[:20])
    return info
