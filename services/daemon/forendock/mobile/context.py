"""Classify registered logical paths without inspecting any host directories."""
from __future__ import annotations

import hashlib
import re
from pathlib import PurePosixPath

from ..protocol import encode


PACKAGES = {
    "org.telegram.messenger": "telegram", "org.telegram.messenger.web": "telegram",
    "org.thunderdog.challegram": "telegram", "ph.telegra.telegraph": "telegram",
    "com.tencent.mm": "wechat", "com.tencent.xin": "wechat",
    "com.tencent.mobileqq": "qq", "com.tencent.mqq": "qq",
    "com.whatsapp": "whatsapp", "com.whatsapp.w4b": "whatsapp",
    "com.mattermost.rn": "mattermost",
}
PACKAGE = re.compile(r"[A-Za-z][\w]*(?:\.[\w]+)+")
PROFILE = re.compile(r"(?:^|[._ -])(?:dual|clone|parallel)(?:apps?|space)?(?:[._ -]?\d+)?(?:$|[._ -])")
REPORT = {"report", "reports", "vendor_report", "报告", "取证报告"}
DESKTOP = {"desktop", "desktop_export", "telegram desktop", "chat export"}


def _profile(parts):
    # An explicit clone container can itself hold a user/0 tree.
    profiles = [f"{part}/{number}" for part, number in zip(parts, parts[1:])
                if part in {"user", "user_de"} and number.isdecimal() and number != "0"]
    profiles.extend(p for p in parts if PROFILE.search(p) or "分身" in p)
    if profiles:
        return "/".join(profiles)
    if "primary" in parts or any(pair in {("user", "0"), ("user_de", "0"), ("data", "data")}
                                 for pair in zip(parts, parts[1:])):
        return "primary"
    return "unknown"


def _package(parts):
    for i, part in enumerate(parts):
        if part.lower() in PACKAGES:
            return part
        if part.startswith(("AppDomain-", "AppDomainGroup-")):
            return part.split("-", 1)[1]
        if (PACKAGE.fullmatch(part) and i and
                (parts[i-1].lower() in {"data", "media", "obb", "apps"}
                 or (i >= 2 and parts[i-2].lower() in {"user", "user_de"} and parts[i-1].isdecimal()))):
            return part
    return ""


def classify_source(node, files=None):
    """Path hints are provisional. Unknown identity or export scope stays unknown."""
    logical = node.get("relative") or node.get("path") or node["name"]
    path = PurePosixPath(str(logical).replace("\\", "/"))
    parts = path.parent.parts
    dirs = tuple(p.lower() for p in parts)
    name = path.name.lower()
    base = name.rsplit("-", 1)[0] if name.endswith(("-shm", "-journal", "-wal")) else name
    package = node.get("app_package") or _package(parts)
    family = PACKAGES.get(package.lower(), next((p for p in dirs if p in PACKAGES.values()), "unknown"))
    space = _profile(dirs)
    ios_manifest = base in {"manifest.db", "info.plist", "manifest.plist", "status.plist"}
    has_manifest = any(f.get("name", "").lower() == "manifest.db" for f in files or ())
    if REPORT.intersection(dirs) or re.match(r"(?:vendor[_-]?)?report[._-]", base):
        platform = "report"
    elif DESKTOP.intersection(dirs) or (base == "result.json" and family == "telegram"):
        platform = "desktop_export"
    elif ios_manifest or has_manifest or {"ios", "iphone", "mobilesync"}.intersection(dirs) or base in {
            "photos.sqlite", "sms.db"} or any(p.startswith("appdomain") for p in dirs):
        platform = "ios"
    elif ({"harmony", "harmonyos", "ohos", "鸿蒙", "el1", "el2", "kvstore"}.intersection(dirs)
          or base.endswith((".hap", ".rdb")) or base.startswith("backup_info")):
        platform = "harmony"
    elif ("android" in dirs or package or space != "unknown" or base in {"packages.xml", "build.prop"}
          or node.get("kind") in {"abx", "apk", "axml", "dex"}):
        platform = "android"
    else:
        platform = "unknown"

    if name != base:
        role = name.rsplit("-", 1)[1]
    elif ios_manifest:
        role = "backup_manifest"
    elif {"cache", "caches", "thumbnails"}.intersection(dirs):
        role = "cache"
    elif {"attachments", "media", "photos", "files", "附件"}.intersection(dirs) and not (
            node.get("kind") == "sqlite" or name.endswith((".db", ".sqlite", ".rdb"))):
        role = "attachment"
    elif platform in {"report", "desktop_export"}:
        role = "vendor_report" if platform == "report" else "desktop_export"
    elif node.get("kind") == "sqlite" or name.endswith((".sqlite", ".db", ".sqlite3", ".rdb")):
        role = "raw_db"
    elif name.endswith((".plist", ".prop", ".xml", ".json", ".json5")) or node.get("kind") == "abx":
        role = "config"
    else:
        role = "other"

    device = next((p for p in parts if re.match(r"^(?:device|phone)[_ -]?\w+", p, re.I)), "unknown")
    account = next((m[1] for p in parts if (m := re.fullmatch(r"account[_-]?(\d+)", p, re.I))), "")
    context = dict(platform=platform, device=device, user_space=space, app_family=family,
                   app_package=package, channel=package, account_id=account, source_role=role,
                   tool_name="", tool_version="", export_scope="unknown")
    context.update({k: node[k] for k in context if k in node})
    # Importing a sidecar separately can change its relative root. Use registered
    # physical paths for originals and container-local paths for extracted members.
    origin = path if node.get("source") or not node.get("path") else PurePosixPath(node["path"])
    main_name = path.name.rsplit("-", 1)[0] if name != base else path.name
    group = [node.get("source"), str(origin.parent), main_name]
    context["source_group"] = node.get("source_group") or hashlib.sha256(encode(group)).hexdigest()[:24]
    return context


REPORT_SUFFIXES = {".csv", ".tsv", ".xlsx", ".html", ".htm", ".json", ".jsonl"}
ATTACHMENT_DIRS = {"attachments", "media", "files", "photos", "video_files", "voice_messages",
                   "audio_files", "stickers", "附件"}


def report_path(node, context=None):
    path = PurePosixPath(node["relative"].lower())
    if path.suffix not in REPORT_SUFFIXES:
        return False
    if path.name == "result.json":
        return True
    dirs = set(path.parent.parts)
    if dirs & ATTACHMENT_DIRS:
        return False
    platform = (context or classify_source(node))["platform"]
    return (platform in {"report", "desktop_export", "android", "ios"}
            or bool(dirs & {"mobile", "exports", "export", "reports", "vendor", "competition"})
            or any(word in path.name for word in ("chat", "report", "export", "messages", "报告", "导出"))
            or path.suffix in {".xlsx", ".tsv"})
