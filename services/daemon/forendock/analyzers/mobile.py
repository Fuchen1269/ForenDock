"""Android, iOS and HarmonyOS metadata and SQLite residual record candidates."""
from __future__ import annotations

import hashlib
import json
import plistlib
import re
import zipfile
from copy import copy
from functools import partial
from pathlib import PurePosixPath

from ..dependencies import SQLITE_SIDECARS, check_rollback_journal, wal_companion
from ..mobile.history import snapshot_schema
from ..mobile.pages import MAX_PAGES, MAX_ROWS, leaf_candidates, record, residuals, varint
from ..mobile.sqlite_wal import materialize_wal_snapshot, scan_group, sqlite_group, wal_records
from ..mobile.store import MobileStore
from ..native.archives import safe_path, zip_preflight
from ..native.database import check_sidecars
from ..native.members import verified_stream
from ..protocol import Fault
from ..workspace import reader
from .computer import xml_root

TRACK = "mobile"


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
    data = json.loads(clean)
    if not isinstance(data, dict):
        raise Fault("需要 JSON 对象")
    return data


def _schema(path):
    check_sidecars(path)
    with materialize_wal_snapshot(path, None) as db:
        return snapshot_schema(db)


def harmony(ctx):
    with reader(ctx.path) as f:
        zip_preflight(f)
        remaining = 16*1024**2
        with zipfile.ZipFile(f) as z:
            for i, entry in enumerate(z.infolist()[:256]):
                if (entry.flag_bits & 1 or not safe_path(entry.filename)
                        or entry.file_size > min(remaining, 4*1024**2)):
                    continue
                name = PurePosixPath(entry.filename).name
                remaining -= entry.file_size
                if name in ("module.json5", "module.json", "pack.info"):
                    doc = json5_object(z.read(entry))
                    details = doc.get("module", doc.get("summary", {}).get("app", {}))
                    data = {k: details[k] for k in ("name", "type", "bundleName", "deviceTypes", "mainElement")
                            if k in details}
                    ctx.add(TRACK, "harmony_module", dict(data, file=entry.filename))
                elif name.endswith((".rdb", ".db")):
                    raw = z.read(entry)
                    if raw.startswith(b"SQLite format 3\0"):
                        derived = ctx.ws.derive(ctx.node["uri"], f"arkdata-{i}.rdb",
                                                lambda o: o.write(raw), "sqlite",
                                                metadata={"member": entry.filename})
                        info = _schema(ctx.ws.resolve(derived["uri"]))
                        ctx.add(TRACK, "arkdata", dict(info, derived=derived["uri"], member=entry.filename))
                elif "/preferences/" in entry.filename and entry.file_size <= 2**18:
                    raw = z.read(entry)
                    if raw.lstrip().startswith(b"<"):
                        fields = [el.get("name", "") for el in xml_root(raw).iter() if el.get("name")]
                        ctx.add(TRACK, "harmony_preferences", {"file": entry.filename, "fields": fields[:40]})


def ios(ctx):
    check_sidecars(ctx.path)
    with materialize_wal_snapshot(ctx.path, None) as db:
        _ios_files(ctx, db)


def _ios_files(ctx, db):
    if "Files" not in snapshot_schema(db)["tables"]:
        return
    lookup = {n["name"].lower(): n["uri"] for n in ctx.files}
    rows = db.execute("SELECT fileID, domain, relativePath, flags FROM Files ORDER BY fileID LIMIT 5000")
    for line, (id, domain, relative, flags) in enumerate(rows, 1):
        if not isinstance(id, str) or not re.fullmatch("[0-9a-fA-F]{40}", id):
            continue
        if not isinstance(domain, str) or not isinstance(relative, str):
            continue
        match = hashlib.sha1(f"{domain}-{relative}".encode(), usedforsecurity=False).hexdigest()
        ctx.add(TRACK, "ios_file", {"file_id": id, "domain": domain[:240], "path": relative[:400],
                                    "flags": flags, "name_verified": match == id.lower(),
                                    "mapped_uri": lookup.get(id.lower())}, line=line)


def _emit_pages(ctx, info, wal=None):
    candidates = info.pop("candidates")
    ctx.add(TRACK, "sqlite_pages", dict(info, candidates=len(candidates)))
    for item in candidates:
        offset = item.get("offset", 0)
        if wal and item["region"].startswith("wal_"):
            # Entity offsets address the main node. WAL byte ranges belong to the companion.
            item = dict(item, wal_uri=wal["uri"])
            offset = 0
        ctx.add(TRACK, "residual", item, offset=offset)


