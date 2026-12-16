"""Restore verified backup paths without ever opening a path supplied by Manifest.db."""
from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from pathlib import PurePosixPath

from ..dependencies import FILE_ID, SQLITE_SIDECARS, ios_root, sqlite_companions
from ..native.archives import safe_path
from ..native.members import verified_stream
from ..protocol import Fault, encode
from . import validity
from .observations import blob, pick

DOMAIN = re.compile(r"[A-Za-z0-9_]+Domain(?:-[A-Za-z0-9._-]+)?")
MAPPED = "VERIFIED"


def identifier(domain, path):
    return hashlib.sha1(f"{domain}-{path}".encode(), usedforsecurity=False).hexdigest()


def root_key(node):
    path = PurePosixPath(node["relative"] if node["source"] else node["path"])
    base = ios_root(path) if FILE_ID.fullmatch(path.name) else path.parent
    return hashlib.sha256(encode([node["source"], str(base)])).hexdigest()


def is_payload(ws, node):
    """A hash name alone is not a reason to suppress an ordinary content parser."""
    if not FILE_ID.fullmatch(node["name"]):
        return False
    path = PurePosixPath(node["relative"] if node["source"] else node["path"])
    root = ios_root(path)
    with ws.lock:
        unrelated = ws.get("ios_unlisted", node["uri"])
        for manifest, stamp, location in ws.db.execute(
                """SELECT uri,stamp,CASE WHEN source IS NULL THEN path ELSE relative END FROM nodes
                   WHERE is_current=1 AND source IS ? AND lower(name)='manifest.db' AND kind='sqlite'""",
                (node["source"],)):
            if PurePosixPath(location).parent == root and unrelated != [manifest, stamp]:
                return True
        return False


def _status(fields, duplicate, refs):
    domain, path = fields["domain"], fields["path"]
    if (not isinstance(path, str) or not safe_path(path) or str(PurePosixPath(path)) != path
            or not isinstance(domain, str) or not DOMAIN.fullmatch(domain) or len(domain)+len(path)+1 > 1024):
        return "INVALID_PATH"
    if not fields["name_verified"]:
        return "NAME_MISMATCH"
    if duplicate:
        return "DUPLICATE"
    if fields["flags"] not in (None, 1):
        return "NON_FILE"
    if not refs:
        return "MISSING"
    if len(refs) != 1:
        return "AMBIGUOUS"
    if fields.get("metadata_error"):
        return "METADATA_INVALID"
    metadata = fields.get("metadata", {})
    if metadata.get("Domain", domain) != domain or metadata.get("RelativePath", path) != path:
        return "DOMAIN_MISMATCH"
    if "Size" in metadata and (type(metadata["Size"]) is not int or metadata["Size"] != refs[0]["size"]):
        return "SIZE_MISMATCH"
    return MAPPED


def read(batch, tables, unpack):
    refs = defaultdict(list)
    for path, ref in batch.file_refs:
        key = PurePosixPath(path)
        if FILE_ID.fullmatch(key.name) and ios_root(key) == PurePosixPath("."):
            refs[key.name.lower()].append(ref)
    entries, counts = [], Counter()
    for loc, row in tables.rows("files"):
        fid, domain, path = (pick(row, k) for k in ("fileID", "domain", "relativePath"))
        valid = isinstance(fid, str) and FILE_ID.fullmatch(fid)
        verified = bool(valid and isinstance(domain, str) and isinstance(path, str)
                        and identifier(domain, path) == fid.lower())
        matches = refs[fid.lower()] if valid else []
        if valid:
            counts[fid.lower()] += 1
        fields = dict(file_id=fid, domain=domain, path=path, flags=pick(row, "flags"), name_verified=verified,
                      mapped_uri=None, logical_uri=None, candidate_uris=[r["uri"] for r in matches])
        if (data := blob(pick(row, "file"))) is not None:
            try:
                fields["metadata"] = unpack(data)
            except Fault as exc:
                fields["metadata_error"] = str(exc)
        entries.append((loc, row, fields, matches))
    for _, _, fields, matches in entries:
        fid = fields["file_id"]
        duplicate = isinstance(fid, str) and counts[fid.lower()] > 1
        fields["mapping_status"] = _status(fields, duplicate, matches)
        if fields["mapping_status"] == MAPPED:
            fields["mapped_uri"] = matches[0]["uri"]
            fields["payload_sha256"] = matches[0]["sha256"]
    if getattr(batch, "defer_manifest", False):
        batch.manifest_entries, batch.manifest_files = entries, refs
    else:
        _project(batch, entries)


