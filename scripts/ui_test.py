"""Run the built UI in an isolated workspace with an existing local Chromium and Playwright."""
import argparse
import hashlib
import plistlib
import zipfile
import json
import os
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
from contextlib import ExitStack, closing
from pathlib import Path

from build_native import ROOT, WINDOW

sys.path[:0] = [str(ROOT / "services/daemon"), str(ROOT)]
from start_dev import ready, start


def mobile_pair(root):
    """Two isolated Telegram sources, one disputed message and one split, 64-bit-ID record."""
    phone = root / "device1/android/data/user/0/org.telegram.messenger/account12/chat.db"
    report = root / "device1/primary/desktop/telegram/account12/result.json"
    for path in (phone, report):
        path.parent.mkdir(parents=True)
    agreement = dict(kind="agreement", project="施工", amount=696, unit="cents", currency="CNY")
    transfer = dict(agreement, kind="payment", amount=348, direction="out", tx_id="T1", channel="bank",
                    account="007", status="posted", source_kind="statement")
    (root/"settlement.dat").write_text(json.dumps({"records":[agreement, transfer, dict(transfer)]}))
    from tests.test_sheet_stream import header, package, row, sheet, text
    xml = sheet(header()+row(2,text("B2","1007")+'<c r="C2" t="s"><v>1</v></c>'))
    strings = "<sst><si><t>卷一</t></si><si><t>凭单续页甲</t></si></sst>".encode()
    (root/"凭单.xlsx").write_bytes(package([("明细",xml)],strings))
    (root/"report.html").write_text(
        '<table><tr><th>chat_id</th><th>msg_id</th><th>body</th></tr>'
        '<tr><td>文档</td><td>1008</td><td>课间&amp;补录</td></tr></table>',encoding="utf-8")
    bcp = root/"extra.bin"
    bcp.write_text("0001\t071\t核对表格\n")
    entry = dict(path=bcp.name, sha256=hashlib.sha256(bcp.read_bytes()).hexdigest(),
                 format="bcp", encoding="utf-8", columns=["chat_id", "msg_id", "body_text"])
    handoff = dict(schema="ForenDock proposed tool handoff v1", product=dict(name="测试导出", build="样例 1"),
                   handoff_id="合成交接 1", upstream=dict(root_id="fixture", review_record="确认测试设备"),
                   scope=dict(device_alias="D", user_space="primary", account_alias="A", app_id="com.tencent.mm"),
                   mapping=dict(adapter_id="generic", version="1"), export=dict(relative_manifest=[entry]))
    (root/"reports.handoff").write_text(json.dumps(handoff))
    large_id = 9_007_199_254_740_993
    body = "归档记录 🧭\n" * 400 + "末尾校验 017"
    with closing(sqlite3.connect(phone)) as db, db:
        db.execute("CREATE TABLE messages_v2(mid INTEGER PRIMARY KEY, uid INTEGER, body TEXT, data BLOB)")
        wire = "对象正文".encode()
        data = struct.pack("<IIIIIII", 0x7600b9d3, 0, 0, 19, 0x59511722, 12, 0) + struct.pack("<i", 1740000000)
        data += bytes([len(wire)]) + wire + bytes(3)
        db.executemany("INSERT INTO messages_v2 VALUES(?,?,?,?)",
                       [(17, 12, "海棠原文", None), (large_id, 12, body, None), (19, 12, "仅原列可见", data)])
    doc = dict(id="user:12", type="personal_chat",
               messages=[dict(id=17, text="牡丹异文", proof="前\0后"), dict(id=large_id, text=body)])
    report.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf8")
    room = root/"device1/android/data/user/0/com.mattermost.rn/team.sqlite"
    room.parent.mkdir()
    with closing(sqlite3.connect(room)) as db,db:
        db.executescript("""CREATE TABLE ChannelMember(ChannelId,UserId);
            INSERT INTO ChannelMember VALUES('会话甲','003');
            CREATE TABLE User(Id,Name); INSERT INTO User VALUES('002','同名'),('003','同名');
            CREATE TABLE Post(Id,ChannelId,UserId,Message);
            INSERT INTO Post VALUES('P9','会话甲','002','公开课讨论');""")
    wide = root/"device1/long-name.sqlite"
    with closing(sqlite3.connect(wide)) as db,db:
        name = "普通表"+"案"*1550
        fields = ",".join(f"f{n}" for n in range(300))
        db.execute(f'CREATE TABLE "{name}" (id INTEGER PRIMARY KEY,{fields},"末列")')
        db.execute(f'INSERT INTO "{name}" (id,f0,"末列") VALUES (1,?,?)',("量"*1_400_000+"大字段复核","宽表最后一格"))
        db.execute("CREATE TABLE 索引证据(备注 TEXT, id INTEGER PRIMARY KEY,载荷 BLOB) WITHOUT ROWID")
        db.execute("INSERT INTO 索引证据 VALUES('首行',2,zeroblob(4200000))")
        db.execute("INSERT INTO 索引证据 VALUES('末行',3,x'ffa0')")
    source = root/"device1/quarter.sqlite"
    with tempfile.TemporaryDirectory() as tmp:
        writer = Path(tmp)/"entry.sqlite"
        with closing(sqlite3.connect(writer)) as db:
            db.executescript("""CREATE TABLE quarter(id INTEGER PRIMARY KEY, memo TEXT);
              PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0;
              INSERT INTO quarter VALUES(1,'四月初稿');
              UPDATE quarter SET memo='四月定稿';""")
            source.write_bytes(writer.read_bytes())
            source.with_suffix(".sqlite-wal").write_bytes(writer.with_suffix(".sqlite-wal").read_bytes())
    domain, relative = "HomeDomain", "Library/Preferences/course.plist"
    fid = hashlib.sha1(f"{domain}-{relative}".encode(), usedforsecurity=False).hexdigest()
    with closing(sqlite3.connect(":memory:")) as manifest, manifest:
        manifest.execute("CREATE TABLE Files(fileID,domain,relativePath,flags)")
        manifest.execute("INSERT INTO Files VALUES(?,?,?,1)", (fid, domain, relative))
        with zipfile.ZipFile(root/"lessons.zip", "w") as archive:
            archive.writestr("Manifest.db", manifest.serialize())
            archive.writestr(fid[:2]+"/"+fid, plistlib.dumps({"course": 5}, fmt=plistlib.FMT_BINARY))


