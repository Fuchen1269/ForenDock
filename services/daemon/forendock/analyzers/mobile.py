"""Android, iOS and HarmonyOS metadata and SQLite residual record candidates."""
from __future__ import annotations

from copy import copy
from functools import partial
from itertools import chain
from pathlib import PurePosixPath

from ..dependencies import check_rollback_journal, check_sqlite_inputs, wal_companion
from ..mobile import android_files, apps, ios_harmony
from ..mobile import harmony, kv, structures
from ..mobile.harmony import json5_object
from ..mobile.history import snapshot_schema
from ..mobile.observations import Batch, observation
from ..mobile.pages import MAX_PAGES, MAX_ROWS, leaf_candidates, record, residuals, varint
from ..mobile.sqlite_wal import scan_group, sqlite_group, wal_records
from ..mobile.store import MobileStore
from ..native.database import check_sidecars
from ..native.members import verified_stream
from ..protocol import Fault

TRACK = "mobile"


def _publish(ctx, batch, *, history=(), wal_summary=None):
    """Submit one atomic run, including P1 history and the current P2 projection."""
    from . import VERSION

    stage_history = wal_summary is not None and hasattr(batch,"stage_history")
    if stage_history:
        batch.flush()
    result = batch.result()
    summary = result["summary"]
    if not (batch.ordinal or history or wal_summary or batch.summary):
        return
    if "plist_counts" in summary:
        ctx.add(TRACK, "plist_typed_summary", {"counts": summary["plist_counts"], "format": summary["plist_format"]})
    elif "photos" in summary:
        ctx.add(TRACK, "ios_photos_summary", summary["photos"])
    elif batch.context["platform"] == "harmony":
        ctx.add(TRACK, "harmony_kv_summary", {"events": summary["events"]})
    elif batch.ordinal:
        keys = ("primary_count", "fts_count", "fts_supplemental_count", "deduplicated_count", "top_level_count",
                "expanded_child_count", "category_counts", "observation_count", "families", "events", "partial")
        ctx.add(TRACK, "mobile_app_summary", {k: summary[k] for k in keys if k in summary})
    if summary["queues"]:
        ctx.add(TRACK, "mobile_unknown_queue", {"queues": summary["queues"]})
    if batch.context["app_family"] == "ios_backup":
        # Keep the legacy question/search sample. Full mappings are in MobileStore.
        for line, item in enumerate(getattr(batch,"first_rows",[]) or batch.observations[:3], 1):
            fields = item["fields"]
            ctx.add(TRACK, "ios_file", {k: v for k, v in fields.items() if k != "metadata"}, line=line)
    if wal_summary:
        summary["app_events"] = summary["events"]
        partial_read = summary.get("partial", False)
        summary.update(wal_summary)
        summary["partial"] |= partial_read
    if summary.get("recovery", {}).get("partial"):
        summary["partial"] = True
    rows = _archive(batch,history,wal_summary)
    if stage_history:
        batch.stage_history(result,rows)
    else:
        result["observations"] = list(rows) if result.get("prepared") else [*rows,*batch.observations]
    ctx.on_publish.append(partial(MobileStore(ctx.ws).publish_run, ctx.node, files=ctx.files,
                                  parser_version=getattr(ctx, "parser_version", VERSION),
                                  check=ctx.check, generation=ctx.generation, **result))
    if hasattr(batch,"history_checkpoint"):
        ctx.on_publish.append(batch.history_checkpoint.released)


def _archive(batch, history, wal_summary):
    # Keep P1's top-level row, diff and offsets available for history readers.
    # Residual previews are capped independently of the records saved here.
    for i, record in enumerate(history):
        committed = record.get("tier") == "committed_wal_history"
        loc = {k: record[k] for k in ("table", "key", "line", "rowid", "row_commit", "commit_index", "first_frame",
                                      "commit_frame", "page", "byte_range",
                                      "byte_ranges", "region", "offset", "frame") if k in record}
        if wal_summary and record["region"].startswith("wal_"):
            loc["wal_uri"] = wal_summary["wal_uri"]
        ident = f"{batch.context['source_group']}-history-{i}"
        item = observation(ident, batch.context["app_family"], loc, record.get("row", {}),
                           namespace=batch.context["source_group"], event_type=record.get("event", "residual"),
                           source_kind="wal_history" if committed else "page_residual",
                           version_tag=f"commit:{record['commit_index']}" if committed else "fragment",
                           record_status="historical" if committed else "candidate")
        if committed and str(record.get("table","")).lower()=="zasset":
            ios_harmony.asset_history(item,batch.context)
        yield {**item, **record}


def _emit_pages(ctx, info, wal=None):
    candidates = info.pop("candidates")
    ctx.add(TRACK, "sqlite_pages", dict(info, candidates=len(candidates), sample_count=min(3, len(candidates))))
    for item in candidates[:3]:
        offset = item.get("offset", 0)
        if wal and item["region"].startswith("wal_"):
            item = dict(item, wal_uri=wal["uri"])
            offset = 0
        ctx.add(TRACK, "residual", item, offset=offset)
    return candidates


