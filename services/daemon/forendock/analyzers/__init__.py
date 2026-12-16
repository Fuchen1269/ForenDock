"""Offline analysis operators. Facts are stored locally and paged as bounded entities."""
from __future__ import annotations

from ..dependencies import MMKV_WEAK_MAGIC
from ..mobile import enterprise_im, vendor_backups
from ..native import expansion, configs, containers_weblogs, database, fat, headers, media, windows_artifacts
from ..workspace import reader

from . import ai_forensics, binary_program, computer, iov_can, mobile, network_pcap, server

OPERATORS = (computer, mobile, server, binary_program, iov_can, ai_forensics)
VERSION = "3.43"
DISKS = {"raw", "qcow2", "vmdk", "vhd", "vhdx", "ewf", "dmg", "android_sparse"}


def _snapshot_operators(ctx):
    # All legacy SQLite consumers see only this immutable working copy.
    for operator in OPERATORS:
        if operator is not mobile:
            ctx.check()
            operator.analyze(ctx)


def analyze(ctx):
    node, path, uri = ctx.node, ctx.path, ctx.node["uri"]
    match, head, tail = headers.examine(path)
    ctx.head, ctx.tail = head, tail
    # The suffix on $I is the deleted file's extension, never the metadata format.
    if windows_artifacts.is_recycle(ctx):
        ctx.add("computer", "signature", dict(format="recycle_bin", basis="name and version"))
        windows_artifacts.analyze(ctx, computer.link_data)
        return
    if vendor_backups.analyze(ctx):
        return
    kind = match.kind
    # Never treat a guessed replacement header as a readable enterprise database.
    if enterprise_im.protected(ctx):
        ctx.add("mobile", "signature", dict(format=kind if not match.repair else "unknown",
                                            basis="missing SQLite header"))
        return
    if kind in MMKV_WEAK_MAGIC and not match.repair and mobile.kv.matches_weak_magic(ctx):
        ctx.add("mobile","signature",dict(format="mmkv",basis="length and records",weak_magic=kind))
        mobile.analyze(ctx)
        return
    config_kind = configs.config_type(node["relative"])
    ctx.container_kind = containers_weblogs.classify(node, head, config_kind, tail, read=ctx.read)
    if ctx.container_kind == "whiteout":
        config_kind = None
    track = ("mobile" if kind in {"abx", "apk", "axml", "dex"} else
             "binary_program" if kind in {"pe", "elf"} else
             "network_pcap" if kind in {"pcap", "pcapng"} else
             "iov_can" if kind == "blf" else
             "ai_forensics" if kind in {"png", "jpeg", "gif", "tiff", "bmp", "wav"} else
             "server" if config_kind or ctx.container_kind or kind == "sqlite" else "computer")
    entropy = headers.entropy(head)
    ctx.add(track, "signature", {"format": kind, "basis": match.reason, "entropy": entropy,
                                 "prefix_damage": bool(match.repair)})
    if match.repair:
        fixed = headers.repair(ctx.ws, uri, match)
        ctx.add(track, "repair", {"derived": fixed["uri"], "sha256": fixed["sha256"],
                                  "replaced": len(match.repair), "reason": match.reason})
        path = ctx.ws.resolve(fixed["uri"])
        uri = fixed["uri"]
    if kind in DISKS:
        layout = headers.disk_summary(kind, head, tail, node["size"])
        ctx.add("computer", "disk", layout)
        if kind == "raw" and node["area"] == "raw_evidence":
            from ..disk.source import family
            if family(node):
                layout.update(scope="segment_only",requires_logical_scan=True)
            else:
                fat.analyze(ctx, layout)
    if kind == "abx":
        ctx.abx = media.translate_abx(ctx.ws, uri)
        ctx.add("mobile", "abx", ctx.abx)
    if kind in ("jpeg", "tiff"):
        with reader(path) as f:
            if info := media.media_metadata(f):
                ctx.add("ai_forensics", "exif", info)
    if kind == "sqlite":
        if not match.repair:
            ctx.head, ctx.tail = head, tail
            mobile.analyze(ctx, on_snapshot=_snapshot_operators)
            return
        ctx.add("server", "database", database.schema(path))
    if kind in ("pcap", "pcapng"):
        network_pcap.analyze(ctx, path)
    if kind in expansion.KINDS:
        data = expansion.analyze(ctx, uri, kind)
        for item in data.pop("configs"):
            ctx.add("server", item["type"], item)
        if package := data.pop("apk", None):
            ctx.add("binary_program", "apk", package)
        ctx.add(track, "archive", data)
        if data["encrypted"]:
            ctx.flag("ZIP 目录标记为加密")
    elif config_kind and config_kind != "environment":
        with reader(path) as f:
            info = configs.config(node["relative"], f.read(configs.LIMIT+1))
        ctx.add("server", info["type"], info)
        # Only standalone source files have directly addressable physical line numbers.
        if info["type"] in ("history", "cron"):
            for row in info.get("commands", info.get("entries", [])):
                ctx.add("server", info["type"]+"_entry", row, line=row["line"])
        if info["type"] == "web":
            for row in info["directives"]:
                ctx.add("server", "web_directive", row, line=row["line"])
    if head[3:11] == b"-FVE-FS-" or head.startswith(b"LUKS\xba\xbe"):
        ctx.flag("磁盘加密容器标记")
    elif kind == "unknown" and len(head) >= 4096 and entropy > 7.85:
        ctx.flag("高熵样本，可能为加密或压缩数据")

    ctx.head, ctx.tail = head, tail
    for operator in OPERATORS:
        ctx.check()
        operator.analyze(ctx)
