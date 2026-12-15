"""Android, iOS and HarmonyOS metadata and SQLite residual record candidates."""
from __future__ import annotations

import io
import re
import zipfile
from collections import Counter
from copy import copy
from functools import partial
from pathlib import PurePosixPath

from ..dependencies import check_rollback_journal, wal_companion
from ..mobile import apps, ios_harmony
from ..mobile.formats import parse_json_stream, safe_xml
from ..mobile.history import snapshot_schema
from ..mobile.observations import Batch, observation
from ..mobile.pages import MAX_PAGES, MAX_ROWS, leaf_candidates, record, residuals, varint
from ..mobile.sqlite_wal import materialize_wal_snapshot, scan_group, sqlite_group, wal_records
from ..mobile.store import MobileStore
from ..native.archives import safe_path, zip_preflight
from ..native.database import check_sidecars
from ..native.members import verified_stream
from ..protocol import Fault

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
    data = parse_json_stream(clean.encode())["document"]
    if not isinstance(data, dict):
        raise Fault("需要 JSON 对象")
    return data


def harmony(ctx, batch):
    samples = Counter()

    def sample(kind, data):
        # The full set is indexed by member and record in the same batch.
        if samples[kind] < 3:
            ctx.add(TRACK, kind, data)
        samples[kind] += 1

    with verified_stream(ctx.ws, ctx.node, ctx.check) as f:
        zip_preflight(f)
        remaining = 16*1024**2
        with zipfile.ZipFile(f) as z:
            if len(z.infolist()) > 256:
                batch.summary["partial"] = True
            for i, entry in enumerate(z.infolist()[:256]):
                ctx.check()
                member = entry.filename
                name = PurePosixPath(member).name
                if entry.is_dir() or not (name in ("module.json5", "module.json", "pack.info")
                                           or name.endswith((".rdb", ".db", ".json", ".jsonl"))
                                           or "preferences" in PurePosixPath(member).parts):
                    continue
                if (entry.flag_bits & 1 or not safe_path(member) or entry.orig_filename != member
                        or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                        or entry.file_size > min(remaining, 4*1024**2, 200*max(1, entry.compress_size))):
                    batch.summary["partial"] = True
                    continue
                remaining -= entry.file_size
                batch.origin = dict(member=member, member_index=i)
                raw = z.read(entry)
                if name in ("module.json5", "module.json", "pack.info"):
                    doc = json5_object(raw)
                    summary = doc.get("summary")
                    details = doc.get("module", summary.get("app") if isinstance(summary, dict) else {})
                    if not isinstance(details, dict):
                        details = {}
                    data = {k: details[k] for k in ("name", "type", "bundleName", "deviceTypes", "mainElement")
                            if k in details}
                    batch.add("harmony", {}, doc, event_type="module", source_kind="package")
                    sample("harmony_module", dict(data, file=member))
                elif name.endswith((".rdb", ".db")) and raw.startswith(b"SQLite format 3\0"):
                    derived = ctx.ws.derive(ctx.node["uri"], f"arkdata-{i}.rdb", lambda o: o.write(raw),
                                            "sqlite", metadata={"member": member})
                    batch.origin["derived"] = derived["uri"]
                    with materialize_wal_snapshot(ctx.ws.resolve(derived["uri"]), None) as db:
                        info = snapshot_schema(db)
                        apps.read_database(batch, db, harmony=True)
                    sample("arkdata", dict(info, derived=derived["uri"], member=member))
                elif "preferences" in PurePosixPath(member).parts and name.endswith(".xml"):
                    fields = ios_harmony.preferences(batch, raw)
                    sample("harmony_preferences", {"file": member, "fields": fields[:40]})
                elif name.endswith((".json", ".jsonl")) and (
                        name.startswith("backup_info") or {"kv", "kvstore", "el1", "el2"} & set(PurePosixPath(member).parts)):
                    ios_harmony.harmony_json(batch, io.BytesIO(raw), name.startswith("backup_info"))