def _project(batch, entries):
    states = Counter()
    for loc, row, fields, _ in entries:
        state = fields["mapping_status"]
        states[state] += 1
        item = batch.add("ios_backup", loc, row, fields=fields, source_kind="backup_manifest",
                         record_status="present" if state == MAPPED else "partial", event_type="backup_file",
                         locations={"metadata": {"column": "file"}})
        if state not in (MAPPED, "NON_FILE"):
            batch.unknown(item, queue="layout_queue", error=state, file_id=fields["file_id"])
        if fields["mapped_uri"]:
            batch.relation(item, "mapped_file", target_uri=fields["mapped_uri"], name_verified=True)
        if fields["logical_uri"]:
            batch.relation(item, "logical_file", target_uri=fields["logical_uri"], domain=fields["domain"],
                           payload_uri=fields["mapped_uri"], logical_path=fields["path"])
    batch.summary["backup_mapping"] = dict(states)


def _content(ws, ref, fields, check):
    metadata = fields.get("metadata", {})
    if "Digest" not in metadata:
        return True
    expected = blob(metadata["Digest"])
    if not expected or len(expected) not in (20, 32):
        return False
    if len(expected) == 32:
        return expected.hex() == ref["sha256"]
    value = hashlib.sha1(usedforsecurity=False)
    with verified_stream(ws, ref, check) as stream:
        while block := stream.read(1024**2):
            check()
            value.update(block)
    return value.digest() == expected


def _copy(ctx, loc, fields, ref, sides):
    ws = ctx.ws
    logical = fields["domain"]+"/"+fields["path"]
    binding = dict(operation="ios-logical-file", file_id=fields["file_id"], domain=fields["domain"],
                   logical_path=logical, locator=loc, manifest_uri=ctx.node["uri"], payload_uri=ref["uri"],
                   payload_sha256=ref["sha256"], snapshot_inputs=[(s["uri"], s["sha256"]) for s in sides])
    namespace = hashlib.sha256(encode([binding, ctx.node["stamp"], ref["stamp"],
                                       [s["stamp"] for s in sides]])).hexdigest()[:32]
    name = PurePosixPath(logical).name
    if len(name.encode()) > 180:
        name = "logical-"+namespace

    def copy(out):
        with verified_stream(ws, ref, ctx.check) as source:
            while block := source.read(1024**2):
                ctx.check()
                out.write(block)

    child = ws.derive(ctx.node["uri"], name, copy, None, metadata=binding, namespace=namespace, relative=logical)
    uri = child["uri"]
    if child["sha256"] != ref["sha256"]:
        raise Fault("逻辑副本和登记载荷摘要不符")
    ws.bind_inputs(uri, [("payload", ref), *(("manifest_sidecar", s) for s in sides)])
    ws.put("ios_binding", uri, binding)
    fields["logical_uri"] = uri
    root = root_key(ctx.node)
    watch = [fields["file_id"].lower()]
    if child["kind"] == "sqlite":
        watch.extend(identifier(fields["domain"], fields["path"]+s) for s in SQLITE_SIDECARS)
    ws.db.executemany("INSERT OR IGNORE INTO ios_watches VALUES(?,?,?)", ((root, f, uri) for f in watch))
    return child


def dispatch(ctx, batch):
    ws, entries = ctx.ws, batch.manifest_entries
    with ws.transaction():
        ctx.check()
        validity.check_generation(ws, ctx.node["uri"], ctx.generation)
        sides = sqlite_companions(ws, ctx.node)
        for _, _, fields, matches in entries:
            if fields["mapped_uri"] and not _content(ws, matches[0], fields, ctx.check):
                fields.update(mapping_status="DIGEST_MISMATCH", mapped_uri=None)
        by_id = {f["file_id"].lower(): f for _, _, f, _ in entries if isinstance(f["file_id"], str)}
        # A 40-character name is only a hint. Unlisted databases retain independent analysis.
        ctx.unlisted = []
        for key, files in batch.manifest_files.items():
            for ref in files:
                if key not in by_id:
                    ws.put("ios_unlisted", ref["uri"], [ctx.node["uri"], ctx.node["stamp"]])
                    ctx.unlisted.append(ref)
                elif ws.get("ios_unlisted", ref["uri"]):
                    ws.delete("ios_unlisted", ref["uri"])
        for loc, _, fields, matches in entries:
            if not fields["mapped_uri"]:
                continue
            ref = matches[0]
            if ref["kind"] == "sqlite":
                keys = [identifier(fields["domain"], fields["path"]+s) for s in SQLITE_SIDECARS]
                if any((k in by_id or batch.manifest_files.get(k)) and not by_id.get(k, {}).get("mapped_uri")
                       for k in keys):
                    fields.update(mapping_status="COMPANION_UNRESOLVED")
                    continue
            child = _copy(ctx, loc, fields, ref, sides)
            ctx.members.append(child)
            if ws.db.execute("SELECT 1 FROM mobile_runs WHERE source_uri=? AND active=1", (ref["uri"],)).fetchone():
                validity.withdraw(ws, ref["uri"], "已核验备份逻辑路径，请从逻辑件查看应用内容", "IDENTIFIED")
        _project(batch, entries)
        ctx.check()
