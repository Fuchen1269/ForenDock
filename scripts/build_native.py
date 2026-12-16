"""Build the shared Rust host and, when the Apple SDK is present, the native WebKit shell."""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "apps/desktop"
NATIVE = DESKTOP / "src-tauri"
TARGET = NATIVE / "target"
PREVIEW = TARGET / "debug" / ("forendock-preview.exe" if os.name == "nt" else "forendock-preview")
WINDOW = TARGET / "debug/forendock-window"
CRC = ROOT / "services/daemon/forendock/native/crc64.rs"
SQLITE_KERNELS = CRC.with_name("sqlite_kernels.rs")
MEDIA = CRC.parent / "target/forendock-media"
CARD = TARGET / "debug/media-card"


def command(*args, cwd=NATIVE, capture=False):
    env = {**os.environ, "CARGO_TARGET_DIR": str(TARGET), "CARGO_NET_OFFLINE": "true"}
    run = subprocess.run(args, cwd=cwd, check=True, env=env, shell=False, timeout=240,
                         stdout=subprocess.PIPE if capture else None)
    return run.stdout


def build_media(check=False):
    if sys.platform != "darwin" or not shutil.which("swiftc"):
        return
    paths = [(DESKTOP/"macos/media.swift", MEDIA, ("-parse-as-library",))]
    if check:
        paths.append((ROOT/"scripts/media_card.swift", CARD, ()))
    for source, target, options in paths:
        if target.parent.is_symlink():
            raise ValueError("媒体构建目录不能是符号链接")
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            built = Path(tmp)/target.name
            command("swiftc", "-O", "-warnings-as-errors", *options,
                    "-module-name", target.stem.replace("-", "_"),
                    "-file-prefix-map", f"{ROOT}=.", "-module-cache-path", str(TARGET/"swift-modules"),
                    str(source), "-o", str(built))
            if target.is_symlink() or not target.is_file() or built.read_bytes() != target.read_bytes():
                os.replace(built, target)
    print("macOS · offline media helper built", flush=True)


def build_kernel(source, check=False):
    """Build one std-only daemon library independently of Cargo and the desktop host."""
    destination = source.parent / "target"
    if destination.is_symlink():
        raise ValueError("原生构建目录不能是符号链接")
    destination.mkdir(exist_ok=True)
    crate = "fd_" + source.stem
    lib = {"win32": f"{crate}.dll", "darwin": f"lib{crate}.dylib"}.get(sys.platform, f"lib{crate}.so")
    args = ("rustc", "--edition=2024", "--crate-name", crate, "-Dwarnings", "-O", str(source))
    with tempfile.TemporaryDirectory(dir=destination) as tmp:
        if check:
            command("rustfmt", "--edition", "2024", "--check", str(source))
            test = Path(tmp) / (source.stem + ("_tests.exe" if os.name == "nt" else "_tests"))
            command(*args, "--test", "-o", str(test))
            command(str(test))
        # Darwin otherwise embeds the random staging directory in LC_ID_DYLIB.
        link = ("-C", f"link-arg=-Wl,-install_name,@rpath/{lib}") if sys.platform == "darwin" else ()
        command(*args, "--crate-type", "cdylib", *link, "--out-dir", tmp)
        built, target = Path(tmp)/lib, destination/lib
        if check and sys.platform == "darwin":
            names = command("otool", "-D", built, capture=True).decode().splitlines()
            assert names[1:] == [f"@rpath/{lib}"], f"{crate} runtime identifier must be stable"
        if target.is_symlink() or not target.is_file() or built.read_bytes() != target.read_bytes():
            os.replace(built, target)


def build(check=False):
    for source in (CRC, SQLITE_KERNELS):
        build_kernel(source, check)
    if check:
        command("cargo", "fmt", "--check")
        command("cargo", "fmt", "--manifest-path", "host/Cargo.toml", "--check")
        meta = json.loads(command("cargo", "metadata", "--manifest-path", "host/Cargo.toml",
                                  "--format-version=1", "--offline", "--no-deps", capture=True))
        assert meta["packages"][0]["name"] == "forendock-desktop"
        conf = json.loads((NATIVE/"host/tauri.conf.json").read_bytes())
        assert (NATIVE/"host"/conf["build"]["frontendDist"]).resolve() == DESKTOP/"dist"
        assert conf["app"]["withGlobalTauri"]
        icons = {Path(name).suffix: (NATIVE/"host"/name).read_bytes() for name in conf["bundle"]["icon"]}
        png = icons[".png"]
        assert png.startswith(b"\x89PNG\r\n\x1a\n") and png[16:26] == bytes.fromhex("00000100000001000806")
        assert icons[".ico"][:6] == bytes.fromhex("000001000100") and icons[".ico"][22:] == png
        assert icons[".icns"].startswith(b"icns") and png in icons[".icns"]
        if shutil.which("cargo-clippy"):
            command("cargo", "clippy", "--offline", "--locked", "--all-targets", "--", "-D", "warnings")
        command("cargo", "test", "--offline", "--locked")
        print("Tauri 2 · host manifest, configuration and Rust format checked (offline)", flush=True)
    command("cargo", "build", "--offline", "--locked")
    if sys.platform == "darwin" and shutil.which("clang"):
        command("clang", "-Werror", "-fobjc-arc", "-framework", "Cocoa", "-framework", "WebKit",
                str(DESKTOP/"macos/window.m"), "-o", str(WINDOW))
        print("macOS · native WebKit window built", flush=True)
        build_media(check)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    build(parser.parse_args().check)
