"""One private case per daemon. Only registered regular files can resolve in the VFS."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlsplit

from .protocol import EVENTS, SPEC, Fault, encode, page, result


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def key() -> str:
    return uuid.uuid4().hex[:16]


def private_dir(path: Path) -> Path:
    if path.is_symlink() or path.resolve() != path:
        raise Fault("工作目录不能为符号链接")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.resolve() != path or not path.is_dir():
        raise Fault("工作区路径无效")
    return path


@contextmanager
def staged_file(path: Path, write, *, executable=False):
    """Fully write and sync a private file beside its eventual destination."""
    private_dir(path.parent)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        src = Path(f.name)
        try:
            write(f)
            if executable:
                os.fchmod(f.fileno(), 0o700)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            yield src
        finally:
            src.unlink(missing_ok=True)


def atomic_write(path: Path, content: bytes, *, executable=False):
    """Replace only a managed workspace entry. Never follow a previous destination."""
    with staged_file(path, lambda f: f.write(content), executable=executable) as src:
        os.replace(src, path)


def fingerprint(s: os.stat_result) -> str:
    if not stat.S_ISREG(s.st_mode):
        raise Fault("仅允许普通文件")
    return f"{s.st_dev}/{s.st_ino}/{s.st_size}/{s.st_mtime_ns}/{s.st_ctime_ns}"


@contextmanager
def reader(path: Path):
    """Read-only open with file identity checks before and after a stream."""
    before = fingerprint(path.lstat())
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as stream:
        if fingerprint(os.fstat(fd)) != before:
            raise Fault("读取前文件发生变化")
        yield stream
        if fingerprint(os.fstat(fd)) != before or fingerprint(path.lstat()) != before:
            raise Fault("读取期间文件发生变化")


def digest(path: Path, algorithm="sha256") -> str:
    with reader(path) as stream:
        return hashlib.file_digest(stream, algorithm).hexdigest()


def canonical(uri: str) -> str:
    parts = urlsplit(uri)
    if (parts.scheme not in {"vfs", "db", "pcap"} or parts.query or parts.fragment
            or parts.netloc not in {"raw_evidence", "derived"} or not parts.path
            or any(ord(ch) < 32 for ch in uri)):
        raise Fault("需要已登记的本地 VFS 指针")
    return f"vfs://{parts.netloc}{parts.path}"


class CaseWorkspace:
    def __init__(self, root: Path | str, hub_root=None):
        root = Path(root).expanduser().absolute()
        if root.is_symlink():
            raise Fault("工作区不能为符号链接")
        self.root = private_dir(root.resolve())
        self.hub_root = Path(hub_root).resolve() if hub_root else self.root
        self.imports = private_dir(self.root / "imports")
        self.sessions = private_dir(self.root / "agent_sessions")
        self.logs = private_dir(self.root / "logs")
        self.raw = private_dir(self.root / "raw_evidence")
        self.derived = private_dir(self.root / "derived")
        self.overlays = private_dir(self.root / "overlays")
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        self.on_registered = None
        self._published: list[tuple[Path, str]] = []
        for name in ("case.db", "case.db-wal", "case.db-shm", "case.db-journal"):
            path = self.root / name
            if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
                raise Fault("案件索引文件无效")
        self.db = sqlite3.connect(self.root / "case.db", check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA trusted_schema=OFF;
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS nodes(
                uri TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT NOT NULL,
                area TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL,
                stamp TEXT NOT NULL, kind TEXT NOT NULL, source TEXT, relative TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS node_area ON nodes(area);
            CREATE INDEX IF NOT EXISTS node_path ON nodes(path);
            CREATE INDEX IF NOT EXISTS node_source ON nodes(source);
            CREATE TABLE IF NOT EXISTS derived_inputs(
                artifact TEXT, uri TEXT, stamp TEXT NOT NULL, sha256 TEXT NOT NULL, role TEXT NOT NULL,
                PRIMARY KEY(artifact,uri)) WITHOUT ROWID;
            CREATE INDEX IF NOT EXISTS derived_root ON derived_inputs(uri);
            CREATE TABLE IF NOT EXISTS ios_watches(
                root TEXT, file_id TEXT, artifact TEXT, PRIMARY KEY(root,file_id,artifact)) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS docs(
                seq INTEGER PRIMARY KEY AUTOINCREMENT, topic TEXT, id TEXT, body TEXT,
                UNIQUE(topic,id));
            CREATE INDEX IF NOT EXISTS topic_seq ON docs(topic,seq);
            CREATE TABLE IF NOT EXISTS audit(
                seq INTEGER PRIMARY KEY, ts TEXT, kind TEXT, payload_sha256 TEXT,
                previous TEXT, checksum TEXT);
            CREATE TABLE IF NOT EXISTS events(
                seq INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, kind TEXT, body TEXT);
        """)

        with self.transaction():
            if "is_current" not in {r[1] for r in self.db.execute("PRAGMA table_info(nodes)")}:
                self.db.execute("ALTER TABLE nodes ADD COLUMN is_current INTEGER NOT NULL DEFAULT 1")
                self.db.execute("""UPDATE nodes SET is_current=0 WHERE rowid NOT IN
                                (SELECT max(rowid) FROM nodes GROUP BY path)""")
                self.db.execute("""WITH RECURSIVE stale(uri) AS (
                    SELECT uri FROM nodes WHERE is_current=0
                    UNION SELECT n.uri FROM nodes n JOIN stale ON n.source=stale.uri
                ) UPDATE nodes SET is_current=0 WHERE uri IN stale""")
            self.identity = self.get("case", "identity") or key()
            self.put("case", "identity", self.identity)

    def close(self):
        with self.lock:
            self.db.close()

    @contextmanager
    def transaction(self):
        with self.lock:
            nested = self.db.in_transaction
            if not nested:
                self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                if not nested:
                    self.db.commit()
                    self.changed.notify_all()
            except BaseException as error:
                if not nested:
                    self.db.rollback()
                    # Nested derive() calls belong to this same transaction. Never
                    # remove a pre-existing file or an externally replaced entry.
                    for path, stamp in reversed(self._published):
                        try:
                            if (path.parent.resolve() == path.parent and not path.is_symlink()
                                    and path.is_file() and fingerprint(path.lstat()) == stamp):
                                path.unlink(missing_ok=True)
                        except (OSError, Fault, RuntimeError) as exc:
                            error.add_note(f"回滚派生文件时遇到 {type(exc).__name__}")
                raise
            finally:
                if not nested:
                    self._published.clear()

    def _publish_new(self, tmp: Path, path: Path, expected=None) -> str:
        """Atomically install a private temporary inode without replacing an existing path."""
        before = tmp.lstat()
        if before.st_nlink != 1 or (expected is not None and fingerprint(before) != expected):
            raise Fault("派生临时文件已变化")
        try:
            os.link(tmp, path, follow_symlinks=False)
        except FileExistsError as exc:
            raise Fault("同名派生件冲突，拒绝覆盖") from exc
        tmp.unlink()
        st = path.lstat()
        if st.st_nlink != 1 or not os.path.samestat(before, st):
            raise Fault("派生件发布期间发生变化")
        stamp = fingerprint(st)
        self._published.append((path, stamp))
        return stamp

    def get(self, topic, id, default=None):
        with self.lock:
            row = self.db.execute("SELECT body FROM docs WHERE topic=? AND id=?", (topic, id)).fetchone()
        return json.loads(row[0]) if row else default

    def require(self, topic, id):
        value = self.get(topic, id)
        if value is None:
            raise Fault("记录不存在")
        return value

    def put(self, topic, id, doc):
        with self.lock:
            self.db.execute("INSERT INTO docs(topic,id,body) VALUES (?,?,?) "
                            "ON CONFLICT(topic,id) DO UPDATE SET body=excluded.body",
                            (topic, id, encode(doc).decode()))

    def delete(self, topic, id):
        with self.lock:
            if not self.db.execute("DELETE FROM docs WHERE topic=? AND id=?", (topic, id)).rowcount:
                raise Fault("记录不存在")

    def docs(self, topic, *, cursor=0, state=None, host=None, qid=None, text=None,
             track=None, limit=None, newest=False, current=False):
        sql, args = "SELECT body FROM docs WHERE topic=?", [topic]
        if topic == "answer" and current:
            # Filter before paginating. One frequently corrected question must not
            # push unrelated submissions off the evidence screen.
            sql += " AND id IN (SELECT json_extract(q.body,'$.answer_id') FROM docs AS q WHERE q.topic='question')"
        if topic == "analysis":
            sql += " AND json_extract(body,'$.stale_reason') IS NULL"
        if topic in ("analysis", "review"):
            ref = "docs.id" if topic == "analysis" else "json_extract(docs.body,'$.uri')"
            sql += f" AND EXISTS(SELECT 1 FROM nodes WHERE uri={ref} AND is_current=1)"
        for field, value in (("state", state), ("host", host), ("qid", qid), ("track", track)):
            if value is not None:
                sql += f" AND json_extract(body,'$.{field}')=?"
                args.append(value)
        if text:
            sql += " AND instr(lower(json_extract(body,'$.text')),lower(?))>0"
            args.append(text)
        sql += " ORDER BY "
        if topic == "human" and not state:
            sql += "(json_extract(body,'$.state')='WAITING_HUMAN') DESC, "
        sql += "seq " + ("DESC" if newest else "ASC") + " LIMIT ? OFFSET ?"
        with self.lock:
            rows = self.db.execute(sql, [*args, limit if limit is not None else -1, cursor]).fetchall()
        return [json.loads(r[0]) for r in rows]

    def listing(self, topic, cursor=0, **kwargs):
        return page(self.docs(topic, cursor=cursor, limit=51, **kwargs), cursor)

    def emit(self, kind, payload):
        if kind not in EVENTS or len(encode(payload)) > 3200:
            raise Fault("事件无效或过长")
        with self.transaction():
            ts = now()
            seq = self.db.execute("INSERT INTO events(ts,kind,body) VALUES(?,?,?)",
                                  (ts, kind, encode(payload).decode())).lastrowid
            prev = self.db.execute("SELECT checksum FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
            fields = [seq, ts, kind, hashlib.sha256(encode(payload)).hexdigest(),
                      prev[0] if prev else "0"*64]
            self.db.execute("INSERT INTO audit VALUES(?,?,?,?,?,?)",
                            (*fields, hashlib.sha256(encode(fields)).hexdigest()))
            if seq % 1024 == 0:
                self.db.execute("DELETE FROM events WHERE seq<=?", (seq - 10000,))
            return seq

    def audit_snapshot(self, copy=None):
        path = self.logs / "audit.jsonl"
        private_dir(self.logs)
        with self.lock, tempfile.NamedTemporaryFile(dir=self.logs, delete=False) as f:
            tmp = Path(f.name)
            try:
                previous = "0" * 64
                # Events have a shorter retention period than the audit chain.
                # Check every payload that is still available against its commitment.
                query = """SELECT a.*,e.body,e.kind AS event_kind,e.ts AS event_time
                           FROM audit a LEFT JOIN events e USING(seq) ORDER BY a.seq"""
                for seq, row in enumerate(self.db.execute(query), start=1):
                    if (row["seq"] != seq or row["previous"] != previous or
                            hashlib.sha256(encode(list(row)[:5])).hexdigest() != row["checksum"]):
                        raise Fault("审计摘要链校验失败")
                    if row["body"] is not None and (row["event_kind"] != row["kind"] or
                            row["event_time"] != row["ts"] or
                            hashlib.sha256(row["body"].encode()).hexdigest() != row["payload_sha256"]):
                        raise Fault("审计摘要与事件内容不匹配")
                    previous = row["checksum"]
                    line = encode({name: row[name] for name in row.keys()[:6]}) + b"\n"
                    f.write(line)
                    if copy is not None:
                        copy.write(line)
                f.close()
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
        return path

    def poll(self, after=0, timeout=0):
        until = time.monotonic() + min(timeout, 20)
        with self.changed:
            while True:
                rows = self.db.execute("SELECT * FROM events WHERE seq>? ORDER BY seq LIMIT 51",
                                       (after,)).fetchall()
                remaining = until - time.monotonic()
                if rows or remaining <= 0:
                    break
                self.changed.wait(remaining)
            events = page((dict(seq=r["seq"], ts=r["ts"], kind=r["kind"], payload=json.loads(r["body"]))
                           for r in rows))["items"]
        return result("案件事件", {"items": events, "after": events[-1]["seq"] if events else after,
                               "gap": bool(events and events[0]["seq"] != after + 1)})

    def status(self, timezone="UTC+08:00"):
        with self.lock:
            counts = {r[0]: r[1] for r in self.db.execute("SELECT area,count(*) FROM nodes WHERE is_current=1 GROUP BY area")}
            seq = self.db.execute("SELECT coalesce(max(seq),0) FROM events").fetchone()[0]
            pending = self.db.execute("SELECT count(*) FROM docs WHERE topic='human' "
                                      "AND json_extract(body,'$.state')='WAITING_HUMAN'").fetchone()[0]
        return result("案件已连接", {"name": self.root.name, "counts": counts, "seq": seq,
                                   "pending": pending, "timezone": timezone, "protocol": SPEC["version"]})

    def import_root(self, path: str | Path) -> Path:
        source = Path(path).expanduser()
        if source.is_symlink():
            raise Fault("跳过符号链接")
        source = source.resolve(strict=True)
        if (self.hub_root.is_relative_to(source) or (source.is_relative_to(self.hub_root)
                and not (source.is_relative_to(self.raw) or source.is_relative_to(self.imports)))):
            raise Fault("检材目录与可写工作区不能重叠")
        if source.is_file() and source.stat().st_nlink > 1 and source.is_relative_to(self.hub_root):
            raise Fault("案件内部不接受硬链接")
        if not (source.is_file() or source.is_dir()):
            raise Fault("请选择文件或目录")
        return source

    def retire(self, uri):
        """Call within a transaction. Historical rows remain available for past submissions."""
        self.db.execute("""WITH RECURSIVE prior(uri) AS (
            SELECT ? UNION SELECT nodes.uri FROM nodes JOIN prior ON nodes.source=prior.uri
            UNION SELECT d.artifact FROM derived_inputs d JOIN prior ON d.uri=prior.uri
        ) UPDATE nodes SET is_current=0 WHERE uri IN prior""", (uri,))

    def outputs(self, uri):
        """Include derived grandchildren, such as a DBC timeline inside a disk image."""
        with self.lock:
            return [r[0] for r in self.db.execute("""WITH RECURSIVE children(uri) AS (
                SELECT uri FROM nodes WHERE source=? AND is_current=1
                UNION SELECT n.uri FROM nodes n JOIN children c ON n.source=c.uri WHERE n.is_current=1
            ) SELECT uri FROM children""", (uri,))]

    def register(self, path: Path, *, kind="unknown", source=None, relative=None, sha=None,
                 expected_stamp=None) -> dict:
        area = "derived" if source else "raw_evidence"
        if source:
            source = self.node(source)["uri"]
            if not path.resolve().is_relative_to(self.derived) or path != path.resolve():
                raise Fault("派生件越界")
        else:
            path = self.import_root(path)
        before = path.lstat()
        stamp = fingerprint(before)
        if expected_stamp is not None and stamp != expected_stamp:
            raise Fault("哈希计算后文件已变化")
        sha = sha or digest(path)
        if stamp != fingerprint(path.lstat()):
            raise Fault("文件已变化，请重新导入")
        name = path.name
        identifier = hashlib.sha256(self.identity.encode() + os.fsencode(path) + b"\0" + sha.encode()).hexdigest()[:24]
        uri = f"vfs://{area}/{identifier}/{quote(name)}"
        if len(uri) > 500:
            uri = f"vfs://{area}/{identifier}/file"
        with self.transaction():
            # Keep old evidence identities for writeup history, including every derived descendant.
            prior = self.db.execute("SELECT * FROM nodes WHERE path=? AND is_current=1",
                                    (str(path),)).fetchone()
            old = prior if prior and prior["uri"] != uri else None
            if prior and not old and not source and relative == name:
                # A later single-file import supplies no new logical root.
                relative = prior["relative"]
            if old:
                self.retire(old["uri"])
            self.db.execute("""
                INSERT INTO nodes(uri,name,path,area,size,sha256,stamp,kind,source,relative)
                VALUES(?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(uri) DO UPDATE SET stamp=excluded.stamp,kind=excluded.kind,
                    relative=excluded.relative,is_current=1""",
                            (uri, name, str(path), area, before.st_size, sha, stamp, kind, source,
                             relative or name))
            if self.on_registered:
                self.on_registered(self, self.node(uri), prior)
            self.emit("VFS_SYNC", {"uri": uri, "area": area, "kind": kind,
                                   "superseded": old[0] if old else None})
        return self.node(uri)

    def node(self, uri: str) -> dict:
        with self.lock:
            row = self.db.execute("SELECT * FROM nodes WHERE uri=?", (canonical(uri),)).fetchone()
        if not row:
            raise Fault("指针未登记或不属于本案件")
        return dict(row)

    def bind_inputs(self, artifact, secondary):
        """Pin all additional sources of a derived artifact in the same publishing transaction."""
        with self.transaction():
            if not self.node(artifact)["source"]:
                raise Fault("只有派生件可以关联附加输入")
            self.db.execute("DELETE FROM derived_inputs WHERE artifact=?", (artifact,))
            for role, ref in secondary:
                self.resolve(ref["uri"])
                if self.node(ref["uri"])["stamp"] != ref["stamp"]:
                    raise Fault("派生件的附加来源已改变")
                self.db.execute("INSERT INTO derived_inputs VALUES(?,?,?,?,?)",
                                (artifact, ref["uri"], ref["stamp"], ref["sha256"], role))

    def resolve(self, uri: str) -> Path:
        return self._resolve(uri, set())

    def _resolve(self, uri, ancestors):
        row = self.node(uri)
        result = Path(row["path"])
        seen = set(ancestors)
        while True:
            path = Path(row["path"])
            if (row["uri"] in seen or not row["is_current"] or path.resolve() != path or path.is_symlink()
                    or not path.is_file() or fingerprint(path.lstat()) != row["stamp"]):
                raise Fault("检材已变化或不可用，请重新导入")
            if not row["source"]:
                return result
            seen.add(row["uri"])
            if stamp := self.get("proof_stamp", row["uri"]):
                proof = path.with_name(path.name+".provenance.json")
                if proof.is_symlink() or not proof.is_file() or fingerprint(proof.lstat()) != stamp:
                    raise Fault("派生件溯源单已变化或不可用")
            with self.lock:
                inputs = self.db.execute("SELECT uri,stamp,sha256 FROM derived_inputs WHERE artifact=?",
                                         (row["uri"],)).fetchall()
            for link in inputs:
                secondary = self.node(link["uri"])
                if secondary["stamp"] != link["stamp"] or secondary["sha256"] != link["sha256"]:
                    raise Fault("派生件的附加来源与原记录不符")
                self._resolve(link["uri"], seen)
            row = self.node(row["source"])

    def resolve_rpc(self, uri):
        path = self.resolve(uri)
        row = self.node(uri)
        data = {k: row[k] for k in ("uri", "kind", "size", "sha256", "stamp", "source", "area", "name")}
        data["badges"] = self.get("analysis", row["uri"], {}).get("badges", [])
        data["relative"] = row["relative"][-300:]
        return result("本地只读指针", data, path)

    def nodes(self, cursor=0, filter="", area=None, kinds=None):
        selected = kinds or []
        restrict = "AND kind IN (" + ",".join("?" for _ in selected) + ") " if selected else ""
        sql = ("SELECT uri,name,size,area,kind,sha256,source,relative FROM nodes "
               "WHERE is_current=1 AND (instr(lower(relative),lower(?))>0 OR instr(lower(kind),lower(?))>0) "
               "AND (? IS NULL OR area=?) " + restrict +
               "ORDER BY rowid LIMIT 51 OFFSET ?")
        with self.lock:
            rows = self.db.execute(sql, (filter, filter, area, area, *selected, cursor)).fetchall()
        def expose(row):
            badges = self.get("analysis", row["uri"], {}).get("badges", [])
            return dict(dict(row), relative=row["relative"][-300:], badges=badges)
        return result("只读检材索引", page((expose(row) for row in rows), cursor))

    def derive(self, uri: str, filename: str, write, kind: str | None, *, metadata=None,
               namespace=None, relative=None) -> dict:
        """Stream to a new private file, attribute it to the source and publish atomically."""
        if (not filename or Path(filename).name != filename or filename in {".", ".."}
                or "\\" in filename or ":" in filename or len(filename.encode()) > 180):
            raise Fault("派生件名称无效")
        raw = self.node(uri)
        self.resolve(uri)
        folder = private_dir(self.derived / raw["uri"].split("/")[3])
        if relative is not None:
            member = PurePosixPath(relative)
            if (not member.parts or member.is_absolute() or ".." in member.parts or str(member) != relative
                    or "\\" in relative or ":" in relative or len(relative) > 1024
                    or any(ord(c) < 32 for c in relative)):
                raise Fault("派生成员路径无效")
        if namespace is not None:
            if len(namespace) != 32 or not all(c in "0123456789abcdef" for c in namespace):
                raise Fault("无效的派生目录标识")
            folder = private_dir(folder/namespace)
        path = folder / filename
        proof = folder / (filename + ".provenance.json")
        with staged_file(path, write) as tmp:
            original = fingerprint(tmp.lstat())
            if kind is None:
                from .native.headers import examine
                kind = examine(tmp, suffix=PurePosixPath(relative or filename).suffix)[0].kind
            sha = digest(tmp)
            record = encode({"source": raw["uri"], "path": raw["path"], "source_sha256": raw["sha256"],
                             "sha256": sha, "file": filename, "details": metadata or {}})
            with self.transaction():
                self.resolve(uri)
                if path.is_symlink() or proof.is_symlink() or folder.resolve() != folder:
                    raise Fault("同名派生件冲突，拒绝覆盖")
                if path.exists() or proof.exists():
                    stamp, proof_stamp = self._reuse(raw["uri"], path, proof, sha, record)
                else:
                    with staged_file(proof, lambda f: f.write(record)) as sidecar:
                        stamp = self._publish_new(tmp, path, original)
                        proof_stamp = self._publish_new(sidecar, proof)
                item = self.register(path, kind=kind, source=raw["uri"], sha=sha,
                                     relative=relative, expected_stamp=stamp)
                self.put("proof_stamp", item["uri"], proof_stamp)
                self.resolve(item["uri"])
                self.resolve(uri)
                return item

    def _reuse(self, source, path, proof, sha, record):
        """Reopen only a previously registered and still identical artifact/proof pair."""
        previous = self.db.execute(
            "SELECT uri,stamp FROM nodes WHERE source=? AND path=? AND sha256=?",
            (source, str(path), sha)).fetchone()
        if (not previous or not path.is_file() or not proof.is_file()
                or path.stat().st_nlink != 1 or fingerprint(path.lstat()) != previous["stamp"]
                or proof.stat().st_nlink != 1 or proof.stat().st_size != len(record)):
            raise Fault("派生件或溯源单冲突，拒绝覆盖")
        proof_stamp = fingerprint(proof.lstat())
        if (self.get("proof_stamp", previous["uri"], proof_stamp) != proof_stamp
                or digest(proof) != hashlib.sha256(record).hexdigest() or digest(path) != sha):
            raise Fault("派生件或溯源单校验不一致")
        return previous["stamp"], proof_stamp
