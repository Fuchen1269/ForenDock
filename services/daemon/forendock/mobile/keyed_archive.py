"""Link NSKeyedArchiver slots in a typed plist index. Never instantiate archived classes."""
from __future__ import annotations

import plistlib


_FOUNDATION = frozenset((
    "NSObject", "NSNull", "NSString", "NSMutableString", "NSData", "NSMutableData",
    "NSDate", "NSNumber", "NSValue", "NSArray", "NSMutableArray", "NSSet", "NSMutableSet",
    "NSOrderedSet", "NSMutableOrderedSet", "NSDictionary", "NSMutableDictionary",
))


class _GraphLimit(Exception):
    """Stop traversal without discarding the physical plist index."""


def inspect_archive(document, nodes, max_depth, max_nodes, remaining, *, xml):
    """Follow $top first, then inspect disconnected slots. Shared targets are visited once."""
    index = {tuple(node["key_path"]): node for node in nodes}
    unknowns = []
    active, visited = set(), set()
    count = 0

    def report(path, code, reason):
        unknowns.append({"key_path": list(path), "code": code, "reason": reason})
        if path in index:
            index[path]["issue"] = reason

    version = document.get("$version")
    if type(version) is not int or version != 100000:
        report(("$version",), "unknown_version", "未知或缺失的 NSKeyedArchiver 版本，仅检查物理引用")
    objects = document.get("$objects")
    if not isinstance(objects, list):
        report(("$objects",), "invalid_objects", "归档 $objects 缺失或不是数组")
        objects = []
    top = document.get("$top")
    if not isinstance(top, dict) or not top:
        report(("$top",), "invalid_top", "归档 $top 缺失或不是非空字典")

    def slot(uid, depth):
        if uid in visited:
            return
        active.add(uid)
        walk(objects[uid], ("$objects", uid), depth)
        active.remove(uid)
        visited.add(uid)

    def link(value, path, depth):
        nonlocal remaining
        uid = value.data if isinstance(value, plistlib.UID) else value["CF$UID"]
        if type(uid) is not int or uid < 0:
            report(path, "invalid_uid", "归档 CF$UID 必须是非负整数")
            return
        if uid >= len(objects):
            report(path, "uid_out_of_bounds", "归档 UID 越过 $objects 槽位范围")
            return
        target = ["$objects", uid]
        index[path]["target_path"] = target
        if uid in active:
            report(path, "cycle", "归档 UID 循环引用，停止沿此边展开")
            return
        slot(uid, depth+1)
        if path[-1] == "$class":
            descriptor = objects[uid]
            name = descriptor.get("$classname") if isinstance(descriptor, dict) else None
            if not isinstance(name, str) or not name:
                report(path, "invalid_class", "$class 目标缺少有效的 $classname")
                return
            # A large class name can be referenced from many small dictionaries.
            remaining -= len(name.encode())
            if remaining < 0:
                report(path, "expansion_limit", "归档类名引用展开超过字节预算")
                raise _GraphLimit
            index[path[:-1]].update(classname=name, class_path=target)

    def walk(value, path, depth):
        nonlocal count
        if depth > max_depth:
            report(path, "depth_limit", "归档引用深度超过预算")
            raise _GraphLimit
        if count >= max_nodes:
            report(path, "node_limit", "归档图节点数量超过预算")
            raise _GraphLimit
        count += 1
        # XML plists may encode a reference as a single-key CF$UID dictionary.
        if isinstance(value, plistlib.UID) or (
                xml and isinstance(value, dict) and len(value) == 1 and "CF$UID" in value):
            link(value, path, depth)
            return
        if path[-1] == "$class":
            report(path, "invalid_class", "归档 $class 不是 UID")
        if isinstance(value, dict):
            if "$classname" in value:
                name = value["$classname"]
                if not isinstance(name, str) or name not in _FOUNDATION:
                    report((*path, "$classname"), "unknown_class", "未知归档类，仅保留原始类描述和字段")
            keys, values = value.get("NS.keys"), value.get("NS.objects")
            if isinstance(keys, list) and isinstance(values, list) and len(keys) != len(values):
                report(path, "container_mismatch", "NS.keys 与 NS.objects 数量不符，保留两组原始序号")
            for key, child in value.items():
                walk(child, (*path, key), depth+1)
        elif isinstance(value, list):
            for i, child in enumerate(value):
                walk(child, (*path, i), depth+1)

    try:
        if isinstance(top, dict):
            walk(top, ("$top",), 0)
        for uid in range(len(objects)):
            slot(uid, 0)
    except _GraphLimit:
        pass
    return {"archiver": document["$archiver"], "version": version if type(version) is int else None,
            "object_count": len(objects), "node_count": count, "unknowns": unknowns,
            "complete": not unknowns}
