"""Classify registered logical paths without inspecting any host directories."""
from __future__ import annotations

import hashlib
import re
from pathlib import PurePosixPath

from ..protocol import encode


# NEXT bundle names are path evidence. The media provider serves multiple applications.
HARMONY_PACKAGES = {
    "com.tencent.mqq": "qq", "com.tencent.wechat": "wechat",
    "com.alipay.mobile.client": "alipay", "com.ctrip.harmonynext": "ctrip",
    "com.qunar.hos": "qunar", "com.baidu.baiduapp": "baidu",
    "com.sankuai.hmeituan": "meituan", "com.sankuai.dianping": "dianping",
    "com.qiyi.video.hmy": "iqiyi", "com.kuaishou.hmapp": "kuaishou",
    "com.sogou.input": "sogou_input", "com.ss.hm.ugc.aweme": "douyin",
    "com.tencent.wework.hmos": "wework", "com.dangdang.buy2.hm": "dangdang",
    "yylx.danmaku.bili": "bilibili", "com.zhihu.hmos": "zhihu",
    "com.kuaishou.hmnebula": "kuaishou_lite", "com.uc.mobile": "uc_browser",
    "com.tencent.mtthm": "qq_browser", "com.sina.weibo.stage": "weibo",
    "com.ccb.mobilebank.hm": "ccb", "com.alicloud.hmdatabox": "aliyundrive",
    "com.ohos.medialibrary.medialibrarydata": "shared_media_domain", "com.larus.nova.hm": "doubao",
}
COMPATIBLE_PACKAGES = {
    **dict.fromkeys((
        "com.tencent.tim", "com.tencent.qqlite", "com.tencent.minihd.qq", "com.tencent.mobileqqi",
        "com.tencent.eim", "com.tencent.qq", "com.tencent.mqqi", "com.tencent.mipadqq", "com.tencent.mqq.1",
    ), "qq"),
    **dict.fromkeys((
        "org.thunderdog.challegram", "org.telegram.messenger.web", "org.telegram.messenger.beta",
        "org.telegram.android", "org.telegram.messengers", "org.telegram.mtt.messenger",
        "org.telegram.csc.messenger", "org.telegram.telegramhd", "com.tgcn.messenger", "com.tgcn2.messenger",
        "com.easy.abroad", "luktpn.ekdrsw.ykbdrx", "org.telegram.biftogram", "org.telegram.plus", "org.telegram.flychat",
        "org.telegram.flygram", "org.telegram.zhifeiji", "tw.nekomimi.nekogram", "top.qwq2333.nullgram",
        "com.radolyn.ayugram", "org.vidogram.messenger", "org.vidogram.lite", "org.aka.messenger",
        "com.ime.android", "app.nicegram", "com.nicegram.telegram-ios", "app.swiftgram.ios",
    ), "telegram"),
}
ENTERPRISE_PACKAGES = {
    "com.alibaba.android.rimet": "dingtalk", "com.laiwang.dingtalk": "dingtalk",
    "com.ss.android.lark": "feishu", "com.larksuite.lark": "feishu",
    "com.tencent.wework": "wecom",
}
SUPERAPP_PACKAGES = {
    "com.eg.android.alipaygphone": "alipay", "com.alipay.iphoneclient": "alipay",
    "com.ss.android.ugc.aweme": "douyin", "com.zhiliaoapp.musically": "douyin",
    "com.smile.gifmaker": "kuaishou", "com.jiangjia.gif": "kuaishou",
    "com.xingin.xhs": "xiaohongshu", "com.xingin.discover": "xiaohongshu",
    "com.baidu.netdisk": "cloud_drive", "com.alicloud.databox": "cloud_drive",
    "com.autonavi.minimap": "navigation_map", "com.baidu.baidumap": "navigation_map",
}
IOS_PACKAGES = {"ph.telegra.telegraph", "group.ph.telegra.telegraph", "com.alipay.iphoneclient",
                "com.jiangjia.gif", "com.xingin.discover"}
