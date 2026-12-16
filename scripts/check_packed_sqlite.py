"""Run with the app's isolated interpreter from Contents/Resources/runtime."""
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile


def sample(root):
    """Keep a merged freeblock in the main DB and capture a multi-batch WAL."""
    source = root/"mobile"
    source.mkdir()
    work = root/"writer.db"
    with closing(sqlite3.connect(work)) as db:
        db.executescript("""
            PRAGMA page_size=512;
            PRAGMA auto_vacuum=NONE;
            PRAGMA secure_delete=OFF;
            CREATE TABLE messages(mid INTEGER PRIMARY KEY, body TEXT);
            INSERT INTO messages VALUES (1,'第一条消息'),(2,'freeblock sample two'),
                                        (3,'freeblock sample three'),(4,'最后一条消息');
            DELETE FROM messages WHERE mid IN (2,3);
            PRAGMA journal_mode=WAL;
            PRAGMA wal_autocheckpoint=0;
        """)
        with db:
            db.executemany("INSERT INTO messages VALUES(?,?)", ((n, "x"*370) for n in range(5, 145)))
        with db:
            db.execute("UPDATE messages SET body='更新消息' WHERE mid=1")
        (source/"chat.sqlite").write_bytes(work.read_bytes())
        (source/"chat.sqlite-wal").write_bytes(work.with_name("writer.db-wal").read_bytes())
    return source


def main():
    runtime = Path.cwd()
    daemon = runtime/"services/daemon"
    sys.path.insert(0, str(daemon))
    from forendock.native import sqlite_accel
    from forendock.service import Service

    library = daemon/"forendock/native/target/libfd_sqlite_kernels.dylib"
    assert library.relative_to(runtime).as_posix() in json.loads((runtime/"runtime.json").read_bytes())
    assert Path(sqlite_accel.__file__).resolve().is_relative_to(daemon)
    assert sqlite_accel.AVAILABLE and Path(sqlite_accel._LIB._name).resolve() == library

    # Count completed C calls only after the loader's self-test. Preserve every
    # result code so normal auto selection and fallback behavior remain intact.
    calls = Counter()
    failures = []

    def observe(result, fn, args):
        calls[fn.__name__] += 1
        if result:
            failures.append((fn.__name__, result))
        return result

    symbols = ("fd_wal_checksum", "fd_wal_scan_batch", "fd_sqlite_probe_freeblock", "fd_sqlite_printable_runs")
    for name in symbols:
        getattr(sqlite_accel._LIB, name).errcheck = observe
    with tempfile.TemporaryDirectory(prefix="fd-packed-sqlite-") as folder:
        root = Path(folder).resolve()
        with closing(Service(root/"case")) as service:
            job = service.engine.submit(sample(root), wait=True)["data"]
            assert (job["state"], job["warnings"]) == ("SUCCEEDED", 0), job
            fact, = service.engine.index.search(kind="sqlite_wal_history")["data"]["items"]
            history = fact["data"]
            assert history["wal_status"] == "verified" and history["commits"] == 2, history
            assert history["frames"] > sqlite_accel.BATCH_FRAMES and calls["fd_wal_scan_batch"] >= 2
    assert not failures and all(calls[name] for name in symbols), (calls, failures)
    print(f"macOS .app · SQLite Rust auto · {history['frames']} frames · {dict(calls)} · all returned 0", flush=True)


if __name__ == "__main__":
    main()
