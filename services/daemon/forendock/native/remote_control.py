"""Remote desktop configuration and session observations from registered, static files."""
from __future__ import annotations

import codecs
import io
import ipaddress
import re

from ..protocol import Fault, encode
from ..timeline import time_fields
from .members import verified_stream

CONFIG_BYTES = 1024**2
LOG_BYTES = 8*1024**2
MAX_LOG_OUTPUT = 8*1024**2
MAX_FIELDS = 8192
MAX_LINES = 50000
MAX_EVENTS = 2048
MAX_LINE = 16384


class _LineLimit(Fault):
    """Do not confuse a sampling boundary with a cancelled case."""


BRANDS = {
    "ToDesk": re.compile(r"(?i)(?<![a-z])todesk(?:client|service|server|host)?(?![a-z])"),
    "SunLogin": re.compile(r"(?i)(?<![a-z])sunlogin(?:client|service|remote|server)?(?![a-z])|向日葵"),
    "AnyDesk": re.compile(r"(?i)(?<![a-z])anydesk(?![a-z])"),
    "TeamViewer": re.compile(r"(?i)(?<![a-z])teamviewer(?![a-z])"),
}
TEAM_FILES = {"connections_incoming.txt": "incoming", "connections.txt": "outgoing"}
ANY_TRACES = {"ad.trace", "ad_svc.trace", "connection_trace.txt"}
CONFIGS = {"config.ini", "client.ini", "config.conf", "todesk.ini", "sunlogin.ini", "sunloginclient.ini",
           "sunlogin_service.ini", "teamviewer.ini", "system.conf", "user.conf", "service.conf"}
KEYS = {
    "local_id": {"id", "deviceid", "devicecode", "clientid", "clientcode", "localid", "localcode", "localclientid",
                 "localdeviceid", "localdevicecode", "fastcode", "sunlogincode", "todeskid", "adanynetid",
                 "本机识别码", "设备代码", "设备码", "识别码"},
    "version": {"version", "clientversion", "appversion", "productversion", "版本"},
    "account": {"account", "loginaccount", "loginuser", "loginname", "username", "useraccount",
                "accountname", "bindaccount", "boundaccount", "binduser", "accountid", "绑定账号", "登录账号"},
    "phone": {"phone", "mobile", "telephone", "loginphone", "mobilephone", "phonenumber", "手机号"},
    "email": {"email", "mail", "loginemail", "usermail", "邮箱"},
    "alias": {"alias", "adanynetalias", "adanynetmyalias", "aduseralias", "别名"},
    "hostname": {"hostname", "computername", "devicename", "adanynethostname", "主机名"},
}
CONFIG_KEY = {name: field for field, aliases in KEYS.items() for name in aliases}
PASSWORD_KEYS = {"temppassword", "temporarypassword", "securitypassword", "safepassword", "temppass",
                 "tempauthpass", "authpass", "permanentpassword", "securitypass", "temppwd", "safepwd",
                 "securitypwd", "password", "临时密码", "安全密码"}
STAMP = re.compile(
    r"(?<!\d)(?P<date>\d{4}[-/.]\d\d[-/.]\d\d|\d\d[.-]\d\d[.-]\d{4})[ T]"
    r"(?P<time>\d\d:\d\d:\d\d(?:[.,]\d{1,9})?)(?![.,]?\d)"
    r"(?P<zone>[ ]?(?:(?:Z|UTC)(?:[ ]?[+-]\d{1,4}(?::\d{1,2}){0,2})?|[+-]\d{1,4}(?::\d{1,2}){0,2}))?"
    r"(?![a-zA-Z0-9]|[+-]\d|:\d)", re.I)
INCOMING = re.compile(r"(?i)\b(?:incoming|inbound|accept(?:ed|ing)? (?:a )?(?:remote )?connection|"
                      r"(?:connect(?:ed|ion)?|session|request) from|controlled by)\b|被控|被动连接|"
                      r"远程连接本机|连接到本机|接入|连入|接受连接|被连接")
