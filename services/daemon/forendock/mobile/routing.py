"""Choose a compatible decoder per physical table and record the strength of attribution."""
from __future__ import annotations

import re
import sqlite3
from collections import defaultdict

from ..protocol import Fault
from . import android, enterprise_im, exports, ios_harmony, ios_system, mattermost, qq, qq_nt, wechat, whatsapp
from . import mobile_stores, telegram_postbox
from .context import COMPATIBLE_PACKAGES, PACKAGES, SUPERAPP_PACKAGES

APPS = ({"mattermost", "telegram", "wechat", "qq", "whatsapp"} | enterprise_im.FAMILIES
        | set(SUPERAPP_PACKAGES.values()))
MESSAGE = {"message", "messages", "msg", "chatmsg"}
WX_IDS = {"msgid", "msgsvrid", "msg_id", "meslocalid", "localid", "entity_id", "docid"}
WX_TEXT = {"content", "strcontent", "message", "body", "text", "content_text"}
WX_CHAT = {"strtalker", "talker", "username", "chat_id", "aux_index"}
SUGGESTIONS = re.compile(r"(?:^|[/_. -])(?:search[_ -]?)?suggest(?:ion)?s?(?:$|[/_. -])")


def attribution(context, parser, evidence):
    package = context.get("app_package", "")
    known = PACKAGES.get(package.lower())
    state = "STRUCTURE"
    if parser in APPS:
        state = "CANDIDATE"
        if known and known != parser:
            state = "CONFLICT"
        elif known == parser:
            state = "COMPATIBLE" if package.lower() in COMPATIBLE_PACKAGES else "PACKAGE"
        elif package:
            state = "COMPATIBLE"
    basis = [evidence]
    if package:
        basis.append(package)
    return dict(parser=parser, state=state, basis=basis)


