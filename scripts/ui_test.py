"""Run the built UI in an isolated workspace with an existing local Chromium and Playwright."""
import argparse
import json
import os
import shutil
import sqlite3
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
    large_id = 9_007_199_254_740_993
    body = "归档记录 🧭\n" * 400 + "末尾校验 017"
    with closing(sqlite3.connect(phone)) as db, db:
        db.execute("CREATE TABLE messages_v2(mid INTEGER PRIMARY KEY, uid INTEGER, body TEXT)")
        db.executemany("INSERT INTO messages_v2 VALUES(?,?,?)", [(17, 12, "海棠原文"), (large_id, 12, body)])
    doc = dict(id="user:12", type="personal_chat",
               messages=[dict(id=17, text="牡丹异文"), dict(id=large_id, text=body)])
    report.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf8")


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