def _publish(ctx, batch, *, history=(), wal_summary=None):
    """Submit one atomic run, including P1 history and the current P2 projection."""
    from . import VERSION

    result = batch.result()
    summary = result["summary"]
    if not (batch.observations or history or wal_summary or batch.summary):
        return
    if "plist_counts" in summary:
        ctx.add(TRACK, "plist_typed_summary", {"counts": summary["plist_counts"], "format": summary["plist_format"]})
    elif "photos" in summary:
        ctx.add(TRACK, "ios_photos_summary", summary["photos"])
    elif batch.context["platform"] == "harmony":
        ctx.add(TRACK, "harmony_kv_summary", {"events": summary["events"]})
    elif batch.observations:
        keys = ("primary_count", "fts_count", "fts_supplemental_count", "deduplicated_count", "top_level_count",
                "expanded_child_count", "category_counts", "observation_count", "families", "events", "partial")
        ctx.add(TRACK, "mobile_app_summary", {k: summary[k] for k in keys if k in summary})
    if summary["queues"]:
        ctx.add(TRACK, "mobile_unknown_queue", {"queues": summary["queues"]})
    if batch.context["app_family"] == "ios_backup":
        # Keep the legacy question/search sample. Full mappings are in MobileStore.
        for line, item in enumerate(batch.observations[:3], 1):
            fields = item["fields"]
            ctx.add(TRACK, "ios_file", {k: v for k, v in fields.items() if k != "metadata"}, line=line)
    if wal_summary:
        summary["app_events"] = summary["events"]
        partial_read = summary.get("partial", False)
        summary.update(wal_summary)
        summary["partial"] |= partial_read
    # Keep P1's top-level row, diff and offsets available for history readers.
    # Residual previews are capped independently of the records saved here.
    archived = []
    for i, record in enumerate(history):
        committed = record.get("tier") == "committed_wal_history"
        loc = {k: record[k] for k in ("table", "key", "commit_index", "first_frame", "commit_frame", "page", "byte_range",
                                      "byte_ranges", "region", "offset", "frame") if k in record}
        if wal_summary and record["region"].startswith("wal_"):
            loc["wal_uri"] = wal_summary["wal_uri"]
        ident = f"{batch.context['source_group']}-history-{i}"
        item = observation(ident, batch.context["app_family"], loc, record.get("row", {}),
                           namespace=batch.context["source_group"], event_type=record.get("event", "residual"),
                           source_kind="wal_history" if committed else "page_residual",
                           version_tag=f"commit:{record['commit_index']}" if committed else "fragment",
                           record_status="historical" if committed else "candidate")
        archived.append({**item, **record})
    result["observations"] = [*archived, *batch.observations]
    ctx.on_publish.append(partial(MobileStore(ctx.ws).publish_run, ctx.node, files=ctx.files,
                                  parser_version=VERSION, check=ctx.check, **result))


def _emit_pages(ctx, info, wal=None):
    candidates = info.pop("candidates")
    ctx.add(TRACK, "sqlite_pages", dict(info, candidates=len(candidates)))
    for item in candidates[:3]:
        offset = item.get("offset", 0)
        if wal and item["region"].startswith("wal_"):
            item = dict(item, wal_uri=wal["uri"])
            offset = 0
        ctx.add(TRACK, "residual", item, offset=offset)
    return candidates


def _wal_history(ctx, group, wal):
    history = group.replay()
    pages = scan_group(group, history)
    summary = {k: history[k] for k in ("db_sha256", "wal_sha256", "wal_status", "verified_commit",
                                      "first_comparable_commit", "replayed_commits", "partial")}
    summary.update(wal_uri=wal["uri"], commits=len(history["commits"]), frames=len(history["frames"]),
                   events=len(history["events"]), unverified_frames=sum(
                       not frame["verified_commit"] for frame in history["frames"]))
    ctx.add(TRACK, "sqlite_wal_history", summary)
    candidates = _emit_pages(ctx, pages, wal)
    physical = [r for r in candidates if r["tier"] != "committed_wal_history"]
    return history["events"] + physical, dict(summary, snapshots=history["snapshots"], boundaries=history["commits"])