def resolve_browser():
    modules = [ROOT/"apps/desktop/node_modules/playwright-core", ROOT/"node_modules/playwright-core"]
    cache = Path(os.getenv("npm_config_cache", Path.home()/".npm"))
    modules.extend(sorted((cache/"_npx").glob("*/node_modules/playwright-core"), reverse=True))
    lib = os.getenv("FDOCK_PLAYWRIGHT") or next((str(p) for p in modules if (p/"package.json").is_file()), None)
    paths = []
    for base in (Path.home()/"Library/Caches", Path.home()/".cache"):
        for candidate in sorted((base/"ms-playwright").glob("chromium_headless_shell-*"), reverse=True):
            paths.extend(candidate.glob("*/chrome-headless-shell"))
            paths.extend(candidate.glob("*/headless_shell"))
    paths.append(Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    exe = os.getenv("FDOCK_CHROMIUM") or next((str(p) for p in paths if p.is_file()), shutil.which("chromium"))
    return lib, exe


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--optional", action="store_true")
    parser.add_argument("--shots", action="store_true")
    parser.add_argument("--survey", action="store_true")
    parser.add_argument("--rebuild", action="store_true", help="Exercise the default offline startup build")
    parser.add_argument("--webkit", action="store_true", help="Run the native macOS window without taking focus")
    parser.add_argument("--icons", action="store_true", help="Recompile the project SVG into native resources")
    args = parser.parse_args()
    lib, browser = resolve_browser()
    if args.icons:
        if not lib or not browser:
            raise ValueError("需要本机已有的 Playwright 和 Chromium")
        subprocess.run(["node", "scripts/build_icons.mjs"], cwd=ROOT, shell=False, timeout=30, check=True,
                       env={**os.environ, "FDOCK_PLAYWRIGHT": lib, "FDOCK_CHROMIUM": browser})
        return 0
    if args.webkit and (sys.platform != "darwin" or not (WINDOW.is_file() or args.rebuild)):
        print("No local macOS WebKit build. Native window test not run.")
        return 0 if args.optional else 1
    if not args.webkit and (not lib or not browser):
        print("No local Chromium/Playwright. UI browser smoke test not run.")
        return 0 if args.optional else 1
    with tempfile.TemporaryDirectory(prefix="fd-ui-") as root, ExitStack() as stack:
        env = {**os.environ, "FDOCK_PLAYWRIGHT": lib or "", "FDOCK_CHROMIUM": browser or "", "FDOCK_WORKSPACE": root,
               "FDOCK_SHOTS": str(int(args.shots)), "FDOCK_SURVEY": str(int(args.survey))}
        evidence = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="fd-view-"))).resolve()
        env["FDOCK_SAMPLE_DIR"] = str(evidence)
        for i in range(205):
            (evidence / f"sample-{i:03d}.txt").write_text(str(i))
        (evidence / "zz-search-test.txt").write_text("SYNTH-START\n"+"x"*65536+"\nSYNTH-LINE-3\n")
        args_dev = [ROOT/"scripts/start_dev.sh", "--no-open", "--workspace", root]
        if not args.rebuild:
            args_dev.append("--no-build")
        proc = start(stack, args_dev, stdout=True, cwd=ROOT, env=env)
        line = ready(proc, b"http://127.0.0.1:", 300 if args.rebuild else 25)
        # Imported separately after the first 206 files, outside the initial VFS page.
        extra = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="fd-tools-"))).resolve()
        env["FDOCK_EXTRA_DIR"] = str(extra)
        for name in ("disk.raw", "trace.pcapng"):
            shutil.copyfile(ROOT/"tests/fixtures/sample"/name, extra/("later-"+name))
        if not args.webkit and not args.survey:
            mobile = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="fd-mobile-"))).resolve()
            mobile_pair(mobile)
            env["FDOCK_MOBILE_DIR"] = str(mobile)
        ui = [WINDOW, "--self-test"] if args.webkit else ["node", "scripts/ui_test.mjs"]
        outcome = subprocess.run(ui, env=env, timeout=65 if args.webkit else 145, cwd=ROOT,
                                 shell=False, input=(line+"\n").encode())
        proc.terminate()
        proc.wait(timeout=30)
        assert not (Path(root)/".control.json").exists(), "stale daemon descriptor"
        return outcome.returncode


if __name__ == "__main__":
    sys.exit(main())
