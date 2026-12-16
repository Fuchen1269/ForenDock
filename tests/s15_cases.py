"""Collect S15 observations through the product. This module does not import the scoring code."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path

from forendock.project_hub import ProjectHub
from forendock.protocol import BUDGET, Fault, encode
from forendock.workspace import digest, fingerprint

NAME = "org.telegram.messenger/files/cache4.db"
GROUPS = {"01-wal": "-wal", "02-wal-cut": "-wal", "03-shm": "-shm",
          "04-journal-marker": "-journal", "05-journal-sqlite": "-journal"}
FORMATS = ("md", "json", "txt", "csv")


def generate(samples):
    """Build equivalent pairs without requiring the audit kit for unittest discovery."""
    for mode, targets in [("WAL", ("01-wal", "02-wal-cut")),
                          ("DELETE", ("03-shm", "04-journal-marker", "05-journal-sqlite", "control"))]:
        with tempfile.TemporaryDirectory() as temp:
            writer = Path(temp) / "writer.db"
            with closing(sqlite3.connect(writer, isolation_level=None)) as db:
                db.execute("PRAGMA journal_mode=" + mode)
                db.execute("PRAGMA wal_autocheckpoint=0")
                db.execute("PRAGMA cache_spill=OFF")
                db.execute("CREATE TABLE messages_v2(mid INTEGER PRIMARY KEY,uid INTEGER,date INTEGER,"
                           "sender_id INTEGER,data BLOB,body TEXT)")
                db.execute("INSERT INTO messages_v2 VALUES(101,101,1700000000,42,NULL,'initial')")
                if mode == "WAL":
                    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                db.execute("BEGIN IMMEDIATE")
                db.execute("UPDATE messages_v2 SET body='updated'")
                if mode == "WAL":
                    db.commit()
                side = Path(str(writer) + ("-wal" if mode == "WAL" else "-journal")).read_bytes()
                assert len(side) > 512
                for group in targets:
                    dest = samples / group / NAME
                    dest.parent.mkdir(parents=True)
                    if group == "control":
                        db.rollback()
                        db.execute("UPDATE messages_v2 SET mid=202,uid=202,body='independent'")
                    shutil.copyfile(writer, dest)
                    if group != "control":
                        payload = {"02-wal-cut": side[:-7], "03-shm": b"placeholder",
                                   "04-journal-marker": b"nonempty"}.get(group, side)
                        Path(str(dest) + GROUPS[group]).write_bytes(payload)


def identity(path):
    return digest(path), fingerprint(path.lstat())


class Trial:
    def __init__(self, root, samples, group):
        self.root, self.samples, self.group = root, samples, group
        self.originals, self.copies, self.jobs = {}, {}, []
        self.old = None
        self.open()

    def open(self):
        self.hub = ProjectHub(self.root / "workspace", watch=False)
        self.service = self.hub.services[self.hub.active]
        self.ws = self.service.ws

    def close(self):
        self.hub.close()

    def rpc(self, method, **params):
        data = self.hub.call(method, params)["data"]
        assert len(encode(data)) <= BUDGET
        return data

    def rows(self, method="mobile.messages", **params):
        cursor, parts, rows = 0, [], []
        while cursor is not None:
            page = self.rpc(method, cursor=cursor, **params)
            for item in page["items"]:
                if "part" in item:
                    assert item["part"] == len(parts)
                    parts.append(item["json"])
                    if item["last"]:
                        rows.append(json.loads("".join(parts)))
                        parts.clear()
                else:
                    assert not parts
                    rows.append(item)
            assert page["next"] is None or page["next"] > cursor
            cursor = page["next"]
        assert not parts
        return rows

    def copy(self, *, control=False, side=False):
        suffix = GROUPS[self.group] if side else ""
        source = self.samples / ("control" if control else self.group) / (NAME + suffix)
        dest = self.root / ("control" if control else "target") / (NAME + suffix)
        dest.parent.mkdir(parents=True, exist_ok=True)
        self.originals[source] = identity(source)
        shutil.copyfile(source, dest)
        self.copies[dest] = identity(dest)
        assert self.copies[dest][0] == self.originals[source][0]
        return dest

    def ingest(self, path):
        job = self.rpc("case.import", path=str(path), wait=True)
        self.jobs.append(dict(path=path.relative_to(self.root).as_posix(), **job))
        assert job["state"] == "SUCCEEDED", job
        return job

    def uri(self, path):
        return self.ws.db.execute("SELECT uri FROM nodes WHERE path=? AND is_current=1", (str(path),)).fetchone()[0]

    def submit(self, qid, uri):
        row, = [r for r in self.rows() if r["source_uri"] == uri]
        self.rpc("questions.import", text=f"{qid} [mobile] 核对记录的正文")
        answer = self.rpc("answer.submit", qid=qid, value=row["body_text"], uri=uri, command="人工逐行核对正文")
        assert answer["accepted"] and answer["mobile_snapshot"]["runs"][uri]
        return answer

    def control(self):
        control = self.copy(control=True)
        self.ingest(self.root / "control")
        self.control_uri = self.uri(control)
        self.submit("Q2", self.control_uri)

    def before(self):
        self.control()
        main = self.copy()
        self.ingest(self.root / "target")
        self.uri_main = self.uri(main)
        assert len(self.ws.nodes()["data"]["items"]) == 2
        self.old = self.submit("Q1", self.uri_main)

    def capture(self, step):
        messages = self.rows()
        questions = {q["qid"]: q for q in self.rows("questions.list")}
        official, exports = [], {}
        for fmt in FORMATS:
            try:
                result = self.hub.call("report.export", {"format": fmt})
            except Fault as exc:
                exports[fmt] = str(exc)
            else:
                exports[fmt] = "PASS"
                official.append(Path(result["artifact_path"]).read_bytes())
        result = self.hub.call("project.export", {"id": self.hub.active})
        with zipfile.ZipFile(result["artifact_path"]) as z:
            for line in z.read("SHA256SUMS").decode().splitlines():
                sha, member = line.split("  ", 1)
                assert hashlib.sha256(z.read(member)).hexdigest() == sha
            status = json.loads(z.read("report_status.json"))
            packed = [n for n in z.namelist() if n == "writeup.md" or n.startswith("answers.")]
            official.extend(z.read(n) for n in packed)
        files = {p.relative_to(self.root).as_posix(): self.ws.node(self.uri(p))["sha256"] for p in self.copies}
        intact = all(identity(p) == v for p, v in (self.copies | self.originals).items())
        intact &= all(files[p.relative_to(self.root).as_posix()] == v[0] for p, v in self.copies.items())
        try:
            schema = self.rpc("sql.schema", uri=self.uri_main)
        except Fault as exc:
            schema = str(exc)
        receipt = dict(group=self.group, step=step, case=self.hub.active, jobs=list(self.jobs),
                       inputs=files, messages=messages, questions=questions, exports=exports,
                       package=status, official_members=packed, schema=schema, inventory=self.rows("mobile.inventory"),
                       runs=self.service.mobile.store.runs(history=True), warnings=self.rows("analysis.search", kind="warning"),
                       state_version=self.service.mobile.store.version())
        md = exports["md"]
        if self.old and "STALE" in md and "Q1" in md:
            md = "BLOCKED"
        values = dict(group=self.group, step=step,
                      current_bodies=[m["body_text"] for m in messages if m["source_uri"] == self.uri_main],
                      old_answer=questions["Q1"]["state"] if self.old else "N/A",
                      strict_md_old=md if self.old else "N/A",
                      old_official_output=any(self.old["value"].encode() in item for item in official)
                      if self.old else any(b"Q1" in item for item in official),
                      control_bodies=[m["body_text"] for m in messages if m["source_uri"] == self.control_uri],
                      control_answer=questions["Q2"]["state"], original_hashes_unchanged=intact)
        return values, receipt


def collect(samples):
    for group in GROUPS:
        for order in ("late", "batch", "side-first"):
            with tempfile.TemporaryDirectory() as temp, closing(Trial(Path(temp).resolve(), samples, group)) as t:
                if order == "late":
                    t.before()
                    yield t.capture("before")
                    t.ingest(t.copy(side=True))
                    yield t.capture(order)
                    t.ingest(t.root / "target")
                    yield t.capture("repeat")
                    t.close()
                    t.open()
                    yield t.capture("reopen")
                else:
                    t.control()
                    side = t.copy(side=True)
                    if order == "side-first":
                        t.ingest(side)
                    main = t.copy()
                    t.ingest(t.root / "target" if order == "batch" else main)
                    t.uri_main = t.uri(main)
                    yield t.capture(order)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("samples", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    with (args.output / "actual.jsonl").open("xb") as rows, (args.output / "receipts.jsonl").open("xb") as receipts:
        for i, (values, receipt) in enumerate(collect(args.samples), 1):
            receipts.write(encode(receipt) + b"\n")
            rows.write(encode(dict(values, evidence_ref=f"receipts.jsonl#L{i}")) + b"\n")
