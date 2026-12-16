"""Project typed NTQQ elements from explicit JSON keys or 40800 wire segments, in source order."""
from __future__ import annotations

from ..native.nested import json_value
from ..protocol import Fault,encode
from .im import column,key
from .observations import blob,pick,pointer
from .qq import _children
from .structures import AUTO_BYTES,inspect_blob

LIMIT = 4096
WIRE = {
    45001: ("element_id",0), 45002: ("element_type",0), 45003: ("media_type",0),
    45101: ("text",2), 45402: ("file_name",2), 45403: ("file_path",2),
    45405: ("file_size",0), 45406: ("md5",2), 47404: ("quoted_time",0),
    # The referenced number may be a sequence rather than a primary ID.
    47401: ("quoted_id_candidate",0), 47402: ("quoted_sequence_candidate",0),
}


def _wire(data,doc,source,issues):
    roots = {}
    parts = []
    for node in doc["nodes"]:
        number = node.get("field_number")
        if number is None or node["depth"]>1:
            continue
        where = dict(node_id=node["id"],byte_range=[node["offset"],node["end"]],field_number=number)
        if node["parent"] is None:
            if number==40800 and node["wire_type"]==2:
                roots[node["id"]] = dict(nodes=[],**where)
                parts.append(roots[node["id"]])
            else:
                issues.append(dict(error="unknown_nt_field",field=source,**where))
            continue
        part = roots.get(node["parent"])
        if part is None:
            continue
        name,wire = WIRE.get(number,(None,None))
        if wire!=node["wire_type"]:
            issues.append(dict(error="unknown_nt_field",field=source,**where))
            continue
        if wire==2:
            start,end = where["payload_range"] = node["payload_range"]
            raw = data[start:end]
            try:
                if name=="md5" and len(raw)!=16:
                    raise ValueError
                value = raw.hex() if name=="md5" else raw.decode("utf-8")
            except ValueError:
                issues.append(dict(error="invalid_nt_value",field=source,**where))
                continue
        else:
            value = node["value"]
        part["nodes"].append(dict(name=name,**where))
        part.setdefault(name,[]).append(value)
    for part in parts:
        if not part["nodes"]:
            issues.append(dict(error="unreadable_nt_segment",field=source,node_id=part["node_id"]))
        for name in dict.fromkeys(n["name"] for n in part["nodes"]):
            if len(part[name])==1:
                part[name] = part[name][0]
            else:
                issues.append(dict(error="repeated_nt_field",field=source,node_id=part["node_id"],name=name))
        if part.get("element_type") not in (None,1,2,3,4,5,7):
            issues.append(dict(error="unknown_nt_element_type",field=source,node_id=part["node_id"]))
    return parts


NAMES = {
    "text": ("text","content","body"), "reply_msg_id": ("reply_msg_id","replymsgid","reply_to_msg_id"),
    "file_path": ("file_path","filepath","local_path","path","file"),
    "file_name": ("file_name","filename"), "file_size": ("file_size","filesize","size"),
    "md5": ("md5","file_md5","filemd5"), "sha256": ("sha256","file_sha256"),
}
FORWARD = ("multimsg","multi_msg","children","merged_forward","mergedforward","multimsgelement")
WRAPPERS = ("textelement","replyelement","fileelement","picelement","attachment")
KNOWN = {name for group in NAMES.values() for name in group} | {"type","elementtype","element_type"}


