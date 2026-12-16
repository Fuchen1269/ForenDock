"""Readable enterprise IM tables. Bind typed identifiers to the complete tenant tuple."""
from __future__ import annotations

import hashlib
from contextlib import closing

from ..protocol import encode
from .context import ENTERPRISE_PACKAGES, classify_source
from .im import Keys, add, attachments, column, key, position
from .observations import pick

FAMILIES = frozenset(ENTERPRISE_PACKAGES.values())
LAYOUT = "Enterprise IM SQLite / 1"
TABLES = {
    **dict.fromkeys(("org", "corp", "tenant"), "organization"),
    **dict.fromkeys(("user", "contact", "employee"), "contact"),
    "department": "department",
    **dict.fromkeys(("conversation", "chat", "session"), "dialog"),
    **dict.fromkeys(("message", "messages", "tbmsg", "chat_msg"), "messages"),
    **dict.fromkeys(("attachment", "file", "space_file"), "file"),
}
TENANT = ("org_id", "corp_id", "tenant_id", "orgid", "corpid", "tenantid")
USER = ("user_id", "userid", "uid", "employee_id", "employeeid", "contact_id", "account_id")
SENDER = ("sender_id", "senderid", "sender_uid", "from_user_id", "from_id", "fromuid", "sender", *USER)
CHAT = ("conversation_id", "conversationid", "chat_id", "chatid", "session_id", "sessionid", "cid", "room_id")
MESSAGE = ("message_id", "messageid", "msg_id", "msgid", "mid", "local_id", "server_id")
BODY = ("content", "body", "text", "message", "msg", "msg_content", "message_content", "body_text")
NAME = ("display_name", "displayname", "name", "nickname", "nick_name", "username", "real_name", "title")
TITLE = ("conversation_name", "chat_name", "session_name", "topic", "title", "name", "display_name")
FILE = ("file_id", "fileid", "attachment_id", "resource_id")
PATH = ("file_path", "filepath", "local_path", "file", "path", "media_path")
TIME = ("timestamp_ms", "send_time_ms", "create_time_ms", "send_time", "sendtime", "sent_at",
        "sent_ts", "timestamp", "create_time", "createtime", "created_at", "msg_time", "time")
ID = ("id", "_id")


def protected(ctx):
    """An absent SQLite signature alone does not identify a particular encryption scheme."""
    if (not ctx.node["relative"].lower().endswith((".db", ".sqlite", ".sqlite3"))
            or ctx.head.startswith(b"SQLite format 3\x00")):
        return False
    context = classify_source(ctx.node)
    family = context["app_family"]
    if family not in FAMILIES:
        return False
    issue = dict(code="ENCRYPTED_DATABASE", app_family=family, app_package=context["app_package"],
                 reason="未见 SQLite 明文头，可能受保护、损坏或格式不符，未尝试解密")
    ctx.add("mobile", "enterprise_database_issue", issue)
    ctx.coverage = dict(catalog_complete=False, issue=issue["code"])
    return True


def route(table, columns):
    """Require both a recognized path (caller) and table-specific column evidence."""
    role = TABLES.get(table)
    if role == "messages":
        return bool(columns.intersection(BODY) and columns.intersection(CHAT + SENDER + MESSAGE + ID))
    if role == "file":
        return bool(columns.intersection(PATH + ("url", "file_url", "name", "file_name", "filename"))
                    and columns.intersection(MESSAGE + FILE + ID + CHAT))
    if role == "dialog":
        return bool(columns.intersection(CHAT + ID) and columns.intersection(TITLE + TENANT + ("type",)))
    if role == "contact":
        return bool(columns.intersection(USER + ID) and columns.intersection(NAME + TENANT + ("department_id",)))
    if role == "department":
        return bool(columns.intersection(("department_id", "dept_id") + ID) and columns.intersection(
            NAME + TENANT + ("department_name", "dept_name")))
    if role == "organization":
        return bool(columns.intersection(TENANT + ID) and columns.intersection(
            NAME + ("org_name", "corp_name", "tenant_name")))
    return False


def _scope(batch, loc, row, issues):
    tenant = {k: v for k, v in row.items() if k.lower() in TENANT}
    # Keep ALL dimensions, their SQLite types and numeric-looking strings. A missing
    # discriminator must never act as a wildcard for another table or file.
    if not tenant:
        basis = ["table", batch.context["source_group"], loc["table"]]
    elif any(key(v) is None for v in tenant.values()):
        basis = ["row", batch.context["source_group"], loc]
        issues.append(dict(error="invalid_tenant_key", columns=list(tenant)))
    else:
        basis = ["tenant", sorted((k.lower(), v) for k, v in tenant.items())]
    return tenant, batch.context["app_family"] + ":" + hashlib.sha256(encode(basis)).hexdigest()


def _clock(row, issues):
    name = column(row, *TIME)
    if not name:
        return
    if name.lower().endswith("_ms"):
        return name, "unix_ms"
    value = row[name]
    if isinstance(value, (str, int)):
        digits = str(value).removeprefix("-")
        unit = {10: "unix_s", 13: "unix_ms", 16: "unix_us", 19: "unix_ns"}.get(len(digits))
        if unit and digits.isascii() and digits.isdecimal():
            return name, unit
    issues.append(dict(error="unknown_time", field=name, reason="无法确定纪元单位，保留原字段"))


