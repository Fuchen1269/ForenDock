"""Case-local, non-destructive reconciliation of active mobile observations."""
from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from decimal import Decimal, localcontext

from ..protocol import Fault, encode
from ..timeline import instant
from .context import ENTERPRISE_PACKAGES
from .exports import mapping
from .observations import Batch

REPORTS = {"vendor_report", "desktop_export"}
FIELDS = ("sender_id", "sender_name", "sent_ts", "edit_ts", "body_text", "reply_to_msg_id",
          "url", "card_title", "attachment", "event_type")
STATES = ("agreed", "only_left", "only_right", "conflict", "version_diff", "unparsed", "out_of_scope")
ID_ERRORS = {"message_id_mismatch", "dialog_peer_mismatch"}
HASH = re.compile("[a-fA-F0-9]{64}")


def _id(value):
    # Keep leading zeros, sign and peer type. A boolean is never a native ID.
    return str(value) if type(value) in (int, str) and str(value).strip() else None


def _token(key):
    return "mobile:" + hashlib.sha256(encode(key)).hexdigest()[:32]


def timestamp(value, nanos=0, *, strict=False):
    """Comparable Unix instants, including the remainder saved by custom templates."""
    try:
        if type(value) not in (int, str, Decimal) or type(nanos) is not int or not 0 <= nanos < 10**9:
            raise Fault("移动时间须为精确时间戳")
        with localcontext() as ctx:
            ctx.prec = 48
            sec, ns = instant(str(value))
        return sec * 10**9 + ns + nanos
    except Fault:
        if strict:
            raise
        return None


def _outside(source, row):
    scope = source.get("export_scope")
    if not isinstance(scope, dict):
        return False
    for name, value in (("chats", row.get("chat_id")), ("categories", row.get("category", row.get("event_type")))):
        choices = scope.get(name)
        if isinstance(choices, list) and _id(value) and _id(value) not in map(_id, choices):
            return True
    time = timestamp(row.get("sent_ts"), row.get("sent_ns", 0))
    start, end = timestamp(scope.get("since")), timestamp(scope.get("until"))
    return time is not None and (start is not None and time < start or end is not None and time > end)


def _chains(sources):
    """Transitive components by byte identity and parent edge, including a common absent parent."""
    parents = {}

    def root(node):
        while node in parents:
            if parents[node] in parents:
                parents[node] = parents[parents[node]]
            node = parents[node]
        return node

    for uri, src in sources.items():
        edges = [src.get("parent_uri"), src.get("sha256")]
        if src.get("upstream_reviewed"):
            upstream = src["upstream"]
            if upstream.get("source_group_sha256"):
                edges.append(upstream["source_group_sha256"].lower())
            if upstream.get("root_id"):
                edges.append("root:" + upstream["root_id"])
        for edge in edges:
            if edge and root(uri) != root(edge):
                parents[root(uri)] = root(edge)
    return {uri: root(uri) for uri in sources}


class _HistoryTables:
    """Feed the same application parsers only complete, verified historical rows."""

    def __init__(self, events):
        self.tables = defaultdict(list)
        self.catalog = {}
        self.fts = {}
        for event in events:
            if not event.get("verified_commit") or not event.get("row"):
                continue
            values = dict(event["row"])
            if event["event"] == "updated":
                # The archived row is the post-image. The previous version ends
                # immediately before this commit; never relabel it as the edit.
                values.update({k: v["before"] for k, v in event["diff"].items()})
            elif event["event"] != "deleted_in_later_commit":
                continue
            loc = dict(event["locator"], history_obs_id=event["obs_id"], row_commit=event["commit_index"]-1)
            if event["event"] == "updated" and event.get("prior_line"):
                loc.update(line=event["prior_line"], rowid=event.get("prior_rowid"))
            self.tables[event["table"].lower()].append((loc, values))
            self.catalog[event["table"].lower()] = {"primary_key": list(event["key"])}
        self.names = {name: name for name in self.tables}

    def columns(self, name):
        return list(self.tables[name][0][1])

    def rows(self, name):
        return self.tables.get(name, ())


def _historical(events, source):
    # Only changed rows are available here. Never join a prior identity or index to a different commit.
    snapshots = defaultdict(list)
    for event in events:
        if event.get("verified_commit") and event.get("row"):
            snapshots[event["commit_index"]].append(event)
    for rows in snapshots.values():
        yield from _historical_snapshot(rows, source)


def _historical_snapshot(events, source):
    tables = _HistoryTables(events)
    if not tables.names:
        return
    from .routing import plan, TableSelection
    from .apps import IM_HANDLERS
    batch = Batch(dict(source, name=source["relative"].rsplit("/", 1)[-1]), context=source)
    for family, keys in plan(tables, batch, False).items():
        if family in IM_HANDLERS:
            IM_HANDLERS[family](batch, TableSelection(tables, keys))
    by_id = {event["obs_id"]: event for event in events}
    for item in batch.observations:
        event = by_id[item["locator"]["history_obs_id"]]
        last = event["commit_index"] - 1
        obs_id = event["obs_id"]
        if "child_index" in item["locator"]:
            obs_id += f'-child-{item["locator"]["child_index"]}'
        yield {**event, **item, "obs_id": obs_id, "version_tag": f"commit:{last}",
               "source_kind": "wal_history", "record_status": "historical", "evidence_state": "HISTORICAL"}


