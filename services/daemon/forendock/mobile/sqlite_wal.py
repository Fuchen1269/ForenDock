"""Inspect static SQLite groups. Only the private snapshot is ever written."""
from __future__ import annotations

import hashlib
import shutil
import sqlite3
import struct
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from ..native import sqlite_accel
from ..protocol import Fault, encode
from ..workspace import fingerprint, reader
from .history import History
from .wal_index import Commits, Frames
from .recovery import LiveRows, annotate
from .pages import ENCODINGS, leaf_candidates, page_schema, residuals


_FRAME_FAILURES = (None, "salt_reused_unverified", "checksum_mismatch", "invalid_header")


def wal_checksum(data, big_endian, s0=0, s1=0, *, backend=None):
    """WAL checksums use pairs of native-order words, stored big-endian on disk."""
    if len(data) % 8:
        raise ValueError("WAL checksum requires whole pairs of 32-bit words")
    result = sqlite_accel.wal_checksum(data, big_endian, s0, s1, backend=backend)
    if result is not None:
        return result
    return _python_checksum(data, big_endian, s0, s1)


def _python_checksum(data, big_endian, s0, s1):
    for x, y in struct.iter_unpack(">II" if big_endian else "<II", data):
        s0 = (s0 + x + s1) & 0xffffffff
        s1 = (s1 + y + s0) & 0xffffffff
    return s0, s1


def _python_frame(frame, big, salt1, salt2, checksum):
    number, after, a, b, x, y = struct.unpack_from(">6I", frame)
    if (a, b) != (salt1, salt2):
        return number, after, checksum, "salt_reused_unverified"
    checksum = _python_checksum(frame[:8], big, *checksum)
    checksum = _python_checksum(frame[24:], big, *checksum)
    failure = None
    if checksum != (x, y):
        failure = "checksum_mismatch"
    elif not 1 <= number <= 0xfffffffe:
        failure = "invalid_header"
    return number, after, checksum, failure


def _width(n):
    return 512 <= n <= 65536 and not n & (n - 1)


def _header(db):
    if db is None:
        return None, 0
    size = db.seek(0, 2)
    db.seek(0)
    head = db.read(100)
    width = int.from_bytes(head[16:18], "big")
    width = 65536 if width == 1 else width
    if (len(head) < 100 or not head.startswith(b"SQLite format 3\0")
            or not _width(width) or size % width or width - head[20] < 480):
        raise Fault("SQLite 主库页头或长度无效")
    return width, size


