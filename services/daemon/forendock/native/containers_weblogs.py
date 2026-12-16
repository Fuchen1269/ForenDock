"""Offline HTTP access records, container layers and declarative Kubernetes resources."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import PurePosixPath
from urllib.parse import urlsplit, urlunsplit

from ..protocol import Fault, encode
from ..timeline import time_fields
from . import manifest_yaml
from .members import verified_stream

LOG_BYTES = 8*1024**2
LOG_LINES = 6000
LINE_BYTES = 65536
MANIFEST_BYTES = 4*1024**2
MAX_OBJECTS = 2048
MAX_PROJECTION = 8*1024**2
MONTHS = {k: i for i, k in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
STAMP = re.compile(r"([0-9]{2})/([A-Za-z]{3})/([0-9]{4}):([0-9]{2}:[0-9]{2}:[0-9]{2})(?: ([+-][0-9]{4}))?")
QUOTED = r'"((?:[^"\\]|\\.)*)"'
ACCESS = re.compile(r'(\S+)\s+(\S+)\s+(\S+)\s+\[([^\]]{1,48})\]\s+' + QUOTED +
                    r'\s+([0-9]{3})\s+([0-9]{1,19}|-)(?:\s+'+QUOTED+r'\s+'+QUOTED+r')?(?:\s+.*)?')
LOG_START = re.compile(r'\S+\s+\S+\s+\S+\s+\[([^\]]{1,48})\]\s+"')
W3C = {
    "c-ip": "client_ip", "cs-username": "username", "s-ip": "server_ip", "s-port": "server_port",
    "cs-method": "method", "cs-uri-stem": "uri_stem", "cs-uri-query": "uri_query", "sc-status": "status",
    "sc-substatus": "substatus", "sc-win32-status": "win32_status", "sc-bytes": "sc_bytes", "cs-bytes": "cs_bytes",
    "time-taken": "time_taken", "cs(user-agent)": "user_agent", "cs(referer)": "referer",
}
NUMERIC = {"server_port", "status", "substatus", "win32_status", "sc_bytes", "cs_bytes", "time_taken"}
WORKLOADS = {"Pod", "Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob"}
KINDS = WORKLOADS | {"Service", "Ingress"}
CONFIG_NAMES = {"kubeconfig", "kubeconfig.yaml", "kubeconfig.yml", "kubeconfig.json"}
KIND = re.compile(rb"""(?m)(?:^|[ \t{,])["']?kind["']?\s*:\s*["']?(?:Config|Pod|Deployment|StatefulSet|DaemonSet|Job|CronJob|Service|Ingress|List)\b""")
SEPARATOR = re.compile(r"(?m)^(?:---|\.\.\.)[ \t]*(?:#[^\n]*)?\r?$")


def _web_kind(head):
    for raw in head[:LINE_BYTES].decode("utf-8-sig", "replace").splitlines()[:128]:
        line = raw.strip()
        if not line:
            continue
        if line.lower().startswith(("#software: microsoft internet information services", "#fields:")):
            return "iis_w3c"
        if line.startswith("#"):
            continue
        if ACCESS.fullmatch(line):
            return "common_combined"
        if len(head) >= LINE_BYTES and (match := LOG_START.match(line)) and STAMP.fullmatch(match[1]):
            return "common_combined"


def classify(node, head, config=None, tail=b"", *, read=None):
    """Require syntax as well as filenames. Existing config and history routes take precedence."""
    name = PurePosixPath(node["relative"]).name
    if name.startswith(".wh.") and name[4:] not in ("", ".", ".."):
        return "whiteout"
    if config or node["kind"] not in ("unknown", "text", "json", "xml", "txt", "log", "yaml", "yml"):
        return
    lower = name.lower()
    if lower == "repositories.json":
        return "repositories"
    prefix = head.removeprefix(b"\xef\xbb\xbf").lstrip()
    if b"\0" not in head and not prefix.startswith((b"{", b"[")) and (log := _web_kind(head)):
        return log
    if (KIND.search(prefix) or lower in CONFIG_NAMES
            or node["relative"].endswith(".kube/config")
            or (lower.endswith((".yaml", ".yml", ".json")) and KIND.search(tail))):
        return "kubernetes"
    if prefix.startswith(b"{") and (b'"rootfs"' in head or b'"rootfs"' in tail or (
            "/imagedb/content/sha256/" in "/"+node["relative"] and re.fullmatch("[a-f0-9]{64}", lower))):
        return "image"
    # Large configuration entries can put the discriminator in neither sampled window.
    if (read and node["size"] > len(head)+len(tail) and node["size"] <= MANIFEST_BYTES
            and (lower.endswith((".yaml", ".yml", ".json")) or lower == "config")):
        data = read(MANIFEST_BYTES)
        if KIND.search(data):
            return "kubernetes"
        if prefix.startswith(b"{") and b'"rootfs"' in data:
            return "image"


def _http(line):
    m = ACCESS.fullmatch(line)
    if not m:
        return
    client, ident, user, stamp, request, status, size, referer, agent = m.groups()
    parts = STAMP.fullmatch(stamp)
    if not parts or parts[2].lower() not in MONTHS:
        return
    d, mon, y, clock, zone = parts.groups()
    normalized = f"{y}-{MONTHS[mon.lower()]:02d}-{d}T{clock}"+(zone or "")
    data = dict(format="combined" if agent is not None else "common", client_ip=client, identity=ident,
                auth_user=user if user != "-" else None, request=request, status=int(status),
                response_bytes=None if size == "-" else int(size), referer=referer, user_agent=agent)
    data.update(time_fields(stamp, normalized=normalized))
    words = request.split(" ", 2)
    if len(words) >= 2:
        data.update(method=words[0], request_target=words[1],
                    http_version=words[2] if len(words) == 3 else None)
    return data


def _iis(line, cols, date):
    values = line.split()
    if not cols or len(values) != len(cols):
        return
    row = dict(zip(cols, values))
    data = dict(format="iis_w3c")
    for src, dst in W3C.items():
        v = row.get(src)
        if v in (None, "-"):
            data[dst] = None
        elif dst in NUMERIC:
            if not re.fullmatch(r"[0-9]{1,19}", v):
                return
            data[dst] = int(v)
        else:
            data[dst] = v
    day, clock = row.get("date", date), row.get("time")
    if day and clock and day != "-" and clock != "-":
        raw = day+" "+clock
        data.update(time_fields(raw, normalized=day+"T"+clock+"Z"), date_from_header="date" not in row)
    return data


def _web(ctx, stream, kind):
    cols, date = [], None
    records = []
    state, formats = Counter(), Counter()
    summary = dict(format=kind, partial=False, lines_scanned=0, bytes_scanned=0, records=0, malformed_lines=0,
                   first_line=None, last_line=None, field_changes=0, date_changes=0)
    size = ctx.node["size"]
    while summary["bytes_scanned"] < size:
        ctx.check()
        start = summary["bytes_scanned"]
        remaining = LOG_BYTES-start
        if summary["lines_scanned"] >= LOG_LINES or remaining <= 0:
            summary.update(partial=True, reason="line_budget" if remaining > 0 else "byte_budget")
            break
        limit = min(remaining, LINE_BYTES)
        raw = stream.readline(limit)
        if not raw or not raw.endswith(b"\n") and start+len(raw) < size:
            summary.update(partial=True, reason="line_width" if limit == LINE_BYTES else "byte_budget")
            break
        n = summary["lines_scanned"]+1
        summary.update(lines_scanned=n, bytes_scanned=start+len(raw), first_line=1, last_line=n)
        line = raw.decode("utf-8-sig" if n == 1 else "utf-8", "replace").strip()
        if not line:
            continue
        if line.startswith("#"):
            directive, _, value = line.partition(":")
            if kind == "iis_w3c" and directive.lower() == "#fields":
                cols = value.lower().split()
                if not cols or len(cols) > 256 or len(set(cols)) != len(cols):
                    cols = []
                    summary["malformed_lines"] += 1
                summary["field_changes"] += 1
            if kind == "iis_w3c" and directive.lower() == "#date":
                date = value.strip().split(maxsplit=1)[0] if value.strip() else None
                summary["date_changes"] += 1
            continue
        row = _iis(line, cols, date) if kind == "iis_w3c" else _http(line)
        if not row:
            summary["malformed_lines"] += 1
            continue
        row["line"] = n
        if row["status"] is not None:
            state[str(row["status"])] += 1
        formats[row["format"]] += 1
        summary["records"] += 1
        records.append((start, row))
    summary.update(status_counts=dict(state), formats=dict(formats))
    if summary["malformed_lines"]:
        summary["partial"] = True
    return records, summary


def _whiteout(ctx):
    path = PurePosixPath(ctx.node["relative"])
    opaque = path.name == ".wh..wh..opq"
    target = path.parent if opaque else path.with_name(path.name[4:])
    data = dict(layer_path=str(path.parent), marker_path=str(path), target_name=target.name,
                target_path=str(target), whiteout_type="opaque" if opaque else "delete", opaque=opaque)
    for parent in path.parents:
        if parent.name == "diff" and parent.parent.parent.name == "overlay2":
            data.update(layer_root=str(parent), layer_id=parent.parent.name,
                        layer_relative_path=str(path.relative_to(parent)))
            break
    ctx.add("server", "container_layer_whiteout", data)


def _object(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, list) else []


def _objects(value):
    return (v for v in _list(value) if isinstance(v, dict))


def _text(value):
    return value if isinstance(value, str) else None


def _docker(ctx, kind, doc):
    if kind == "repositories":
        repositories = _object(doc.get("Repositories", doc))
        count = used = 0
        for name, refs in repositories.items():
            for ref, ident in _object(refs).items():
                if not isinstance(ident, str):
                    continue
                used += len(name.encode())+2*len(ref.encode())+len(ident.encode())
                if count == MAX_OBJECTS or used > MAX_PROJECTION:
                    raise Fault("Docker 仓库映射数量或展开长度超限")
                tag = ref.removeprefix(name+":")
                digest = ref.removeprefix(name+"@") if ref.startswith(name+"@") else None
                ctx.add("server", "docker_repository",
                        dict(repository=name, reference=ref, tag=None if digest else tag, digest=digest, image_id=ident))
                count += 1
        if not count:
            raise Fault("Docker 仓库清单缺少有效的镜像映射")
        return
    diff = _object(doc.get("rootfs")).get("diff_ids")
    if not isinstance(diff, list):
        return
    config = _object(doc.get("config"))
    created = doc.get("created")
    body = dict(image_id="sha256:"+ctx.node["sha256"], created=created, architecture=doc.get("architecture"),
                os=doc.get("os"), diff_ids=diff, env=config.get("Env"), cmd=config.get("Cmd"),
                entrypoint=config.get("Entrypoint"), exposed_ports=config.get("ExposedPorts"),
                history=doc.get("history"))
    body.update(time_fields(created))
    ctx.add("server", "docker_image", body)


def _endpoint(value):
    if isinstance(value, str):
        try:
            parts = urlsplit(value)
            if parts.scheme in ("http", "https") and parts.hostname:
                return urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1], parts.path, "", ""))
        except ValueError:
            pass
    return None


def _kubeconfig(ctx, doc, number, line):
    ctx.metadata_only = True
    fields = dict(document=number, current_context=_text(doc.get("current-context")), clusters=[], contexts=[], users=[])
    for item in _objects(doc.get("clusters")):
        cluster = _object(item.get("cluster"))
        fields["clusters"].append(dict(name=_text(item.get("name")), server=_endpoint(cluster.get("server")),
            certificate_authority_present=bool({"certificate-authority", "certificate-authority-data"} & cluster.keys())))
    for item in _objects(doc.get("contexts")):
        binding = _object(item.get("context"))
        fields["contexts"].append(dict(name=_text(item.get("name")), cluster=_text(binding.get("cluster")),
            user=_text(binding.get("user")), namespace=_text(binding.get("namespace")) or "default",
            namespace_defaulted=not binding.get("namespace")))
    for item in _objects(doc.get("users")):
        user = _object(item.get("user"))
        presence = {k: True for k in ("token", "tokenFile", "password", "client-key", "client-key-data",
                    "client-certificate", "client-certificate-data", "exec", "auth-provider") if k in user}
        fields["users"].append(dict(name=_text(item.get("name")), username=_text(user.get("username")),
                                    credential_fields=presence))
    ctx.add("server", "k8s_kubeconfig", fields, line=line)


def _labels(value):
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > 256 or any(
            len(k) > 317 or not isinstance(v, str) or len(v) > 63 for k, v in value.items()):
        return None
    return value


class _Projection:
    """Charge repeated strings across all documents, before expanding joins into JSON."""
    def __init__(self):
        self.left = MAX_PROJECTION

    def reference(self, text):
        self.left -= len((text or "").encode())
        if self.left < 0:
            raise Fault("Kubernetes 路径或主机名重复引用超限")


def _workload(kind, doc, spec, data, budget):
    if kind == "CronJob":
        spec = _object(_object(spec.get("jobTemplate")).get("spec"))
    template = doc if kind == "Pod" else _object(spec.get("template"))
    pod = _object(template.get("spec"))
    data.update(labels=_labels(_object(template.get("metadata")).get("labels")),
                node_name=_text(pod.get("nodeName")), containers=[], images=[], volumes=[],
                host_paths=[], privileged=False)
    paths, seen = {}, set()
    for volume in _objects(pod.get("volumes")):
        name = _text(volume.get("name"))
        if name in seen:
            raise Fault("Kubernetes 卷名重复，无法唯一关联挂载点")
        seen.add(name)
        source = {k: True for k in volume if k != "name"}
        record = dict(name=name, sources=list(source))
        if "hostPath" in volume:
            path = _text(_object(volume["hostPath"]).get("path"))
            record["hostPath"] = path
            if path is not None:
                data["host_paths"].append(path)
                if name:
                    paths[name] = path
        for key, field in (("persistentVolumeClaim", "claimName"), ("configMap", "name"), ("secret", "secretName")):
            if key in volume:
                record[key] = _text(_object(volume[key]).get(field))
        data["volumes"].append(record)
    for role in ("containers", "initContainers", "ephemeralContainers"):
        for item in _objects(pod.get(role)):
            image = _text(item.get("image"))
            privileged = _object(item.get("securityContext")).get("privileged") is True
            mounts = []
            for m in _objects(item.get("volumeMounts")):
                name = _text(m.get("name"))
                if name in paths:
                    budget.reference(paths[name])
                mounts.append(dict(name=name, mount_path=_text(m.get("mountPath")),
                                   read_only=m.get("readOnly") is True, hostPath=paths.get(name)))
            data["containers"].append(dict(name=_text(item.get("name")), role=role, image=image,
                                           privileged=privileged, volume_mounts=mounts))
            if image is not None:
                data["images"].append(image)
            data["privileged"] |= privileged


def _backend(value):
    obj = _object(value)
    service = _object(obj.get("service"))
    port = _object(service.get("port"))
    return dict(service_name=service.get("name", obj.get("serviceName")),
                service_port=port.get("number", port.get("name", obj.get("servicePort"))))


def _resource(ctx, doc, number, line, index, budget):
    kind = _text(doc.get("kind"))
    if kind == "Config" and ("clusters" in doc or "contexts" in doc):
        _kubeconfig(ctx, doc, number, line)
        return
    if kind not in KINDS:
        return
    meta, spec = _object(doc.get("metadata")), _object(doc.get("spec"))
    name, namespace = meta.get("name"), meta.get("namespace")
    if (not isinstance(name, str) or not 1 <= len(name) <= 253 or
            namespace is not None and (not isinstance(namespace, str) or len(namespace) > 63)):
        raise Fault("Kubernetes 名称或命名空间无效")
    data = dict(kind=kind, document=number, item=index, name=name, namespace=namespace or "default",
                namespace_defaulted=not namespace, api_version=_text(doc.get("apiVersion")))
    if kind in WORKLOADS:
        _workload(kind, doc, spec, data, budget)
    elif kind == "Service":
        data.update(service_type=spec.get("type", "ClusterIP"), selector=_labels(spec.get("selector")),
                    ports=[dict(name=p.get("name"), port=p.get("port"), target_port=p.get("targetPort", p.get("port")),
                                protocol=p.get("protocol", "TCP"), node_port=p.get("nodePort"))
                           for p in _objects(spec.get("ports"))])
    else:
        data["routes"] = []
        for rule in _objects(spec.get("rules")):
            host = _text(rule.get("host"))
            for path in _objects(_object(rule.get("http")).get("paths")):
                budget.reference(host)
                data["routes"].append(dict(host=host, path=path.get("path"),
                                           path_type=path.get("pathType"), **_backend(path.get("backend"))))
        if "defaultBackend" in spec or "backend" in spec:
            data["default_backend"] = _backend(spec.get("defaultBackend", spec.get("backend")))
    ctx.add("server", "k8s_resource", data, line=line)


def _manifests(ctx, text):
    start = number = count = 0
    budget = _Projection()
    path = PurePosixPath(ctx.node["relative"])
    if path.name.lower() in CONFIG_NAMES or path.as_posix().endswith(".kube/config"):
        ctx.metadata_only = True
    line = 1
    for end, following in _boundaries(text):
        chunk = text[start:end]
        position = line
        line += text.count("\n", start, following)
        start = following
        if not chunk.strip():
            continue
        number += 1
        if number > MAX_OBJECTS:
            raise Fault("Kubernetes 文档数超限")
        try:
            doc = _object(manifest_yaml.load(chunk))
            items = _list(doc.get("items")) if doc.get("kind") == "List" else [doc]
            if count+len(items) > MAX_OBJECTS:
                raise Fault("Kubernetes 资源数超限")
            count += len(items)
        except (ValueError, RecursionError) as exc:
            ctx.metadata_only = True
            reason = str(exc) if isinstance(exc, Fault) else "清单编码、结构或标量无效"
            ctx.add("server", "k8s_diagnostic", dict(document=number, partial=True, reason=reason), line=position)
            continue
        for index, item in enumerate(items):
            ctx.check()
            item = _object(item)
            if item.get("kind") in ("Secret", "Config") or "users" in item and (
                    "contexts" in item or "clusters" in item):
                ctx.metadata_only = True
            try:
                _resource(ctx, item, number, position, index, budget)
            except Fault as exc:
                ctx.add("server", "k8s_diagnostic", dict(document=number, item=index, partial=True,
                                                        reason=str(exc)), line=position)


def _boundaries(text):
    for sep in SEPARATOR.finditer(text):
        yield sep.start(), min(len(text), sep.end()+1)
    yield len(text), len(text)


def analyze(ctx):
    kind = getattr(ctx, "container_kind", None)
    if not kind:
        return False
    if kind == "whiteout":
        _whiteout(ctx)
        return True
    if kind in ("iis_w3c", "common_combined"):
        with verified_stream(ctx.ws, ctx.node, ctx.check) as stream:
            records, summary = _web(ctx, stream, kind)
        for offset, row in records:
            ctx.add("server", "web_access_log", row, line=row["line"], offset=offset)
        ctx.add("server", "web_log_summary", summary)
        return True
    with verified_stream(ctx.ws, ctx.node, ctx.check) as stream:
        raw = stream.read(MANIFEST_BYTES+1)
    try:
        if len(raw) > MANIFEST_BYTES:
            raise Fault("清单超过 4 MiB 限制")
        text = raw.decode("utf-8-sig")
        if kind == "kubernetes":
            _manifests(ctx, text)
        else:
            _docker(ctx, kind, _object(manifest_yaml.json_data(text)))
    except (ValueError, RecursionError) as exc:
        if kind == "kubernetes":
            ctx.metadata_only = True
        reason = str(exc) if isinstance(exc, Fault) else "清单格式或编码无效"
        label = "k8s_diagnostic" if kind == "kubernetes" else "docker_diagnostic"
        ctx.add("server", label, dict(partial=True, reason=reason))
    return True


def reconcile_services(ws, current):
    """Join committed, current entities after all concurrent operators finish, including replacement imports."""
    with ws.transaction():
        db = ws.db
        if not db.execute("SELECT 1 FROM entities WHERE kind='k8s_resource' LIMIT 1").fetchone():
            return
        sql = f"""SELECT e.id,e.uri,json_extract(e.body,'$.line'),json_extract(e.body,'$.data.kind'),
                         json_extract(e.body,'$.data.namespace'),json_extract(e.body,'$.data.name'),
                         json_extract(e.body,'$.data.document'),json_extract(e.body,'$.data.item'),
                         json_extract(e.body,'$.data.labels'),json_extract(e.body,'$.data.selector')
                  FROM entities e JOIN nodes n USING(uri)
                  WHERE e.kind='k8s_resource' AND n.is_current=1 AND {current}"""
        targets, labels = [], defaultdict(list)
        limit, references = 200000, 65536
        complete = True
        for ident, uri, _, kind, ns, name, number, index, raw, _ in db.execute(
                sql+" AND json_extract(e.body,'$.data.kind')!='Service' ORDER BY e.uri,e.rowid"):
            if kind not in WORKLOADS or not raw:
                continue
            attributes = json.loads(raw)
            if not attributes:
                continue
            limit -= len(attributes)
            if len(targets) >= 16384 or limit < 0:
                complete = False
                break
            for key, value in attributes.items():
                labels[ns, key, value].append(len(targets))
            targets.append((attributes, dict(id=ident, uri=uri, kind=kind, name=name, document=number, item=index)))

        # Read the old edge IDs separately. Replacing a source removes its old rows on publish.
        old = {key: uri for key, uri in db.execute("""SELECT e.id,e.uri FROM entities e JOIN nodes n USING(uri)
                    WHERE e.kind='k8s_service_target' AND n.is_current=1""")}
        changed = set()
        work = 4000000
        for ident, uri, line, _, ns, name, number, index, _, raw in db.execute(
                sql+" AND json_extract(e.body,'$.data.kind')='Service' ORDER BY e.uri,e.rowid"):
            selector = json.loads(raw) if raw else None
            matches = []
            status = "no_selector" if selector == {} else "invalid_selector"
            if selector:
                bucket = min((labels.get((ns, k, v), ()) for k, v in selector.items()), key=len)
                work -= len(bucket)*len(selector)
                if not complete or work < 0:
                    status = "partial"
                else:
                    matches = [targets[i][1] for i in bucket if selector.items() <= targets[i][0].items()]
                    status = "multiple" if len(matches) > 1 else "unique" if matches else "no_match"
            sample = matches[:min(1024, references)]
            references -= len(sample)
            data = dict(namespace=ns, service_name=name, service_id=ident, document=number, item=index,
                        selector=selector, match_status=status, match_count=None if status == "partial" else len(matches),
                        targets=sample, partial=status == "partial" or len(sample) < len(matches))
            if status == "unique":
                target, = matches
                data.update(target_kind=target["kind"], target_name=target["name"], target_uri=target["uri"])
            fact = dict(track="server", type="k8s_service_target", data=data, offset=0, line=line)
            key = hashlib.sha256(encode([uri, ident, fact])).hexdigest()[:20]
            if old.pop(key, None) is None:
                db.execute("INSERT INTO entities VALUES(?,?,?,?,?)", (key, uri, "server", fact["type"], encode(fact).decode()))
                changed.add(uri)
        if old:
            db.executemany("DELETE FROM entities WHERE id=?", ((k,) for k in old))
            changed.update(old.values())
        if changed:
            ws.put("search_meta", "entities", ws.get("search_meta", "entities", 0)+1)
            for uri in changed:
                if meta := ws.get("analysis", uri):
                    meta["facts"] = db.execute("SELECT count(*) FROM entities WHERE uri=?", (uri,)).fetchone()[0]
                    ws.put("analysis", uri, meta)