OUTGOING = re.compile(r"(?i)\b(?:outgoing|outbound|(?:connect(?:ed|ing|ion)?|session|request) to|"
                      r"initiat(?:e|ing|ed) (?:a )?(?:connection|session))\b|主控|主动连接|发起(?:远控|连接|会话)|远程连接其他")
DISCONNECT = re.compile(r"(?i)\b(?:disconnect(?:ing|ed)?|ended|closed|terminated|session end|close session)\b"
                        r"|断开|断连|结束会话|会话结束|连接关闭")
FAILURE = re.compile(r"(?i)\b(?:fail(?:ed|ure)?|denied|rejected|refused|timeout|unsuccessful)\b|失败|拒绝|超时")
CONNECTED = re.compile(r"(?i)\b(?:connected|established|accepted|success(?:ful(?:ly)?)?|started)\b|"
                       r"连接成功|建立连接|连接建立|会话建立|接入成功|远控成功")
REQUEST = re.compile(r"(?i)\b(?:request(?:ed)?|connecting|attempt)\b|请求|尝试")
SESSION = re.compile(r"(?i)\b(?:connect(?:ion)?|remote|session|remote_control)\b|连接|会话|远控|控制|连入|接入")
TRANSFER = re.compile(r"(?i)\b(?:file[ _-]?transfer|send(?:ing)?[ _-]?file|receiv(?:e|ing)[ _-]?file|"
                      r"download(?:ed)?|upload(?:ed)?)\b|文件传输|传输文件|发送文件|接收文件|上传文件|下载文件")
PEER = re.compile(r"(?i)(?<![\w])(?:peer|remote|partner|target|client|device|from|to)"
                  r"(?:[ _-]?(?:client|device|desk|anydesk))?(?:[ _-]?(?:id|code))?[\"']?\s*[:=：]\s*"
                  r"[\"']?([\w@.-]{1,128})|(?:对端|对方|目标|远端)(?:设备)?(?:ID|识别码|代码|码)?"
                  r"\s*[:=：]\s*([\w@.-]{1,128})")
PEER_NUMBER = re.compile(r"(?i)(?:\b(?:from|to|peer|partner|remote id|client id|device id|desk|"
                         r"(?:session|connection) request|incoming connection|outgoing connection)\b|"
                         r"来自|连接到|连接设备|对端|识别码)\s{0,12}[:=：]?\s{0,12}(?:the )?(?:desk |client |device )?"
                         r"[#\[(]?(\d{5,18}|\d{3}(?: \d{3}){2,3})(?![\d.:])")
LOCAL_LABEL = re.compile(r"(?i)(?:local|my|server|relay)[ _-]*$")
ENDPOINT = re.compile(r"(?i)(?<![\w])(?:(?:peer|remote|partner|target|source)[ _-]?)?"
                      r"(?:ip(?:[ _-]?address)?|addr(?:ess)?|endpoint)[\"']?\s*[:=：]\s*[\"']?"
                      r"(\[[0-9a-f:.]{2,48}\]|[0-9a-f:.]{2,48})(?::(\d{1,5}))?")
IPV4 = re.compile(r"(?<![\d.])((?:\d{1,3}\.){3}\d{1,3})(?::(\d{1,5}))?(?![\d.])")
PORT = re.compile(r"(?i)(?<!\w)(?:(?:remote|peer)[ _-]?)?port\s*[:=：]\s*(\d{1,5})(?!\d)")
HOST = re.compile(r"(?i)(?<!\w)(?:(?:peer|remote|partner)[ _-]?)?(?:host(?:name)?|computer(?:name)?|主机名)"
                  r"\s*[:=：]\s*[\"']?([\w.-]{1,255})")
