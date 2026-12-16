"""A data-only manifest grammar. No constructors, directives, references, merges or implicit dates."""
from __future__ import annotations

import json
import math
import re

from ..mobile.formats import _json_preflight
from ..protocol import Fault

DEPTH = 32
NODES = 65536
LINES = 65536
WIDTH = 65536


def _pairs(items):
    result = {}
    for key, value in items:
        if not isinstance(key, str) or not key or key == "<<" or key in result:
            raise Fault("清单键类型错误、重名或使用合并键")
        result[key] = value
    return result


def _validate(value):
    todo = [(value, 0)]
    left = NODES
    while todo:
        node, depth = todo.pop()
        left -= 1
        if depth > DEPTH or left < 0:
            raise Fault("清单层级或节点数量超限")
        if isinstance(node, (list, dict)):
            if len(node)+len(todo) > left:
                raise Fault("清单集合过长")
            if isinstance(node, dict):
                for key in node:
                    key.encode()
                node = node.values()
            todo.extend((child, depth+1) for child in node)
        elif isinstance(node, str):
            node.encode()
        elif isinstance(node, float) and not math.isfinite(node):
            raise Fault("清单不接受非有限数值")
    return value


def json_data(text):
    _json_preflight(text)
    return _validate(json.loads(text, object_pairs_hook=_pairs))


def _delimiters(text, delim, *, flow=False):
    """Delimiters within strings, flow collections and unquoted URLs are data."""
    quote, escape, level = "", False, []
    for i, char in enumerate(text):
        if quote:
            if escape:
                escape = False
            elif char == "\\" and quote == '"':
                escape = True
            elif char == quote:
                quote = ""
            continue
        if char == "#" and (i == 0 or text[i-1].isspace()):
            if delim == "#":
                yield i
            break
        if char in ("'", '"') and (not i or text[i-1] in " \t[{,:"):
            quote = char
        elif char in "[{":
            level.append("]" if char == "[" else "}")
            if len(level) > DEPTH:
                raise Fault("清单内联集合过深")
        elif char in "]}":
            if not level or level.pop() != char:
                raise Fault("清单内联集合括号不匹配")
        elif not level and char == delim:
            if delim != ":" or flow or i+1 == len(text) or text[i+1].isspace():
                yield i
    if quote or level:
        raise Fault("清单引号或内联集合跨行，超出子集")


def _scalar(text, depth):
    text = text.strip()
    if depth > DEPTH:
        raise Fault("清单层级超限")
    if not text or text in ("~", "null", "Null", "NULL"):
        return None
    if text[0] in "!&*|>%@`":
        raise Fault("拒绝 YAML 标签、引用、块字符串或指令")
    if text[0] in "[{":
        mapping = text[0] == "{"
        if text[-1] != ("}" if mapping else "]"):
            raise Fault("清单内联集合未闭合")
        inner = text[1:-1].strip()
        result = []
        start = 0
        for end in (*_delimiters(inner, ","), len(inner)):
            part = inner[start:end].strip()
            start = end+1
            if not part and end == len(inner):
                break
            if mapping:
                split = next(_delimiters(part, ":", flow=True), None)
                if split is None:
                    raise Fault("清单内联映射缺少键")
                result.append((_scalar(part[:split], depth+1), _scalar(part[split+1:], depth+1)))
            else:
                result.append(_scalar(part, depth+1))
        return _pairs(result) if mapping else result
    if text.startswith('"'):
        return json.loads(text)
    if text.startswith("'"):
        if not re.fullmatch("'(?:[^']|'')*'", text):
            raise Fault("清单单引号格式错误")
        return text[1:-1].replace("''", "'")
    if text.lower() in ("true", "false"):
        return text.lower() == "true"
    if re.fullmatch("-?(?:0|[1-9][0-9]{0,18})", text):
        return int(text)
    return text


def _dash(item):
    return item == "-" or item.startswith("- ")


def load(text):
    if text.lstrip().startswith(("{", "[")):
        return json_data(text)
    tokens = []
    for line in text.splitlines():
        if len(line) > WIDTH or len(tokens) >= LINES:
            raise Fault("YAML 行数或行宽超限")
        if "\t" in line[:len(line)-len(line.lstrip())]:
            raise Fault("YAML 不接受制表符缩进")
        end = next(_delimiters(line, "#"), len(line))
        raw = line[:end].rstrip()
        if not raw:
            continue
        item = raw.lstrip()
        indent = len(raw)-len(item)
        if _dash(item):
            tokens.append((indent, "-"))
            item = item[1:].lstrip()
            if not item:
                continue
            indent = len(raw)-len(item)
        tokens.append((indent, item))
    if not tokens:
        return

    def group(pos, depth):
        if depth > DEPTH:
            raise Fault("YAML 层级超限")
        indent, first = tokens[pos]
        seq = first == "-"
        values = []
        while pos < len(tokens) and tokens[pos][0] == indent and (tokens[pos][1] == "-") == seq:
            raw = tokens[pos][1]
            pos += 1
            if seq:
                if pos >= len(tokens) or tokens[pos][0] <= indent:
                    values.append(None)
                    continue
                child = tokens[pos][1]
                if child != "-" and next(_delimiters(child, ":"), None) is None:
                    value = _scalar(child, depth+1)
                    pos += 1
                else:
                    value, pos = group(pos, depth+1)
                values.append(value)
            else:
                at = next(_delimiters(raw, ":"), None)
                if at is None:
                    raise Fault("YAML 映射格式无效")
                key = _scalar(raw[:at], depth)
                rest = raw[at+1:].strip()
                # kubectl commonly emits indentless sequences at the map's own indentation.
                if not rest and pos < len(tokens) and (tokens[pos][0] > indent or tokens[pos] == (indent, "-")):
                    value, pos = group(pos, depth+1)
                else:
                    value = _scalar(rest, depth+1)
                values.append((key, value))
        return (values if seq else _pairs(values)), pos

    doc, consumed = group(0, 0)
    if consumed != len(tokens):
        raise Fault("YAML 非法缩进或不支持的内容")
    return _validate(doc)
