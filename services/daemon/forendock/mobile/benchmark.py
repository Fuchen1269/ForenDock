"""Score frozen, independently labelled scalar fields. A and B alone determine U."""
from __future__ import annotations

import math

from ..protocol import Fault, encode

_STATES = ("unique_correct", "missing", "unique_wrong", "conflict_with_truth", "conflict_without_truth",
           "extra_keys")
_SOURCES = ("native_decode", "wal_history", "report_deep_read", "other")
_GAPS = ("parsed", "partial", "rejected", "unknown", "not_provided")


def _scalar(value):
    # JSON encodings distinguish false, 0, "0", null and an absent candidate.
    if type(value) not in (str, int, bool, type(None)) and not (type(value) is float and math.isfinite(value)):
        raise Fault("五路评分只接受有限标量，请将多值真值展开为单独字段")
    return encode(value)


def _candidates(value):
    values = value if isinstance(value, (list, tuple, set, frozenset)) else [value]
    return {_scalar(candidate): candidate for candidate in values}


def _state(expected, candidates):
    if expected is None:
        return "extra_keys" if candidates else "missing"
    if not candidates:
        return "missing"
    if len(candidates) == 1:
        return "unique_correct" if expected in candidates else "unique_wrong"
    return "conflict_with_truth" if expected in candidates else "conflict_without_truth"


def _compare(details, baseline, label):
    changes = dict(added_correct=0, resolved_conflicts=0, regressions=0)
    sources = dict.fromkeys(_SOURCES, 0)
    for item in details:
        states = item["states"]
        before, after = states[baseline], states["F"]
        if before == "unique_correct" and after != "unique_correct":
            change = "regressions"
        elif before != "unique_correct" and after == "unique_correct":
            if before == "conflict_with_truth":
                change = "resolved_conflicts"
            else:
                change = "added_correct"
                source = item["source"]
                sources[source if source in _SOURCES else "other"] += 1
        else:
            continue
        item[label] = change
        changes[change] += 1
    net = changes["added_correct"] + changes["resolved_conflicts"] - changes["regressions"]
    return dict(changes, added_by_source=sources, net_delta=net)


def _ratio(count, total):
    return count / total if total else None


def _counts(counts, names):
    if (not isinstance(counts, dict) or counts.keys() - set(names)
            or any(type(n) is not int or n < 0 for n in counts.values())):
        raise Fault("评测计数须使用已定义的分类和非负整数")
    return {name: counts.get(name, 0) for name in names}


def _recovery(counts):
    values = _counts(counts, ("correct_full_rows", "claimed_full_rows", "recoverable_rows", "known_deleted_rows"))
    correct, claimed, recoverable, deleted = values.values()
    if correct > claimed or correct > recoverable or recoverable > deleted:
        raise Fault("正确完整行数、宣称完整行数、独立标注可恢复行数或已知删除行数不一致")
    return dict(values, full_row_precision=_ratio(correct, claimed), full_row_recall=_ratio(correct, recoverable),
                recoverable_ratio=_ratio(recoverable, deleted))


def evaluate_five_way(truth, tool_a, tool_b, native_n, fused_f, *, provenance=None, disputed_keys=(),
                      recovery=None, gap_counts=None):
    """Keys represent scoped field paths. Values are scalar labels or collections of tool candidates.

    Each recovery count refers to complete rows, except known_deleted_rows which includes all known
    deletions. Gap counts may describe one population or be grouped by record type.
    """
    tools = {"A": tool_a, "B": tool_b, "N": native_n, "F": fused_f}
    provenance = {} if provenance is None else provenance
    if any(not isinstance(doc, dict) or not all(isinstance(k, str) for k in doc)
           for doc in (truth, *tools.values(), provenance)):
        raise Fault("五路评测需要按字段键索引的字典")
    if (not isinstance(disputed_keys, (list, tuple, set, frozenset))
            or not all(isinstance(k, str) for k in disputed_keys)):
        raise Fault("争议字段须提供键列表")
    disputed = set(disputed_keys)
    keys = set(truth).union(*tools.values()) - disputed
    labelled = len(truth.keys() - disputed)
    scores = {name: dict.fromkeys(_STATES, 0) for name in ("A", "B", "U", "N", "F")}
    overlap = dict(common_correct=0, n_only_correct=0, f_only_correct=0)
    details = []
    for key in sorted(keys):
        expected = _scalar(truth[key]) if key in truth else None
        values = {name: _candidates(data.get(key, ())) for name, data in tools.items()}
        values["U"] = values["A"] | values["B"]
        states = {name: _state(expected, values[name]) for name in scores}
        for name, state in states.items():
            if expected is not None or state == "extra_keys":
                scores[name][state] += 1
        item = dict(key=key, states=states, source=provenance.get(key, "other"),
                    candidates={name: [group[v] for v in sorted(group)] for name, group in values.items()})
        if key in truth:
            item["truth"] = truth[key]
        n, f = states["N"] == "unique_correct", states["F"] == "unique_correct"
        if n or f:
            common = "common_correct" if n and f else ("n_only_correct" if n else "f_only_correct")
            item["native_vs_fused"] = common
            overlap[common] += 1
        details.append(item)
    for score in scores.values():
        score["unique_accuracy"] = _ratio(score["unique_correct"], labelled)

    best = max(("A", "B"), key=lambda name: scores[name]["unique_correct"])
    union = _compare(details, "U", "vs_union")
    gaps = {} if gap_counts is None else gap_counts
    if isinstance(gaps, dict) and gaps and all(isinstance(v, dict) for v in gaps.values()):
        gaps = {kind: _counts(counts, _GAPS) for kind, counts in gaps.items()}
    else:
        gaps = _counts(gaps, _GAPS)
    return dict(truth_count=labelled, disputed_count=len(disputed), scores=scores, vs_union=union, best_tool=best,
                vs_best=_compare(details, best, "vs_best"), native_vs_fused=overlap,
                needs_fix=bool(union["regressions"] or overlap["n_only_correct"]),
                recovery=_recovery({} if recovery is None else recovery), gap_counts=gaps, details=details)


def ex14_dataset():
    """Synthetic EX-14 inputs, including two different messages with the same text."""
    truth = {f"message/{i}/body": f"内容 {i}" for i in range(1, 15)}
    truth["message/6/body"] = truth["message/5/body"]

    def answers(correct, wrong):
        rows = {f"message/{i}/body": truth[f"message/{i}/body"] for i in correct}
        rows.update({f"message/{i}/body": value for i, value in wrong.items()})
        rows["message/15/body"] = "未标注"
        return rows

    return dict(truth=truth,
                tool_a=answers(range(1, 9), {9: "误读", 10: "误读", 11: "甲"}),
                tool_b=answers([1, 2, 3, 4, 5, 9], {7: "误读", 8: "误读", 10: "误读", 11: "乙"}),
                native_n=answers([1, 2, 3, 4, 5, 6, 7, 8, 12], {}),
                fused_f=answers([1, 2, 3, 4, 5, 7, 8, 10, 12], {9: ["误读", truth["message/9/body"]], 11: "甲"}),
                provenance={"message/10/body": "report_deep_read", "message/12/body": "wal_history"})
