"""Static Mini Program inventories. Package paths never become host paths or executable code."""
from __future__ import annotations

import hashlib
import re
import struct
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from ..protocol import encode
from .archives import network_literals, safe_path
from .expansion import MAX_DEPTH
from .members import verified_stream
from .nested import json_value

TRACK = "binary_program"
MIB = 1024**2
HEADER = struct.Struct(">BIIIB")
MAX_DIRECTORY = 4*MIB
MAX_MEMBERS = 4096
MAX_DATA = 128*MIB
CONFIG_NAMES = {"app-config.json", "app.json", "project.config.json"}
MAX_CONFIGS = 64
CONFIG_BYTES = 8*MIB
SCRIPT_BYTES = 16*MIB
MAX_SCRIPT = 2*MIB
MAX_HITS = 2048
APP_ID = re.compile(rb"(?<![a-zA-Z0-9])wx[0-9a-fA-F]{16}(?![a-zA-Z0-9])")
ENDPOINT = re.compile(rb"""(?i)(?:https|wss)://[^\x00-\x20"'<>\\\x60{}]{1,2048}""")
TOKEN = re.compile(rb"""//|/\*|<!--|[a-zA-Z_$][\w$]*|[^\s]""")
LINE_END = re.compile(rb"[\r\n]|\xe2\x80[\xa8\xa9]")
QUOTE_END = {c: re.compile(rb"\\[\s\S]|"+bytes([c])) for c in b"'\"\x60"}
ENV = re.compile(rb"(?:env|env_?id|cloud_?env(?:_?id)?)", re.I)
ASSIGNMENT = re.compile(rb"(?:[a-z0-9_$]{0,80})?(?:api_?key|token)", re.I)


class Invalid(Exception):
    def __init__(self, reason, offset, entry=None):
        super().__init__(reason)
        self.offset, self.entry = offset, entry


def matches(ctx):
    head = ctx.head
    return (ctx.node["name"].lower().endswith(".wxapkg") or head.startswith(b"V1MMWX")
            or head[:1] == b"\xbe" and head[13:14] == b"\xed")


def _encrypted(node):
    # Only the six-byte envelope is identified. Do not read ciphertext as plaintext lengths.
    path = node["relative"] if node["source"] else node["path"]
    candidates = list(dict.fromkeys(m[0].decode() for m in APP_ID.finditer(path.encode())))
    data = dict(header="V1MMWX", version="V1", header_length=6, declared_length=None,
                size=node["size"], encrypted=True, requires_decrypted_derivative=True,
                reason="请先提供已解密的派生件，未将密文解释为明文目录")
    if candidates:
        data["appid_candidates"] = candidates
        if len(candidates) == 1:
            data["appid"] = candidates[0]
    return data


