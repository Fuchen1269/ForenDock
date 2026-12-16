"""Independent scorer. Uses only JSON files and separately recorded SHA-256 commitments."""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.blind_format import load, require, save, serialized


def compare(label, result):
    values = {serialized(c["value"]) for c in result["candidates"]}
    if label == {"unknown": True} and label.get("unknown") is True:
        return "unknown"
    if result.get("error"):
        return "query_failed"
    if label == {"absent": True} and label.get("absent") is True:
        if values:
            return "false_positive"
        return "missing_field" if result["missing_fields"] else "absent_match"
    require(set(label) == {"value"}, "每个问题都必须单列真值、确认不存在或未知")
    if not values:
        return "missing_field" if result["missing_fields"] else "missing"
    correct = serialized(label["value"]) in values
    if len(values) > 1:
        return "conflict_with_truth" if correct else "conflict_without_truth"
    return "correct" if correct else "incorrect"


def score(receipt, receipt_sha256, truth, truth_sha256):
    data, observed = load(receipt)
    key, reference = load(truth)
    require(observed == receipt_sha256 and reference == truth_sha256, "回执或独立真值摘要不匹配")
    require(data["format"] == 1 and key["public_sha256"] == data["public_sha256"], "不同版本的清单不能比较")
    plan = data["public"]
    sample = plan["sample"]
    require([o["probe"] for o in data["outcomes"]] == plan["probes"], "查询顺序或内容不一致")
    ids = [p["id"] for p in plan["probes"]]
    require(len(set(ids)) == len(ids) and set(ids) == key["labels"].keys(), "真值和问题编号必须逐项一致")
    require(key["reviewer"].strip(), "缺少独立标注人或小组编号")
    blockers = []
    if sample["split"] == "synthetic":
        blockers.append("合成样本")
    if key["reviewer"] == sample["producer"]:
        blockers.append("标注和样本生成未分离")
    if sample["app_build"].lower() in ("unknown", "n/a", "未知") or not data["analyzer"]:
        blockers.append("缺少构建版本")
    if data["registered"] != plan["files"] or data["job"]["state"] != "SUCCEEDED":
        blockers.append("登记不完整或任务未成功")
    gaps = Counter(row["state"] for row in data["coverage"])
    complete = not (gaps.keys() - {"PARSED"}) and not data["issues"] and data["registered"] == plan["files"]
    details = []
    for name, result in zip(ids, data["outcomes"], strict=True):
        state = compare(key["labels"][name], result)
        if state == "absent_match" and not complete:
            state = "absence_unverified"
        details.append(dict(id=name, state=state, expected=key["labels"][name], rows=result["rows"],
                            missing_fields=result["missing_fields"], error=result.get("error"),
                            candidates=result["candidates"]))
    counts = Counter(d["state"] for d in details)
    known = len(ids) - counts["unknown"]
    if not known:
        blockers.append("缺少可核对真值")
    return dict(sample=sample, reviewer=key["reviewer"], truth_sha256=reference, receipt_sha256=observed,
                public_sha256=data["public_sha256"], analyzer=data["analyzer"], runtime=data["runtime"],
                files=plan["files"], coverage=gaps, issues=data["issues"], counts=counts, known=known,
                missed=sum(counts[k] for k in ("missing", "missing_field", "incorrect", "conflict_without_truth")),
                spurious=sum(counts[k] for k in ("false_positive", "incorrect", "conflict_with_truth",
                                                  "conflict_without_truth")),
                correct=counts["correct"] + counts["absent_match"], details=details,
                blocking_reasons=blockers, ranking_eligible=False,
                review="未满足独立验收条件" if blockers else "须独立核对样本授权、构建与保留集来源")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("receipt", "receipt-sha256", "truth", "truth-sha256", "report"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    print(save(args.report, score(args.receipt, args.receipt_sha256, args.truth, args.truth_sha256)))