def _fields(row, attachments):
    values = dict(row.get("fields", {}))
    if isinstance(row.get("extra_fields"), dict):
        values.update(row["extra_fields"])
    values.update({k: row[k] for k in FIELDS if row.get(k) is not None})
    if row.get("parent_msg_id") is not None and row.get("event_type") != "forward_child":
        values.setdefault("reply_to_msg_id", row["parent_msg_id"])
    if attachments:
        values.setdefault("attachment", [a.get("sha256") or a.get("path") for a in attachments])
    elif row.get("attachment_path") is not None:
        values.setdefault("attachment", row["attachment_path"])
    if "url" not in values:
        urls = {e["url"] for e in values.get("entities") or ()
                if isinstance(e, dict) and isinstance(e.get("url"), str)}
        body = row.get("body_text")
        if isinstance(body, str) and re.fullmatch(r"https?://[^\s]+", body):
            urls.add(body)
        if len(urls) == 1:
            values["url"] = urls.pop()
    if row.get("event_type") == "web_card":
        # A supplemental card is not a second assertion about the send event.
        values.pop("event_type", None)
    return {k: v for k, v in values.items() if v is not None}


def _alias(row, aliases):
    """Aliases are explicit confirmations, keyed by namespace, URI or (namespace, chat)."""
    ns = row.get("namespace") or row["source_group"]
    chat = _id(row.get("chat_id"))
    uri = row["source_uri"]
    return aliases.get((uri, row["obs_id"]), aliases.get((ns, chat),
                        aliases.get((uri, ns), aliases.get(uri, aliases.get(ns)))))


def _namespace(row, aliases):
    ns = row.get("namespace") or row["source_group"]
    chat = _id(row.get("chat_id"))
    alias = _alias(row, aliases)
    if alias is not None:
        if isinstance(alias, dict):
            chat = _id(alias.get("chat_id", chat))
            alias = alias.get("canonical_namespace", alias.get("namespace"))
        if not _id(alias):
            raise Fault("确认映射需要规范命名空间")
        scope, ns = ("confirmed", row.get("app_family")), _id(alias)
    else:
        scope = tuple(row.get(k) for k in ("device", "user_space", "app_family", "account_id"))
        # A generic family label cannot prove that two files belong to the same account.
        if ns == "unknown" or ns == row.get("app_family") and (not scope[-1] or "unknown" in scope):
            ns = row["source_group"]
    # The common lookup normalizes identifiers to strings. Keep physical key types
    # and the tenant boundary even if a reviewer confirms a shared account alias.
    if row.get("im_scope") and row.get("app_family") in ENTERPRISE_PACKAGES.values():
        ns = (ns, row["im_scope"], type(row.get("chat_id")).__name__, type(row.get("msg_id")).__name__)
    if row.get("source_kind") == "embedded_forward":
        ns = (ns, "child", _id(row.get("parent_msg_id")))
    if row.get("source_kind") in {"fts_index", "index_candidate", "draft", "group_member",
                                  "cache_only", "notification_only", "social_feed", "social_comment", "favorite_item"}:
        # An index or a draft can describe the same local key without being a primary message.
        ns = (ns, row["source_kind"], row["obs_id"])
    elif row.get("app_family") == "wechat" and row.get("source_kind") == "primary_table" and alias is None:
        ns = (ns, "local" if row.get("local_msg_id") is not None else "server", type(row.get("msg_id")).__name__)
    return (*scope, ns), chat


def _active(decisions):
    stacks = defaultdict(list)
    for item in decisions:
        stack = stacks[item["target_id"]]
        if item["action"] == "revert":
            if stack:
                stack.pop()
        else:
            stack.append(item)
    return {k: entries[-1] for k, entries in stacks.items() if entries}


def _confirm_endpoints(aliases, rows):
    """A direct B → A mapping is sufficient if A identifies exactly one scoped account."""
    destinations = {a for a in aliases.values() if isinstance(a, str)}
    if not destinations:
        return
    owners = defaultdict(set)
    for row in rows:
        ns = row.get("namespace")
        if ns in destinations:
            owners[ns].add(tuple(row.get(k) for k in ("device", "user_space", "app_family", "account_id")))
        uri = row["source_uri"]
        if uri in destinations:
            owners[uri].add(ns)
    for destination, scope in owners.items():
        if len(scope) == 1:
            aliases.setdefault(destination, destination)


