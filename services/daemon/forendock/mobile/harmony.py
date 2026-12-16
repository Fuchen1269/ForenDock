"""Separate install-time material, expanded copies and user directory records in HarmonyOS inputs."""
from __future__ import annotations

import math
import re
from pathlib import PurePosixPath

from ..native.members import verified_stream
from ..protocol import Fault
from .activity import artifact,point
from .context import CLONE_BUNDLE, HARMONY_PACKAGES, PACKAGES
from .formats import parse_json_stream,safe_xml
from .observations import blob,pick,pointer
from .stream_json import read_json

MODULES = {"module.json5","module.json","pack.info","app.json5","app.json"}
PACKAGE = re.compile(r"[A-Za-z]\w*(?:\.[A-Za-z0-9_]\w*)+")
LEVELS = {"el1","el2","el3","el4","el5"}
INSTANCE = re.compile(r"(?:app[_-]?index|clone(?:index)?|instance(?:id)?)[._=-]?([0-9]{1,10})", re.I)
META_BYTES = 4*1024**2


def backup_document(name,raw):
    """Validate a single complete document. A filename or a matching JSON prefix is insufficient."""
    try:
        doc = parse_json_stream(raw,max_bytes=META_BYTES,max_records=1)["document"]
    except (Fault,UnicodeError,RecursionError):
        return None
    if not isinstance(doc,dict):
        return None

    def scalar(value):
        return type(value) in (str,int) and bool(str(value).strip())

    device = doc.get("deviceInfo",doc.get("device"))
    info = device if isinstance(device,dict) else {}
    model = info.get("model",info.get("productModel"))
    os_version = doc.get("osVersion",doc.get("systemVersion",info.get("osVersion",info.get("systemVersion"))))
    api = doc.get("apiVersion",doc.get("sdkVersion",info.get("apiVersion")))
    if isinstance(os_version,str) and os_version.strip().lower().startswith(("android","ios","ipados")):
        return None
    # Prior extensionless device descriptors can lack both an OS and a bundle list.
    if name=="backup_info" and (scalar(model) or scalar(device)) and scalar(doc.get("backupVersion",doc.get("version"))):
        return doc
    if not scalar(doc.get("backupVersion")):
        return None
    bundles = doc.get("bundleInfos")
    if isinstance(bundles,list) and any(
            isinstance(entry,dict) and isinstance(entry.get("bundleName"),str)
            and PACKAGE.fullmatch(entry["bundleName"]) for entry in bundles):
        return doc
    # A generic app backup may contain a device model and Android API level without an OS name.
    # Preserve the older backup_info and renamed device layouts, but require a platform-specific
    # field or bundle declaration for both generic filenames.
    device_layout = (name not in {"backupinfo.json","backup.json"} and
                     (scalar(model) and name.startswith("backup_info")
                      or re.fullmatch(r"[0-9]{1,10}",str(api)) and scalar(model) and scalar(os_version)))
    if (scalar(doc.get("ohosVersion",info.get("ohosVersion")))
            or isinstance(os_version,str) and os_version.strip().lower().startswith(("harmonyos","openharmony","ohos"))
            or device_layout
            or isinstance(doc.get("bundleName"),str) and doc["bundleName"].lower() in HARMONY_PACKAGES
            and isinstance(doc.get("moduleName"),str) and doc["moduleName"].strip()):
        return doc
    return None


def backup(batch,doc):
    batch.context.update(platform="harmony",source_role="backup_descriptor")
    batch.context.setdefault("harmony",identity(batch.node["relative"]))
    row(batch,dict(json_pointer=""),doc,source="backup_info")