# A directory label is weaker evidence than a package. Match whole components only.
ENTERPRISE_DIRS = {
    "dingtalk": "dingtalk", "钉钉": "dingtalk", "com.alibaba.dingtalkmac": "dingtalk",
    "feishu": "feishu", "lark": "feishu", "飞书": "feishu",
    "wecom": "wecom", "wxwork": "wecom", "wework": "wecom", "企业微信": "wecom",
}
PACKAGES = {
    **HARMONY_PACKAGES, **COMPATIBLE_PACKAGES, **ENTERPRISE_PACKAGES, **SUPERAPP_PACKAGES,
    "org.telegram.messenger": "telegram", "ph.telegra.telegraph": "telegram",
    "group.ph.telegra.telegraph": "telegram",
    "com.tencent.mm": "wechat", "com.tencent.xin": "wechat",
    "com.tencent.mobileqq": "qq",
    "net.whatsapp.whatsapp": "whatsapp", "com.whatsapp": "whatsapp", "com.whatsapp.w4b": "whatsapp",
    "com.mattermost.rn": "mattermost",
}
PACKAGE = re.compile(r"[A-Za-z][\w]*(?:\.[\w]+)+")
CLONE_BUNDLE = re.compile(r"\+clone-([0-9]{1,10})\+([A-Za-z]\w*(?:\.\w+)+)", re.I)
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
        if clone := CLONE_BUNDLE.fullmatch(part):
            return clone[2]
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
    if not parts and node.get("area") == "raw_evidence" and node.get("path"):
        # A single-file import retains just the basename. Use only exact package
        # components of the registered path, without enumerating its parent.
        registered = PurePosixPath(str(node["path"]).replace("\\", "/")).parent.parts
        for i, part in enumerate(registered):
            bundle = _package((part,)).lower()
            if bundle in ENTERPRISE_PACKAGES or bundle in SUPERAPP_PACKAGES or bundle in IOS_PACKAGES:
                start = i
                if i >= 2 and registered[i-2].lower() in {"user", "user_de"} and registered[i-1].isdecimal():
                    start -= 2
                elif i >= 2 and registered[i-2:i] == ("data", "data"):
                    start -= 2
                parts = registered[start:]
                break
            if part.lower() == "postbox":
                parts = registered[max(0, i-1):]
                break
    dirs = tuple(p.lower() for p in parts)
    name = path.name.lower()
    base = name.rsplit("-", 1)[0] if name.endswith(("-shm", "-journal", "-wal")) else name
    package = node.get("app_package") or _package(parts)
    family = PACKAGES.get(package.lower(), next((p for p in dirs if p in {
        "wechat", "qq", "telegram", "whatsapp", "mattermost"}), "unknown"))
    postbox = dirs[-2:] == ("postbox", "db") and base == "db_sqlite"
    if postbox and not package:
        family = "telegram"
    if family == "unknown" and not package:
        candidates = {ENTERPRISE_DIRS[p] for p in dirs if p in ENTERPRISE_DIRS}
        if len(candidates) == 1:
            family = next(iter(candidates))
    space = _profile(dirs)
    ios_manifest = base in {"manifest.db", "info.plist", "manifest.plist", "status.plist"}
    has_manifest = any(f.get("name", "").lower() == "manifest.db" for f in files or ())
    if REPORT.intersection(dirs) or re.match(r"(?:vendor[_-]?)?report[._-]", base):
        platform = "report"
    elif (DESKTOP.intersection(dirs) or (base == "result.json" and family == "telegram")
          or family in ENTERPRISE_PACKAGES.values() and {"windows", "macos", "appdata"}.intersection(dirs)):
        platform = "desktop_export"
    elif (ios_manifest or has_manifest or postbox or package.lower() in IOS_PACKAGES
          or {"ios", "iphone", "mobilesync"}.intersection(dirs)
          or base in {"photos.sqlite", "sms.db"} and "android" not in dirs and not package.startswith("com.android.")
          or any(p.startswith(("appdomain", "syscontainerdomain-", "syssharedcontainerdomain-"))
                 or p in {"homedomain", "camerarolldomain", "mediadomain", "wirelessdomain"} for p in dirs)):
        platform = "ios"
    elif ({"harmony", "harmonyos", "ohos", "鸿蒙", "el1", "el2", "el3", "el4", "el5", "kvstore"}.intersection(dirs)
          or base.endswith((".hap", ".rdb"))
          or package.lower() in HARMONY_PACKAGES and "android" not in dirs and not any(
              pair in {("data","user"), ("data","user_de"), ("data","data")} for pair in zip(dirs,dirs[1:]))):
        platform = "harmony"
    elif ("android" in dirs or package or space != "unknown" or base in {"packages.xml", "build.prop"}
          or node.get("kind") in {"abx", "apk", "axml", "dex"}):
        platform = "android"
        if space=="unknown":
            from .android import path_scope
            space = path_scope(path.as_posix().lower()) or space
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
    elif postbox or node.get("kind") == "sqlite" or name.endswith((".sqlite", ".db", ".sqlite3", ".rdb")):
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
    if platform == "harmony":
        from .harmony import identity
        meta = context["harmony"] = identity(path)
        if bundle := meta.get("bundle"):
            context.update(app_package=bundle, channel=bundle, app_family=PACKAGES.get(bundle.lower(), "unknown"))
        if user := meta.get("user_id"):
            context["user_space"] = "ohos/" + user
        if instance := meta.get("instance_id"):
            context["user_space"] += "/instance/" + instance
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
    if node.get("report_hint"):
        return True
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