def _wal(stream, db_width, db_bytes, check, *, backend=None):
    """Keep the first failure sticky. A commit promotes its entire pending frame group."""
    info = {"frames": [], "commits": [], "page_size": db_width,
            "verified_commit": False, "wal_status": "empty_wal", "partial": False}
    if stream is None:
        return info
    size = stream.seek(0, 2)
    stream.seek(0)
    header = stream.read(32)
    if not header:
        return info
    if len(header) < 32:
        return dict(info, wal_status="invalid_header", partial=True)
    magic, version, width, sequence, salt1, salt2, c0, c1 = struct.unpack(">8I", header)
    if magic not in (0x377f0682, 0x377f0683) or version != 3007000 or not _width(width):
        return dict(info, wal_status="invalid_header", partial=True)

    big = magic == 0x377f0683
    checksum = wal_checksum(header[:24], big, backend=backend)
    info.update(page_size=width, big_endian=big, checkpoint_sequence=sequence, salt1=salt1, salt2=salt2)
    failure = None
    if db_width is None:
        failure = "orphan_wal"
    elif db_width != width:
        failure = "page_size_mismatch"
    elif checksum != (c0, c1):
        failure = "checksum_mismatch"

    commits = Commits()
    frames = Frames(commits, width)
    info.update(commits=commits, frames=frames)
    pages = db_bytes // width
    highest = 0
    stride = 24 + width
    native = sqlite_accel.enabled(backend)
    while (offset := stream.tell()) < size:
        check()
        count = min(sqlite_accel.BATCH_FRAMES, (size - offset) // stride) if native else 1
        block = stream.read(count * stride if count else size - offset)
        full, tail = divmod(len(block), stride)
        batch = None
        if native and not failure and full and not tail:
            batch = sqlite_accel.wal_scan_batch(block, width, big, salt1, salt2, *checksum,
                                                backend=backend)
            # No index updates precede a successful call. On a bridge failure,
            # replay this same buffer in Python from the incoming checksum.
            if batch is None:
                native = False
        for i in range(full):
            if batch is not None:
                meta = batch[i]
                number, after = meta.pgno, meta.db_size_after
                failure = failure or _FRAME_FAILURES[meta.status]
                checksum = meta.s0, meta.s1
            elif failure:
                number, after = struct.unpack_from(">II", block, i * stride)
            else:
                if i:
                    check()
                frame = memoryview(block)[i*stride:(i+1)*stride]
                number, after, checksum, failure = _python_frame(frame, big, salt1, salt2, checksum)
            frames.add(number, after)
            if failure:
                continue
            highest = max(highest, number)
            if after:
                # A forged page number/commit length may never expand a sparse copy.
                # Check growth by counting actual pages, never by iterating to 'after'.
                if (after * width > db_bytes + len(frames)*width or highest > after
                        or after > pages and frames.added_pages(pages) != after - pages):
                    failure = "invalid_header"
                    continue
                commits.add(len(frames), after)
                pages, highest = after, 0
        if tail or not block:
            failure = failure or "partial_tail_truncated"
            info["tail_bytes"] = tail
            break
    info.update(verified_commit=bool(commits),
                wal_status=failure or ("verified" if frames else "empty_wal"),
                partial=bool(failure or commits.last < len(frames)),
                unverified_frames=len(frames)-commits.last)
    return info


def _digest(stream, check):
    stream.seek(0)
    sha = hashlib.sha256()
    while block := stream.read(1024**2):
        check()
        sha.update(block)
    stream.seek(0)
    return sha.hexdigest()


@contextmanager
def _input(path, expected, check):
    if path is None:
        if expected is not None:
            raise Fault("缺少已登记的 SQLite 文件")
        yield None, None
        return
    path = Path(path).absolute()
    # tempfile on macOS returns the system /var or /tmp alias. Resolve only
    # that fixed prefix, never an evidence-provided symlink.
    if sys.platform == "darwin" and path.parts[1:2] in (("var",), ("tmp",)):
        path = Path("/private", *path.parts[1:])
    if path.parent.resolve() != path.parent:
        raise Fault("SQLite 路径不能经过符号链接")
    with reader(path) as stream:
        sha = _digest(stream, check)
        if expected is not None and sha != expected:
            raise Fault("SQLite 文件与登记摘要不符")
        yield stream, sha
        if _digest(stream, check) != sha:
            raise Fault("SQLite 读取期间摘要已变化")


@contextmanager
def _inputs(db_path, wal_path, expected=(None, None), check=lambda: None, *, backend=None):
    if db_path is not None and not Path(db_path).exists() and not Path(db_path).is_symlink():
        db_path = None
    if wal_path is not None and not Path(wal_path).exists() and not Path(wal_path).is_symlink():
        wal_path = None
    with _input(db_path, expected[0], check) as (db, db_sha), _input(wal_path, expected[1], check) as (wal, wal_sha):
        width, size = _header(db)
        info = _wal(wal, width, size, check, backend=backend)
        info.update(db_sha256=db_sha, wal_sha256=wal_sha)
        yield db, wal, info, size


def inspect_wal(db_path, wal_path, *, backend=None):
    """Return seekable frame and commit metadata. An absent main DB cannot verify a WAL."""
    with _inputs(db_path, wal_path, backend=backend) as (_, _, info, _):
        return info


class _Snapshot(sqlite3.Connection):
    """Bound each query and each reader step without charging downstream parsing to SQLite."""
    def renew(self, *_):
        self.until = time.monotonic() + 3

    def expired(self):
        return int(time.monotonic() >= self.until)


@contextmanager
def _connection(path,check=lambda:None):
    before = fingerprint(path.lstat())
    db = sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True, timeout=1,
                         cached_statements=0, isolation_level=None, factory=_Snapshot)
    try:
        db.check = check
        db.snapshot_path = path
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        for name, limit in (("LENGTH", 4*1024**2), ("SQL_LENGTH", 100000),
                            ("EXPR_DEPTH", 64), ("ATTACHED", 0), ("WORKER_THREADS", 0)):
            db.setlimit(getattr(sqlite3, "SQLITE_LIMIT_" + name), limit)
        db.renew()
        db.set_trace_callback(db.renew)
        db.set_progress_handler(db.expired, 1000)
        yield db
        if fingerprint(path.lstat()) != before:
            raise Fault("SQLite 快照读取期间发生变化")
    finally:
        db.close()


def _page(stream, offset, width):
    stream.seek(offset)
    page = stream.read(width)
    if len(page) != width:
        raise Fault("SQLite 页不完整")
    return page


