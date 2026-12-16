"""Assemble a local, self-contained UI and daemon for this machine's existing Python runtime."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile

from build_native import DESKTOP, MEDIA, NATIVE, PREVIEW, ROOT, WINDOW, build, command
from bundle_session import check_runtime
from check_dist import check_bundle
from forendock.agents import local_skills
from forendock.engine import demo_catalog
from forendock.workspace import digest, private_dir
from scripts.gen_fixtures import generate

OUT = DESKTOP/"out"
APP = OUT/"ForenDock.app"
IDENTIFIER = "local.forendock.desktop"


def copy(source, target):
    if not source.is_file() or source.resolve() != source:
        raise ValueError(f"无效的构建输入 {source.name}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    target.chmod(0o755 if os.access(source, os.X_OK) else 0o644)


def resources(runtime):
    source = ROOT/"services/daemon/forendock"
    files = [ROOT/"packages/protocol/contract.json",
             *(ROOT/"scripts"/name for name in
               ("desktop_server.py", "desktop_process.py", "bundle_session.py", "fdock.py")),
             *(file for path in (source, source/"analyzers", source/"mobile", source/"native", source/"disk", source/"audiovisual") for file in path.glob("*.py")),
             source/"native/target/libfd_crc64.dylib",
             source/"native/target/libfd_sqlite_kernels.dylib",
             *(path for _, path, _ in local_skills())]
    if MEDIA.is_file():
        copy_ready = not MEDIA.is_symlink() and os.access(MEDIA,os.X_OK)
        if not copy_ready:
            raise ValueError("本地识别程序不完整")
        files.append(MEDIA)
    dist = DESKTOP/"dist"
    files += [dist/name for name in json.loads((dist/"manifest.json").read_bytes())]
    files += [dist/"manifest.json", dist/"inputs.json"]
    for file in files:
        copy(file, runtime/file.relative_to(ROOT))
    # Build the synthetic input from code. Never copy a user's local fixture directory.
    fixtures = runtime/"tests/fixtures"
    generate(fixtures)
    demo_catalog(fixtures/"sample")
    assets = {file.relative_to(runtime).as_posix(): digest(file) for file in sorted(runtime.rglob("*"))
              if file.is_file()}
    (runtime/"runtime.json").write_text(json.dumps(assets, sort_keys=True)+"\n")
    check_runtime(runtime)


def make_app(target):
    contents = target/"Contents"
    plist = {
        "CFBundleExecutable": "ForenDock", "CFBundleIdentifier": IDENTIFIER,
        "CFBundleDisplayName": "证枢 ForenDock", "CFBundleName": "ForenDock",
        "CFBundlePackageType": "APPL", "CFBundleIconFile": "icon.icns",
        "CFBundleShortVersionString": "2.0.0", "CFBundleVersion": "2",
        "NSHighResolutionCapable": True, "NSPrincipalClass": "NSApplication",
        "FDInterpreter": str(Path(sys.executable).resolve()), "FDWorkspace": str(ROOT/"workspace"),
        "FDLocalBuild": True,
    }
    copy(WINDOW, contents/"MacOS/ForenDock")
    copy(PREVIEW, contents/"MacOS/forendock-preview")
    copy(NATIVE/"host/icons/icon.icns", contents/"Resources/icon.icns")
    resources(contents/"Resources/runtime")
    (contents/"Info.plist").write_bytes(plistlib.dumps(plist))
    # Ad-hoc signing is local to the staged product. No certificate, timestamp server or installer.
    command("/usr/bin/codesign", "--force", "--sign", "-", "--timestamp=none", target, cwd=ROOT)
    command("/usr/bin/codesign", "--verify", "--strict", target, cwd=ROOT)


def publish_build(staged):
    if APP.is_symlink():
        raise ValueError("应用输出路径不能是符号链接")
    old = staged.parent/"previous.app"
    if APP.exists():
        info = APP/"Contents/Info.plist"
        if not info.is_file() or info.resolve() != info:
            raise ValueError("输出位置已有其他文件")
        plist = plistlib.loads(info.read_bytes())
        if not plist.get("FDLocalBuild") or plist.get("CFBundleIdentifier") != IDENTIFIER:
            raise ValueError("保留已有的其他程序，请核对输出目录")
        # Only replace an intact product generated here. Never erase untracked user additions.
        command("/usr/bin/codesign", "--verify", "--strict", APP, cwd=ROOT)
        if all(digest(staged/name) == digest(APP/name) for name in
               ("Contents/Info.plist", "Contents/Resources/runtime/runtime.json",
                "Contents/Resources/icon.icns", "Contents/MacOS/ForenDock", "Contents/MacOS/forendock-preview")):
            return
        APP.rename(old)
    try:
        staged.rename(APP)
    except BaseException:
        if old.exists():
            old.rename(APP)
        raise


def check_demo_index(db, case, catalog):
    """Check facts from the actual packaged daemon and one complete derivation chain."""
    def facts(name, kind):
        return [json.loads(row[0])["data"] for row in db.execute(
            """SELECT e.body FROM entities e JOIN nodes n USING(uri)
               WHERE n.is_current=1 AND n.name=? AND e.kind=? ORDER BY e.rowid""", (name, kind))]

    raw = dict(db.execute("SELECT relative,sha256 FROM nodes WHERE area='raw_evidence' AND is_current=1"))
    assert raw == catalog, "演示检材与包内清单不符"
    assert db.execute("SELECT COUNT(DISTINCT track) FROM entities").fetchone()[0] == 7
    assert db.execute("SELECT COUNT(*) FROM docs WHERE topic='question'").fetchone()[0] == 8
    assert not db.execute("SELECT 1 FROM entities WHERE kind='warning'").fetchone()
    assert [r["event_id"] for r in facts("System.evtx", "windows_event")] == [6005, 6006]
    assert any(r["rid"] == 1001 for r in facts("SAM", "sam_rid"))
    can, = facts("trace.blf", "can_summary")
    assert (can["frames"], can["window_frames"], can["trigger"]) == (13, 11, "6.123456789")
    assert len(facts("trace.blf", "edr")) == 11
    sound, = facts("bands.wav", "audio")
    assert (sound["channels"], sound["sample_rate"], sound["duration"]) == (2, 8000, 4)
    assert not db.execute("""SELECT 1 FROM nodes n JOIN nodes s ON s.uri=n.source
                             WHERE s.name='sealed.zip'""").fetchone()
    volume, = facts("campus.raw", "filesystem")
    assert volume["format"] == "FAT16"
    report, = [f for f in facts("campus.raw", "disk_entry") if f["path"].endswith(".csv")]
    name, path, parent, sha = db.execute(
        "SELECT name,path,source,sha256 FROM nodes WHERE area='derived' AND uri=?",
        (report["derived"],)).fetchone()
    file = Path(path)
    assert file.resolve() == file and file.is_relative_to(case/"derived")
    proof = json.loads(file.with_name(name+".provenance.json").read_bytes())
    assert proof["source"] == parent and proof["source_sha256"] == raw["computer/volumes/campus.raw"]
    assert digest(file) == sha == proof["sha256"] == report["sha256"]
    assert proof["details"]["member"] == report["path"] and len(proof["details"]["extents"]) == 2
    guest, = [json.loads(r[0]) for r in db.execute(
        "SELECT body FROM disk_rows WHERE section='entries' AND state='FILE' AND path=?",(report["path"],))]
    assert guest["sha256"] == sha and guest["extents"] == 2
    ledger, = facts(name, "ledger")
    assert (ledger["included"], ledger["net"]) == (24, "30.00")


def smoke_test(app):
    runtime = app/"Contents/Resources/runtime"
    assets = json.loads((runtime/"runtime.json").read_bytes())
    for name, expected in assets.items():
        if not name.startswith("tests/"):
            assert digest(ROOT/name) == expected, f"程序包资源与仓库构建不一致 {name}"
    print(f"macOS .app · {len(assets)} resources, repository inputs and local manifest OK", flush=True)
    with tempfile.TemporaryDirectory(prefix="fd-packed-") as root:
        workspace = Path(root).resolve()/"临时 演示"
        env = {"PATH": "/usr/bin:/bin", "HOME": str(workspace.parent), "LANG": "en_US.UTF-8",
               "FDOCK_WORKSPACE": str(workspace)}
        interpreter = plistlib.loads((app/"Contents/Info.plist").read_bytes())["FDInterpreter"]
        subprocess.run([interpreter, "-I", "-B", ROOT/"scripts/check_packed_sqlite.py"],
                       cwd=runtime, env=env, stdin=subprocess.DEVNULL, timeout=60, shell=False, check=True)
        proc = subprocess.run([app/"Contents/MacOS/ForenDock", "--self-test"], cwd=root,
                              env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              timeout=90, shell=False, check=True)
        assert b"seven tracks OK" in proc.stdout and b"WAV spectrum" in proc.stdout and b"http://" not in proc.stdout
        assert b"media clip" in proc.stdout and b"mobile EX-14" in proc.stdout and b"logical image" in proc.stdout
        assert not list(workspace.rglob(".control.json")), "packaged process left a descriptor"
        registry = json.loads((workspace/"projects.json").read_bytes())
        case = workspace/"projects"/registry["active"]
        db = sqlite3.connect((case/"case.db").as_uri()+"?mode=ro&immutable=1", uri=True)
        try:
            check_demo_index(db, case, demo_catalog(runtime/"tests/fixtures/sample"))
        finally:
            db.close()
        print("macOS .app · isolated WebKit, seven tracks, 8 questions, FAT proofs, logical image, "
              "Hive/EVTX, BLF, media clip, WAV and shutdown OK", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-build", action="store_true", help="复用本地已验证的构建")
    parser.add_argument("--test", action="store_true", help="用临时工作区运行本机窗口联调")
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("本地 .app 打包仅适用于 macOS，其他平台请使用 scripts/start_dev.sh")
    if not args.no_build:
        command("npm", "run", "build", cwd=DESKTOP)
        build()
    check_bundle()
    private_dir(OUT)
    with tempfile.TemporaryDirectory(dir=OUT, prefix=".pack-") as folder:
        staged = Path(folder)/APP.name
        make_app(staged)
        if args.test:
            smoke_test(staged)
        publish_build(staged)
    print(f"本机桌面程序 · {APP}", flush=True)


if __name__ == "__main__":
    main()
