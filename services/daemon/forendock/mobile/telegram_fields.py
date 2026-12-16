"""Compare independent columns with TL projections without rewriting either witness."""
from __future__ import annotations

from collections import Counter, defaultdict

from ..protocol import encode


def form(context):
    package = context["app_package"].casefold()
    if package in {"org.telegram.messenger", "org.telegram.messenger.web"} and context["platform"] == "android":
        return "android_sqlite"
    if package and context["platform"] == "android":
        return "compatible_sqlite"
    return "unattributed_sqlite"


class Coverage:
    def __init__(self, context):
        self.input_form = form(context)
        self.types = defaultdict(Counter)
        self.nested = Counter()
        self.missing = self.conflicts = self.unread = 0

    def restore(self, data):
        if self.input_form != data["input_form"]:
            raise ValueError("Telegram 来源布局已变化")
        for name,counts in data["constructors"].items():
            self.types[name].update(counts)
        self.nested.update(data["all_constructor_counts"])
        self.unread = data["unread_bytes"]
        self.missing = data["without_blob"]
        self.conflicts = data["conflicting_rows"]

    def record(self, obj):
        if not obj:
            self.missing += 1
            return
        self.types[obj.get("constructor") or "short_header"][obj["decode_status"]] += 1
        self.unread += obj["unread"]
        self.nested.update(obj["constructor_counts"])

    def summary(self):
        return dict(input_form=self.input_form, objects=sum(sum(c.values()) for c in self.types.values()),
                    constructors=dict(self.types), all_constructor_counts=dict(self.nested),
                    without_blob=self.missing, unread_bytes=self.unread, conflicting_rows=self.conflicts)


def column(row, *names):
    lookup = {k.lower(): k for k in row}
    return next((lookup[n] for n in names if n in lookup and row[lookup[n]] is not None), None)


def describe(obj):
    if not obj:
        return {}
    return dict(status=obj["decode_status"], **{k: obj[k] for k in
                ("constructor", "layer", "consumed", "unread_range") if k in obj})


def _equivalent(field, value, decoded):
    if type(value) in (int, str) and type(decoded) in (int, str):
        if field == "chat_id" and str(decoded).startswith(("chat:", "channel:", "user:")):
            kind, key = decoded.split(":", 1)
            return str(value) in (decoded, key if kind == "user" else "-"+key)
        if field == "sender_id":
            return str(value) == str(decoded) or "user:"+str(value) == str(decoded)
        if field in {"msg_id", "sent_ts", "edit_ts", "reply_to_msg_id"}:
            return str(value) == str(decoded)
    return encode(value) == encode(decoded)


def compare(row, tl, is_media):
    fields = (("msg_id", ("mid", "id"), "id"), ("chat_id", ("uid", "did", "dialog_id"), "peer"),
              ("sender_id", ("sender_id", "from_id"), "from_id"),
              ("sent_ts", ("date",), "date"), ("edit_ts", ("edit_date", "edit_ts"), "edit_date"),
              ("body_text", ("message", "text", "body"), "text"),
              ("reply_to_msg_id", ("reply_to_msg_id", "reply_to_message_id"), "reply_to"))
    sources, differences = {}, []
    data = column(row, "data")
    for field, names, key in fields:
        if is_media and field == "msg_id" and tl.get("kind") == "media":
            continue
        decoded = tl.get(key)
        path = ["fields", "tl", key]
        if key == "reply_to" and decoded:
            decoded = decoded.get("reply_to_msg_id")
            path.append("reply_to_msg_id")
        candidates = []
        for name in names:
            if col := column(row, name):
                candidates.append(dict(origin="SQL", column=col, value=row[col], path=["raw_fields", col]))
        if decoded is not None:
            candidates.append(dict(origin="TL", column=data, value=decoded, path=path, constructor=tl["constructor"],
                                   byte_range=tl["wire_ranges"].get(key), layer=tl.get("layer")))
        if not candidates:
            continue
        selected = candidates[0] if field == "msg_id" else candidates[-1] if decoded is not None else candidates[0]
        sources[field] = {k: v for k, v in selected.items() if k != "value"}
        if any(not _equivalent(field, c["value"], candidates[-1]["value"]) for c in candidates[:-1]):
            differences.append(dict(field=field, candidates=candidates, display_origin=selected["origin"]))
    return sources, differences