SESSION_ID = re.compile(r"(?i)(?<!\w)(?:session[ _-]?id|sid|会话ID)\s*[:=：]\s*([\w{}.-]{1,128})")
FILE_PATH = re.compile(r"""(?ix)(?:\b(?:file(?:[ _-]?path)?|path|src|dst)|文件(?:路径)?|路径)\s*[:=：]\s*+
                        (?:"([^"]+)"|'([^']+)'|(.+?)(?=\s{1,12}[\w.-]{1,40}\s{0,12}[:=]|[,;]\s{0,12}\w{1,40}=|$))""")
ABSOLUTE = re.compile(r"""(?i)(?:[a-z]:[\\/]|\\\\|/)[^"'\t\r\n]+""")


def _key(value):
    return re.sub(r"[ ._-]", "", value.casefold())


def _one_brand(value):
    found = [name for name, marker in BRANDS.items() if marker.search(value)]
    return found[0] if len(found) == 1 else None


def _configuration(brand, lines):
    entries, props, labels, statuses = [], {}, {}, {}
    section = ""
    remaining = 4*CONFIG_BYTES
    for line, raw in lines:
        text = raw.strip()
        if not text or text.startswith(("#", ";")):
            continue
        if text.startswith("[") and text.endswith("]"):
            section = text[1:-1]
            continue
        key, sep, value = raw.partition("=")
        key = key.strip()
        if not sep or not key:
            continue
        entry = dict(section=section, key=key, value=value, line=line)
        remaining -= len(encode(entry))
        if len(entries) >= MAX_FIELDS or remaining < 0:
            raise Fault(f"远控配置第 {line} 行超过键值或展开预算")
        entries.append(entry)
        props.setdefault(key, []).append(value)
        normalized = _key(key)
        if field := CONFIG_KEY.get(normalized):
            labels.setdefault(field, []).append(value.strip())
        if normalized in PASSWORD_KEYS:
            statuses.setdefault(key, []).append(bool(value.strip()))
    names = {_key(k) for k in props}
    if not brand:
        candidates = {_one_brand(s) for s in {e["section"] for e in entries}}
        if any(k.casefold().startswith(("ad.anynet.", "ad.user.")) for k in props):
            candidates.add("AnyDesk")
        if "todeskid" in names or ("clientid" in names and
                                   names.intersection({"tempauthpass", "temppassword", "securitypassword"})):
            candidates.add("ToDesk")
        if "sunlogincode" in names or ("fastcode" in names and "account" in labels):
            candidates.add("SunLogin")
        candidates.discard(None)
        if len(candidates) == 1:
            brand, = candidates
    if not brand or not ({"local_id", "alias", "account", "email", "phone"} & labels.keys()):
        return None
    # Entries carry exact section/key spelling, repetition and value whitespace.
    # A conflicting local ID must not be silently resolved using row order.
    data = dict(product=brand, entries=entries, properties={k: v[0] if len(v) == 1 else v for k, v in props.items()})
    for field, values in labels.items():
        unique = list(dict.fromkeys(values))
        if len(unique) == 1:
            data[field] = unique[0]
        else:
            data.setdefault("conflicts", {})[field] = unique
    if statuses:
        data["password_configured"] = {k: v[0] if len(v) == 1 else v for k, v in statuses.items()}
    return data


def _stamp(match, prefix=""):
    date = match["date"]
    if date[2] in ".-":
        day, month, year = date.split(date[2])
        date = f"{year}-{month}-{day}"
    zone = (match["zone"] or "").replace(" ", "").upper()
    if hours := re.fullmatch(r"UTC([+-])(\d{1,2})", zone):
        zone = f"{hours[1]}{hours[2].zfill(2)}:00"
    else:
        zone = "Z" if zone == "UTC" else zone.removeprefix("UTC")
    normalized = date.replace("/", "-").replace(".", "-")+"T"+match["time"]+zone
    fields = time_fields(match[0], normalized=normalized)
    return {prefix+k: v for k, v in fields.items()}