@dataclass(eq=False)
class _Record:
    row: dict
    base: tuple
    version: str
    values: dict
    details: dict
    errors: list
    chain: str
    outside: bool = False
    weak: str | None = None
    rejection: dict | None = None
    blocked: set = field(default_factory=set)

    @property
    def uri(self):
        return self.row["source_uri"]

    @property
    def key(self):
        return (*self.base, self.version)

    def ref(self):
        ref = {k: self.row.get(k) for k in ("source_uri", "run_id", "obs_id", "source_role", "locator")}
        if self.row.get("wal_snapshot") and self.version == "current":
            ref["wal_snapshot"] = self.row["wal_snapshot"]
        return ref

    def candidate(self, name):
        detail = self.details.get(name, {})
        item = dict(self.ref(), value=self.values[name], version_tag=self.version)
        if reason := self.problem(name):
            item["excluded_reason"] = reason
        if "locator" in detail:
            item["locator"] = detail["locator"]
        for k in ("unit", "raw_value", "semantics", "path"):
            if k in detail:
                item[k] = detail[k]
        return item

    def comparable(self, name):
        value = self.values[name]
        if name in ("sent_ts", "edit_ts"):
            return timestamp(value, self.row.get(name.removesuffix("_ts") + "_ns", 0))
        if name in ("sender_id", "reply_to_msg_id") and _id(value):
            return _id(value)
        return encode(value)

    def problem(self, name):
        if self.outside:
            return "out_of_scope"
        for item in self.errors:
            if (item.get("field") == name or (not item.get("field") and name not in self.values
                                              and item.get("queue") != "clock_anomaly")):
                reason = item.get("reason")
                return reason if reason in ("missing_column", "filtered", "not_collected") else "unparsed"
        if name in self.blocked or self.row.get("record_status") == "filtered":
            return "filtered"
        if name in ("sent_ts", "edit_ts") and name in self.values and self.comparable(name) is None:
            return "unparsed"
        if self.row.get("event_type") == "unparsed_message" and name == "body_text":
            return "unparsed"
        return None

    def has(self, name):
        return name in self.values and not self.problem(name)


def _by_observation(items):
    out = defaultdict(list)
    for item in items:
        out[item["run_id"], item.get("obs_id")].append(item)
    return out


def _select(store, uris):
    if uris is None:
        return None
    if isinstance(uris, str):
        uris = [uris]
    if not isinstance(uris, (list, tuple, set, frozenset)) or any(not isinstance(uri, str) for uri in uris):
        raise Fault("请指定本案移动来源")
    return {store.ws.node(uri)["uri"] for uri in uris}