class _Group:
    """One sequential working copy. Close all SQLite handles before advancing it."""

    def __init__(self, db, wal, info, size, path, check, *, backend=None):
        self.db, self.wal, self.info, self.size = db, wal, info, size
        self.path, self.check = path, check
        self.backend = backend
        self.index = 0
        self.schema = {}
        if db is None:
            return
        largest = info["commits"].largest*info["page_size"] if info["commits"] else size
        free = shutil.disk_usage(path.parent).free
        if max(size,largest)>free:
            raise Fault(f"临时快照需要 {max(size,largest)} 字节，剩余 {free} 字节")
        db.seek(0)
        with path.open("xb") as out:
            while block := db.read(1024**2):
                check()
                if block.count(0)==len(block):
                    out.seek(len(block),1)
                else:
                    out.write(block)
            out.truncate(size)
        try:
            with _connection(path) as conn:
                self.schema = page_schema(conn, info)
        except sqlite3.Error:
            info["schema_partial"] = True

    def advance(self, index):
        commits = self.info["commits"]
        if self.db is None or type(index) is not int or not self.index <= index <= len(commits):
            raise Fault("缺少主库或请求的 WAL 提交未通过校验")
        if self.index == index:
            return
        width = self.info["page_size"]
        with self.path.open("r+b") as out:
            for commit in commits.between(self.index, index):
                for frame in self.info["frames"].between(commit["first_frame"]-1, commit["commit_frame"]):
                    self.check()
                    out.seek((frame["page"] - 1) * width)
                    out.write(_page(self.wal, frame["offset"], width))
                out.truncate(commit["db_size_after_commit"] * width)
                self.index += 1

    def connection(self):
        return _connection(self.path,self.check)

    def commit_location(self, index):
        """The verified closing frame locates the snapshot, not an individual cell."""
        if not 1 <= index <= len(self.info["commits"]):
            raise Fault("未找到已验证的 WAL 提交")
        commit = self.info["commits"][index-1]
        frame = self.info["frames"][commit["commit_frame"]-1]
        offset = frame["offset"]
        return dict(first_frame=commit["first_frame"], commit_frame=commit["commit_frame"],
                    commit_page=frame["page"], offset=offset,
                    commit_byte_range=[offset, offset+self.info["page_size"]])

    def _baseline(self):
        return self.baseline(self.db, self.wal, self.info, self.size, self.check)

    @staticmethod
    def baseline(db, wal, info, size, check):
        # A checkpoint can have placed later versions in the base file. A page
        # matching any WAL version is reliable only from its first overwrite.
        width = info["page_size"]
        safe = 0
        for frame in info["frames"]:
            if not frame["verified_commit"]:
                break
            check()
            offset = (frame["page"] - 1) * width
            if (offset < size and frame["commit_index"] > safe
                    and _page(db, offset, width) == _page(wal, frame["offset"], width)):
                safe = max(safe, info["frames"].initial(frame["page"]))
        return safe

    def replay(self, max_commits=None, max_rows_per_table=None, *, checkpoint=None):
        if max_commits is None:
            max_commits = len(self.info["commits"])
        if type(max_commits) is not int or max_commits < 0:
            raise Fault("WAL 回放次数超出范围")
        if self.db is None:
            return dict(self.info, events=[], snapshots=[], partial=True)
        history = History(max_rows_per_table,check=self.check,location=self.commit_location)
        first = self._baseline()
        count = len(self.info["commits"])
        windows = history.windows
        resume = checkpoint.restore(history,self,first,count) if checkpoint else first
        for start in range(resume, min(max_commits, count)+1, 16):
            begin = len(history._events)
            stop = min(start+15, max_commits, count)
            incomplete = []
            for index in range(start,stop+1):
                self.check()
                self.advance(index)
                with self.connection() as conn:
                    snap = history.capture(conn, index)
                if snap["partial"]:
                    incomplete.append(index)
            windows.append(dict(start=start, end=stop, compared_from=max(first,start-1),
                                events=len(history._events)-begin, incomplete=incomplete))
            if checkpoint:
                checkpoint.save(history,first,count)
        comparison = history.finish(final=count <= max_commits and not self.info["partial"])
        partial = self.info["partial"] or comparison["partial"] or first > 0 or count > max_commits
        return {**self.info, **comparison, "partial": partial, "first_comparable_commit": first,
                "replayed_commits": self.index, "commit_limit_reached": count > max_commits,
                "windows": windows.small(), "unreplayed": max(0,count-self.index)}


@contextmanager
def sqlite_group(db_path, wal_path=None, *, expected=(None, None), check=lambda: None, backend=None):
    """Share validation, the original streams and one isolated snapshot across operators."""
    with _inputs(db_path, wal_path, expected, check, backend=backend) as inputs, tempfile.TemporaryDirectory() as tmp:
        yield _Group(*inputs, Path(tmp).resolve() / "snapshot.sqlite", check, backend=backend)


