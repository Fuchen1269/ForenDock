"""Typed container views. Key paths address decoded values without inventing file offsets."""
from __future__ import annotations

import json

from ..mobile.formats import (_invalid_number, _json_integer, _json_preflight, _object,
                              _wire_iter, inspect_plist)
from ..protocol import Fault, encode

MAX_LAYERS = 8
MAX_EXPANSION = 16 * 1024**2


class _Number(str):
    """A numeric lexeme that would be rounded by a JSON number projection."""


def _integer(token):
    value = _json_integer(token)
    return _Number(token) if isinstance(value,str) else value


def json_value(raw):
    try:
        text = raw.decode("utf-8-sig")
        _json_preflight(text)
        value = json.loads(text, object_pairs_hook=_object, parse_int=_integer,
                           parse_float=_Number, parse_constant=_invalid_number)
        encode(value)  # Also reject escaped, unpaired surrogates in keys or values.
        return value
    except UnicodeError as exc:
        raise Fault(f"JSON 包含无效 Unicode，偏移 {exc.start}") from exc
    except json.JSONDecodeError as exc:
        raise Fault(f"JSON 第 {exc.lineno} 行第 {exc.colno} 列格式无效") from exc


def signature(raw):
    if raw.startswith(b"bplist"):
        return "plist"
    prefix = raw.removeprefix(b"\xef\xbb\xbf").lstrip(b" \n\r\t")
    if prefix.startswith(b"<plist") or prefix.startswith(b"<?xml") and b"<plist" in prefix[:2048]:
        return "plist"
    if prefix.startswith((b"{", b"[")):
        # A newline can be field #1, wire 2, with a byte length of 91 or 123.
        if raw[:1] in (b"\t",b"\n",b"\r",b" "):
            try:
                json_value(raw)
            except Fault:
                try:
                    for _ in _wire_iter(raw,0,len(raw)):
                        pass
                except Fault:
                    pass
                else:
                    return None
        return "json"


def _json_nodes(value, path):
    container = isinstance(value, (dict, list))
    kind = "number" if isinstance(value,_Number) else type(value).__name__
    yield dict(key_path=path, type=kind, value=len(value) if container else value)
    if container:
        entries = value.items() if isinstance(value, dict) else enumerate(value)
        for key, child in entries:
            yield from _json_nodes(child, [*path, key])


def _document(raw, codec):
    if codec == "plist":
        parsed = inspect_plist(raw)
        info = dict(format=parsed["format"])
        if archive := parsed.get("archive"):
            info["archive"] = archive
        return info, parsed["nodes"]
    return dict(format="json"), _json_nodes(json_value(raw), [])


class Layers:
    """One expansion budget for the entire selection, including shared plist subtrees."""
    def __init__(self, tree):
        self.tree = tree
        self.remaining = MAX_EXPANSION

    def charge(self, count):
        self.remaining -= count
        if self.remaining < 0:
            raise Fault("嵌套载体累计展开超过预算")

    def document(self, raw, codec, parent, span, layer, decoded=False):
        from .objects import Invalid
        if layer > MAX_LAYERS:
            raise Fault("嵌套载体层数超过预算")
        self.charge(len(raw))
        info, nodes = _document(raw, codec)
        tree = self.tree
        lo, hi = span
        root = tree.start(codec, lo, parent, candidate=parent is not None, **info)
        tree.finish(root, hi)
        if decoded:
            root.update(coordinates="container", decoded_range=[0, len(raw)])
        if info.get("archive", {}).get("unknowns"):
            tree.mark(root, info["archive"]["unknowns"][0]["reason"])
        parents = {():root}
        try:
            for node in nodes:
                path = tuple(node["key_path"])
                self.charge(len(encode(node)))
                item = tree.start(node["type"], lo, parents[path[:-1]], coordinates="container")
                tree.finish(item, hi)
                if "issue" in node:
                    tree.mark(item, node["issue"])
                item.update(node)
                if path:
                    item["key"] = str(path[-1])
                if node["type"] in ("dict", "list"):
                    parents[path] = item
                elif node["type"] in ("bytes", "str"):
                    binary = node["type"] == "bytes"
                    payload = bytes.fromhex(node["value"]) if binary else node["value"].encode()
                    self.embedded(payload, item, span, layer+1, decoded=True, wire=binary)
        except (Fault, Invalid) as exc:
            tree.mark(root, str(exc))
            root["unread_key_path"] = list(path)

    def embedded(self, raw, parent, span, layer, *, decoded=False, wire=True):
        from .objects import Invalid, Tree
        if not raw:
            return
        codec = signature(raw)
        if not codec and not wire:
            return
        tree = self.tree
        try:
            if codec:
                self.document(raw, codec, parent, span, layer, decoded)
                return
            # Only project wire fields after the whole byte sequence validates.
            self.charge(len(raw))
            lo, hi = span
            origin = 0 if decoded else tree.base+lo
            nested = Tree(raw, origin)
            try:
                nested.wire()
            except Invalid as exc:
                parent["rejected_wire"] = dict(reason=str(exc), coordinates="decoded" if decoded else "source",
                                               unread_range=[origin+exc.pos,origin+len(raw)])
                return
            if layer > MAX_LAYERS:
                raise Fault("嵌套载体层数超过预算")
            wrapper = tree.start("protobuf", lo, parent, candidate=True)
            tree.finish(wrapper, hi)
            if decoded:
                wrapper.update(coordinates="container", decoded_range=[0, len(raw)])
            mapped = {None:wrapper}
            for row in nested.nodes:
                a,b = row["offset"]-origin,row["end"]-origin
                item = tree.start(row["type"], lo if decoded else lo+a, mapped[row["parent"]], candidate=True)
                tree.finish(item, hi if decoded else lo+b)
                mapped[row["id"]] = item
                item.update({k:v for k,v in row.items() if k not in
                             {"id","parent","depth","offset","end","size","issue","payload_range","candidate"}})
                if decoded:
                    item.update(coordinates="container", decoded_range=[a,b])
                    if "rejected_wire" in item:
                        item["rejected_wire"]["coordinates"] = "decoded"
                if "issue" in row:
                    tree.mark(item, row["issue"])
                if pair := row.get("payload_range"):
                    start,stop = [n-origin for n in pair]
                    bounds = [lo+start,lo+stop]
                    if decoded:
                        item["decoded_payload_range"] = pair
                    else:
                        item["payload_range"] = [tree.base+n for n in bounds]
                    self.embedded(raw[start:stop], item, span if decoded else bounds, layer+1,
                                  decoded=decoded, wire=False)
        except (Fault, Invalid) as exc:
            tree.mark(parent, f"{codec or 'protobuf'} 候选未完整解释，{exc}")
            if decoded:
                parent["unread_decoded_range"] = [0,len(raw)]
            else:
                parent["unread_payload_range"] = [tree.base+n for n in span]

    def payloads(self):
        tree = self.tree
        for row in tuple(tree.nodes):
            if "payload_range" not in row or row.get("incomplete"):
                continue
            lo,hi = [n-tree.base for n in row["payload_range"]]
            # Tree.wire already validates same-codec submessages.
            wire = row["type"] in {"bytes","binary","array","block_data","long_block_data"} and "encoding" not in row
            self.embedded(tree.data[lo:hi], row, (lo,hi), 1, wire=wire)