class _Evidence:
    def __init__(self, store, *, view="fused", include_history=False, mappings=None, uris=None,
                 app_family=None, user_space=None, chat_id=None, source_role=None, focus=None):
        if view not in ("fused", "raw_only", "report_only"):
            raise Fault("未知移动视图")
        with store.ws.lock:
            sources = store.sources()
            self.sources = {s["source_uri"]: s for s in sources if (uris is None or s["source_uri"] in uris)
                            and (s.get("mixed_roles") or ((view == "fused"
                                 or (s["source_role"] in REPORTS) == (view == "report_only"))
                                 and (source_role is None or source_role == s["source_role"])))}
            self.decisions = _active(store.decisions())
            # Avoid querying each field separately. Filter at the source when comparing a subset.
            def read(query):
                if len(self.sources) == len(sources):
                    return query(focus=focus)
                return [r for uri in self.sources for r in query(source_uri=uri, focus=focus)]

            rows = read(store.observations)
            details = _by_observation(read(store.field_values))
            problems = _by_observation(read(store.unknowns))
            self.attachments = read(store.attachments)
            self.relations = read(store.relations)
        aliases = {}
        rejected = {}
        for target, choice in self.decisions.items():
            source = choice.get("source_uri")
            if choice["action"] == "confirm_mapping":
                alias = (source, target) if source and source != target else target
                aliases[alias] = choice.get("value")
            elif choice["action"] == "reject_merge":
                if target.startswith("mobile:"):
                    rejected[":".join(target.split(":", 2)[:2])] = choice
                else:
                    rejected[(source, target) if source and source != target else target] = choice
        aliases.update(mappings or {})
        attachments = _by_observation(self.attachments)
        chains = _chains(self.sources)
        self.records = []
        self.history = defaultdict(list)
        self.namespaces = defaultdict(set)
        self.chats = defaultdict(set)
        self.unknowns = problems
        for row in rows:
            if row.get("source_kind") == "wal_history" and row.get("msg_id") is None:
                self.history[row["source_uri"]].append(row)
        if include_history:
            for uri, events in self.history.items():
                rows.extend(_historical(events, self.sources[uri]))
        if focus is not None and any(isinstance(a, str) for a in aliases.values()):
            from .lookup import scopes
            _confirm_endpoints(aliases, scopes(store.db, self.sources))
        else:
            _confirm_endpoints(aliases, rows)
        for row in rows:
            kind = row.get("source_kind")
            if view != "fused" and (row["source_role"] in REPORTS) != (view == "report_only"):
                continue
            if source_role is not None and row["source_role"] != source_role:
                continue
            if kind == "wal_history" and row.get("msg_id") is None:
                continue
            if not include_history and (row.get("version_tag", "current") != "current"
                                        or kind in ("wal_history", "page_residual")):
                continue
            if app_family is not None and row.get("app_family") != app_family:
                continue
            if user_space is not None and row.get("user_space") != user_space:
                continue
            uri, obs = row["source_uri"], row["obs_id"]
            ref = row["run_id"], obs
            namespace, chat = _namespace(row, aliases)
            self.namespaces[uri].add(namespace)
            if chat is not None:
                self.chats[namespace, chat].add(uri)
            if chat_id is not None and chat != _id(chat_id):
                continue
            mid = _id(row.get("msg_id"))
            binding = _alias(row, aliases)
            if isinstance(binding, dict) and binding.get("identity_field") in ("server_msg_id", "local_msg_id"):
                # Preserve the local key separately. Absence of the chosen key cannot
                # authorize substitution of an unrelated local number in this group.
                key = binding["identity_field"]
                mid = _id(row.get(key))
                if mid in {"0", "-1"}:
                    mid = None
                row = dict(row, mapped_identity_field=key)
            confirmed = aliases.get((uri, obs))
            if mid is None and isinstance(confirmed, dict):
                mid = _id(confirmed.get("msg_id"))
            base = namespace, chat, mid
            version = str(row.get("version_tag", "current"))
            fields = _fields(row, attachments.get(ref))
            locators = {}
            raw = row.get("raw_fields", {})
            columns = mapping(raw, row.get("field_dictionary")) if isinstance(raw, dict) else {}
            if "reply_to_message_id" in raw:
                columns["reply_to_msg_id"] = "reply_to_message_id"
            mapped = set(columns.values())
            for column, value in raw.items():
                if column not in mapped and value is not None:
                    fields["raw_fields." + column] = value
            for item in details.get(ref, ()):
                name = item.get("field")
                if (item.get("path") or [None])[0] == "raw_fields":
                    locators["raw_fields." + name] = item
                    for canonical, column in columns.items():
                        if column == name:
                            locators.setdefault(canonical, dict(item, raw_value=item.get("value")))
                    continue
                locators[name] = item
                if item.get("value") is not None:
                    fields.setdefault(name, item["value"])
            for name, pos in row.get("source_fields", {}).items():
                column = pos.get("column_label",pos.get("column"))
                locators[name] = dict(locator={**row["locator"], **pos},
                                      path=pos.get("path", ["raw_fields", column]),
                                      raw_value=raw.get(column) if pos.get("origin") != "TL" else fields.get(name))
            errors = problems.get(ref, []) + problems.get((ref[0], None), [])
            rec = _Record(row, base, version, fields, locators, errors, chains[uri], _outside(self.sources[uri], row))
            if not chat or not base[2] or kind == "page_residual":
                rec.weak = "missing_native_id"
            elif any(e.get("error") in ID_ERRORS for e in errors):
                rec.weak = "identity_mismatch"
            if rejected:
                targets = (obs, uri, row.get("namespace"), (uri, obs), (uri, row.get("namespace")), _token(rec.key))
                rec.rejection = max((rejected[k] for k in targets if k in rejected),
                                    key=lambda choice: choice["version"], default=None)
                if rec.rejection:
                    rec.weak = "reject_merge"
            self.records.append(rec)
        self.groups = defaultdict(list)
        for rec in self.records:
            if not rec.weak:
                self.groups[rec.key].append(rec)
        for key, group in list(self.groups.items()):
            edits = {r.comparable("edit_ts") for r in group if r.has("edit_ts")}
            if len(edits) > 1:
                del self.groups[key]
                for rec in group:
                    suffix = rec.comparable("edit_ts") if rec.has("edit_ts") else "unknown"
                    rec.version += f"@{suffix}"
                    self.groups[rec.key].append(rec)
        for key, group in list(self.groups.items()):
            if rejection := rejected.get(_token(key)):
                for rec in self.groups.pop(key):
                    rec.weak = "reject_merge"
                    rec.rejection = rejection
            else:
                _check_cards(group)
        self.columns = defaultdict(set)
        for rec in self.records:
            self.columns[rec.uri].update(rec.values)
            self.columns[rec.uri].update(rec.details)

    def reason(self, uri, ref, name, group):
        source = self.sources[uri]
        if _outside(source, ref.row):
            return "out_of_scope"
        scope = source.get("export_scope")
        if isinstance(scope, dict):
            if scope.get("filtered") is True or name in (scope.get("filtered_fields") or ()):
                return "filtered"
            if scope.get("not_collected") is True or name in (scope.get("not_collected") or ()):
                return "not_collected"
            if isinstance(scope.get("columns"), list) and name and name not in scope["columns"]:
                return "missing_column"
        local = [r for r in group if r.uri == uri]
        for rec in local:
            if issue := rec.problem(name):
                return issue
        if not local:
            for error in self.unknowns.get((source["run_id"], None), ()):
                if error.get("field") in (None, name):
                    reason = error.get("reason")
                    return reason if reason in ("missing_column", "filtered", "not_collected") else "unparsed"
            return "not_present"
        if name and name not in self.columns[uri]:
            return "missing_column"
        return "not_present"


def _is_card(record):
    return (record.row.get("event_type") == "web_card"
            or record.row["source_role"] == "vendor_report" and "card_title" in record.values)


def _check_cards(group):
    group.sort(key=lambda r: (_is_card(r), r.row["source_role"] in REPORTS))
    messages = [r for r in group if not _is_card(r)]
    if not messages:
        return
    urls = {r.values["url"] for r in messages if r.has("url") and isinstance(r.values["url"], str)}
    times = {r.comparable("sent_ts") for r in messages if r.has("sent_ts")}
    for rec in group:
        if not _is_card(rec):
            continue
        url = rec.values.get("url")
        if (not url or not isinstance(url, str) or urls != {url}
                or times and "sent_ts" in rec.values and times != {rec.comparable("sent_ts")}):
            rec.blocked.update(rec.values)


