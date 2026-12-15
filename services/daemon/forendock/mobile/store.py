"""Append-only mobile observations in the current case's SQLite transaction."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager

from ..protocol import Fault, encode
from ..workspace import canonical, now
from . import lookup
from .context import classify_source


DETAILS = ("field_values", "attachments", "unknowns", "relations")
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS mobile_sources(source_uri TEXT PRIMARY KEY, body TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS mobile_runs(
        run_id TEXT PRIMARY KEY, source_uri TEXT NOT NULL, inputs_sha256 TEXT NOT NULL,
        parser_version TEXT NOT NULL, active INTEGER NOT NULL, body TEXT NOT NULL, summary TEXT NOT NULL,
        UNIQUE(source_uri,inputs_sha256,parser_version))""",
    "CREATE UNIQUE INDEX IF NOT EXISTS mobile_active ON mobile_runs(source_uri) WHERE active=1",
    """CREATE TABLE IF NOT EXISTS mobile_observations(
        run_id TEXT NOT NULL, obs_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
        body TEXT NOT NULL, search TEXT NOT NULL, UNIQUE(run_id,obs_id), UNIQUE(run_id,ordinal))""",
    """CREATE TABLE IF NOT EXISTS mobile_decisions(
        version INTEGER PRIMARY KEY, target_id TEXT NOT NULL, source_uri TEXT, body TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS mobile_templates(
        version INTEGER PRIMARY KEY, name TEXT NOT NULL, body TEXT NOT NULL)""",
)

# Only the currently registered set is eligible, even between retirement of one
# sidecar and publication of a replacement run for the unchanged main file.
CURRENT = """r.active=1 AND n.is_current=1 AND NOT EXISTS (
    SELECT 1 FROM json_each(r.body,'$.inputs') i LEFT JOIN nodes c
    ON c.uri=json_extract(i.value,'$.uri') AND c.sha256=json_extract(i.value,'$.sha256')
    AND c.is_current=1 WHERE c.uri IS NULL)"""


