"""Stream Android text inventories and XML. Scope is taken only from the registered logical path or row."""
from __future__ import annotations

import re
from collections import Counter
from pathlib import PurePosixPath
from xml.parsers import expat

from ..native.members import verified_stream
from ..timeline import instant, time_fields
from .activity import artifact,point
from .android import CHANGES,USAGE,path_scope,scope

# A single token may span many input blocks. Large fields stay reachable via their original range.
TOKEN_BYTES = 4*1024**2
WIFI_TIMES = ("LastConnected", "LastConnectedTime", "LastTimeConnected", "LastConnectedTimeMillis",
              "LastUpdatedTime", "UpdateTime", "CreationTime", "ConnectTime", "LastConnectionTime")
WIFI_DATA = {"SSID", "ConfigKey", "SecurityType", "MacRandomizationSetting", "RandomizedMacAddress",
             "IpAssignment", "LinkAddress", "LinkPrefixLength", "GatewayAddress", "DNSServers",
             "DnsServers", "RandomizedMacExpirationTime", *WIFI_TIMES}


class AndroidXMLIssue(Exception):
    """An input limit reported by a parser callback. Publication and cancellation errors propagate."""


def _preferences(path):
    # ADB uses short domain names under the package, including device-protected data.
    return ("shared_prefs" in path.parent.parts or
            len(path.parts) >= 4 and path.parts[0] == "apps" and path.parts[2] in {"sp", "d_sp"})


def classify(node,context,head):
    path = PurePosixPath(node["relative"].lower())
    dirs = set(path.parent.parts)
    if context["platform"] in {"ios","harmony","report","desktop_export"}:
        return
    name = path.name
    android = context["platform"]=="android" or bool(dirs & {"system","system_de","system_ce","usagestats"})
    if name=="build.prop" or re.search(rb"(?m)^ro\.(?:build\.|product\.)[a-zA-Z0-9_.-]+=",head):
        return "build"
    if name=="packages.list" or re.match(rb"^[\w.]+\.[\w.]+ [0-9]+ [01] /data/",head):
        return "list"
    if "dropbox" in dirs and re.match(r"system_(boot|restart)@[0-9]{13}",name):
        return "boot"
    if node["kind"]=="abx":
        return "xml"
    prefix = head.lstrip(b" \t\r\n\xef\xbb\xbf")
    if (name in {"packages.xml","userlist.xml","package-restrictions.xml","wificonfigstore.xml"}
            or re.search(rb"<WifiConfigStore(?:\s|>)",prefix[:2048])
            or (_preferences(path) or dirs & {"users","usagestats"}) and (prefix.startswith(b"<") or name.endswith(".xml"))
            or re.search(rb"<packages(?:\s[^>]*)?>\s*<(?:package|updated-package|shared-user)\s",prefix[:2048])
            or android and re.search(rb"<(?:packages|usagestats|package-restrictions|package-events|users|user|notifications|clipboard|settings)\b",prefix[:2048])):
        return "xml"


def _problem(batch,loc,reason,raw=None):
    batch.summary["partial"] = True
    artifact(batch,"android","android_unparsed",loc,raw or {},layout="Android text / 1",
             issues=[reason],record_status="unparsed")