def _json(raw,source,tagged,issues,forwards):
    doc = json_value(raw)
    prefix = []
    if isinstance(doc,dict) and (field:=column(doc,"elements")):
        extra = [k for k in doc if k!=field]
        if extra:
            issues.append(dict(error="unknown_nt_field",field=source,key_path=[],keys=extra))
        doc,prefix = doc[field],[field]
    direct = isinstance(doc,list)
    records = doc if direct and not tagged else [doc]
    if len(records)>LIMIT:
        raise Fault("NTQQ 元素数量超出预算")
    parts = []
    for i,record in enumerate(records):
        path = [*prefix,i] if direct and not tagged else list(prefix)
        payload = record
        while isinstance(payload,dict):
            marker = str(pick(payload,"type","msg_type","msgtype","element_type","elementtype")).lower()
            nested = tagged or marker in FORWARD or payload is not record
            names = FORWARD + (("messages","items","records","msg") if nested else ())
            if not (field:=column(payload,*names)):
                break
            extra = [k for k in payload if k!=field and k.lower() not in {"type","msg_type","msgtype","element_type","elementtype"}]
            if extra:
                issues.append(dict(error="unknown_nt_field",field=source,key_path=list(path),keys=extra))
            path.append(field)
            payload = payload[field]
        if isinstance(payload,list) and (tagged or payload is not record):
            forwards.append((payload,source,"json","".join("/"+pointer(k) for k in path)))
            continue
        if not isinstance(record,dict):
            issues.append(dict(error="invalid_nt_element",field=source,key_path=path))
            continue
        for field in [None,*(k for k in record if k.lower() in WRAPPERS)]:
            obj = record if field is None else record[field]
            location = path if field is None else [*path,field]
            if not isinstance(obj,dict):
                issues.append(dict(error="invalid_nt_element",field=source,key_path=location))
                continue
            part = {"key_path":location}
            for alias,names in NAMES.items():
                present = [k for k in obj if k.lower() in names and obj[k] is not None]
                if not present:
                    continue
                value = obj[present[0]]
                if any(encode(obj[k])!=encode(value) for k in present[1:]):
                    issues.append(dict(error="conflicting_nt_field",field=source,key_path=location,keys=present))
                else:
                    part[alias] = value
            if len(part)>1:
                parts.append(part)
            unknown = [k for k in obj if k.lower() not in KNOWN and k.lower() not in WRAPPERS]
            if unknown:
                issues.append(dict(error="unknown_nt_field",field=source,key_path=location,keys=unknown))
    return parts


def elements(row,fields,positions,issues):
    """Only declared text is promoted. Readable strings inside unidentified BLOBs remain candidates."""
    body = pick(row,"text","content","body","msg_content")
    names = (*FORWARD,"elements","40800","msg_elements","msg_data","msgdata")
    source = column(row,*names)
    present = [k for k in row if k.lower() in names and row[k] is not None]
    if len(present)>1:
        fields["payload_columns"] = present
        if any(row[k]!=row[source] for k in present):
            # Preserve every raw cell and automatic BLOB view. Do not choose one arbitrary text or child count.
            issues.append(dict(error="conflicting_nt_payloads",columns=present))
            source = None
    kind = str(pick(row,"msg_type","msgtype","type")).lower()
    tagged = kind in FORWARD or bool(source and source.lower() in FORWARD)
    parts,forwards = [],[]
    if source:
        fields["source_field"] = source
        data = blob(row[source])
        doc = None
        if data is not None:
            doc = inspect_blob(data)
            fields["blob_structures"] = {source:doc}
        elif isinstance(row[source],str):
            data = row[source].encode("utf-8")
        try:
            if data is None or len(data)>AUTO_BYTES:
                raise Fault("NTQQ 元素类型无效或超过 1 MiB")
            if doc and doc["codec"]=="protobuf":
                if doc["node_count"]>LIMIT:
                    raise Fault("NTQQ 字段数量超出预算")
                parts = _wire(data,doc,source,issues)
            elif data.removeprefix(b"\xef\xbb\xbf").lstrip().startswith((b"{",b"[")):
                parts = _json(data,source,tagged,issues,forwards)
            elif data.lstrip().startswith(b"<") and (result:=_children(data.decode("utf-8"),tagged)):
                children,codec,path = result
                forwards.append((children,source,codec,path))
            elif doc is None and not tagged:
                parts = [dict(text=row[source])]
            else:
                issues.append(dict(error="uninterpreted_object",field=source))
            if len(parts)>LIMIT or sum(len(group[0]) for group in forwards)>LIMIT:
                raise Fault("NTQQ 元素或转发子项数量超出预算")
        except (Fault,UnicodeError) as exc:
            parts,forwards = [],[]
            issues.append(dict(error="invalid_nt_elements",field=source,reason=str(exc)))
    if parts:
        fields["element_parts"] = parts
        positions["fields","element_parts"] = dict(column=source)
        texts = [part["text"] for part in parts if isinstance(part.get("text"),str)]
        if texts:
            if body is None:
                body = "".join(texts)
            elif body!="".join(texts):
                issues.append(dict(error="conflicting_nt_text",field=source))
        replies = [part["reply_msg_id"] for part in parts if key(part.get("reply_msg_id"))]
        if replies:
            declared = fields.get("reply_msg_id")
            if all(key(r)==key(replies[0]) for r in replies) and declared is None:
                fields["reply_msg_id"] = replies[0]
                positions["fields","reply_msg_id"] = dict(column=source)
            elif any(key(r)!=key(declared) for r in replies):
                issues.append(dict(error="conflicting_reply_id",field=source))
    if tagged and not forwards:
        issues.append(dict(error="unreadable_multimsg",field=source))
    files = [part for part in parts if "file_name" in part or "file_path" in part]
    return body,files,forwards,bool(tagged or forwards)
