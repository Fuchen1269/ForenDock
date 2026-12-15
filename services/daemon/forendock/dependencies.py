"""Resolve companions only among registered, current files in the same evidence folder."""
from __future__ import annotations

import os
import re
from collections import defaultdict
from graphlib import TopologicalSorter
from pathlib import Path, PurePosixPath

from .protocol import Fault

SQLITE_SIDECARS = ("-wal", "-journal", "-shm")
CAN_EXT = {".asc", ".log", ".csv", ".candump", ".blf"}
FILE_ID = re.compile(r"[a-fA-F0-9]{40}")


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
                link(manifest, payloads[folder])
        for path, sides in sidecars.items():
            with ws.lock:
                db = ws.db.execute("""SELECT * FROM nodes WHERE path=? AND kind='sqlite'
                                      AND area='raw_evidence' AND is_current=1""", (str(path),)).fetchone()
            if db:
                link(dict(db), sides)

        self._prepare()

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

    def _prepare(self):
        for uri in self.nodes:
            parents = [n["uri"] for n in self.inputs[uri] if n["uri"] in self.nodes]
            self.sorter.add(uri, *parents)
            self.edges += len(self.inputs[uri])
        self.sorter.prepare()

    def layers(self):
        while self.sorter.is_active():
            group = self.sorter.get_ready()
            yield [self.nodes[uri] for uri in group]
            self.sorter.done(*group)