@contextmanager
def materialize_wal_snapshot(db_path, wal_path, commit_index=None, *, backend=None):
    """Zero denotes the base. With no index use the last fully verified commit."""
    with sqlite_group(db_path, wal_path, backend=backend) as group:
        group.advance(len(group.info["commits"]) if commit_index is None else commit_index)
        with _connection(group.path) as db:
            yield db


def replay_wal_history(db_path, wal_path=None, *, max_commits=None, max_rows_per_table=None, backend=None):
    with sqlite_group(db_path, wal_path, backend=backend) as group:
        return group.replay(max_commits, max_rows_per_table)


def _unverified(wal, info, max_pages, max_rows, check, region="wal_frame_unverified", *, db=None, backend=None):
    rows = []
    remaining = 8 * 1024**2
    encoding, reserved = "utf-8", 0
    if db is not None and info["wal_status"] != "page_size_mismatch":
        head = _page(db, 0, 100)
        encoding = ENCODINGS.get(int.from_bytes(head[56:60], "big"), "utf-8")
        reserved = head[20]
    frames = info["frames"]
    start = frames.commits.last if frames else 0
    for frame in frames[start:start+max_pages]:
        if not frame["page"]:
            continue
        check()
        page = _page(wal, frame["offset"], info["page_size"])
        for cell in leaf_candidates(page, frame["page"], frame["offset"], "wal_frame", encoding,
                                    reserved=reserved, backend=backend):
            remaining -= len(encode(cell))
            if remaining < 0:
                return rows, True
            rows.append(dict(cell, frame=frame["frame"], region=region, verified_commit=False,
                             confidence="wal_unverified_candidate"))
            if len(rows) >= max_rows:
                return rows, True
    return rows, len(frames)-start > max_pages


def wal_records(stream, check=lambda: None, *, backend=None):
    """Legacy standalone WAL page view; without a main DB even valid cells are candidates."""
    info = _wal(stream, None, 0, check, backend=backend)
    if info["wal_status"] == "invalid_header":
        raise Fault("WAL 文件头无效")
    rows, partial = _unverified(stream, info, 2048, 100, check, "wal_frame", backend=backend)
    return annotate({"frames": len(info["frames"]), "verified_commit": False, "wal_status": info["wal_status"],
                     "partial": partial or info["partial"], "candidates": rows}, LiveRows(None))


def scan_group(group, history, max_pages=2048, max_rows=200, *, backend=None):
    """Physical offsets always refer to the input named by region, never a replay copy."""
    if (type(max_pages) is not int or type(max_rows) is not int
            or not 1 <= max_pages <= 2048 or not 1 <= max_rows <= 5000):
        raise Fault("SQLite 残留扫描预算无效")
    if backend is None:
        backend = group.backend
    if group.db is not None:
        group.db.seek(0)
        summary = residuals(group.db, group.size, max_pages=max_pages, max_rows=max_rows,
                            schema=group.schema, check=group.check, backend=backend)
    else:
        summary = {"page_size": history["page_size"], "pages": 0, "free_pages": 0,
                   "inspected": 0, "partial": True, "candidates": []}
    unverified, partial = _unverified(group.wal, history, max_pages, max_rows, group.check,
                                      db=group.db, backend=backend)
    events = history["events"]
    rows = list(events.preview(max_rows) if hasattr(events,"preview") else events)
    total = len(events)+len(unverified)+len(summary["candidates"])
    # Prioritize missing/edited versions; inserts alone can fill a whole result page.
    priority = {"deleted_in_later_commit": 0, "updated": 1, "inserted": 3}
    rows.extend(unverified)
    rows.extend(summary["candidates"])
    rows.sort(key=lambda r: priority.get(r.get("event"), 4 if r["confidence"] == "fragment_only" else 2))
    summary.update(wal_status=history["wal_status"], verified_commit=history["verified_commit"],
                   candidates=rows[:max_rows],
                   partial=partial or summary["partial"] or history["partial"] or total > min(max_rows,len(rows)))
    summary.update(candidate_limit=max_rows, enumerated=total, returned=len(summary["candidates"]),
                   skipped=total-len(summary["candidates"]), total_known=not summary["partial"])
    if group.db is None or group.info["partial"]:
        return annotate(summary, LiveRows(None), group.check)
    group.advance(len(group.info["commits"]))
    with group.connection() as db:
        return annotate(summary, LiveRows(db), group.check)


def scan_sqlite_residuals(db_path, wal_path=None, *, max_pages=2048, max_rows=200, backend=None):
    with sqlite_group(db_path, wal_path, backend=backend) as group:
        history = group.replay() if group.info["commits"] else dict(group.info, events=[])
        return scan_group(group, history, max_pages, max_rows)