def directory(stream, size, check):
    head = stream.read(HEADER.size)
    if len(head) != HEADER.size:
        raise Invalid("wxapkg 头截断", len(head))
    magic, edition, length, body, marker = HEADER.unpack(head)
    if magic != 0xbe or marker != 0xed:
        raise Invalid("wxapkg 双标记无效", 0 if magic != 0xbe else 13)
    start = HEADER.size+length
    end = start+body
    if not 4 <= length <= MAX_DIRECTORY or body > MAX_DATA or end > size:
        raise Invalid("wxapkg 目录、数据段长度越界或超过预算", 5)
    raw = stream.read(length)
    if len(raw) != length:
        raise Invalid("wxapkg 目录被截断", HEADER.size+len(raw))
    count = int.from_bytes(raw[:4], "big")
    if count > MAX_MEMBERS or count*13+4 > length:
        raise Invalid("wxapkg 成员数量超限或目录无法容纳", HEADER.size)
    members, names = [], set()
    cursor, total = 4, 0
    for entry in range(1, count+1):
        check()
        at = HEADER.size+cursor
        width = int.from_bytes(raw[cursor:cursor+4], "big")
        cursor += 4
        if not 1 <= width <= 4096 or cursor+width+8 > length:
            raise Invalid("wxapkg 文件名或目录记录越界", at, entry)
        try:
            name = raw[cursor:cursor+width].decode("utf8")
        except UnicodeDecodeError as exc:
            raise Invalid("wxapkg 文件名不是 UTF-8", at+4+exc.start, entry) from exc
        # One leading slash denotes the virtual package root in standard producer output.
        path = name.removeprefix("/")
        if not safe_path(path) or str(PurePosixPath(path)) != path or path in names:
            raise Invalid("wxapkg 成员路径不安全、非规范或重复", at+4, entry)
        names.add(path)
        cursor += width
        offset, n = struct.unpack_from(">II", raw, cursor)
        if not start <= offset <= offset+n <= end:
            raise Invalid("wxapkg 成员越出声明数据段", HEADER.size+cursor, entry)
        cursor += 8
        total += n
        if total > body or total > MAX_DATA:
            raise Invalid("wxapkg 累计成员字节超过数据段或预算", at, entry)
        members.append(dict(entry=entry, entry_offset=at, name=name, path=path, offset=offset, length=n))
    if cursor != length:
        raise Invalid("wxapkg 目录尾部存在未解释字节", HEADER.size+cursor)
    previous = start
    for item in sorted(members, key=lambda row: row["offset"]):
        if item["length"]:
            if item["offset"] < previous:
                raise Invalid("wxapkg 成员数据区重叠", item["entry_offset"], item["entry"])
            previous = item["offset"]+item["length"]
    return dict(size=size, edition=edition, info_list_length=length, data_length=body,
                data_offset=start, member_count=count, member_bytes=total, unclaimed_bytes=body-total,
                trailing_bytes=size-end, encrypted=False, partial=False), members


def _tokens(raw, check):
    """Yield byte spans of identifiers, delimiters and whole string literals, skipping comments."""
    pos = steps = 0
    while found := TOKEN.search(raw, pos):
        if steps % 1024 == 0:
            check()
        steps += 1
        pos, token = found.end(), found[0]
        if token == b"//":
            line_end = LINE_END.search(raw, pos)
            if line_end is None:
                return
            pos = line_end.end()
        elif token in (b"/*", b"<!--"):
            close = b"*/" if token == b"/*" else b"-->"
            end = raw.find(close, pos)
            if end < 0:
                return
            pos = end+len(close)
        elif token[0] in QUOTE_END:
            start = pos
            for match in QUOTE_END[token[0]].finditer(raw, start):
                if match[0] == token:
                    yield start, raw[start:match.start()], True
                    pos = match.end()
                    break
            else:
                return
        else:
            yield found.start(), token, False


def _endpoint(value):
    try:
        url = value.decode("utf8")
        parsed = urlsplit(url)
        if parsed.username is not None or not parsed.hostname or parsed.port == 0:
            return None
        host = parsed.hostname
        if not re.fullmatch(r"[0-9a-zA-Z.:-]{1,253}", host):
            return None
    except (ValueError, UnicodeError):
        return None
    # Use the archive recognizer for HTTPS. WebSocket literals need their own scheme.
    network = network_literals(value)
    result = dict(domain=host, scheme=parsed.scheme, addresses=network["addresses"])
    if parsed.query or parsed.fragment:
        url = url.partition("?")[0].partition("#")[0]
        result["has_parameters"] = True
    result["url"] = url
    return result