def _analyze_wal(ctx, wal, on_snapshot):
    from . import VERSION

    check_rollback_journal(ctx.path)
    names = {ctx.node["name"] + suffix for suffix in SQLITE_SIDECARS}
    files = [f for f in ctx.files if f["name"] in names]
    expected = ctx.node["sha256"], wal["sha256"]
    with sqlite_group(ctx.path, ctx.ws.resolve(wal["uri"]), expected=expected, check=ctx.check) as group:
        history = group.replay()
        pages = scan_group(group, history)
        summary = {k: history[k] for k in ("db_sha256", "wal_sha256", "wal_status", "verified_commit",
                                          "first_comparable_commit", "replayed_commits", "partial")}
        summary.update(wal_uri=wal["uri"], commits=len(history["commits"]), frames=len(history["frames"]),
                       events=len(history["events"]), unverified_frames=sum(
                           not frame["verified_commit"] for frame in history["frames"]))
        ctx.add(TRACK, "sqlite_wal_history", summary)
        physical = [r for r in pages["candidates"] if r["tier"] != "committed_wal_history"]
        _emit_pages(ctx, pages, wal)
        # A partial WAL prefix is history only. Do not publish it as a current ledger or chat.
        if not group.info["partial"]:
            group.advance(len(history["commits"]))
            snapshot = copy(ctx)
            snapshot.path = group.path
            name = ctx.node["name"].lower()
            with group.connection() as db:
                info = snapshot_schema(db)
                ctx.add("server", "database", info)
                if name == "manifest.db":
                    _ios_files(ctx, db)
                if name.endswith(".rdb"):
                    ctx.add(TRACK, "arkdata", info)
            if on_snapshot:
                on_snapshot(snapshot)

    check_rollback_journal(ctx.path)
    observations = history["events"] + physical
    # Publish only after the engine has rechecked all inputs, in the same transaction as the facts.
    ctx.on_publish.append(partial(MobileStore(ctx.ws).publish_run, ctx.node, observations,
                                  files=files, parser_version=VERSION, check=ctx.check,
                                  summary=dict(summary, snapshots=history["snapshots"],
                                               boundaries=history["commits"])))


def analyze(ctx, *, on_snapshot=None):
    name, kind = ctx.node["name"].lower(), ctx.node["kind"]
    rel = ctx.node["relative"].lower()
    if name in {"info.plist", "manifest.plist"}:
        doc = plistlib.loads(ctx.read(2**20))
        fields = ("Device Name", "Product Type", "Product Version", "IsEncrypted",
                  "Last Backup Date", "Version", "Build Version")
        ctx.add(TRACK, "ios_backup", {k: str(doc[k])[:200] for k in fields if k in doc})
    if kind == "sqlite" and (wal := wal_companion(ctx.node, ctx.files)):
        _analyze_wal(ctx, wal, on_snapshot)
        return
    if kind == "sqlite" and name == "manifest.db":
        ios(ctx)
    if name == "build.prop":
        props = {}
        for line in ctx.head.decode("utf8", "replace").splitlines():
            k, _, v = line.partition("=")
            if k.startswith(("ro.product.", "ro.build.version.", "ro.build.fingerprint", "persist.sys.timezone")):
                props[k] = v[:200]
        ctx.add(TRACK, "android_build", props)
    if name == "packages.xml" and kind != "abx":
        root = xml_root(ctx.read(2**20))
        for element in root.findall("package")[:500]:
            ctx.add(TRACK, "android_package", {k: element.attrib[k] for k in
                                              ("name", "version", "codePath", "ft", "it", "ut", "userId")
                                              if k in element.attrib})
    if "dropbox/" in rel and (match := re.match(r"system_(boot|restart)@(\d{13})", name)):
        ctx.add(TRACK, "android_boot", {"epoch_ms": match[2], "event": match[1]})
    if name.endswith((".hap", ".app")) and kind == "zip":
        harmony(ctx)
    if name.endswith(".rdb") and kind == "sqlite":
        ctx.add(TRACK, "arkdata", _schema(ctx.path))
    chat = ("chat" in name or "message" in name or "mobile/" in rel or name.endswith(".rdb"))
    if chat and (kind == "sqlite" or name.endswith("-wal")) and name != "manifest.db":
        with verified_stream(ctx.ws, ctx.node, ctx.check) as stream:
            if name.endswith("-wal"):
                # The standalone stream has no main file. Verification belongs to the DB operator.
                info = wal_records(stream)
                info["scope"] = "standalone_wal"
            else:
                info = residuals(stream, ctx.node["size"], check=ctx.check)
        _emit_pages(ctx, info)
