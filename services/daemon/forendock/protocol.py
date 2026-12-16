"""A small, closed, schema-checked JSON-RPC control plane. No binary endpoints."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
SPEC = json.loads((ROOT / "packages/protocol/contract.json").read_text(encoding="utf8"))
FRAME = SPEC["max_frame_bytes"]
BUDGET = SPEC["max_data_bytes"]
EVENTS = frozenset(SPEC["events"])
METHODS = SPEC["methods"]
FIELDS = {"summary", "data", "artifact_path", "hints"}


class Fault(ValueError):
    def __init__(self, message: str, code: int = -32602):
        super().__init__(message)
        self.code = code


def encode(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode("utf8")


def _invalid(_: str):
    raise Fault("无效 JSON 数值", -32700)


def decode(raw: bytes):
    if len(raw) > FRAME:
        raise Fault("控制帧超出限制", -32600)
    try:
        return json.loads(raw.decode("utf8"), parse_constant=_invalid)
    except (RecursionError, UnicodeError, ValueError) as exc:
        raise Fault("无效 JSON", -32700) from exc


def validate(method: str, params: dict) -> None:
    if not isinstance(method, str) or method not in METHODS:
        raise Fault("未知方法", -32601)
    fields = METHODS[method]
    if not isinstance(params, dict) or params.keys() - {k.rstrip("?") for k in fields}:
        raise Fault("请检查参数名称")
    tests = {
        "literal": lambda v: isinstance(v,str) and len(v.encode())<=BUDGET,
        "integer": lambda v: type(v) is int and 0 <= v < 2**53,
        "string": lambda v: isinstance(v, str) and len(v.encode()) <= 3200 and "\0" not in v,
        "strings": lambda v: isinstance(v, list) and len(v) <= 8
        and all(tests["string"](s) for s in v),
        "boolean": lambda v: type(v) is bool,
        "object": lambda v: isinstance(v, dict),
        "array": lambda v: isinstance(v, list),
    }
    for key, kind in fields.items():
        name = key.rstrip("?")
        if name not in params and key.endswith("?"):
            continue
        if not tests[kind](params.get(name)):
            raise Fault(f"请检查参数 {name} ({kind})")
    if len(encode(params)) > BUDGET:
        raise Fault("参数过长，请分批提交或传入路径")


def result(summary: str, data: Any = None, artifact_path=None, hints=()) -> dict:
    data = {} if data is None else data
    if len(encode(data)) > BUDGET:
        raise Fault("摘要超出限制，请缩小范围", -32001)
    message = dict(summary=summary, data=data,
                   artifact_path=str(artifact_path) if artifact_path else None,
                   hints=list(hints))
    if len(encode(message)) > FRAME - 512:
        raise Fault("响应超出帧限制", -32001)
    return message


def page(rows, cursor=0, limit=50, budget=BUDGET - 128) -> dict:
    """Paginate an iterable already positioned at cursor, accounting for JSON cost."""
    items, size = [], 0
    for row in rows:
        cost = len(encode(row)) + 1
        if cost > budget:
            raise Fault("单条摘要过长，请使用文件指针")
        if size + cost > budget or len(items) >= limit:
            return {"items": items, "next": cursor + len(items)}
        items.append(row)
        size += cost
    return {"items": items, "next": None}