def literals(raw, check):
    """Static references only. Positions are in the original UTF-8 member, not decoded characters."""
    key = separator = None
    for at, token, quoted in _tokens(raw, check):
        if quoted:
            assigned = key and separator in (b"=", b":") and len(token) > 0
            if assigned and ASSIGNMENT.fullmatch(key[1]):
                yield "wxapkg_assignment", key[0], dict(variable=key[1].decode(), candidate=True)
            # A single literal can also contain independent public references.
            if assigned and ENV.fullmatch(key[1]) and re.fullmatch(rb"[\w.-]{1,160}", token):
                yield "wxapkg_cloud_env", at, dict(env=token.decode(), candidate=True)
            for found in APP_ID.finditer(token):
                yield "wxapkg_appid", at+found.start(), dict(appid=found[0].decode())
            if b"\\/" in token:
                # Escaped separators are normalized only for URL parsing, never for locating the member.
                matches = re.finditer(rb"""(?i)(?:https|wss):(?:\\?/){2}[^\x00-\x20"'<>\x60{}]{1,2048}""", token)
            else:
                matches = ENDPOINT.finditer(token)
            for match in matches:
                # Interpolation or an unsupported escape changes the rest of the URL.
                if match.end() < len(token) and (len(match[0]) >= 2048 or token[match.end()] in b"{\\}"):
                    continue
                value = match[0].replace(b"\\/", b"/")
                if b"\\" not in value and (info := _endpoint(value)):
                    yield "wxapkg_endpoint", at+match.start(), dict(info, literal_length=len(match[0]))
        if not quoted and token in (b"=", b":") and separator is None:
            separator = token
        else:
            key = (at, token) if len(token) <= 96 else None
            separator = None


def _member(stream, item, keep, check):
    stream.seek(item["offset"])
    remaining = item["length"]
    sha, prefix = hashlib.sha256(), bytearray()
    while remaining:
        check()
        part = stream.read(min(remaining, 256*1024))
        if not part:
            raise Invalid("wxapkg 成员截断", stream.tell(), item["entry"])
        sha.update(part)
        if len(prefix) < keep:
            prefix.extend(part[:keep-len(prefix)])
        remaining -= len(part)
    item["sha256"] = sha.hexdigest()
    return bytes(prefix)


def _config(raw):
    doc = json_value(raw)
    if not isinstance(doc, dict):
        raise ValueError
    keys = ("pages", "entryPagePath", "subPackages", "subpackages", "tabBar", "permission", "networkTimeout",
            "appid", "projectname", "miniprogramRoot")
    info = {key: doc[key] for key in keys if key in doc}
    routes, remaining = [], MIB

    def add(path, root=""):
        nonlocal remaining
        if not isinstance(path, str) or not isinstance(root, str):
            return
        cost = len(root)+len(path)+1
        if len(routes) >= 4096 or cost > remaining:
            info["routes_partial"] = True
            return
        remaining -= cost
        routes.append(root.rstrip("/")+"/"+path.lstrip("/") if root else path)

    if isinstance(doc.get("pages"), list):
        for page in doc["pages"]:
            add(page)
    for field in ("subPackages", "subpackages"):
        if isinstance(doc.get(field), list):
            for pkg in doc[field]:
                if isinstance(pkg, dict) and isinstance(pkg.get("pages"), list):
                    for page in pkg["pages"]:
                        add(page, pkg.get("root"))
    info["routes"] = routes
    return info