def _wal_history(ctx, batch, group, wal):
    from ..mobile.history_catalog import collect
    from ..mobile.wal_resume import ReplayCursor
    checkpoint = ReplayCursor(batch) if hasattr(batch,"slot") and len(group.info["commits"])>=16 else None
    history = group.replay(checkpoint=checkpoint)
    if checkpoint:
        batch.history_checkpoint = checkpoint
    catalogs = collect(batch,history)
    # The physical preview budget is independent of the complete logical event stream.
    pages = scan_group(group, dict(group.info,events=[]))
    summary = {k: history[k] for k in ("db_sha256", "wal_sha256", "wal_status", "verified_commit",
                                      "first_comparable_commit", "replayed_commits", "partial")}
    summary.update(wal_partial=group.info["partial"], window_count=len(history["windows"]), unreplayed=history["unreplayed"],
                   events_truncated=history["events_truncated"], wal_uri=wal["uri"], commits=len(history["commits"]), frames=len(history["frames"]),
                   events=len(history["events"]), unverified_frames=history.get("unverified_frames",0))
    if checkpoint:
        summary["resumed_through_commit"] = checkpoint.resumed
    ctx.add(TRACK, "sqlite_wal_history", summary)
    candidates = _emit_pages(ctx, pages, wal)
    for item in history["events"][:3]:
        ctx.add(TRACK,"residual",dict(item,wal_uri=wal["uri"]))
    return chain(history["events"], candidates), dict(summary,recovery=pages,**catalogs)


def _database(ctx, batch, on_snapshot, scan_pages):
    with ctx.ws.lock:
        check_sqlite_inputs(ctx.ws, ctx.node, ctx.files)
    wal = wal_companion(ctx.node, ctx.files)
    verify = check_rollback_journal if wal else check_sidecars
    verify(ctx.path)
    expected = ctx.node["sha256"], wal["sha256"] if wal else None
    wal_path = ctx.ws.resolve(wal["uri"]) if wal else None
    history, summary = [], None
    with sqlite_group(ctx.path, wal_path, expected=expected, check=ctx.check) as group:
        if wal:
            history, summary = _wal_history(ctx, batch, group, wal)
            if group.info["partial"]:
                summary["snapshot_error"] = group.info["wal_status"]
        elif scan_pages:
            pages = scan_group(group, dict(group.info, events=[]), max_rows=100)
            history = _emit_pages(ctx, pages)
            batch.summary["recovery"] = pages
        # Never present a verified prefix of a damaged WAL as a current chat.
        if not group.info["partial"]:
            group.advance(len(group.info["commits"]))
            if wal and group.index:
                batch.context["wal_snapshot"] = dict(wal_uri=wal["uri"], commit_index=group.index,
                                                     **group.commit_location(group.index))
            batch.reserved = 0 if wal else len(history)
            with group.connection() as db:
                info = snapshot_schema(db)
                ctx.add("server", "database", info)
                if ctx.node["name"].lower().endswith(".rdb"):
                    ctx.add(TRACK, "arkdata", dict(info, derived=ctx.node["uri"], member=ctx.node["relative"])
                            if ctx.node.get("source") else info)
                try:
                    batch.defer_manifest = True
                    apps.read_database(batch, db)
                finally:
                    ctx.coverage = getattr(batch, "coverage", {})
                    ctx.coverage["snapshot"] = batch.context.get("wal_snapshot")
            if on_snapshot:
                snapshot = copy(ctx)
                snapshot.path = group.path
                on_snapshot(snapshot)
    verify(ctx.path)
    if hasattr(batch, "manifest_entries"):
        from ..mobile.ios_backup import dispatch
        dispatch(ctx, batch)
    _publish(ctx, batch, history=history, wal_summary=summary)


def analyze(ctx, *, on_snapshot=None):
    name, kind = ctx.node["name"].lower(), ctx.node["kind"]
    rel = ctx.node["relative"].lower()
    from ..mobile.streaming import StreamBatch
    batch = StreamBatch(ctx) if hasattr(ctx,"parse_key") else Batch(ctx.node, ctx.files, ctx.check)
    if binding := ctx.ws.get("ios_binding", ctx.node["uri"]):
        from ..mobile.context import classify_source
        batch.context["backup_mapping"] = binding
        batch.context["platform"] = "ios"
        manifest = classify_source(ctx.ws.node(binding["manifest_uri"]))
        for key in ("device","user_space"):
            if batch.context[key]=="unknown":
                batch.context[key] = manifest[key]
        batch.origin = dict(manifest_uri=binding["manifest_uri"], payload_uri=binding["payload_uri"],
                            file_id=binding["file_id"], logical_path=ctx.node["relative"])
    harmony.configure(ctx,batch)
    chat = "chat" in name or "message" in name or "mobile/" in rel or name.endswith(".rdb")
    if getattr(ctx, "manifest_payload", False):
        ctx.coverage = {"catalog_complete": False, "dispatch": "awaiting_manifest"}
        ctx.add(TRACK, "backup_payload", {"file_id": name, "status": "awaiting_manifest"})
        return
    if kind == "sqlite":
        _database(ctx, batch, on_snapshot, chat and name != "manifest.db")
        return
    if kv.decode(ctx,batch) or structures.inspect_file(ctx,batch) or android_files.analyze(ctx,batch):
        _publish(ctx,batch)
        return
    if kind=="zip" and harmony.archive(ctx,batch):
        _publish(ctx,batch)
        return
    elif chat and name.endswith("-wal"):
        with verified_stream(ctx.ws, ctx.node, ctx.check) as stream:
            info = wal_records(stream, ctx.check)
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
    elif file_kind := apps.file_kind(ctx.node, batch.context, ctx.head):
        with verified_stream(ctx.ws, ctx.node, ctx.check) as stream:
            doc = apps.read_file(batch, stream, file_kind)
        if file_kind=="preferences" and doc is not None:
            ctx.add(TRACK,"harmony_preferences",{"file":ctx.node["relative"],"fields":doc[:40],"total_keys":len(doc)})
        if name in {"info.plist", "manifest.plist"} and isinstance(doc, dict):
            fields = ("Device Name", "Product Type", "Product Version", "IsEncrypted",
                      "Last Backup Date", "Version", "Build Version")
            ctx.add(TRACK, "ios_backup", {k: str(doc[k])[:200] for k in fields if k in doc})
    _publish(ctx, batch)