def _team(line, name):
    dates = list(STAMP.finditer(line))
    if len(dates) != 2:
        return None
    prefix = line[:dates[0].start()].strip(" \t,;")
    match = re.fullmatch(r"(\d{5,18}|\d{3}(?: \d{3}){2,3})[\s,;]+(.{1,255})", prefix)
    if not match or not re.fullmatch(r"[\s,;|]+", line[dates[0].end():dates[1].start()]):
        return None
    fields = dict(product="TeamViewer", action="session", direction=TEAM_FILES[name],
                  peer_id=match[1], hostname=match[2].strip(), **_stamp(dates[0]), **_stamp(dates[1], "end_"))
    if ident := re.search(r"\{[0-9a-fA-F-]{36}\}", line[dates[1].end():]):
        fields["session_id"] = ident[0]
    return fields


def _endpoint(line):
    for pattern in (ENDPOINT, IPV4):
        for found in pattern.finditer(line):
            before = line[max(0, found.start(1)-40):found.start(1)]
            if re.search(r"""(?i)(?:local|server|relay)[ _-]?(?:ip|address)?["']?\s*[:=]\s*["']?$""", before):
                continue
            address, port = found.groups()
            if address.count(":") == 1 and "." in address:
                address, port = address.split(":")
            address = address.strip("[]")
            try:
                ipaddress.ip_address(address)
            except ValueError:
                continue
            fields = {"peer_ip": address}
            if not port and (match := PORT.search(line)):
                port = match[1]
            if port and port.isascii() and port.isdigit() and 0 < int(port) <= 65535:
                fields["peer_port"] = int(port)
            return fields
    return {}


def _peer(line):
    # Do not turn the local ClientID into the remote peer on a two-endpoint line.
    candidates, generic = [], []
    for match in PEER.finditer(line):
        if LOCAL_LABEL.search(line[max(0, match.start()-16):match.start()]):
            continue
        ident = match[1] or match[2]
        if IPV4.fullmatch(ident):
            continue
        target = generic if match[0].casefold().startswith(("client", "device")) else candidates
        target.append(ident)
    if not candidates:
        for match in PEER_NUMBER.finditer(line):
            if not LOCAL_LABEL.search(line[max(0, match.start()-16):match.start()]):
                candidates.append(match[1])
    ids = list(dict.fromkeys(candidates or generic))
    if len(ids) == 1:
        return {"peer_id": ids[0]}
    return {"peer_conflicts": ids} if ids else {}


def _observation(brand, line):
    first = STAMP.search(line)
    # Some labelled logs place peer and direction before start_time.
    content = line[:first.start()]+" "+line[first.end():] if first else line
    incoming, outgoing = bool(INCOMING.search(content)), bool(OUTGOING.search(content))
    direction = "unknown" if incoming == outgoing else ("incoming" if incoming else "outgoing")
    fields = _endpoint(content)
    fields.update(_peer(content))
    if host := HOST.search(content):
        fields["hostname"] = host[1]
    if sid := SESSION_ID.search(content):
        fields["session_id"] = sid[1]
    if not first and (direction == "unknown" or "peer_id" not in fields):
        return None
    if TRANSFER.search(content):
        if path := FILE_PATH.search(content):
            fields["path"] = next(val for val in path.groups() if val is not None)
        elif path := ABSOLUTE.search(content):
            fields["path"] = path[0].rstrip()
        if not fields:
            return None
        action = "transfer"
    else:
        if not (fields and (incoming or outgoing or "peer_id" in fields or "session_id" in fields)):
            return None
        if FAILURE.search(content):
            action = "failed"
        elif DISCONNECT.search(content):
            action = "disconnected"
        elif CONNECTED.search(content):
            action = "connected"
        elif REQUEST.search(content):
            action = "requested"
        elif SESSION.search(content) and (incoming or outgoing):
            action = "connection"
        else:
            return None
    stamp = _stamp(first) if first else {"timezone_explicit": False}
    fields.update(product=brand, action=action, direction=direction, **stamp)
    if first and (second := STAMP.search(line, first.end())):
        if re.search(r"(?i)\b(?:end|end_time|until|to)\s*[:=]?\s*$|结束时间\s*[:=：]?\s*$", line[:second.start()]):
            fields.update(_stamp(second, "end_"))
    return fields