class Package:
    def __init__(self, ctx):
        self.ctx = ctx
        self.members, self.configs, self.hits = [], [], []
        self.output_left = 8*MIB
        self.script_left, self.config_left = SCRIPT_BYTES, CONFIG_BYTES
        self.issues = []

    def partial(self, member, reason):
        member["partial"] = True
        if len(self.issues) < 24:
            self.issues.append(dict(entry=member["entry"], reason=reason))

    def script(self, item, raw):
        item["script_scanned"] = len(raw)
        self.script_left -= len(raw)
        if len(raw) < item["length"]:
            self.partial(item, "脚本采样达到字节上限")
        for label, local, data in literals(raw, self.ctx.check):
            if len(self.hits) >= MAX_HITS:
                self.partial(item, "静态引用达到条数上限")
                break
            data.update(member=item["path"], member_offset=local, entry=item["entry"])
            cost = len(encode(data))
            if cost > self.output_left:
                self.partial(item, "静态引用达到输出字节上限")
                break
            self.output_left -= cost
            self.hits.append((label, data, item["offset"]+local))

    def config(self, item, raw):
        if len(raw) != item["length"] or len(self.configs) >= MAX_CONFIGS:
            self.partial(item, "配置大小、条数或累计字节超限")
            return
        self.config_left -= len(raw)
        try:
            data = _config(raw)
        except (ValueError, RecursionError):
            self.partial(item, "配置 JSON 无效、重复键或嵌套过深")
            return
        if data.get("routes_partial"):
            self.partial(item, "路由汇总超限")
        data.update(member=item["path"], entry=item["entry"], sha256=item["sha256"])
        cost = len(encode(data))
        if cost > self.output_left:
            self.partial(item, "配置投影超过字节预算，请回读派生件")
            data = dict(member=item["path"], entry=item["entry"], sha256=item["sha256"], partial=True)
        else:
            self.output_left -= cost
        self.configs.append((item, data, raw))

    def inspect(self, stream):
        self.summary, self.members = directory(stream, self.ctx.node["size"], self.ctx.check)
        for item in self.members:
            path = PurePosixPath(item["path"].lower())
            config = path.name in CONFIG_NAMES
            script = path.suffix in (".js", ".mjs", ".html", ".htm", ".wxs") or "workers" in path.parts
            keep = 0
            if config and item["length"] <= min(2*MIB, self.config_left) and len(self.configs) < MAX_CONFIGS:
                keep = item["length"]
            elif script and not config:
                keep = min(MAX_SCRIPT, self.script_left)
            raw = _member(stream, item, keep, self.ctx.check)
            if config:
                self.config(item, raw)
            elif script:
                self.script(item, raw)

    def publish(self):
        ctx = self.ctx
        budget = getattr(ctx, "archive_budget", None)
        children = []
        with ctx.ws.transaction():
            for item, data, raw in self.configs:
                ctx.check()
                if (getattr(ctx, "archive_depth", 0) >= MAX_DEPTH or
                        budget and (budget.left < len(raw) or budget.entries <= 0)):
                    self.partial(item, "外层归档剩余预算或嵌套深度不允许派生")
                    data["partial"] = True
                    continue
                path = item["path"]
                namespace = hashlib.sha256(encode(["wxapkg-config", path])).hexdigest()[:32]
                proof = dict(operation="wxapkg-config", member=path, entry=item["entry"], offset=item["offset"],
                             length=len(raw), edition=self.summary["edition"], original_name=item["name"])
                child = ctx.ws.derive(ctx.node["uri"], PurePosixPath(path).name, lambda out: out.write(raw),
                                      "json", relative=path, namespace=namespace, metadata=proof)
                if budget:
                    budget.entries -= 1
                    budget.left -= len(raw)
                    budget.written += len(raw)
                data["derived"] = item["derived"] = child["uri"]
                children.append(child)
        ctx.members.extend(children)
        self.summary.update(partial=bool(self.issues), issues=self.issues, derived_configs=len(children),
                            static_references=len(self.hits), script_bytes=SCRIPT_BYTES-self.script_left)
        ctx.add(TRACK, "wxapkg", self.summary)
        for item in self.members:
            ctx.add(TRACK, "wxapkg_member", item, offset=item["offset"])
        for item, data, _ in self.configs:
            ctx.add(TRACK, "wxapkg_config", data, offset=item["offset"])
        for label, data, offset in self.hits:
            ctx.add(TRACK, label, data, offset=offset)


def analyze(ctx):
    package = Package(ctx)
    diagnosis = None
    with verified_stream(ctx.ws, ctx.node, ctx.check) as stream:
        if stream.read(6) == b"V1MMWX":
            diagnosis = "wxapkg_encrypted", _encrypted(ctx.node), 0
        else:
            stream.seek(0)
            try:
                package.inspect(stream)
            except Invalid as exc:
                diagnosis = "wxapkg_invalid", dict(reason=str(exc), size=ctx.node["size"],
                                                   entry=exc.entry, partial=True), exc.offset
    if diagnosis:
        kind, data, at = diagnosis
        ctx.add(TRACK, kind, data, offset=at)
    else:
        package.publish()