def json5_object(raw):
    """A conservative JSON5 subset for module.json5, never evaluated as code."""
    text = raw.decode("utf-8-sig")
    token = re.compile(r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|//[^\n]*|/\*.*?\*/''', re.S)
    strings = []

    def hold(match):
        value = match[0]
        if value[0] == "/":
            return " "
        if value[0] == "'":
            value = '"' + value[1:-1].replace("\\'", "'").replace('"', '\\"') + '"'
        strings.append(value)
        return "\x00" + str(len(strings)-1) + "\x00"

    if "\x00" in text:
        raise Fault("JSON5 含非法空字符")
    stripped = token.sub(hold, text)
    stripped = re.sub(r"([,{]\s*)([a-zA-Z_$][\w$]*)(\s*:)", r'\1"\2"\3', stripped)
    stripped = re.sub(r",(\s*[\]}])", r"\1", stripped)
    clean = re.sub(r"\x00(\d+)\x00", lambda m: strings[int(m[1])], stripped)
    data = parse_json_stream(clean.encode())["document"]
    if not isinstance(data, dict):
        raise Fault("需要 JSON 对象")
    return data


def identity(logical):
    path = PurePosixPath(logical)
    dirs = path.parent.parts
    lowered = tuple(part.lower() for part in dirs)
    level = next((i for i,p in enumerate(lowered) if p in LEVELS),None)
    result = {}
    if level is not None:
        result["storage_level"] = lowered[level]
        following = dirs[level+1:]
        if following and re.fullmatch(r"[0-9]{1,10}",following[0]):
            result["user_id"] = following[0]
        for i,part in enumerate(following):
            if PACKAGE.fullmatch(part) and not INSTANCE.fullmatch(part) and (i==0 or following[i-1].lower() in {
                    "base","app","database","data","bundle","bundles"} or following[i-1].isdigit()):
                result["bundle"] = part
                break
    # Keep explicit app instances below the OS user, never derive one from an account or a database name.
    instances = []
    for i,part in enumerate(dirs):
        if clone := CLONE_BUNDLE.fullmatch(part):
            instances.append(clone[1])
            result.setdefault("bundle",clone[2])
        elif index := INSTANCE.fullmatch(part):
            instances.append(index[1])
        elif i and lowered[i-1] in {"instances","instance","appindex","clone","cloneindex"} and re.fullmatch(
                r"[0-9]{1,10}",part):
            instances.append(part)
        elif part.lower() in HARMONY_PACKAGES:
            result.setdefault("bundle",part)
        elif i and lowered[i-1] in {"haps","modules"}:
            result.setdefault("module",part)
    if instances:
        result["instance_id"] = "/".join(instances)
    if family := HARMONY_PACKAGES.get(result.get("bundle","").lower()):
        result["package_family"] = family
    if set(lowered)&{"backup","backups","backup_data","data_backup","harmony_backup","备份"}:
        origin = "expanded_backup"
    elif level is not None and ("app" in lowered[:level] or "storage" in lowered[:level]):
        origin = "app_directory"
    else:
        origin = "expanded_layout"
    result["origin"] = origin
    return result


def configure(ctx,batch):
    path = PurePosixPath(ctx.node["relative"])
    context = batch.context
    if context.get("backup_mapping") or context["platform"]=="ios":
        return
    parent = ctx.node.get("source")
    info = ctx.ws.get("harmony_archive",parent) if parent else None
    if not info and context["platform"]!="harmony" and not (
            ctx.node["kind"]=="zip" and path.suffix.lower() in {".hap",".app"}):
        return
    meta = context.get("harmony") or identity(path)
    if info:
        meta = dict(origin="package",container_uri=parent,archive=info)
        # A packaged directory can itself be named el2/100. It cannot identify a real user.
        context.update(user_space="unknown",device=info["device"],source_role="package")
        if info.get("bundle"):
            meta.update(bundle=info["bundle"])
        else:
            context.update(app_package="",channel="",app_family="unknown")
    context.update(platform="harmony",harmony=meta)
    if name:=meta.get("bundle"):
        context.update(app_package=name,channel=name,app_family=PACKAGES.get(name.lower(),"unknown"))


def _issue(batch,loc,reason,raw=None):
    batch.summary["partial"]=True
    artifact(batch,"harmony","harmony_unparsed",loc,raw or {},issues=[reason],record_status="unparsed",
             fields=_fields(batch),layout="HarmonyOS / 1")


def _fields(batch):
    return {k:v for k,v in batch.context.get("harmony",{}).items() if k!="archive"}


def _module(doc):
    summary = doc.get("summary")
    app = doc.get("app",summary.get("app") if isinstance(summary,dict) else None)
    details = doc.get("module")
    if not isinstance(details,dict):
        details = {}
    if not isinstance(app,dict):
        app = {}
    out = {k:details[k] for k in ("name","type","bundleName","deviceTypes","mainElement","deliveryWithInstall")
           if k in details}
    out.update({k:app[k] for k in ("bundleName","versionCode","versionName","apiReleaseType","vendor","version")
                if k in app})
    return out


def archive(ctx,batch):
    """Use the verified member graph. Never run a second ZIP reader or publish packaged content as user history."""
    path = PurePosixPath(ctx.node["relative"])
    children = [ref for ref in ctx.members if ref["source"]==ctx.node["uri"]]
    names = {PurePosixPath(n["relative"]).name.lower() for n in children}
    declared = path.suffix.lower() in {".hap",".app"}
    inherited = batch.context.get("harmony",{}).get("archive")
    if not (declared or inherited or MODULES&names):
        return False
    bundles = set()
    modules = []
    errors = []
    for ref in children:
        if PurePosixPath(ref["relative"]).name.lower() not in MODULES:
            continue
        ctx.check()
        with verified_stream(ctx.ws,ref,ctx.check) as stream:
            raw = stream.read(META_BYTES+1)
        if len(raw)>META_BYTES:
            errors.append((ref,"模块描述超出单文件预算"))
            continue
        try:
            doc = json5_object(raw)
        except (Fault,UnicodeError,RecursionError) as exc:
            errors.append((ref,str(exc) if isinstance(exc,Fault) else "模块编码或嵌套无效"))
            continue
        fields = _module(doc)
        if not fields or not (declared or inherited or set(fields)&{
                "bundleName","deviceTypes","mainElement","deliveryWithInstall"}):
            errors.append((ref,"缺少模块或应用描述字段"))
            continue
        name = fields.get("bundleName")
        if isinstance(name,str) and PACKAGE.fullmatch(name):
            bundles.add(name)
        modules.append((ref,fields))
    if not (modules or declared or inherited):
        return False
    if inherited and inherited.get("bundle"):
        bundles.add(inherited["bundle"])
    summary = dict(device=batch.context["device"],bundle=next(iter(bundles)) if len(bundles)==1 else None,
                   module_documents=len(modules),invalid_documents=len(errors),declared=declared,
                   embedded_packages=sum(n["name"].lower().endswith((".hap",".app")) for n in children))
    ctx.ws.put("harmony_archive",ctx.node["uri"],summary)
    batch.context.update(platform="harmony",app_package=summary["bundle"] or "",source_role="package",
                         harmony=dict(origin="package",archive=summary))
    batch.summary["package"] = summary
    for n,(ref,fields) in enumerate(modules):
        if n<3:
            ctx.add("mobile","harmony_module",dict(fields,file=ref["relative"],member_uri=ref["uri"]))
    for ref,reason in errors:
        _issue(batch,dict(member=ref["relative"],derived=ref["uri"]),reason)
    if not modules and not summary["embedded_packages"]:
        _issue(batch,{},"未发现可验证的包描述，成员按安装包线索处理")
    if len(bundles)>1:
        _issue(batch,{},"不同描述中的包标识冲突，未指定统一归属",{"bundles":sorted(bundles)})
    return True


def preferences(batch, root):
    keys = []

    def walk(el, path, indices):
        tag = el.tag.rsplit("}", 1)[-1].lower()
        key = el.get("name", el.get("key"))
        if key is not None:
            keys.append(key)
            path = [*path, key]
        elif indices:
            path = [*path, indices[-1]]
        if len(el):
            for i, child in enumerate(el):
                walk(child, path, [*indices, i])
            return
        text = el.get("value", el.text or "")
        value = text
        issues = []
        try:
            if tag in {"boolean", "bool"}:
                value = {"true": True, "false": False}[text.lower()]
            elif tag in {"int", "long", "integer", "short"}:
                value = int(text)
            elif tag in {"float", "double"}:
                value = float(text)
                if not math.isfinite(value):
                    raise ValueError
        except (ValueError, KeyError):
            value = text
            issues.append("偏好声明的类型与原始值不符")
        loc = {"key_path": path, "indices": indices}
        fields = dict(_fields(batch),value=value,type=type(value).__name__,declared_type=tag)
        packaged = fields.get("origin")=="package"
        artifact(batch,"harmony","package_preference" if packaged else "preference",loc,
                 {"tag":el.tag,"attributes":el.attrib,"text":el.text},fields=fields,source="preferences",
                 issues=issues,evidence_state="PACKAGED_DEFAULT" if packaged else "TYPED_VALUE",
                 activity_preview=key,layout="HarmonyOS Preferences XML / 1")
    walk(root, [], [])
    return keys


def _event(key,payload):
    action = pick(payload,"event","event_type","action","type","status")
    action = str(action or "").casefold()
    if action in {"preload","preloaded","prefetch","preload_cache"}:
        declared = "preload_cache"
    elif action in {"cache","cached","cache_only"}:
        declared = "cache_only"
    elif action in {"download","downloaded","download_event"}:
        declared = "download_event"
    elif action in {"read","open","opened","read_event","verified_read_event"}:
        declared = "verified_read_event"
    else:
        declared = "kv_record"
    hint = None
    if re.search(r"(^|[_./:-])(preload|prefetch)([_./:-]|$)",str(key),re.I):
        hint = "preload_cache"
    elif re.search(r"(^|[_./:-])cache([_./:-]|$)",str(key),re.I):
        hint = "cache_only"
    if pick(payload,"is_preload","preloaded","prefetched") in (1,"1","true"):
        hint = "preload_cache"
    return declared,hint,action


def _clock(payload,label):
    clocks = {
        "verified_read_event":(("read_time_ms","unix_ms"),("read_at","unix_s")),
        "download_event":(("download_time_ms","unix_ms"),("download_at","unix_s")),
        "note":(("modified_time_ms","unix_ms"),("created_time_ms","unix_ms")),
    }
    for key,unit in (*clocks.get(label,()),("timestamp_ns","unix_ns"),("timestamp_ms","unix_ms"),("at","unix_s")):
        if (raw:=pick(payload,key)) is not None:
            return point(raw,unit,key)


def _resource(payload,key):
    value = pick(payload,"article_id","articleId","book_id","resource_id","note_no")
    if type(value) in (int,str) and value!="":
        return value,"payload"
    if isinstance(key,str) and (m:=re.fullmatch(r"(?:article|book)/([^/]+)(?:/[^/]+)?",key,re.I)):
        return m[1],"map_key"
    return None,None


def row(batch,loc,raw,*,source="rdb",extra=None):
    # Do not overwrite the source column with the decoded object. Conflicting action declarations stay visible.
    key = pick(raw,"key","k","name")
    value = pick(raw,"value","v","data")
    fields,issues,locations = _fields(batch),[],{}
    if extra:
        fields.update(extra)
    table = loc.get("table","").lower()
    columns = {k.lower() for k in raw}
    if source=="rdb" and table in {"local_data","sync_data","meta_data"} and {"key","value"}<=columns:
        source = "distributed_sqlite"
        fields.update(storage_table=loc["table"],record_flag=pick(raw,"flag"),peer=pick(raw,"device"),
                      original_peer=pick(raw,"ori_device"),storage_timestamp=pick(raw,"timestamp"),
                      write_timestamp=pick(raw,"w_timestamp"),key_hash=pick(raw,"hash_key"))
        if (rawkey:=blob(key)) is not None:
            try:
                key = rawkey.decode("utf-8")
                fields["key_encoding"]="utf-8"
            except UnicodeError:
                issues.append("键不是 UTF-8，保留键字节")
    elif source=="rdb" and key is not None and value is not None:
        source = "kv_sqlite"
    if source in {"rdb","kv_sqlite","distributed_sqlite"} and (binary:=blob(value)) is not None:
        try:
            value = binary.decode("utf-8")
            fields["value_encoding"]="utf-8"
        except UnicodeError:
            issues.append("键值载荷不是 UTF-8，保留完整字节")
    if isinstance(value,str) and value.lstrip().startswith(("{","[")):
        try:
            doc = parse_json_stream(value.encode(),max_records=8192,max_bytes=META_BYTES)
            if doc["format"]=="json":
                value = doc["document"]
                fields["embedded"]="json"
            else:
                issues.append("单值包含多个 JSON 根，未将其合并")
        except (Fault,UnicodeError):
            issues.append("嵌套 JSON 不完整或超过单项预算，保留原列")
    payload = {**raw,**value} if isinstance(value,dict) else raw
    declared,hint,action = _event(key,payload)
    if batch.context.get("source_role")=="cache":
        hint = "cache_only"
    event = hint or declared
    outer = _event(key,raw)[0]
    if hint and declared not in ("kv_record",hint):
        issues.append("缓存或预加载位置与记录声明冲突，未按用户阅读计入")
    elif outer!="kv_record" and outer!=declared:
        event = "kv_record"
        issues.append("外层字段与嵌套值对事件解释不同")
    if source=="distributed_sqlite" and (table=="meta_data" or fields.get("record_flag") not in (None,0,"0")):
        event="storage_metadata" if table=="meta_data" else "storage_flagged"
        fields["behavior_unconfirmed"]=True
        if event=="storage_flagged":
            issues.append("未声明同步标志版本，不能判为现行的操作记录")
    if source=="backup_info":
        event = "backup_info"
        device = raw.get("deviceInfo",raw.get("device"))
        device = device if isinstance(device,dict) else {}
        fields.update(backup_version=pick(raw,"backupVersion","version"),model=pick(device,"model","productModel"),
                      os_version=pick(raw,"osVersion","systemVersion","ohosVersion",
                                      default=pick(device,"osVersion","systemVersion","ohosVersion")),
                      build=pick(device,"buildVersion","buildNumber"),
                      api_version=pick(raw,"apiVersion","sdkVersion",default=pick(device,"apiVersion")),
                      bundle_infos=raw.get("bundleInfos"),declared_instance=pick(raw,"appIndex","cloneIndex","instanceId"),
                      declared_bundle=raw.get("bundleName"),declared_module=raw.get("moduleName"))
    elif table in {"notes","note","note_info","notecards"}:
        event = "note"
        fields.update(note_id=pick(raw,"note_no","note_id","id","_id"),title=pick(raw,"title","name"),
                      deleted_flag=pick(raw,"deleted","is_deleted","recycled"))
        if not any(pick(raw,k) is not None for k in ("title","data","content","body","text")):
            issues.append("表名类似便签但缺少内容字段")
    when = _clock(payload,event) if event not in ("storage_metadata","storage_flagged","backup_info") else None
    resource,basis = _resource(payload,key)
    if resource is not None:
        fields.update(resource_id=resource,resource_basis=basis,
                      resource_key=("i:" if type(resource) is int else "s:")+str(resource))
    fields.update(key=key,value=value,type=type(value).__name__,declared_action=action,declared_event=declared)
    if source=="kv_json" and "map_key" in loc:
        locations = {("raw_fields",name):dict(loc) for name in raw}
    body = pick(payload,"title","content","text","body")
    if fields.get("origin")=="package":
        fields["packaged_record_type"]=event
        event = "package_default"
        body = None
        if when:
            fields["declared_clock"]=when
        when = None
    if event=="backup_info":
        fields["origin"]="backup_descriptor"
    fields["explicit_read"] = event=="verified_read_event"
    artifact(batch,"harmony",event,loc,raw,source=source,locations=locations,fields=fields,when=when,body=body,
             activity_preview=body if isinstance(body,str) else str(key) if key is not None else fields.get("model"),
             evidence_state="PACKAGED_DEFAULT" if event=="package_default" else event.upper(),
             layout="HarmonyOS "+source+" / 1",issues=issues)


def _project(batch,loc,value):
    if isinstance(value,dict) and not any(k in value for k in ("key","k","event","event_type","action","article_id",
                                                               "articleId","book_id","note_no")):
        if not value:
            row(batch,loc,{},source="kv_json")
        for k,v in value.items():
            pos = dict(loc,json_pointer=loc["json_pointer"]+"/"+pointer(k),map_key=k)
            row(batch,pos,{"key":k,"value":v},source="kv_json")
    else:
        row(batch,loc,value if isinstance(value,dict) else {"value":value},source="kv_json")


def _kv_map(reader,check):
    # Read each top-level map value independently. Preserve duplicate keys and their sequence numbers.
    reader.take("{")
    seq = 0
    while reader.peek()!="}":
        check()
        key = reader.value()
        if not isinstance(key,str):
            raise Fault("键值对象包含非文本键")
        reader.take(":")
        reader.peek()
        start = reader.base+reader.pos
        line = reader.lineno
        value = reader.value()
        yield dict(map_key=key,member_ordinal=seq,char_range=[start,reader.base+reader.pos],line=line,
                   json_pointer="/"+pointer(key)),value
        seq += 1
        if reader.peek()=="}":
            break
        reader.take(",")
        if reader.peek()=="}":
            raise Fault("键值对象末尾含多余逗号")
    reader.take("}")
    if reader.peek():
        raise Fault("键值对象后存在未处理数据")


def _json_rows(stream,batch):
    from .stream_json import Reader,encoding,RECORD_BYTES
    import tempfile
    # A large JSON object need not fit the 8 MiB container used by messaging exports.
    if not batch.node["name"].lower().endswith(".jsonl"):
        codec = encoding(stream,batch.check)
        batch.summary["encoding"] = codec
        with tempfile.TemporaryFile() as scratch:
            reader = Reader(stream,codec,scratch,batch.check)
            if reader.peek()=="{":
                size = batch.node["size"]
                if size<=RECORD_BYTES:
                    stream.seek(0)
                    raw = stream.read(RECORD_BYTES+1)
                    try:
                        doc = parse_json_stream(raw)
                    except Fault:
                        stream.seek(0)
                        reader = Reader(stream,codec,scratch,batch.check)
                    else:
                        for rec in doc["records"]:
                            yield {k:rec[k] for k in ("json_pointer","line") if rec.get(k) is not None},rec["value"]
                        return
                yield from _kv_map(reader,batch.check)
                return
    stream.seek(0)
    with read_json(stream,batch.check,lines=batch.node["name"].lower().endswith(".jsonl")) as doc:
        batch.summary["encoding"] = doc["encoding"]
        for rec in doc["records"]:
            loc = {k:rec[k] for k in ("json_pointer","line","byte_range","reason") if rec.get(k) is not None}
            yield loc,rec.get("value")
        if issue:=doc.get("issue"):
            yield dict(issue),None


def _read_map(batch,stream):
    from contextlib import closing
    with closing(_json_rows(stream,batch)) as records:
        while True:
            try:
                loc,value = next(records)
            except StopIteration:
                return
            except (Fault,UnicodeError,RecursionError) as exc:
                _issue(batch,dict(stream_position=stream.tell()),str(exc) if isinstance(exc,Fault) else "数据编码或嵌套错误")
                return
            if "reason" in loc:
                _issue(batch,loc,loc["reason"])
            elif "map_key" in loc:
                row(batch,loc,dict(key=loc["map_key"],value=value),source="kv_json")
            else:
                _project(batch,loc,value)


def read_file(batch,stream,kind):
    batch.context["platform"]="harmony"
    batch.context.setdefault("harmony",identity(batch.node["relative"]))
    if kind=="harmony":
        return _read_map(batch,stream)
    if kind=="harmony_binary":
        _issue(batch,dict(byte_range=[0,batch.node["size"]]),"未识别的原生存储布局，不能按 SQLite 读取")
        return
    raw = stream.read(META_BYTES+1)
    if len(raw)>META_BYTES:
        _issue(batch,dict(byte_range=[0,batch.node["size"]]),"结构描述超出单文件预算")
        return
    if kind=="preferences":
        try:
            root = safe_xml(raw,max_nodes=8192)
        except Fault as exc:
            _issue(batch,dict(byte_range=[0,len(raw)]),str(exc))
            return
        return preferences(batch,root)
    try:
        doc = json5_object(raw)
    except (Fault,UnicodeError,RecursionError) as exc:
        _issue(batch,dict(byte_range=[0,len(raw)]),str(exc) if isinstance(exc,Fault) else "描述文件格式无效")
        return
    fields = _module(doc)
    artifact(batch,"harmony","module",dict(json_pointer=""),doc,source="package",
             activity_preview=fields.get("name",fields.get("bundleName")),fields={**_fields(batch),**fields},
             layout="HarmonyOS JSON / JSON5 subset 1",evidence_state="MODULE_DECLARATION",
             issues=[] if fields else ["模块描述字段不足"])