def _lineage(records):
    groups = defaultdict(set)
    for record in records:
        source = record.row
        claim = source["upstream"].get("independence") if source.get("upstream_reviewed") else "unknown"
        groups[record.chain].add(claim or "unknown")
    # Identical bytes and parent edges never become extra votes. An unreviewed
    # origin or contradictory declaration supplies no affirmative independence.
    independent = sum(values == {"independent"} for values in groups.values())
    unknown = sum("unknown" in values or len(values) > 1 for values in groups.values())
    return dict(source_group_count=len(groups), confirmed_independent_count=independent,
                unknown_source_count=unknown, independent_source_count=len(groups))


def _summary(group):
    first = group[0]
    chat = first.row.get("chat_id")
    mid = first.row.get("msg_id")
    return dict(target_id=_token(first.key), canonical_namespace=first.base[0],
                chat_id=chat if _id(chat)==first.base[1] else first.base[1],
                msg_id=mid if _id(mid)==first.base[2] else first.base[2], version_tag=first.version,
                **_lineage(r for r in group if not r.blocked), sources=[r.ref() for r in group])


def _compatible(records, name):
    return len({encode([r.details.get(name, {}).get(k) for k in ("unit", "semantics")]) for r in records}) <= 1


def _accepted(evidence, target, name, records):
    decision = evidence.decisions.get(target + ":" + name) or evidence.decisions.get(target)
    if not decision:
        choices = [evidence.decisions[r.row["obs_id"]] for r in records
                   if r.row["obs_id"] in evidence.decisions and
                   evidence.decisions[r.row["obs_id"]].get("source_uri") == r.uri]
        decision = max(choices, key=lambda d: d["version"], default=None)
    if not decision or decision["action"] not in ("accept", "accept_value"):
        return None
    choice = decision.get("value")
    if isinstance(choice, dict) and "field" in choice:
        if choice["field"] != name:
            return None
        choice = choice.get("value")
    if choice is not None:
        if decision.get("explicit_source"):
            records = [r for r in records if r.uri == decision.get("source_uri")]
        if any(encode(rec.values[name]) == encode(choice) for rec in records):
            return dict(decision, value=choice)
    else:
        supported = [rec for rec in records if decision.get("source_uri") == rec.uri]
        if len({r.comparable(name) for r in supported}) == 1:
            return dict(decision, value=supported[0].values[name])
    return None


def _compare_field(evidence, target, name, group, left, right, version_diff):
    sides = {label: [r for r in group if r.uri in uris and r.has(name)]
             for label, uris in (("left", left), ("right", right))}
    records = sides["left"] + sides["right"]
    item = dict(target_id=target + ":" + name, **{k: [r.candidate(name) for r in v] for k, v in sides.items()})
    excluded = [r.candidate(name) for r in group if name in r.values and not r.has(name)]
    if excluded:
        item["excluded"] = excluded
    if version_diff:
        state = "version_diff"
    elif not records:
        state = "unparsed"
    elif not sides["left"] or not sides["right"]:
        side = "right" if sides["left"] else "left"
        absent = left if side == "left" else right
        reasons = {uri: evidence.reason(uri, records[0], name, group) for uri in sorted(absent)}
        reason = next((r for r in ("not_present", "unparsed", "missing_column", "filtered", "not_collected",
                                   "out_of_scope") if r in reasons.values()), "not_present")
        item.update(missing_reason=reason, missing_sources=reasons)
        state = reason if reason in ("unparsed", "out_of_scope") else "only_" + ("left" if sides["left"] else "right")
    elif not _compatible(records, name):
        state = "unparsed"
        item["missing_reason"] = "incompatible_semantics"
    elif len({r.comparable(name) for r in records}) > 1:
        state = "conflict"
        if decision := _accepted(evidence, target, name, records):
            item["adjudication"] = decision
    else:
        state = "agreed"
    item["status"] = state
    return item