def _text(ctx,batch,stream,kind):
    sample = {}
    line = offset = 0
    while data:=stream.readline(TOKEN_BYTES+1):
        batch.check()
        line += 1
        begin = offset
        offset += len(data)
        if len(data)>TOKEN_BYTES:
            while not data.endswith(b"\n") and (data:=stream.readline(TOKEN_BYTES)):
                batch.check()
                offset += len(data)
            _problem(batch,dict(line=line,offset=begin,end=offset),"超长行，按原始范围读取")
            continue
        loc = dict(line=line,offset=begin,end=offset)
        try:
            text = data.decode("utf-8-sig" if line==1 else "utf-8").rstrip("\r\n")
        except UnicodeError as exc:
            _problem(batch,dict(loc,error_offset=begin+exc.start),"非法 UTF-8，原始范围保留")
            continue
        if not text.strip() or text.lstrip().startswith("#"):
            continue
        if kind=="build":
            name,sep,value = text.partition("=")
            if not sep or not name.strip():
                _problem(batch,loc,"属性未使用键值分隔",dict(line=text))
                continue
            if len(sample)<128 and len(name)<=160 and len(value)<=512:
                sample[name] = value
            artifact(batch,"android","android_property",loc,dict(key=name,value=value,line=text),
                     fields=dict(key=name.strip()),body=value,layout="Android properties / 1")
        else:
            cols = text.split()
            names = ("package","uid","debuggable","data_dir","seinfo","gids","profileable_from_shell",
                     "version_code","profileable","installer")
            row = dict(zip(names,cols))
            uid = row.get("uid","")
            if not re.fullmatch("[0-9]{1,10}",uid) or "." not in cols[0]:
                _problem(batch,loc,"缺少包名或数字 UID",dict(line=text,tokens=cols))
                continue
            user,app = divmod(int(uid),100000)
            directory = path_scope(row.get("data_dir",""))
            fields = dict(row,android_user_id=user,app_id=app,directory_scope=directory)
            issues = ["缺少应用数据目录"] if len(cols)<4 else []
            if directory and directory!=scope(user):
                issues.append("数据目录与 UID 的用户空间不一致")
            artifact(batch,"android","android_package_list",loc,dict(line=text,tokens=cols),fields=fields,
                     space=scope(user),body=cols[0],package=cols[0],issues=issues,layout="Android packages.list / 1")
    if kind=="build":
        ctx.add("mobile","android_build",sample)


def _typed(tag,attrs,text,values):
    raw = attrs.get("value")
    if tag=="string":
        return text
    if tag=="boolean" and raw in ("true","false"):
        return raw=="true"
    if tag in ("int","long") and re.fullmatch(r"-?[0-9]{1,19}",raw or ""):
        n = int(raw)
        bits = 31 if tag=="int" else 63
        if -(2**bits)<=n<2**bits:
            return n
    if tag=="float" and re.fullmatch(r"[-+]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][-+]?[0-9]+)?",raw or ""):
        return raw
    if tag=="set":
        return values
    if tag=="null":
        return None
    raise ValueError


def _wifi(ctx, batch, entry):
    values, structure, loc = entry["wifi"], entry["structure"], entry["loc"]
    ssid, config = values.get("SSID"), values.get("ConfigKey")
    security = values.get("SecurityType")
    if security is None and isinstance(config, str):
        if isinstance(ssid, str) and ssid and config.startswith(ssid):
            security = config[len(ssid):] or None
        elif '"' in config:
            security = config.rsplit('"', 1)[-1] or None
    fields = dict(ssid=ssid, config_key=config, security_type=security,
                  mac_randomization_setting=values.get("MacRandomizationSetting"),
                  randomized_mac_address=values.get("RandomizedMacAddress"),
                  ip_assignment=values.get("IpAssignment"), ip_address=values.get("LinkAddress"),
                  prefix_length=values.get("LinkPrefixLength"), gateway=values.get("GatewayAddress"),
                  dns_servers=values.get("DNSServers", values.get("DnsServers", [])),
                  credential_fields=structure, xpath=loc["xpath"])
    when = None
    times = {}
    for k in WIFI_TIMES:
        raw = values.get(k)
        if raw in (None, 0, "0", -1, "-1"):
            continue
        unit = "ms" if isinstance(raw, int) or k.endswith("Millis") else "auto"
        time = time_fields(raw, unix_unit=unit)
        times[k] = time
        if "timestamp_utc" in time and not when:
            fields.update(time, time_column=k)
            sec, nano = instant(time["timestamp_utc"], "iso")
            when = dict(field=k, raw=raw, sec=sec, nano=nano, unit=time["time_basis"])
    fields["timestamps"] = times
    artifact(batch, "android", "mobile_wifi_config", loc, values, fields=fields, when=when, body=ssid,
             layout="Android WifiConfigStore / XML", issues=[] if ssid or config else ["网络缺少 SSID 与 ConfigKey"])
    ctx.add("mobile", "mobile_wifi_config", fields, offset=loc.get("offset", 0), line=loc.get("line"))