def plan(tables, batch, harmony):
    """Read column names once, never infer ownership from the order of schema entries."""
    name = batch.node["name"].lower()
    path = batch.node["relative"].lower().replace("\\", "/")
    context = batch.context
    family, role = context["app_family"], context["source_role"]
    known_tg = family == "telegram" or name == "cache4.db"
    known_wx = family == "wechat" or "micromsg" in name
    known_wa = family == "whatsapp" or name in {"msgstore.db", "wa.db"}
    secondary = ios_harmony.clue_kind(path)
    if not secondary and SUGGESTIONS.search(path):
        secondary = "cache_only"
    postbox_path = path
    if "/" not in path and batch.node.get("area") == "raw_evidence" and batch.node.get("path"):
        postbox_path = str(batch.node["path"]).lower().replace("\\", "/")
    groups = defaultdict(set)
    columns, routes = {}, {}
    for table, original in tables.names.items():
        try:
            columns[table] = {c.lower() for c in tables.columns(table)}
        except (sqlite3.Error, UnicodeError, Fault) as exc:
            issue = str(exc) if isinstance(exc, Fault) else getattr(exc, "sqlite_errorname", type(exc).__name__)
            tables._issue(original, issue)
            routes[original] = dict(parser=None, state="FAILED", basis=[issue])

    def route(table, parser, reason, *, owner=None, layout=None):
        info = attribution(context, owner or parser, reason)
        if owner:
            info.update(parser=parser, app_family=owner)
        if layout:
            info["layout"] = layout
        routes[tables.names[table]] = info
        groups[parser].add(table)
        if parser in enterprise_im.FAMILIES:
            info["layout"] = enterprise_im.LAYOUT

    nt_tables = qq_nt.routes(columns, tables.fts, name, family == "qq")
    postbox = telegram_postbox.routes(columns, tables.fts, name, postbox_path, tables=tables)
    postbox_clue = ios_harmony.clue_kind(postbox_path) if postbox else None
    enterprise = {t for t, c in columns.items() if family in enterprise_im.FAMILIES
                  and t not in tables.fts and enterprise_im.route(t, c)}
    enterprise_package = PACKAGES.get(context.get("app_package", "").lower()) == family
    for table, c in columns.items():
        original = tables.names[table]
        if context.get("harmony",{}).get("origin")=="package":
            route(table,"harmony","安装包内的数据库成员，未作为用户操作")
        elif table == "files" and name == "manifest.db" and {"fileid", "relativepath"} <= c:
            route(table, "ios_backup", "Files · fileID / relativePath")
        elif table == "zasset" and c & {"z_pk", "zuuid", "zfilename", "zdatecreated"}:
            route(table, "ios_photos", "ZASSET 资产键或原始时间")
        elif (secondary in (None, "cache_only") and table not in tables.fts
              and (event := mobile_stores.activity_route(table, c, context))):
            route(table, "superapp_activity", "应用包与活动表、业务列匹配 · " + event,
                  owner=family, layout=mobile_stores.ACTIVITY_LAYOUT)
        elif system:=android.route(table,c,context,path):
            route(table,system,"Android 系统记录的表与字段布局")
        elif system:=ios_system.route(table,c,context,path):
            route(table,system,"iOS 系统表结构和列组合")
        elif secondary:
            route(table, secondary, "缓存或通知路径")
        elif table in postbox:
            if postbox_clue or role == "cache" or SUGGESTIONS.search(postbox_path):
                route(table, postbox_clue or "cache_only", "登记路径为缓存或通知")
            else:
                route(table, "telegram_postbox", "多张 tN 键值表与 Postbox 路径或复合键匹配",
                      owner="telegram", layout=telegram_postbox.LAYOUT)
                routes[original].update(platform="ios", roles=telegram_postbox.roles(tables, table))
        elif table in enterprise and c.intersection(enterprise_im.TENANT):
            route(table, family, "企业应用路径与业务表、租户列组合")
        elif mattermost.route(table,c,context,columns):
            route(table,"mattermost","频道、成员及 Post / User / File 关联字段")
        elif whatsapp.route(table,c,known_wa or bool(
                columns.get("message",set()) & {"key_remote_jid","chat_row_id","sender_jid_row_id"}
                or columns.get("messages",set()) & {"key_remote_jid","media_wa_type"})):
            route(table,"whatsapp","可读 WhatsApp 辅助表、参与者或 ZWA 布局")
        elif (table in {"message","messages","deleted_messages"} and
              (c & {"key_remote_jid", "chat_row_id", "sender_jid_row_id", "remote_jid"}
               or known_wa and c & {"message_type", "key_id", "media_wa_type", "text_data"})):
            route(table, "whatsapp", "JID / 会话外键或消息类型")
        elif table in nt_tables:
            route(table, "qq", "NTQQ 消息、身份或全文索引布局")
            routes[original]["layout"] = qq_nt.LAYOUT
        elif qq.route(table,c,family=="qq" or any(k.startswith("mr_") and v & {"senderuin","frienduin","senderuid"}
                                                          for k,v in columns.items())):
            route(table,"qq","群成员键或账号与联系人列")
        elif ((table in {"msg", "messages", "multimsg", "troop"} or table.startswith("mr_"))
              and (c & {"senderuin", "frienduin", "troopuin", "peeruid", "multimsg", "msguid"}
                   or (family == "qq" or table.startswith("mr_") or table == "multimsg")
                   and c & {"msg", "msgdata", "msgtype", "msgseq", "msgid", "senderuid", "children"})):
            route(table, "qq", "会话、发送方或转发对象列")
        elif wechat.social_route(table, c, known_wx):
            route(table, "wechat", "微信朋友圈或收藏的业务主键与正文、来源列")
        elif (table in MESSAGE or table.startswith("chat_")) and (
                c & {"talker", "strtalker"} and c & (WX_IDS | WX_TEXT)
                or known_wx and c & WX_TEXT and c & (WX_IDS | WX_CHAT)):
            route(table, "wechat", "会话列或微信路径与消息键、内容相符")
        elif table in wechat.DRAFT and known_wx and c & WX_CHAT and c & (WX_TEXT | {"draft"}):
            route(table, "wechat", "微信路径与草稿、会话列相符")
        elif (table in tables.fts or wechat.INDEX.fullmatch(table)) and (
                c & WX_TEXT and c & (WX_IDS | WX_CHAT) and
                (known_wx or table.startswith("fts5indexmessage") or c & {"talker", "strtalker"})):
            route(table, "wechat", "索引布局与消息内容列相符")
        elif ((table == "messages_v2" or table == "messages" and (
                known_tg or {"mid", "uid"} <= c and not (table in enterprise and enterprise_package))
               or table == "media_v2") and c & {"mid", "id", "uid", "dialog_id"} and
              c & {"data", "body", "message", "text", "date", "uid", "did"} and len(c) > 1):
            route(table, "telegram", "消息布局及 ID、对话或载荷列")
        elif table in enterprise:
            # Without a tenant column, check native companion tables before
            # assigning an otherwise generic contact or conversation layout.
            continue
        elif (kind := ios_harmony.clue_kind(table)):
            route(table, kind, "通知或缓存表")
        elif table not in {"users", "chats", "dialogs", "wa_contacts", "jid", "chat"} and (
                exports.report_table(original, tables.columns(table), role)):
            route(table, "report", "导出表与字段映射")
        elif harmony or context["platform"] == "harmony":
            route(table, "harmony", "鸿蒙应用或已展开备份路径")

    for table, c in columns.items():
        original = tables.names[table]
        if original in routes:
            continue
        if table in {"zadditionalassetattributes", "zgenericalbum"} and groups.get("ios_photos"):
            route(table, "ios_photos", "照片资产关联表")
        elif (table in {"users", "chats", "dialogs"} and (known_tg or groups.get("telegram"))
              and c & {"uid", "did", "id"}):
            route(table, "telegram", "身份表与同库 Telegram 布局")
        elif (table in wechat.MEMBERS and c & {"chatroomname", "roomid", "room_id", "roomname"}
              and c & {"memberid", "member_id", "membername", "member_username", "memberlist", "member_list"}
              and (known_wx or groups.get("wechat"))):
            route(table, "wechat", "群聊号与成员键")
        elif (table in {"rcontact", "contact", "chatroom"} and c & {"username", "chatroomname", "wxid"}
              and (known_wx or groups.get("wechat") or table == "rcontact")):
            route(table, "wechat", "联系人或群成员键")
        elif (table in {"jid", "wa_contacts", "chat"} and c & {"jid", "key_remote_jid", "raw_string", "jid_row_id"}
              and (known_wa or groups.get("whatsapp") or table == "wa_contacts")):
            route(table, "whatsapp", "JID 身份或会话表")
        elif table in enterprise:
            route(table, family, "企业应用路径与可读业务表列组合，缺少租户列")
        else:
            routes[original] = dict(parser=None, state="UNMATCHED", basis=["没有同时满足表与列特征的规则"])
    batch.routes = routes
    batch.context["mixed_roles"] = bool(groups.get("report") and len(groups) > 1)
    return groups


class TableSelection:
    """A decoder sees only the tables assigned to it, sharing the original read and coverage counters."""

    def __init__(self, tables, keys):
        self._tables = tables
        self.names = {k: v for k, v in tables.names.items() if k in keys}
        self.fts = {k: v for k, v in tables.fts.items() if k in keys}
        self.catalog = tables.catalog

    def rows(self, table):
        return self._tables.rows(table) if table in self.names else iter(())

    def columns(self, table):
        return self._tables.columns(table) if table in self.names else ()
