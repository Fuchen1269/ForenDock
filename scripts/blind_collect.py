"""Process only a public inventory and read-only probes, without access to answer keys."""
from __future__ import annotations

import argparse
import json
import os
import platform
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"services/daemon"), str(ROOT)]

from scripts.blind_format import load, require, save, serialized, sha
from forendock.analyzers import VERSION
from forendock.engine import ACTIVE
from forendock.field_proof import descend
from forendock.protocol import BUDGET, Fault, SPEC, encode
from forendock.service import Service
from forendock.workspace import digest, fingerprint

READ = {"mobile.messages", "mobile.history", "mobile.inventory", "mobile.trace",
        "analysis.coverage", "analysis.search", "analysis.timeline"}
META = {"corpus", "version", "split", "platform", "app_build", "device", "root_alias", "producer"}
LOCATION = ("run_id", "source_uri", "obs_id", "locator", "uri", "record_status", "target_id", "version_tag")


def validate(plan):
    require(set(plan) == {"sample", "files", "probes"}, "公开清单只允许样本信息、文件摘要和查询")
    meta = plan["sample"]
    require(set(meta) == META and all(isinstance(v, str) and v.strip() for v in meta.values()), "样本信息缺失")
    require(meta["split"] in {"synthetic", "holdout", "historical"}, "无效的样本分组")
    require(isinstance(plan["files"], dict) and plan["files"], "缺少输入摘要")
    require(isinstance(plan["probes"], list) and plan["probes"], "缺少查询")
    ids = set()
    for probe in plan["probes"]:
        require(set(probe) == {"id", "method", "params", "path"} and probe["method"] in READ,
                "只允许取证只读查询")
        require(isinstance(probe["params"], dict) and "cursor" not in probe["params"], "游标由采集器维护")
        name, path = probe["id"], probe["path"]
        require(isinstance(name, str) and name and name not in ids, "问题编号为空或重复")
        ids.add(name)
        require(isinstance(path, list) and 0 < len(path) <= 64 and all(
            type(k) in (str, int) and (type(k) is str or k >= 0) for k in path), "字段路径无效")


def inventory(root, expected):
    stamps = {}
    for folder, dirs, files in os.walk(root, onerror=raise_error):
        base = Path(folder)
        for name in dirs + files:
            require(not (base/name).is_symlink(), "测评目录不能包含符号链接")
        for name in files:
            path = base/name
            key = path.relative_to(root).as_posix()
            require(key in expected and path.is_file(), f"输入清单外的文件或特殊项 {key}")
            stamps[key] = fingerprint(path.lstat())
            require(digest(path) == expected[key] and stamps[key] == fingerprint(path.lstat()),
                    f"文件指纹或摘要变化 {key}")
    require(stamps.keys() == expected.keys(), "缺少指定的检材")
    return stamps


def raise_error(error):
    raise error


def pages(svc, method, params, *, stats=None):
    cursor, version, parts, index = 0, None, [], None
    while cursor is not None:
        data = svc.call(method, dict(params, cursor=cursor))["data"]
        if stats is not None:
            size = len(encode(data))
            require(size<=BUDGET,"分页数据超过控制帧限制")
            stats["pages"] = stats.get("pages",0)+1
            stats["max_data_bytes"] = max(stats.get("max_data_bytes",0),size)
            stats["pieces"] = stats.get("pieces",0)+len(data["items"])
        require(not data.get("incomplete_index"), "查询时索引尚未稳定")
        if version is None:
            version = data.get("state_version")
        require(data.get("state_version") == version, "查询时数据版本改变")
        for row in data["items"]:
            if isinstance(row,dict) and set(row) == {"row_index", "part", "last", "json"}:
                if not parts:
                    index = row["row_index"]
                require(row["row_index"] == index and row["part"] == len(parts), "分页片段不连续")
                parts.append(row["json"])
                if not row["last"]:
                    continue
                row = json.loads("".join(parts))
                parts.clear()
            require(not parts, "记录未拼接完整")
            if not isinstance(row,dict) or row.get("section") != "metadata" or not data.get("paged_metadata"):
                yield row
        following = data["next"]
        require(following is None or following > cursor, "游标未推进")
        cursor = following
    require(not parts, "末条记录不完整")


def probe_fields(svc, probe):
    result = dict(probe=probe, candidates=[], missing_fields=[], rows=0)
    try:
        for row in pages(svc, probe["method"], probe["params"]):
            result["rows"] += 1
            origin = {k: row[k] for k in LOCATION if k in row}
            origin.update(ordinal=result["rows"], row_sha256=sha(serialized(row)))
            try:
                value = descend(row, probe["path"])
            except Fault as exc:
                result["missing_fields"].append(dict(origin=origin, reason=str(exc)))
            else:
                result["candidates"].append(dict(origin=origin, value=value))
    except Fault as exc:
        result["error"] = str(exc)
    return result


def collect(public, source, destination):
    plan, public_hash = load(public)
    validate(plan)
    source = Path(source).absolute()
    require(source.is_dir() and source.resolve() == source, "显式指定无链接的检材目录")
    for path in (public, destination):
        require(not Path(path).resolve().is_relative_to(source), "清单和回执必须放在检材目录外")
    with tempfile.TemporaryDirectory() as temp:
        svc = Service(Path(temp).resolve()/"case")
        try:
            root = svc.ws.import_root(source)
            stamps = inventory(root, plan["files"])
            job = svc.engine.submit(root, wait=True)["data"]
            while job["state"] in ACTIVE:
                time.sleep(0.1)
                job = svc.engine.get(job["id"])["data"]
            observed = {r[0]: r[1] for r in svc.ws.db.execute(
                "SELECT relative,sha256 FROM nodes WHERE area='raw_evidence' AND is_current=1")}
            receipt = dict(format=1, public_sha256=public_hash, public=plan, job=job,
                           analyzer=VERSION, protocol=SPEC["version"], sqlite=sqlite3.sqlite_version,
                           runtime=[sys.version.split()[0], platform.system(), platform.release(), platform.machine()],
                           registered=observed, coverage=list(pages(svc, "analysis.coverage", {})),
                           issues=list(pages(svc, "mobile.inventory", {"scope": "issues"})),
                           outcomes=[probe_fields(svc, p) for p in plan["probes"]])
            require(stamps == inventory(root, plan["files"]), "采集期间原件变化")
            require(load(public)[1] == public_hash, "采集期间清单变化")
            return save(destination, receipt)
        finally:
            svc.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("public", "input", "receipt"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    print(collect(args.public, args.input, args.receipt))