def compare_sources(store, *, left_uris=None, right_uris=None, app_family=None, user_space=None,
                    chat_id=None, mappings=None, include_history=False):
    """By default compare native evidence on the left against exports on the right."""
    left, right = _select(store, left_uris), _select(store, right_uris)
    evidence = _Evidence(store, app_family=app_family, user_space=user_space, chat_id=chat_id,
                         mappings=mappings, include_history=include_history,
                         uris=left | right if left is not None and right is not None else None)
    sources = evidence.sources
    if left is None:
        left = {u for u, s in sources.items() if s["source_role"] not in REPORTS} - (right or set())
    if right is None:
        right = {u for u, s in sources.items() if s["source_role"] in REPORTS} - left
    if left & right or (left | right) - sources.keys():
        raise Fault("请选择两侧不同且有效的移动来源")
    items, weak = [], []
    participants = left | right
    by_namespace = defaultdict(set)
    empty = set()
    for uri in participants:
        if not evidence.namespaces[uri]:
            empty.add(uri)
        for scope in evidence.namespaces[uri]:
            by_namespace[scope].add(uri)
    bases = {side: {r.base for r in evidence.records if not r.weak and r.uri in uris}
             for side, uris in (("left", left), ("right", right))}
    for rec in evidence.records:
        if rec.uri not in participants:
            continue
        side = "left" if rec.uri in left else "right"
        other = right if side == "left" else left
        comparable = other & by_namespace[rec.base[0]]
        if not rec.weak and other - empty and not comparable:
            rec.weak = "unmapped_namespace"
        if (not rec.weak and comparable and not comparable & evidence.chats[rec.base[:2]]
                and not all(_outside(sources[uri], rec.row) for uri in comparable)):
            rec.weak = "unmapped_chat"
        if rec.weak:
            candidate = dict(side=side, reason=rec.weak, observation=rec.row)
            if rec.rejection:
                candidate["target_id"] = rec.rejection["target_id"]
            weak.append(candidate)
    for key, rows in evidence.groups.items():
        group = [r for r in rows if not r.weak and r.uri in participants]
        if not group:
            continue
        item = _summary(group)
        eligible = by_namespace[key[0]] | empty
        scoped_left, scoped_right = left & eligible, right & eligible
        present = {r.uri for r in group}
        missing = "left" if not present & left else "right" if not present & right else None
        different = missing and key[:3] in bases[missing]
        if missing:
            absent = scoped_left if missing == "left" else scoped_right
            reasons = {uri: evidence.reason(uri, group[0], None, group) for uri in sorted(absent)}
            item["missing_sources"] = reasons
            status = "only_right" if missing == "left" else "only_left"
            if reasons and set(reasons.values()) == {"out_of_scope"}:
                status = "out_of_scope"
                different = False
            elif different:
                status = "version_diff"
            elif "unparsed" in reasons.values():
                status = "unparsed"
            if not different:
                item["missing_reason"] = next(iter(reasons.values())) if len(set(reasons.values())) == 1 else "not_present"
        else:
            status = "agreed"
        names = {k for r in group for k in r.values}
        names.update(e["field"] for r in group for e in r.errors if e.get("field"))
        fields = {name: _compare_field(evidence, item["target_id"], name, group, scoped_left, scoped_right, different)
                  for name in sorted(names)}
        states = {v["status"] for v in fields.values()}
        if not missing:
            if "conflict" in states:
                status = "conflict"
            elif "unparsed" in states or not fields:
                status = "unparsed"
        if any(r.outside for r in group):
            status = "out_of_scope"
            for detail in fields.values():
                detail.update(status=status, missing_reason=status)
        items.append(dict(item, status=status, fields=fields))
    counts = Counter(item["status"] for item in items)
    summary = {"conflicts" if state == "conflict" else state: counts[state] for state in STATES}
    summary.update(total_keys=len(items), weak_candidates=len(weak))
    return dict(summary=summary, items=items, weak_candidates=weak)


def _fuse(evidence, group):
    first = group[0]
    result = _summary(group)
    result.update(first.ref())
    result.update({k: first.row.get(k) for k in ("device", "app_family", "user_space", "namespace", "record_status",
                                                       "attribution", "source_kind", "local_msg_id", "server_msg_id",
                                                       "sender_candidates", "sender_conflict", "direction", "media_type",
                                                       "source_fields", "input_form", "chat_name", "tl_status",
                                                       "account_id", "app_package", "evidence_state")})
    fields, candidates, decisions, conflicts = {}, {}, {}, []
    for name in sorted({k for rec in group for k in rec.values}):
        records = [rec for rec in group if rec.has(name)]
        candidates[name] = [rec.candidate(name) for rec in group if name in rec.values]
        if not records or not _compatible(records, name):
            continue
        if len({r.comparable(name) for r in records}) == 1:
            fields[name] = records[0].values[name]
            if name == "sent_ts" and "sent_ns" in records[0].row:
                result["sent_ns"] = records[0].row["sent_ns"]
        else:
            conflicts.append(name)
            decision = _accepted(evidence, result["target_id"], name, records)
            if decision:
                fields[name] = decision["value"]
                decisions[name] = decision
        # Keep the group identity stable, but cite the record supporting the displayed text.
        if name == "body_text" and name in fields:
            preferred = decisions.get(name, {}).get("source_uri")
            matches = [r for r in records if r.values[name] == fields[name]]
            origin = next((r for r in matches if r.uri == preferred), matches[0])
            location = origin.candidate(name)["locator"] or {}
            # A template can read the body from a joined table.
            if (origin is not first or location.get("coordinates") in
                    ("json_value","delimited_value","xlsx_cell","html_text","html_cell","html_attribute")
                    or location.get("table") != (first.row.get("locator") or {}).get("table")):
                result["body_source"] = dict(origin.ref(), locator=location)
    result.update({k: fields.get(k) for k in FIELDS})
    differences = [dict(d, **rec.ref()) for rec in group for d in rec.row.get("row_conflicts", ())]
    if differences:
        result["row_conflicts"] = differences
        conflicts = sorted(set(conflicts) | {d["field"] for d in differences})
        if result["record_status"] == "present":
            result["record_status"] = "conflict"
    result.update(fields=fields, candidates=candidates, conflicts=conflicts, adjudications=decisions,
                  weak_reason=first.weak)
    if first.weak:
        result["target_id"] = first.row["obs_id"]
    return result