def _wifi_entry(ctx, batch, entry, stack, seen, text):
    name = entry["attrs"].get("name") or entry["tag"]
    if "wifi" in entry:
        seen["mobile_wifi_config"] += 1
        if seen["mobile_wifi_config"] > 2048:
            raise AndroidXMLIssue("WifiConfigStore 网络数超过预算")
        _wifi(ctx, batch, entry)
        return
    network = next((x for x in reversed(stack) if "wifi" in x), None)
    if network is None:
        return
    if entry["tag"] == "item" and stack[-1]["attrs"].get("name") in ("DNSServers", "DnsServers"):
        if len(stack[-1]["values"]) >= 64:
            raise AndroidXMLIssue("Wi-Fi DNS 列表超限")
        stack[-1]["values"].append(entry["attrs"].get("value", text))
        return
    if name in WIFI_DATA:
        value = entry["attrs"].get("value", text)
        if entry["tag"] == "string-array":
            value = entry["values"]
        elif entry["tag"] in ("int", "long", "boolean", "null"):
            try:
                value = _typed(entry["tag"], entry["attrs"], text, [])
            except ValueError:
                pass
        if len(str(value)) > 4096:
            raise AndroidXMLIssue("Wi-Fi 单字段长度超限")
        network["wifi"][name] = value
    elif name in {"PreSharedKey", "WEPKeys", "Password", "ClientPrivateKey", "PrivateKeyId",
                  "ClientCert", "CaCert", "WifiEnterpriseConfiguration", "Identity", "AnonymousIdentity"}:
        network["structure"][name] = dict(present=True, type=entry["tag"], is_null=entry["tag"] == "null")


