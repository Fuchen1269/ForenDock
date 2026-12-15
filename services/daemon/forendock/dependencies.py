"""Resolve companions only among registered, current files in the same evidence folder."""
from __future__ import annotations

import os
import re
from collections import defaultdict
from graphlib import TopologicalSorter
from pathlib import Path, PurePosixPath

from .mobile.context import ATTACHMENT_DIRS, report_path
from .protocol import Fault

SQLITE_SIDECARS = ("-wal", "-journal", "-shm")
CAN_EXT = {".asc", ".log", ".csv", ".candump", ".blf"}
FILE_ID = re.compile(r"[a-fA-F0-9]{40}")


MEDIA_SUFFIXES = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".mov", ".mp4", ".gif", ".dng",
                  ".webp", ".tiff", ".m4v", ".avi", ".3gp", ".bmp"}


def mobile_root(path, node):
    if path.name.lower() == "photos.sqlite":
        return path.parent.parent if path.parent.name.lower() == "photodata" else path.parent
    if report_path(node):
        return path.parent
    return None


def mobile_attachment(path):
    return (path.suffix.lower() in MEDIA_SUFFIXES | {".pdf", ".doc", ".docx", ".zip"}
            or any(p.lower() in ATTACHMENT_DIRS for p in path.parent.parts))


def attachment_for(target, root, path):
    if not path.is_relative_to(root) or target == path:
        return False
    relative = path.relative_to(root)
    if target.name.lower() == "photos.sqlite":
        return relative.suffix.lower() in MEDIA_SUFFIXES
    if len(relative.parts) == 1:
        return path.suffix.lower() in MEDIA_SUFFIXES | {".pdf", ".doc", ".docx", ".zip"}
    return relative.parts[0].lower() in ATTACHMENT_DIRS


def ios_root(path):
    return path.parent.parent if path.parent.name.lower() == path.name[:2].lower() else path.parent


def wal_companion(node, files):
    """Only pair an exact registered sibling, including logical paths in a container."""
    def location(item):
        return (PurePosixPath(item["relative"]) if item["source"] else Path(item["path"]))

    db = location(node)
    for item in files:
        if item["source"] == node["source"] and location(item) == db.with_name(db.name + "-wal"):
            return item
    return None


def check_rollback_journal(path):
    # A WAL snapshot cannot resolve a concurrent rollback journal.
    journal = path.with_name(path.name + "-journal")
    if journal.is_symlink() or (journal.exists() and journal.stat().st_size):
        raise Fault("同时存在 WAL 和回滚日志，无法确认一致快照")