def fused_view(store, *, view="fused", app_family=None, user_space=None, chat_id=None, mappings=None,
               include_history=False, source_role=None, focus=None):
    """Only a unique value or a still-supported human choice is promoted to the message."""
    evidence = _Evidence(store, view=view, app_family=app_family, user_space=user_space, chat_id=chat_id,
                         mappings=mappings, include_history=include_history, source_role=source_role, focus=focus)
    groups = list(evidence.groups.values()) + [[r] for r in evidence.records if r.weak]
    return [_fuse(evidence, group) for group in groups]


def fused_windows(store, windows, resume=None, **filters):
    """The complete view emits regular keys, then split edit versions, then weak occurrences.

    Re-read bounded windows for deferred phases rather than retaining an unbounded
    queue. Each group belongs to the window containing its first eligible record.
    """
    phases = ("regular", "edits", "weak")
    number, pending, mark = resume or (0, (), None)
    deferred = set(pending)
    for index in range(number, len(phases)):
        phase = phases[index]
        if phase != "regular" and phase not in deferred:
            continue
        for focus, owners, last in windows(mark if index==number else None):
            data = _Evidence(store, focus=focus, **filters)
            groups = []
            first = {}
            for rec in data.records:
                ref = rec.row["run_id"], rec.row["obs_id"]
                key = rec.base, str(rec.row.get("version_tag", "current"))
                if rec.version != key[1]:
                    first.setdefault(key, ref)
                if rec.weak and ref in owners:
                    deferred.add("weak")
                    if phase == "weak":
                        groups.append([rec])
            if phase != "weak":
                for group in data.groups.values():
                    rec = group[0]
                    key = rec.base, str(rec.row.get("version_tag", "current"))
                    edited = rec.version != key[1]
                    if edited:
                        deferred.add("edits")
                    if edited == (phase == "edits") and first.get(key, (rec.row["run_id"],rec.row["obs_id"])) in owners:
                        groups.append(group)
            yield focus, [_fuse(data, group) for group in groups], (index, tuple(sorted(deferred)), last)


def decision_sources(store, target_id, source_uri=None, *, revert=False, accepted=False, value=None):
    """Resolve the durable target shown in a diff even when no particular side was selected."""
    if revert:
        # A rejected merge no longer has a live group. Its active decision
        # retains the exact case-local sources that the undo must invalidate.
        decision = _active(store.decisions(target_id)).get(target_id)
        if not decision or not (decision.get("source_uris") or decision.get("source_uri")):
            raise Fault("本案没有可撤销的移动裁决")
        return decision.get("source_uris") or [decision["source_uri"]]
    if target_id.startswith("vfs://"):
        return [s["source_uri"] for s in store.sources(source_uri=target_id)]
    if target_id.startswith("mobile:"):
        data = _Evidence(store, include_history=True)
        for key, group in data.groups.items():
            token = _token(key)
            if target_id == token or (target_id.startswith(token + ":")
                                      and any(target_id[len(token)+1:] in r.values for r in group)):
                if accepted and target_id != token:
                    name = target_id[len(token)+1:]
                    if isinstance(value, dict) and "field" in value:
                        if value["field"] != name:
                            raise Fault("采纳字段与目标不一致")
                        value = value.get("value")
                    available = [r for r in group if r.has(name)]
                    chosen = [r for r in available if source_uri is None or r.uri == source_uri]
                    if not _compatible(available, name) or not chosen:
                        raise Fault("选定的来源不支持此字段或语义不兼容")
                    if value is not None and all(encode(r.values[name]) != encode(value) for r in chosen):
                        raise Fault("采纳值与所选来源的原始候选不符")
                    if value is None and len({r.comparable(name) for r in chosen}) > 1:
                        raise Fault("所选来源含有多个值，请先选择具体值")
                return list(dict.fromkeys(r.uri for r in group))
        return []
    observations = store.observations(obs_id=target_id, source_uri=source_uri, limit=2)
    if len(observations) > 1:
        raise Fault("观察编号对应多个来源，请指定裁决来源")
    if observations:
        return [observations[0]["source_uri"]]
    return list(dict.fromkeys(r["source_uri"] for r in store.observations(source_uri=source_uri)
                              if target_id == r.get("namespace")))


def _related(evidence, selected):
    """Follow typed edges in both directions. Cyclic or repeated replies terminate by observation ID."""
    by_obs, edges = {}, defaultdict(list)
    relations = list(evidence.relations)
    replies = {(r["run_id"], r.get("obs_id"), _id(r.get("msg_id"))) for r in relations
               if r.get("relation") in ("reply_to", "quote_reply")}
    for rec in evidence.records:
        key = rec.row["run_id"], rec.row["obs_id"]
        by_obs[key] = rec
        if not rec.weak and not rec.blocked:
            # One intermediate message vertex keeps duplicate exports and
            # heavily quoted messages linear in the number of occurrences.
            edges[key].append((None, rec.base))
            edges[rec.base].append((None, key))
        reply = (*key, _id(rec.values.get("reply_to_msg_id")))
        if rec.has("reply_to_msg_id") and reply not in replies:
            relations.append(dict(rec.ref(), relation="reply_to", msg_id=rec.values["reply_to_msg_id"],
                                  chat_id=rec.row.get("chat_id")))
    for i, link in enumerate(relations):
        key = link["run_id"], link.get("obs_id")
        rec = by_obs.get(key)
        if rec is None:
            continue
        target = None
        if link.get("target_obs_id"):
            target = link["run_id"], link["target_obs_id"]
        elif (link.get("msg_id") is not None and link.get("key_type") != "server_msg_id"
              and not rec.weak and not rec.blocked):
            chat = _id(link.get("chat_id", rec.base[1]))
            if chat == _id(rec.row.get("chat_id")):
                chat = rec.base[1]
            target = rec.base[0], chat, _id(link["msg_id"])
        edges[key].append((i, target))
        if target:
            edges[target].append((i, key))
    todo = deque((r.row["run_id"], r.row["obs_id"]) for r in selected)
    seen, found = set(), set()
    while todo:
        key = todo.popleft()
        if key in seen:
            continue
        seen.add(key)
        for i, target in edges.get(key, ()):
            if i is not None:
                found.add(i)
            if target is not None and target not in seen:
                todo.append(target)
    initial = set(selected)
    return ([relations[i] for i in sorted(found)],
            [r.row for key, r in by_obs.items() if key in seen and r not in initial])