def _key_column(row, names):
    # Choose the key by schema. A NULL business ID must never select the row's
    # local integer ID (or a different actor) just because that cell has a value.
    columns = {c.lower(): c for c in row}
    return next((columns[name] for name in names if name in columns), None)


def _identity(batch, index, role, loc, row):
    issues = []
    tenant, scope = _scope(batch, loc, row, issues)
    fields = dict(tenant)
    values = {}
    if role == "contact":
        identity = row.get(_key_column(row, USER + ID))
        label = column(row, *NAME)
        values.update(sender_id=identity, sender_name=row.get(label))
        fields.update(user_id=identity, department_id=pick(row, "department_id", "dept_id"))
    elif role == "dialog":
        identity = row.get(_key_column(row, CHAT + ID))
        label = column(row, *TITLE)
        values.update(chat_id=identity, chat_name=row.get(label))
        fields.update(chat_id=identity, chat_type=pick(row, "chat_type", "type"))
    elif role == "department":
        identity = row.get(_key_column(row, ("department_id", "dept_id") + ID))
        label = column(row, "department_name", "dept_name", *NAME)
        fields.update(department_id=identity, parent_id=pick(row, "parent_id", "parent_department_id"))
    else:
        identity = row.get(_key_column(row, TENANT + ID))
        label = column(row, "org_name", "corp_name", "tenant_name", *NAME)
        fields["organization_id"] = identity
    if key(identity) is None:
        issues.append(dict(error="missing_identity_key", role=role))
    fields["name"] = row.get(label)
    item = add(batch, batch.context["app_family"], LAYOUT, role, loc, row, fields=fields,
               source_kind="identity_table", event_type=role, activity_preview=row.get(label),
               im_scope=scope, extra_fields=tenant, issues=issues, **values)
    if role in ("contact", "dialog"):
        index.register(role, identity, item, im_scope=scope, label=row.get(label), column=label)


def _message(batch, index, roles, loc, row):
    issues, edges, locations = [], [], {}
    tenant, scope = _scope(batch, loc, row, issues)
    fields = dict(tenant, message_type=pick(row, "msg_type", "message_type", "type"))
    source = {name: dict(column=c) for name, aliases in (
        ("sender_id", SENDER), ("chat_id", CHAT), ("msg_id", MESSAGE + ID))
        if (c := _key_column(row, aliases))}
    if body := column(row, *BODY):
        source["body_text"] = dict(column=body)
    values = {name: row[p["column"]] for name, p in source.items()}
    if not key(values.get("msg_id")) or not key(values.get("chat_id")):
        issues.append(dict(error="missing_message_key"))
    for role, field, label in (("contact", "sender_id", "sender_name"), ("dialog", "chat_id", "chat_name")):
        values[label] = pick(row, label)
        if role not in roles or field not in source or not tenant:
            continue
        ref = index.resolve(role, values[field], edges, issues, source[field]["column"], im_scope=scope)
        if ref and ref["column"]:
            alias = role + "_label"
            fields[alias] = ref["label"]
            locations["fields", alias] = position(ref, ref["column"])
            if values[label] is None:
                values[label] = ref["label"]
                source[label] = locations["fields", alias]
    when = _clock(row, issues)
    if when:
        source["sent_ts"] = dict(column=when[0])
        locations["fields", "time"] = source["sent_ts"]
    item = add(batch, batch.context["app_family"], LAYOUT, "post", loc, row, fields=fields,
               im_scope=scope, extra_fields=tenant, source_fields=source, edges=edges, issues=issues,
               locations=locations, time=when, **values)
    if "file" in roles:
        index.register("message", item["msg_id"], item, im_scope=scope, chat=item["chat_id"])
    attachments(batch, item, row)


def _file(batch, index, loc, row):
    issues, edges = [], []
    tenant, scope = _scope(batch, loc, row, issues)
    column_id = _key_column(row, MESSAGE)
    mid, chat = row.get(column_id), row.get(_key_column(row, CHAT))
    fields = dict(tenant, file_id=row.get(_key_column(row, FILE + ID)), message_id=mid,
                  path=pick(row, *PATH), name=pick(row, "file_name", "filename", "name"),
                  url=pick(row, "file_url", "url"), size=pick(row, "file_size", "size"))
    ref = index.resolve("message", mid, edges, issues, column_id, optional=True, im_scope=scope)
    if ref and chat is not None and key(chat) != key(ref["chat"]):
        issues.append(dict(error="attachment_chat_mismatch", field=column_id))
        edges.clear()
        ref = None
    item = add(batch, batch.context["app_family"], LAYOUT, "file", loc, row,
               im_scope=scope, fields=fields, extra_fields=tenant, edges=edges, issues=issues,
               parent_msg_id=mid if ref else None, chat_id=ref["chat"] if ref else chat,
               activity_preview=fields["name"] or fields["path"], source_kind="media_record", event_type="file")
    attachments(batch, item, row, "enterprise_file")


def parse(batch, tables):
    """Use a fresh, disk-backed index for each query-only snapshot, preserving physical row coordinates."""
    roles = {TABLES[table] for table in tables.names}
    with closing(Keys()) as index:
        for role in ("organization", "department", "contact", "dialog", "messages", "file"):
            for table in tables.names:
                if TABLES[table] != role:
                    continue
                for loc, row in tables.rows(table):
                    if role == "messages":
                        _message(batch, index, roles, loc, row)
                    elif role == "file":
                        _file(batch, index, loc, row)
                    else:
                        _identity(batch, index, role, loc, row)
