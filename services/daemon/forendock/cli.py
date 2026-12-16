"""Small typed shell facade. Every outcome, including help and failures, is a single object."""
from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

from .commands import ACTIONS, GROUPS, SIMPLE, execute, failure, fields
from .protocol import Fault, decode, encode, result


class Parser(argparse.ArgumentParser):
    def __init__(self):
        super().__init__(add_help=False, allow_abbrev=False, exit_on_error=False)

    def error(self, message):
        raise Fault("命令参数无效，请运行 fdock help <命令>")


def usage(group=None):
    if group:
        if group not in GROUPS:
            raise Fault("未知命令")
        options = {name: fields(method) for name, method in ACTIONS[group].items()}
        hints = ["参数用 --名称 值，? 表示可选，对象和数组用 JSON。必填字段也可按顺序给出。"]
        if any("literal" in fields.values() for fields in options.values()):
            hints.append("literal 用原文，含控制字符时用 --名称-json 传入带双引号的 JSON 字符串。")
        return result(GROUPS[group][0], options, hints=hints)
    return result("fdock [--workspace 目录] [--project 案件编号] <命令> [操作] [参数]",
                  {**{key: list(actions) for key, actions in ACTIONS.items()}, "mcp": "stdio JSON-RPC"},
                  hints=["fdock help <命令>", "fdock project demo", "fdock analyze search --track iov_can",
                         "fdock case import /本地检材 --wait", "fdock focus vfs://... --offset 32"])


def scalar(value):
    return decode(value.encode())


def literal(value):
    text = scalar(value)
    if not isinstance(text,str):
        raise Fault("检索原文须为 JSON 字符串")
    return text


def offset(value):
    """Use decimal by default and accept the 0x offsets displayed on finding cards."""
    return int(value, 16 if value.lower().startswith("0x") else 10)


def parse(argv):
    if not argv or argv[0] in ("-h", "--help", "help"):
        return usage(argv[1] if len(argv) > 1 else None)
    group = argv.pop(0)
    aliases = {"analysis": "analyze", "question": "questions", "import": "case",
               "status": "case", "manifest": "case", "scan": "case", "events": "case"}
    if group == "unlock":
        group = "archive"
        argv.insert(0, "unlock")
    if group in ("import", "status", "manifest", "scan", "events"):
        argv.insert(0, group)
    group = aliases.get(group, group)
    if group not in ACTIONS:
        raise Fault("未知命令")
    if argv and argv[0] in ("--help", "-h", "help"):
        return usage(group)
    actions = ACTIONS[group]
    if argv and argv[0] in actions:
        action = argv.pop(0)
    elif group in SIMPLE:
        action = next(iter(actions))
    elif group == "clue" and argv:
        action = "add"
    elif group == "analyze":
        action = "search" if argv else "stats"
    elif not argv and "list" in actions:
        action = "list"
    elif not argv:
        return usage(group)
    else:
        raise Fault("未知子命令")
    method = actions[action]
    opts = fields(method)
    parser = Parser()
    types = {"literal": str, "string": str, "integer": int, "array": scalar, "strings": scalar, "object": scalar}
    for field, kind in opts.items():
        name = field.rstrip("?")
        if kind == "boolean":
            parser.add_argument("--"+name, action=argparse.BooleanOptionalAction)
        elif kind=="literal":
            query = parser.add_mutually_exclusive_group()
            query.add_argument("--"+name)
            query.add_argument("--"+name+"-json", dest=name, type=literal)
        else:
            parser.add_argument("--"+name, type=offset if name == "offset" else types[kind])
    if method == "human.ask":
        parser.add_argument("--uri", action="append")
    parser.add_argument("args", nargs="*")
    try:
        params = {k: v for k, v in vars(parser.parse_intermixed_args(argv)).items() if v is not None}
        positional = params.pop("args")
        if method == "human.ask" and "uri" in params:
            if "uris" in params:
                raise Fault("请选择 --uri 或 --uris 一种方式")
            params["uris"] = params.pop("uri")
        for field, kind in opts.items():
            # Preserve "sql locate URI TABLE LINE" while also accepting --table_index.
            if method == "sql.locate" and field=="table?" and "table_index" not in params:
                field = "table"
            if not positional or field in params or field.endswith("?"):
                continue
            if kind == "strings":
                params[field], positional = positional, []
            else:
                convert = offset if field == "offset" else types[kind]
                params[field] = convert(positional.pop(0))
        if positional:
            raise Fault("多余的位置参数")
    except argparse.ArgumentError as exc:
        raise Fault("请核对参数类型和 JSON 值") from exc
    return method, params


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    root = os.getenv("FDOCK_WORKSPACE", "workspace")
    project = None
    status = 0
    try:
        while argv and argv[0] in ("--workspace", "--project"):
            if len(argv) < 2:
                raise Fault("全局选项需要参数")
            if argv.pop(0) == "--workspace":
                root = argv.pop(0)
            else:
                project = argv.pop(0)
        root = Path(root).expanduser().resolve()
        if argv == ["mcp"]:
            from .mcp import serve
            return serve(root, project)
        parsed = parse(argv)
        if not isinstance(parsed, dict) and parsed[0] == "archive.unlock":
            if not parsed[1].get("uri") or not sys.stdin.isatty():
                raise Fault("请指定 ZIP 的本案 URI，并在交互终端或桌面窗口输入已知口令")
            try:
                parsed[1]["password"] = getpass.getpass("所选 ZIP 的已知口令：")
            except EOFError:
                raise Fault("已取消本次归档解压") from None
        reply = parsed if isinstance(parsed, dict) else execute(root, *parsed, project=project)
        if reply["data"].get("accepted") is False:
            status = 1
    except (ValueError, OSError, TypeError, OverflowError, RecursionError) as exc:
        reply, status = failure(exc), 2
    except KeyboardInterrupt:
        reply, status = result("已停止等待", {"error": -32800}), 130
    sys.stdout.buffer.write(encode(reply)+b"\n")
    return status