def _sha(value):
    if isinstance(value, str) and HASH.fullmatch(value):
        return value.lower()
    return None


def _row_location(row):
    loc = row.get("locator", row)
    if "table" in loc and "key" in loc:
        return row["source_uri"], loc["table"], encode(loc["key"])
    return None


def trace_evidence(store, *, obs_id=None, field=None, attachment_sha256=None, chat_id=None, msg_id=None, focus=None):
    """Preserve all occurrences, including repeated uploads and paths with no verified digest."""
    if attachment_sha256 is not None and not _sha(attachment_sha256):
        raise Fault("请使用完整的附件 SHA-256")
    data = _Evidence(store, include_history=True, focus=focus)
    if focus is not None and field and any(not r.has(field) for r in data.records if r.row["obs_id"] == obs_id):
        # Missing-column decisions need the source's complete column inventory.
        data = _Evidence(store, include_history=True)
    if (obs_id is not None and not any(r.row["obs_id"] == obs_id for r in data.records)
            and not any(event["obs_id"] == obs_id for events in data.history.values() for event in events)):
        raise Fault("观察编号未登记或不属于本案当前来源")
    matched = [a for a in data.attachments if attachment_sha256 is None
               or _sha(a.get("sha256")) == _sha(attachment_sha256)]
    refs = {(a["run_id"], a.get("obs_id")) for a in matched}
    wal_rows = {_row_location(event) for events in data.history.values() for event in events
                if event["obs_id"] == obs_id and event.get("verified_commit")}
    wal_rows.discard(None)
    seeds = [r for r in data.records if (obs_id is None or r.row["obs_id"] == obs_id or _row_location(r.row) in wal_rows)
             and (chat_id is None or r.base[1] == _id(chat_id))
             and (msg_id is None or r.base[2] == _id(msg_id))
             and (attachment_sha256 is None or (r.row["run_id"], r.row["obs_id"]) in refs)]
    bases = {r.base for r in seeds if not r.weak}
    exact = set(seeds)
    selected = [r for r in data.records if r in exact or not r.weak and r.base in bases]
    selected_ids = {(r.row["run_id"], r.row["obs_id"]) for r in selected}
    attachments = [a for a in matched if (a["run_id"], a.get("obs_id")) in selected_ids
                   or (obs_id is None and chat_id is None and msg_id is None)]
    seen = {sha for a in attachments if (sha := _sha(a.get("sha256")))}
    occurrences, missing, history, unknowns, excluded = [], [], [], [], []
    keys = set(wal_rows)
    for rec in selected:
        loc = rec.row.get("locator", {})
        if key := _row_location(rec.row):
            keys.add(key)
        unknowns.extend(rec.errors)
        if field is None:
            occurrences.append(rec.row)
        elif rec.has(field):
            occurrences.append(rec.candidate(field))
        elif field in rec.values:
            excluded.append(rec.candidate(field))
        elif field in rec.row.get("raw_fields", {}) and not rec.problem(field):
            detail = rec.details.get("raw_fields." + field, {})
            occurrences.append({**rec.ref(), "value": rec.row["raw_fields"][field], "version_tag": rec.version,
                                "locator": detail.get("locator", loc)})
    for events in data.history.values():
        for event in events:
            if _row_location(event) in keys or event["obs_id"] == obs_id:
                history.append(event)
    if seeds:
        ref = next((r for r in seeds if r.row["obs_id"] == obs_id), seeds[0])
        # An archived value is not evidence that the current value was parsed.
        available = {item["source_uri"] for item in occurrences if item.get("version_tag", "current") == ref.version}
        covered = {r.uri for r in data.records if r.base[0] == ref.base[0]}
        same_version = [r for r in selected if r.version == ref.version]
        for uri in sorted(data.sources.keys() - available):
            reason = data.reason(uri, ref, field, same_version)
            if uri not in covered and reason == "not_present":
                reason = "not_collected"
            missing.append(dict(source_uri=uri, reason=reason, field=field))
    relations, related = _related(data, selected)
    return dict(occurrences=occurrences, missing=missing, history=history, relations=relations, related=related,
                unknowns=unknowns, excluded=excluded,
                attachments=attachments, unique_content_count=len(seen), occurrence_count=len(attachments),
                **_lineage(selected))