class AnalysisGraph:
    """A batch can change prior results, e.g. a matrix arrives after an ASC log."""

    @classmethod
    def members(cls, batch):
        # Logical paths are local to one container. Never scan or join a host directory.
        return cls(None, batch, lambda: None)

    def __init__(self, ws, batch, check):
        self.nodes = {n["uri"]: n for n in batch}
        self.inputs = defaultdict(list)
        self.edges = 0
        self.sorter = TopologicalSorter()
        if ws is None:
            self._members(batch)
            self._prepare()
            return
        matrices, logs, manifests, payloads, sidecars = (defaultdict(list) for _ in range(5))
        folders = set()
        for n in batch:
            p = Path(n["path"])
            if (p.suffix.lower() in CAN_EXT | {".dbc"} or n["kind"] == "blf" or p.name.lower() == "manifest.db"
                    or p.name.endswith(SQLITE_SIDECARS) or n["kind"] == "sqlite"):
                folders.add(p.parent)
            if FILE_ID.fullmatch(p.name):
                folders.add(ios_root(p))

        def include(n):
            if n["uri"] in self.nodes:
                return True
            try:
                ws.resolve(n["uri"])
                return True
            except (OSError, Fault):
                return False

        # Query the index only. Discovery of a neighbouring name is never permission to read it.
        for folder in sorted(folders):
            check()
            prefix = str(folder / "_")[:-1]
            upper = prefix[:-1] + chr(ord(os.sep)+1)
            with ws.lock:
                rows = ws.db.execute("""SELECT * FROM nodes WHERE is_current=1 AND area='raw_evidence'
                    AND path>=? AND path<? AND (lower(name) LIKE '%.dbc' OR lower(name) LIKE '%.asc'
                    OR lower(name) LIKE '%.log' OR lower(name) LIKE '%.csv' OR lower(name) LIKE '%.candump'
                    OR lower(name) LIKE '%.blf' OR kind='blf'
                    OR lower(name)='manifest.db' OR length(name)=40 OR name LIKE '%-wal'
                    OR name LIKE '%-journal' OR name LIKE '%-shm' OR kind='sqlite')
                    ORDER BY path""", (prefix, upper)).fetchall()
            for row in rows:
                check()
                p = Path(row["path"])
                item = dict(row)
                if p.parent == folder:
                    if p.suffix.lower() == ".dbc" and item["kind"] != "blf":
                        if include(item):
                            matrices[folder].append(item)
                    elif p.suffix.lower() in CAN_EXT or item["kind"] == "blf":
                        logs[folder].append(item)
                    elif p.name.lower() == "manifest.db":
                        manifests[folder].append(item)
                    if p.name.endswith(SQLITE_SIDECARS) and (main := p.name.rsplit("-", 1)[0]) and include(item):
                        sidecars[p.with_name(main)].append(item)
                if FILE_ID.fullmatch(p.name) and ios_root(p) == folder and include(item):
                    payloads[folder].append(item)

        def link(target, sources):
            uri = target["uri"]
            if uri not in self.nodes:
                if not any(s["uri"] in self.nodes for s in sources) or not include(target):
                    return
                self.nodes[uri] = target
            self.inputs[uri].extend(sources)

        for folder, group in logs.items():
            for log in group:
                link(log, matrices[folder])
        for folder, group in manifests.items():
            for manifest in group:
                path = Path(manifest["path"])
                link(manifest, [*payloads[folder], *sidecars.pop(path, [])])
        for path, sides in sidecars.items():
            with ws.lock:
                db = ws.db.execute("""SELECT * FROM nodes WHERE path=? AND kind='sqlite'
                                      AND area='raw_evidence' AND is_current=1""", (str(path),)).fetchone()
            if db:
                link(dict(db), sides)

        self._mobile(ws, check, include, link)
        self._prepare()

    def _mobile(self, ws, check, include, link):
        # Only the case index is consulted. A late relative file also invalidates
        # its registered report or Photos.sqlite, including an existing WAL group.
        changed = {Path(n["path"]): n for n in self.nodes.values()}
        if not any(mobile_root(p, n) is not None or mobile_attachment(p) for p, n in changed.items()):
            return
        with ws.lock:
            targets = ws.db.execute("""SELECT * FROM nodes WHERE is_current=1 AND area='raw_evidence'
                AND (lower(name)='photos.sqlite' OR lower(name) LIKE '%.json' OR lower(name) LIKE '%.jsonl'
                OR lower(name) LIKE '%.html' OR lower(name) LIKE '%.htm' OR lower(name) LIKE '%.csv'
                OR lower(name) LIKE '%.tsv' OR lower(name) LIKE '%.xlsx')""").fetchall()
        folders = {}
        for row in targets:
            check()
            target = Path(row["path"])
            root = mobile_root(target, dict(row))
            if root is None or (target not in changed and not any(attachment_for(target, root, p) for p in changed)):
                continue
            if root not in folders:
                prefix = str(root / "_")[:-1]
                upper = prefix[:-1] + chr(ord(os.sep) + 1)
                with ws.lock:
                    folders[root] = [dict(r) for r in ws.db.execute("""SELECT * FROM nodes
                        WHERE is_current=1 AND area='raw_evidence' AND path>=? AND path<? ORDER BY path""",
                                                                   (prefix, upper))]
            refs = []
            for ref in folders[root]:
                path = Path(ref["path"])
                if attachment_for(target, root, path) and include(ref):
                    refs.append(ref)
                if (row["kind"] == "sqlite" and target not in changed and path.parent == target.parent
                        and path.name in {target.name + s for s in SQLITE_SIDECARS} and include(ref)):
                    refs.append(ref)
            known = {n["uri"] for n in self.inputs[row["uri"]]}
            link(dict(row), [n for n in refs if n["uri"] not in known])

    def _members(self, batch):
        folders = defaultdict(list)
        for node in batch:
            path = PurePosixPath(node["relative"])
            folders[node["source"], path.parent].append(node)
        for (parent, directory), items in folders.items():
            for node in items:
                name = node["name"]
                if PurePosixPath(name).suffix.lower() in CAN_EXT or node["kind"] == "blf":
                    self.inputs[node["uri"]] = [n for n in items if n["name"].lower().endswith(".dbc")
                                                 and n["kind"] != "blf"]
                elif node["kind"] == "sqlite":
                    companions = {name + suffix for suffix in SQLITE_SIDECARS}
                    refs = [n for n in items if n["name"] in companions]
                    if name.lower() == "manifest.db":
                        refs.extend(n for n in batch if n["source"] == parent and FILE_ID.fullmatch(n["name"])
                                    and ios_root(PurePosixPath(n["relative"])) == directory)
                    self.inputs[node["uri"]] = refs

        for node in batch:
            path = PurePosixPath(node["relative"])
            if (root := mobile_root(path, node)) is not None:
                self.inputs[node["uri"]].extend(n for n in batch if n["source"] == node["source"]
                                                 and attachment_for(path, root, PurePosixPath(n["relative"])))

    def _prepare(self):
        for uri in self.nodes:
            self.inputs[uri].sort(key=lambda n: n["relative"])
            parents = [n["uri"] for n in self.inputs[uri] if n["uri"] in self.nodes]
            self.sorter.add(uri, *parents)
            self.edges += len(self.inputs[uri])
        self.sorter.prepare()

    def layers(self):
        while self.sorter.is_active():
            group = self.sorter.get_ready()
            yield [self.nodes[uri] for uri in group]
            self.sorter.done(*group)
