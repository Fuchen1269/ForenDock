"""Offline, dependency-free invariants shared by every milestone."""
import ast
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, shell=False, timeout=10,
                          capture_output=True, text=True, check=True).stdout.strip()


def check():
    assert git("branch", "--show-current") == "main", "must be on main"
    assert git("branch", "--format=%(refname:short)") == "main", "unexpected local branches"
    assert not git("ls-files", "-u"), "merge conflicts"
    git("diff", "--check")
    git("diff", "--cached", "--check")
    names = git("-c", "core.quotePath=false", "ls-files", "--cached", "--others",
                "--exclude-standard").splitlines()
    for name in names:
        path = ROOT / name
        if not path.is_file():
            continue
        assert path.stat().st_size < 2_000_000, f"large file {path}"
        if path.suffix in {".py", ".rs", ".ts", ".tsx", ".sh", ".mjs", ".css", ".html", ".m", ".swift"}:
            source = path.read_text()
            assert not source.endswith("\n\n"), f"blank line at EOF in {path}"
            assert all(line.rstrip() == line for line in source.splitlines()), f"trailing spaces in {path}"
        if path.suffix == ".json":
            json.loads(path.read_text())
        if path.suffix != ".py":
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        for call in ast.walk(tree):
            if not isinstance(call, ast.Call):
                continue
            name = ast.unparse(call.func)
            assert name not in {"os.system", "os.popen", "subprocess.getoutput"}, path
            if name in {"subprocess.run", "subprocess.check_call", "subprocess.check_output",
                        "subprocess.Popen"}:
                kw = {k.arg: ast.unparse(k.value) for k in call.keywords}
                assert kw.get("shell") == "False", f"shell=False required at {path}:{call.lineno}"
                if name != "subprocess.Popen":
                    assert "timeout" in kw, f"timeout required at {path}:{call.lineno}"
    print(f"main · {len(names)} files · diff, syntax and subprocess policy OK")


if __name__ == "__main__":
    check()