class MobileStore:
    def __init__(self, ws):
        self.ws, self.db = ws, ws.db
        # executescript would implicitly commit a caller's open transaction.
        with ws.transaction():
            for statement in SCHEMA:
                self.db.execute(statement)
            for table in DETAILS:
                self.db.execute(f"""CREATE TABLE IF NOT EXISTS mobile_{table}(
                    run_id TEXT NOT NULL, obs_id TEXT, body TEXT NOT NULL)""")
                self.db.execute(f"CREATE INDEX IF NOT EXISTS mobile_{table}_obs ON mobile_{table}(run_id,obs_id)")
            lookup.initialize(ws)
            try:
                self.db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS mobile_obs_fts USING
                    fts5(search, content='mobile_observations', tokenize='trigram')""")
                # IF NOT EXISTS can succeed even when this runtime cannot load an
                # existing virtual table created by a different SQLite build.
                self.db.execute("SELECT rowid FROM mobile_obs_fts LIMIT 0")
                self.fts = True
            except sqlite3.OperationalError as exc:
                if "no such module" not in str(exc) and "tokenizer" not in str(exc):
                    raise
                self.fts = False
            if self.fts and ws.get("mobile_meta", "reindex"):
                self.db.execute("INSERT INTO mobile_obs_fts(mobile_obs_fts) VALUES('rebuild')")
                ws.put("mobile_meta", "reindex", False)

    @contextmanager
    def _write(self):
        with self.ws.transaction():
            # CaseWorkspace nests by sharing the outer transaction. Even a caller
            # that handles our exception locally must not publish staging rows.
            self.db.execute("SAVEPOINT mobile_write")
            try:
                yield
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute("ROLLBACK TO mobile_write")
                raise
            finally:
                if self.db.in_transaction:
                    self.db.execute("RELEASE mobile_write")

    def version(self):
        return self.ws.get("mobile_meta", "state_version", 0)

    def _advance(self, expected_version):
        if type(expected_version) is not int or expected_version != self.version():
            raise Fault("移动研判版本已更新，请重新核对")
        self.ws.put("mobile_meta", "state_version", expected_version + 1)
        return expected_version + 1

    def _current_node(self, node):
        current = self.ws.node(node["uri"])
        self.ws.resolve(current["uri"])
        if any(node.get(k, current[k]) != current[k] for k in ("sha256", "stamp", "relative")):
            raise Fault("移动检材身份已变化")
        return current

    def _stage(self, run_id, observations, details, check):
        counts = {"observations": 0}
        for index, item in enumerate(observations):
            check()
            obs_id = item.get("obs_id", f"{run_id}-{index}")
            if not isinstance(obs_id, str) or not obs_id:
                raise Fault("观察编号无效")
            body = encode(item).decode()
            search = body.casefold()
            seq = self.db.execute("INSERT INTO mobile_observations VALUES(?,?,?,?,?)",
                                  (run_id, obs_id, index, body, search)).lastrowid
            lookup.index_row(self.db, seq, run_id, item, search)
            if self.fts:
                self.db.execute("INSERT INTO mobile_obs_fts(rowid,search) VALUES(?,?)", (seq, search))
            counts["observations"] += 1
        if not self.fts and counts["observations"]:
            self.ws.put("mobile_meta", "reindex", True)
        for table, items in zip(DETAILS, details, strict=True):
            counts[table] = 0
            for item in items:
                check()
                obs_id = item.get("obs_id")
                body = encode(item).decode()
                if "obs_index" in item or obs_id is not None or table == "field_values":
                    field, ref = ("ordinal", item["obs_index"]) if "obs_index" in item else ("obs_id", obs_id)
                    row = self.db.execute(f"SELECT obs_id,rowid FROM mobile_observations WHERE run_id=? AND {field}=?",
                                          (run_id, ref)).fetchone()
                    if not row or (obs_id is not None and obs_id != row[0]):
                        raise Fault("找不到本次运行对应的观察记录")
                    obs_id = row[0]
                    if table in ("field_values", "attachments"):
                        lookup.index_detail(self.db, row[1], table, item, body)
                self.db.execute(f"INSERT INTO mobile_{table} VALUES(?,?,?)", (run_id, obs_id, body))
                counts[table] += 1
        return counts

    def publish_run(self, node, observations=(), *, files=(), context=None, parser_version="1",
                    inputs_sha256=None, field_values=(), attachments=(), unknowns=(), relations=(),
                    summary=None, check=None):
        """Atomically activate a complete batch. Detail rows may cite a zero-based obs_index or obs_id."""
        from .invalidation import invalidate_stale_questions

        check = check or (lambda: None)
        with self._write():
            check()
            main = self._current_node(node)
            uri = main["uri"]
            others = sorted((self._current_node(f) for f in files), key=lambda n: n["uri"])
            parent = main["source"]
            if not parent and (context or {}).get("parent_uri"):
                # A separately imported screenshot/export can cite a registered upstream report.
                upstream = self._current_node({"uri": context["parent_uri"]})
                parent = upstream["uri"]
                if parent == uri:
                    raise Fault("来源不能作为自己的上游")
                if all(ref["uri"] != parent for ref in others):
                    others.append(upstream)
                    others.sort(key=lambda n: n["uri"])
            context = dict({**classify_source(main, others), **(context or {})}, source_uri=uri,
                           sha256=main["sha256"], relative=main["relative"], parent_uri=parent)
            inputs = [dict(uri=n["uri"], sha256=n["sha256"],
                           role=(context if n is main else classify_source(n))["source_role"])
                      for n in [main, *others]]
            signature = inputs_sha256 or hashlib.sha256(encode([inputs, context])).hexdigest()
            run_id = hashlib.sha256(encode([uri, signature, parser_version])).hexdigest()[:24]
            prior = self.db.execute("SELECT active,body,summary FROM mobile_runs WHERE run_id=?", (run_id,)).fetchone()
            if prior:
                run = json.loads(prior["body"])
                run["summary"] = json.loads(prior["summary"])
                if run["inputs"] != inputs or run["context"] != context:
                    raise Fault("移动运行摘要与来源不一致")
                if prior["active"]:
                    return dict(run, active=True)
            else:
                details = (field_values, attachments, unknowns, relations)
                counts = self._stage(run_id, observations, details, check)
                run = dict(run_id=run_id, source_uri=uri, parser_version=parser_version, inputs=inputs,
                           inputs_sha256=signature, context=context, counts=counts, created=now())
                # Keep potentially large snapshot catalogs out of the per-row CURRENT check.
                self.db.execute("INSERT INTO mobile_runs VALUES(?,?,?,?,0,?,?)",
                                (run_id, uri, signature, parser_version, encode(run).decode(),
                                 encode(summary or {}).decode()))
                run["summary"] = summary or {}
            for ref in [main, *others]:
                self._current_node(ref)
            check()
            self.db.execute("""INSERT INTO mobile_sources VALUES(?,?)
                ON CONFLICT(source_uri) DO UPDATE SET body=excluded.body""", (uri, encode(context).decode()))
            self.db.execute("UPDATE mobile_runs SET active=0 WHERE source_uri=? AND active=1", (uri,))
            self.db.execute("UPDATE mobile_runs SET active=1 WHERE run_id=?", (run_id,))
            self._advance(self.version())
            # Replacing a file at its registered path gives it a new VFS identity.
            replaced = [r[0] for r in self.db.execute(
                "SELECT uri FROM nodes WHERE path=? AND is_current=0", (main["path"],))]
            invalidate_stale_questions(self.ws, changed_uris=[uri, *replaced])
            return dict(run, active=True)

    def retire_source(self, uri):
        """Deactivate prior mobile runs when a re-ingest with updated sidecars fails."""
        from .invalidation import invalidate_stale_questions

        with self._write():
            row = self.db.execute("SELECT 1 FROM mobile_runs WHERE source_uri=? AND active=1", (uri,)).fetchone()
            if not row:
                return False
            self.db.execute("UPDATE mobile_runs SET active=0 WHERE source_uri=? AND active=1", (uri,))
            self._advance(self.version())
            main = self.ws.node(uri)
            replaced = [r[0] for r in self.db.execute(
                "SELECT uri FROM nodes WHERE path=? AND is_current=0", (main["path"],))]
            invalidate_stale_questions(self.ws, changed_uris=[uri, *replaced])
            return True

    def _rows(self, table, *, source_uri=None, run_id=None, obs_id=None, query="", history=False,
              cursor=0, limit=None, focus=None):
        where, args = [], []
        if source_uri is not None:
            where.append("r.source_uri=?")
            args.append(self.ws.node(source_uri)["uri"])
        if run_id is not None:
            where.append("r.run_id=?")
            args.append(run_id)
        if not history:
            where.append(CURRENT)
        cols = "r.run_id,r.source_uri"
        sql = " FROM mobile_runs r JOIN nodes n ON n.uri=r.source_uri JOIN mobile_sources s USING(source_uri)"
        source = "json_extract(r.body,'$.context')" if history else "s.body"
        order = "r.rowid"
        if table == "runs":
            cols += ",r.body,r.summary," + (f"({CURRENT})" if history else "1") + " AS active"
        elif table == "sources":
            cols += f",{source} AS body"
        else:
            cols += ",d.body,d.obs_id"
            if table == "observations":
                cols += f",{source} AS source"
            sql += f" JOIN mobile_{table} d ON d.run_id=r.run_id"
            order = "d.rowid"
            if obs_id is not None:
                where.append("d.obs_id=?")
                args.append(obs_id)
            if focus is not None:
                if table == "observations":
                    where.append("d.rowid IN (SELECT value FROM json_each(?))")
                else:
                    # Detail IDs are run-local. Include run-level parsing errors even
                    # when the index restricts the set of observations.
                    global_rows = (" UNION ALL SELECT rowid FROM mobile_unknowns WHERE obs_id IS NULL"
                                   if table == "unknowns" else "")
                    where.append(f"""d.rowid IN (SELECT x.rowid FROM json_each(?) f
                        CROSS JOIN mobile_observations o ON o.rowid=f.value
                        CROSS JOIN mobile_{table} x ON x.run_id=o.run_id AND x.obs_id=o.obs_id{global_rows})""")
                args.append(encode(focus).decode())
        if query:
            needle = encode(query).decode()[1:-1]
            if table == "observations":
                needle = needle.casefold()
                # Trigram MATCH cannot represent one or two CJK characters.
                # instr also gives literal semantics for quotes and punctuation.
                if self.fts and len(needle) >= 3:
                    where.append("d.rowid IN (SELECT rowid FROM mobile_obs_fts WHERE mobile_obs_fts MATCH ?)")
                    args.append('"' + needle.replace('"', '""') + '"')
                where.append("instr(d.search,?)>0")
            else:
                body = {"runs": "r.body", "sources": source}.get(table, "d.body")
                where.append(f"instr(lower({body}),lower(?))>0")
            args.append(needle)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += f" ORDER BY {order} LIMIT ? OFFSET ?"
        items = []
        with self.ws.lock:
            for row in self.db.execute("SELECT " + cols + sql, (*args, -1 if limit is None else limit, cursor)):
                item = json.loads(row["body"])
                if table == "runs":
                    item["active"] = bool(row["active"])
                    item["summary"] = json.loads(row["summary"])
                elif table == "observations":
                    item = {**json.loads(row["source"]), **item}
                if "obs_id" in row.keys() and row["obs_id"] is not None:
                    item["obs_id"] = row["obs_id"]
                items.append(dict(item, source_uri=row["source_uri"], run_id=row["run_id"]))
        return items

    def sources(self, **filters):
        return self._rows("sources", **filters)

    def runs(self, **filters):
        return self._rows("runs", **filters)

    def observations(self, **filters):
        return self._rows("observations", **filters)

    def field_values(self, **filters):
        return self._rows("field_values", **filters)

    def attachments(self, **filters):
        return self._rows("attachments", **filters)

    def unknowns(self, **filters):
        return self._rows("unknowns", **filters)

    def relations(self, **filters):
        return self._rows("relations", **filters)

    def decide(self, target_id, action, reason, expected_version, **metadata):
        from .invalidation import invalidate_stale_questions

        with self._write():
            if not isinstance(target_id, str) or not target_id:
                raise Fault("移动裁决目标无效")
            sources = metadata.get("source_uris", [])
            if not isinstance(sources, (tuple, list)) or any(not isinstance(u, str) for u in sources):
                raise Fault("移动裁决来源无效")
            sources = list(sources)
            if metadata.get("source_uri") is not None:
                if not isinstance(metadata["source_uri"], str):
                    raise Fault("移动裁决来源无效")
                sources.insert(0, metadata["source_uri"])
            if target_id.startswith("vfs://"):
                sources.append(target_id)
            if action == "revert":
                prior = self.db.execute("""SELECT body FROM mobile_decisions WHERE target_id=?
                    ORDER BY version DESC LIMIT 1""", (target_id,)).fetchone()
                if prior:
                    old = json.loads(prior[0])
                    sources.extend(old.get("source_uris", []))
                    if old.get("source_uri"):
                        sources.append(old["source_uri"])
            if not sources:
                # Direct store users can name a single observation. Its id is
                # guaranteed unique only within a run, so never guess on ties.
                sources = [r[0] for r in self.db.execute(f"""SELECT r.source_uri FROM mobile_runs r
                    JOIN nodes n ON n.uri=r.source_uri
                    JOIN mobile_observations o ON o.run_id=r.run_id AND o.obs_id=?
                    WHERE {CURRENT} LIMIT 2""", (target_id,))]
                if len(sources) > 1:
                    raise Fault("观察编号对应多个来源，请指定裁决来源")
            sources = list(dict.fromkeys(canonical(u) for u in sources))
            for uri in sources:
                self.ws.resolve(uri)
            source = sources[0] if sources else None
            if source is not None:
                metadata["source_uri"] = source
            if len(sources) > 1 or "source_uris" in metadata:
                metadata["source_uris"] = sources
            version = self._advance(expected_version)
            item = dict(metadata, target_id=target_id, action=action, reason=reason, version=version, created=now())
            self.db.execute("INSERT INTO mobile_decisions VALUES(?,?,?,?)",
                            (version, target_id, source, encode(item).decode()))
            invalidate_stale_questions(self.ws, changed_uris=sources, changed_targets=[target_id])
            return item

    def decisions(self, target_id=None, *, history=False):
        with self.ws.lock:
            return [json.loads(r[0]) for r in self.db.execute("""SELECT d.body FROM mobile_decisions d
                LEFT JOIN nodes n ON n.uri=d.source_uri WHERE (? IS NULL OR d.target_id=?)
                AND (? OR d.source_uri IS NULL OR n.is_current=1) ORDER BY d.version""",
                                                              (target_id, target_id, history))]

    def save_template(self, name, rule, expected_version, *, active=True):
        with self._write():
            version = self._advance(expected_version)
            item = dict(name=name, rule=rule, active=active, version=version, created=now())
            self.db.execute("INSERT INTO mobile_templates VALUES(?,?,?)", (version, name, encode(item).decode()))
            return item

    def templates(self, name=None, history=False):
        with self.ws.lock:
            return [json.loads(r[0]) for r in self.db.execute("""SELECT body FROM mobile_templates
                WHERE (? IS NULL OR name=?) AND (? OR version IN (
                  SELECT max(version) FROM mobile_templates GROUP BY name)) ORDER BY version""",
                                                              (name, name, history))]
