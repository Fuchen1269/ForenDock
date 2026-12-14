"""Validate the published local bundle independently from the TypeScript builder."""
import hashlib
import json
import re
import subprocess
from pathlib import Path

from build_native import DESKTOP, ROOT


def check_bundle(desktop: Path = DESKTOP):
    dist = desktop / "dist"
    if dist.is_symlink() or not dist.is_dir():
        raise ValueError("前端目录无效")
    manifest = dist/"manifest.json"
    if not manifest.is_file() or manifest.is_symlink():
        raise ValueError("缺少前端构建清单")
    hashes = json.loads(manifest.read_bytes())
    inputs = dist/"inputs.json"
    if not inputs.is_file() or inputs.is_symlink():
        raise ValueError("缺少构建输入清单")
    sources = [desktop/"tsconfig.json", desktop/"build.mjs", *(desktop/"src").glob("*.ts"),
               *(file for file in (desktop/"static").iterdir() if not file.name.startswith("."))]
    actual = {f.relative_to(desktop).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest() for f in sources}
    if actual != json.loads(inputs.read_bytes()):
        raise ValueError("前端源码与构建结果版本不同，请去掉 --no-build 后重试")
    expected = {file.name for file in (desktop/"static").iterdir() if not file.name.startswith(".")}
    expected.update(file.with_suffix(".js").name for file in (desktop/"src").glob("*.ts"))
    if (set(hashes) != expected or "main.js" not in expected or "index.html" not in expected
            or {file.name for file in dist.iterdir() if not file.name.startswith(".")} != expected | {manifest.name, inputs.name}):
        raise ValueError("前端产物和源码清单不一致")
    for name, sha in hashes.items():
        path = dist / name
        if path.is_symlink() or not path.is_file() or not path.stat().st_size:
            raise ValueError(f"前端资源不可用 · {name}")
        if hashlib.sha256(path.read_bytes()).hexdigest() != sha:
            raise ValueError(f"前端资源校验失败 · {name}")
        if name.endswith((".html", ".css")):
            for ref in re.findall(r"""(?:\b(?:src|href)=|url\()["']?([^"'\s)]+)""", path.read_text()):
                if ref.removeprefix("./") not in expected:
                    raise ValueError(f"无效的本地引用 · {name}")
    return len(expected)


if __name__ == "__main__":
    count = check_bundle()
    files = [*DESKTOP.glob("*.mjs"), *(ROOT/"scripts").glob("*.mjs"), *(DESKTOP/"dist").glob("*.js")]
    for source in files:
        subprocess.run(["node", "--check", source], check=True, timeout=10, shell=False)
    print(f"Desktop · {count} SHA-256 checks, local references and JS syntax OK", flush=True)