def _lines(text):
    for i, raw in enumerate(io.StringIO(text, newline=""), 1):
        if i > MAX_LINES or len(raw) > MAX_LINE:
            raise _LineLimit(f"远控记录第 {i} 行超过行数或单行预算")
        yield i, raw.rstrip("\r\n")


def _decode(raw, partial):
    encodings = ("utf-16",) if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "gb18030")
    for encoding in encodings:
        try:
            text = codecs.getincrementaldecoder(encoding)().decode(raw, final=not partial)
        except UnicodeError:
            continue
        if partial:
            text = text[:max(text.rfind("\n"), text.rfind("\r"))+1]
        return text
    return None


def _link(event, opened):
    """Pair only a unique, explicit session ID within this file, never adjacent peers."""
    sid = event.get("session_id")
    if not sid or "peer_conflicts" in event:
        return
    if event["action"] == "connected":
        opened[sid] = None if sid in opened else event
    elif event["action"] == "disconnected" and (start := opened.pop(sid, None)):
        if any(start.get(k) and event.get(k) and start[k] != event[k] for k in ("peer_id", "peer_ip")):
            return
        if start["direction"] != event["direction"] and "unknown" not in (start["direction"], event["direction"]):
            return
        start["end_line"], event["start_line"] = event["line"], start["line"]
        for k in ("direction", "peer_id", "peer_ip", "hostname"):
            if event.get(k, "unknown") == "unknown" and k in start:
                event[k] = start[k]


def analyze(ctx):
    name = ctx.node["name"].casefold()
    config = name in CONFIGS
    if not config and not (name.endswith((".log", ".trace", ".txt")) or ".log." in name):
        return
    brand = _one_brand(ctx.node["relative"])
    if not brand and not ctx.node.get("source"):
        # A single-file import may have only a basename as its relative path.
        # Read path components of this registered file only, never enumerate siblings.
        brand = _one_brand("/".join(ctx.path.parts[-4:]))
    if name in TEAM_FILES:
        brand = "TeamViewer"
    elif name in ANY_TRACES:
        brand = "AnyDesk"
    elif not config and not brand:
        return
    if not brand and config:
        hints = ctx.head.lower().replace(b"\0", b"")
        if not _one_brand(hints.decode("utf-8", "ignore")) and not any(
                hint in hints for hint in (b"ad.anynet.", b"ad.user.", b"clientid", b"fastcode", b"sunlogincode", b"todeskid")):
            return
    limit = CONFIG_BYTES if config else LOG_BYTES
    with verified_stream(ctx.ws, ctx.node, ctx.check) as stream:
        raw = stream.read(limit+1)
    partial = len(raw) > limit
    text = _decode(raw[:limit], partial)
    if not text or "\0" in text:
        return
    if config:
        data = _configuration(brand, _lines(text))
        if data:
            ctx.add("computer", "remote_config", dict(data, partial=partial), line=data["entries"][0]["line"])
        return
    observations, opened, remaining = [], {}, MAX_LOG_OUTPUT
    try:
        for line, raw_line in _lines(text):
            if line % 128 == 1:
                ctx.check()
            if name in TEAM_FILES:
                event = _team(raw_line, name)
            else:
                event = _observation(brand, raw_line)
            if event is None:
                continue
            event.update(line=line, raw=raw_line)
            remaining -= len(encode(event))
            if len(observations) >= MAX_EVENTS or remaining < 0:
                partial = True
                break
            _link(event, opened)
            observations.append(event)
    except _LineLimit:
        if not observations:
            raise
        partial = True
    for event in observations:
        kind = "remote_transfer" if event["action"] == "transfer" else "remote_session"
        ctx.add("computer", kind, event, line=event["line"])
    if partial and observations:
        ctx.flag("远控日志达到采样预算，剩余行请回原文核对")