def _xml(ctx,batch,stream,translated):
    parser = expat.ParserCreate()
    path = PurePosixPath(ctx.node["relative"].lower())
    stack,seen = [],Counter()
    metadata = {}
    usage_base = None
    sampled = 0
    parser.buffer_text = True

    def deny(*_):
        raise AndroidXMLIssue("不支持含 DTD 或外部实体的系统 XML")

    def start(name,attrs):
        nonlocal usage_base
        if len(stack)>=64 or len(name)>256 or len(attrs)>8192:
            raise AndroidXMLIssue("XML 层级、标签或单节点属性超出解析预算")
        tag = name.rsplit(":",1)[-1]
        if stack:
            owner = stack[-1]
            owner["seen"][tag] += 1
            index = owner["seen"][tag]
        else:
            index = 1
            metadata["root"] = tag
            metadata["version"] = attrs.get("version")
            if tag == "WifiConfigStore":
                ctx.metadata_only = True
            if tag=="usagestats":
                mark = re.match(r"([0-9]{13})(?:[^0-9]|$)",path.name)
                base = attrs.get("beginTime",mark[1] if mark else "")
                if re.fullmatch(r"[0-9]{1,16}",base):
                    usage_base = int(base)
        loc = dict(xpath="".join(n["segment"] for n in stack)+f"/{tag}[{index}]",
                   line=parser.CurrentLineNumber,offset=parser.CurrentByteIndex)
        if translated:
            loc["xml_offset"] = loc.pop("offset")
            loc["xml_line"] = loc.pop("line")
            loc.update(xml_uri=ctx.abx["derived"],event_index=ctx.abx["event_index"])
        stack.append(dict(tag=tag,attrs=attrs,segment=f"/{tag}[{index}]",loc=loc,seen=Counter(),
                          text=[],size=0,values=[]))
        if metadata["root"] == "WifiConfigStore" and tag == "Network":
            stack[-1].update(wifi={}, structure={})

    def body(text):
        if stack:
            item = stack[-1]
            item["size"] += len(text.encode())
            if item["size"]>TOKEN_BYTES:
                raise AndroidXMLIssue("XML 单节点文本超过预算")
            item["text"].append(text)

    def end(_):
        nonlocal sampled
        entry = stack.pop()
        tag,attrs,loc = entry["tag"],entry["attrs"],entry["loc"]
        root = metadata["root"]
        parent = stack[-1]["tag"] if stack else None
        text = "".join(entry["text"])
        row = dict(tag=tag,attributes=attrs,text=text)
        layout = "Android "+root+" / "+(metadata["version"] or "未声明版本")
        package = attrs.get("package") or attrs.get("pkg")

        def emit(label,*,fields=None,when=None,app=None,space=None,body=None,issues=(),**kw):
            seen[label] += 1
            return artifact(batch,"android","android_"+label,loc,row,fields=fields,when=when,layout=layout,
                            package=app or package,space=space,body=body,issues=issues,**kw)

        if root == "WifiConfigStore":
            _wifi_entry(ctx, batch, entry, stack, seen, text)
        elif root=="map" and (_preferences(path) or translated):
            if parent=="set" and tag=="string":
                owner = stack[-1]
                owner["size"] += entry["size"]+16
                if owner["size"]>TOKEN_BYTES:
                    raise AndroidXMLIssue("偏好集合超出单记录预算")
                owner["values"].append(text)
            elif parent=="map":
                fields = dict(key=attrs.get("name"),type=tag)
                issues = [] if "name" in attrs else ["缺少偏好键名"]
                try:
                    fields["value"] = _typed(tag,attrs,text,entry["values"])
                except ValueError:
                    issues.append("偏好类型或取值未识别")
                if tag=="set":
                    row["values"] = entry["values"]
                    if any(k!="string" for k in entry["seen"]):
                        issues.append("集合含非字符串元素")
                emit("preference",fields=fields,body=attrs.get("name"),issues=issues)
        elif root=="packages" and parent=="packages" and tag in {"package","updated-package","shared-user"}:
            app = attrs.get("name")
            issues = [] if app else ["缺少包名"]
            if tag=="package" and sampled<3:
                ctx.add("mobile","android_package",dict(attrs))
                sampled += 1
            emit("package",app=app,body=app,issues=issues,fields=dict(entry=tag,uid=attrs.get("userId"),
                 version=attrs.get("version"),path=attrs.get("codePath")))
            for field,label,unit in (("ft","package_file_time","android_hex_ms"),("it","installed","android_hex_ms"),
                                     ("ut","updated","android_hex_ms"),("firstInstallTime","installed","unix_ms"),
                                     ("lastUpdateTime","updated","unix_ms")):
                if attrs.get(field) not in (None,"0"):
                    emit(label,app=app,when=point(attrs[field],unit,field),body=app,issues=issues)
        elif root=="package-restrictions" and tag=="pkg":
            emit("package_state",app=attrs.get("name"),body=attrs.get("name"),
                 fields=dict(installed=attrs.get("installed"),enabled=attrs.get("enabled"),snapshot_only=True))
        elif root in ("users","user") and tag in ("user","profile"):
            space = scope(attrs.get("id"))
            kind = attrs.get("type","")
            fields = dict(id=attrs.get("id"),type=kind,group=attrs.get("profileGroupId"),name=entry.get("name"),
                          declared_clone=bool(re.search(r"(?:^|[._])CLONE(?:$|[._])",kind,re.I)))
            emit("user",fields=fields,space=space,body=fields["name"],
                 issues=[] if space else ["缺少可用的用户编号"])
        elif tag=="name" and parent=="user":
            stack[-1]["name"] = text
        elif root=="usagestats" and (tag=="event" or tag=="package" and parent=="packages"):
            instant = "time" if tag=="event" else "lastTimeActive"
            fields = dict(usage_type=USAGE.get(attrs.get("type"),"unknown") if tag=="event" else "aggregate")
            if "timeActive" in attrs:
                fields["active_ms"] = attrs["timeActive"]
            when = point(attrs.get(instant),"relative_ms",instant,base_ms=usage_base)
            emit("usage",fields=fields,when=when,body=package,issues=[] if instant in attrs else ["缺少事件时间"])
        elif root in ("package-events","package-history") and tag in ("event","package"):
            change = CHANGES.get(attrs.get("action","").casefold())
            emit("package_event",fields=dict(change=change),when=point(attrs.get("time"),"unix_ms","time"),
                 body=package,issues=[] if change and package else ["缺少可确认的事件类型或应用包名"])
        elif root=="notifications" and tag in ("notification","entry"):
            emit("notification",source="notification_only",evidence_state="NOTIFICATION_ONLY",
                 fields=dict(read_confirmed=False,sent_confirmed=False,evidence_layer="notification_summary"),
                 when=point(attrs.get("postTime"),"unix_ms","postTime"),
                 body=attrs.get("text") or text)
        elif root=="clipboard" and tag in ("clip","item","entry"):
            emit("clipboard",source="clipboard_residual",evidence_state="CLIPBOARD_RESIDUAL",
                 fields=dict(read_confirmed=False,sent_confirmed=False,evidence_layer="clipboard_residual"),
                 when=point(attrs.get("timestamp_ms"),"unix_ms","timestamp_ms"),body=attrs.get("text") or text)
        elif root=="settings" and tag=="setting":
            emit("setting",fields=dict(key=attrs.get("name"),value=attrs.get("value")),body=attrs.get("name"))
        elif parent in ("packages","users","package-restrictions","settings") and root!="usagestats":
            emit("xml_entry",issues=["保留未专门解释的系统节点"])

    parser.StartDoctypeDeclHandler = parser.EntityDeclHandler = parser.ExternalEntityRefHandler = deny
    parser.StartElementHandler,parser.EndElementHandler,parser.CharacterDataHandler = start,end,body
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    try:
        while block:=stream.read(65536):
            batch.check()
            parser.Parse(block,False)
            if stream.tell()-parser.CurrentByteIndex>TOKEN_BYTES:
                raise AndroidXMLIssue("XML 单标记超过读取预算")
        parser.Parse(b"",True)
    except (expat.ExpatError,AndroidXMLIssue,LookupError,UnicodeError) as exc:
        reason = str(exc) if isinstance(exc,AndroidXMLIssue) else "XML 格式、编码或字符错误"
        offset = max(0,parser.CurrentByteIndex)
        loc = dict(xml_offset=offset,xml_uri=ctx.abx["derived"]) if translated else dict(offset=offset)
        _problem(batch,loc,reason)
    if not seen and not batch.summary.get("partial"):
        _problem(batch,{},"未找到受支持的 Android 系统 XML 项",metadata)
    batch.summary["android_xml"] = dict(metadata,events=dict(seen),translated=translated)


def analyze(ctx,batch):
    kind = classify(ctx.node,batch.context,ctx.head)
    if not kind:
        return False
    batch.context.update(platform="android")
    if ctx.node["name"].lower() == "wificonfigstore.xml":
        ctx.metadata_only = True
    space = path_scope(ctx.node["relative"].lower())
    if space and batch.context["user_space"]=="unknown":
        batch.context["user_space"] = space
    if kind=="boot":
        event,raw = re.match(r"system_(boot|restart)@([0-9]{13})",ctx.node["name"].lower()).groups()
        ctx.add("mobile","android_boot",dict(epoch_ms=raw,event=event))
        artifact(batch,"android","android_boot",dict(name=ctx.node["name"]),dict(epoch_ms=raw,event=event),
                 when=point(raw,"unix_ms","filename"),body=event,layout="Android DropBox name / 1",
                 evidence_state="FILENAME_ONLY")
        return True
    translated = kind=="xml" and hasattr(ctx,"abx")
    node = ctx.ws.node(ctx.abx["derived"]) if translated else ctx.node
    with verified_stream(ctx.ws,node,ctx.check) as stream:
        if kind=="xml":
            _xml(ctx,batch,stream,translated)
        else:
            _text(ctx,batch,stream,kind)
    return True
