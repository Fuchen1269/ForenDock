"""Stream a single case index snapshot, without reading loose report files into the package."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import tempfile
import zipfile

from .protocol import Fault, encode, result
from .workspace import key, now, private_dir


class Member:
    def __init__(self, stream):
        self.stream = stream
        self.sha256 = hashlib.sha256()

    def write(self, data):
        self.sha256.update(data)
        return self.stream.write(data)


class CasePackage:
    def __init__(self, archive):
        self.archive = archive
        self.checksums = {}

    @contextmanager
    def member(self, name):
        with self.archive.open(name, "w", force_zip64=True) as stream:
            writer = Member(stream)
            yield writer
            self.checksums[name] = writer.sha256.hexdigest()

    def add(self, name, data):
        with self.member(name) as target:
            target.write(data)

    def snapshot(self, service, record):
        """Each reader uses the same case lock. The caller owns the lock until the final member."""
        ws = service.ws
        self.add("project.json", encode(record))
        with self.member("audit.jsonl") as audit:
            ws.audit_snapshot(audit)
        for topic in ("clue", "review", "question", "answer", "human", "calculation"):
            with self.member(topic + ".json") as stream:
                stream.write(b"[")
                for i, (body,) in enumerate(ws.db.execute("SELECT body FROM docs WHERE topic=? ORDER BY seq", (topic,))):
                    if i:
                        stream.write(b",")
                    stream.write(body.encode())
                stream.write(b"]")
        with self.member("evidence.jsonl") as index:
            for node in ws.db.execute("SELECT uri,name,size,kind,sha256,source,is_current FROM nodes ORDER BY rowid"):
                index.write(encode(dict(node)) + b"\n")
        with self.member("case_manifest.json") as manifest:
            service.engine.index.write_manifest(ws.db, manifest)

        # Preserve review history even when the originals have gone offline. A package
        # carrying unverified versions must not carry ready-to-submit answers as well.
        status = {"generated": now(), "reports": False}
        hints = ["不含原件、会话授权和外部软件配置"]
        try:
            pairs = service.reports.snapshot(strict=True)
        except (Fault, OSError):
            status["reason"] = "答题关联的证据需要复核，已保留历史，未打包机评答案或解题记录"
            hints.append(status["reason"])
        else:
            if pairs:
                status.update(reports=True, total=len(pairs), pending=sum(a is None for _, a in pairs))
                for fmt in ("md", "json", "txt", "csv"):
                    name, data, notices = service.reports.render(pairs, fmt)
                    self.add(name, data)
                    hints.extend(line for line in notices if line not in hints)
            else:
                status["reason"] = "本案尚无赛题"
        self.add("report_status.json", encode(status))
        sums = "".join(f"{digest}  {name}\n" for name, digest in sorted(self.checksums.items()))
        self.archive.writestr("SHA256SUMS", sums)
        return status, hints


def export_case(root, service, record):
    folder = private_dir(root / "exports")
    path = folder / f"{record['id']}-{key()}.zip"
    with tempfile.NamedTemporaryFile(dir=folder, delete=False) as f:
        tmp = Path(f.name)
        try:
            with service.ws.lock, zipfile.ZipFile(f, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                status, hints = CasePackage(archive).snapshot(service, record)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    return result("案件索引包已导出", {"id": record["id"], **status}, path, hints)