def _database(ctx, batch, on_snapshot, scan_pages):
    wal = wal_companion(ctx.node, ctx.files)
    verify = check_rollback_journal if wal else check_sidecars
    verify(ctx.path)
    expected = ctx.node["sha256"], wal["sha256"] if wal else None
    wal_path = ctx.ws.resolve(wal["uri"]) if wal else None
    history, summary = [], None
    with sqlite_group(ctx.path, wal_path, expected=expected, check=ctx.check) as group:
        if wal:
            history, summary = _wal_history(ctx, group, wal)
        elif scan_pages:
            pages = residuals(group.db, group.size, schema=group.schema, check=ctx.check)
            history = _emit_pages(ctx, pages)
        # Never present a verified prefix of a damaged WAL as a current chat.
        if not group.info["partial"]:
            group.advance(len(group.info["commits"]))
            if wal and group.index:
                batch.context["wal_snapshot"] = dict(wal_uri=wal["uri"], **group.commit_location(group.index))
            with group.connection() as db:
                info = snapshot_schema(db)
                ctx.add("server", "database", info)
                if ctx.node["name"].lower().endswith(".rdb"):
                    ctx.add(TRACK, "arkdata", info)
                apps.read_database(batch, db)
            if on_snapshot:
                snapshot = copy(ctx)
                snapshot.path = group.path
                on_snapshot(snapshot)
    verify(ctx.path)
    _publish(ctx, batch, history=history, wal_summary=summary)


def analyze(ctx, *, on_snapshot=None):
    name, kind = ctx.node["name"].lower(), ctx.node["kind"]
    rel = ctx.node["relative"].lower()
    batch = Batch(ctx.node, ctx.files, ctx.check)
    chat = "chat" in name or "message" in name or "mobile/" in rel or name.endswith(".rdb")
    if kind == "sqlite":
        _database(ctx, batch, on_snapshot, chat and name != "manifest.db")
        return
    if name == "build.prop":
        props = {}
        for line in ctx.head.decode("utf8", "replace").splitlines():
            k, _, v = line.partition("=")
            if k.startswith(("ro.product.", "ro.build.version.", "ro.build.fingerprint", "persist.sys.timezone")):
                props[k] = v[:200]
        ctx.add(TRACK, "android_build", props)
    if name == "packages.xml" and kind != "abx":
        root = safe_xml(ctx.read(2**20))
        for element in root.findall("package")[:500]:
            ctx.add(TRACK, "android_package", {k: element.attrib[k] for k in
                                              ("name", "version", "codePath", "ft", "it", "ut", "userId")
                                              if k in element.attrib})
    if "dropbox/" in rel and (match := re.match(r"system_(boot|restart)@(\d{13})", name)):
        ctx.add(TRACK, "android_boot", {"epoch_ms": match[2], "event": match[1]})
    if name.endswith((".hap", ".app")) and kind == "zip":
        harmony(ctx, batch)
    elif chat and name.endswith("-wal"):
        with verified_stream(ctx.ws, ctx.node, ctx.check) as stream:
            info = wal_records(stream)
            info["scope"] = "standalone_wal"
        candidates = _emit_pages(ctx, info)
        # A paired WAL is already handled by the database's verified group.
        # Only a standalone input needs a separate unverified candidate run.
        with ctx.ws.lock:
            if ctx.node["source"]:
                paired = ctx.ws.db.execute("""SELECT 1 FROM nodes WHERE source=? AND relative=?
                    AND kind='sqlite' AND is_current=1""", (ctx.node["source"], ctx.node["relative"][:-4])).fetchone()
            else:
                paired = ctx.ws.db.execute("""SELECT 1 FROM nodes WHERE path=? AND area='raw_evidence'
                    AND kind='sqlite' AND is_current=1""", (ctx.node["path"][:-4],)).fetchone()
        if not paired:
            batch.summary.update(info)
            _publish(ctx, batch, history=candidates)
        return
    elif file_kind := apps.file_kind(ctx.node, batch.context):
        with verified_stream(ctx.ws, ctx.node, ctx.check) as stream:
            doc = apps.read_file(batch, stream, file_kind)
        if name in {"info.plist", "manifest.plist"} and isinstance(doc, dict):
            fields = ("Device Name", "Product Type", "Product Version", "IsEncrypted",
                      "Last Backup Date", "Version", "Build Version")
            ctx.add(TRACK, "ios_backup", {k: str(doc[k])[:200] for k in fields if k in doc})
    _publish(ctx, batch)
