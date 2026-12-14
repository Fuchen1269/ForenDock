"""Build the shared Rust host and, when the Apple SDK is present, the native WebKit shell."""
import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "apps/desktop"
NATIVE = DESKTOP / "src-tauri"
TARGET = NATIVE / "target"
PREVIEW = TARGET / "debug" / ("forendock-preview.exe" if os.name == "nt" else "forendock-preview")
WINDOW = TARGET / "debug/forendock-window"


def command(*args, cwd=NATIVE, capture=False):
    env = {**os.environ, "CARGO_TARGET_DIR": str(TARGET), "CARGO_NET_OFFLINE": "true"}
    run = subprocess.run(args, cwd=cwd, check=True, env=env, shell=False, timeout=240,
                         stdout=subprocess.PIPE if capture else None)
    return run.stdout


def build(check=False):
    if check:
        command("cargo", "fmt", "--check")
        command("cargo", "fmt", "--manifest-path", "host/Cargo.toml", "--check")
        meta = json.loads(command("cargo", "metadata", "--manifest-path", "host/Cargo.toml",
                                  "--format-version=1", "--offline", "--no-deps", capture=True))
        assert meta["packages"][0]["name"] == "forendock-desktop"
        conf = json.loads((NATIVE/"host/tauri.conf.json").read_bytes())
        assert (NATIVE/"host"/conf["build"]["frontendDist"]).resolve() == DESKTOP/"dist"
        assert conf["app"]["withGlobalTauri"]
        if shutil.which("cargo-clippy"):
            command("cargo", "clippy", "--offline", "--locked", "--all-targets", "--", "-D", "warnings")
        command("cargo", "test", "--offline", "--locked")
        print("Tauri 2 · host manifest, configuration and Rust format checked (offline)", flush=True)
    command("cargo", "build", "--offline", "--locked")
    if sys.platform == "darwin" and shutil.which("clang"):
        command("clang", "-Werror", "-fobjc-arc", "-framework", "Cocoa", "-framework", "WebKit",
                str(DESKTOP/"macos/window.m"), "-o", str(WINDOW))
        print("macOS · native WebKit window built", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    build(parser.parse_args().check)
