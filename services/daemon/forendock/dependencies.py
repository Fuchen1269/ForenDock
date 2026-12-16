"""Resolve companions only among registered, current files in the same evidence folder."""
from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from graphlib import TopologicalSorter
from pathlib import Path, PurePosixPath

from .mobile.context import ATTACHMENT_DIRS, ENTERPRISE_PACKAGES, classify_source, report_path
from .protocol import Fault

SQLITE_SIDECARS = ("-wal", "-journal", "-shm")
MMKV_WEAK_MAGIC = {"bmp", "pe", "gzip"}
MMKV_KINDS = {"unknown", "binary", "text", "log", "txt", "json", "xml"} | MMKV_WEAK_MAGIC
CAN_EXT = {".asc", ".log", ".csv", ".candump", ".blf"}
FILE_ID = re.compile(r"[a-fA-F0-9]{40}")


MEDIA_SUFFIXES = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".mov", ".mp4", ".gif", ".dng",
                  ".webp", ".tiff", ".m4v", ".avi", ".3gp", ".bmp"}


DOCUMENT_MEDIA = MEDIA_SUFFIXES | {".pdf", ".doc", ".docx", ".zip", ".mp3", ".wav", ".opus", ".ogg",
                                      ".amr", ".m4a", ".silk", ".webm", ".aac", ".heif", ".tif", ".png", ".caf"}
MEDIA_KINDS = {"jpeg","png","bmp","gif","tiff","wav","flac","ogg","mp3","mp4"}
CHAT_MEDIA_DIRS = ATTACHMENT_DIRS | {"image", "images", "image2", "voice", "voice2", "video", "audio",
                                    "thumb", "thumbs", "thumbnail", "thumbnails", "documents", "open_data"}
IM_FAMILIES = {"wechat", "telegram", "qq", "whatsapp", "mattermost", *ENTERPRISE_PACKAGES.values()}


def mobile_root(path, node):
    if node["kind"]=="sqlite":
        if path.parent.name.lower()=="photodata":
            return path.parent.parent
        if path.name.lower() in {"photos.sqlite","sms.db"} or (
                path.parent.name.lower()=="sms" and path.parent.parent.name.lower()=="library"):
            return path.parent
        context = classify_source(node)
        if context["platform"]=="android" and context["app_package"]:
            # MediaStore and other providers may be renamed and have no recognizable suffix.
            return path.parent
    if report_path(node):
        return path.parent
    if node["kind"] == "sqlite" and (context["app_family"] in IM_FAMILIES
                                     or path.name.lower() in {"cache4.db", "micromsg.db", "enmicromsg.db", "msgstore.db"}):
        return path.parent
    return None


def mobile_attachment(path,kind=None):
    return (kind in MEDIA_KINDS or path.suffix.lower() in DOCUMENT_MEDIA
            or any(p.lower() in CHAT_MEDIA_DIRS for p in path.parent.parts))


def attachment_for(target, root, path, kind=None):
    if not path.is_relative_to(root) or target == path:
        return False
    # A deleted database can carry a media suffix. Its sibling $I records
    # already depend on $R payloads and cannot also be their attachments.
    if target.parent == path.parent and target.name[:2].lower() == "$r" and path.name[:2].lower() == "$i":
        return False
    relative = path.relative_to(root)
    if target.name.lower()=="photos.sqlite" or target.parent.name.lower()=="photodata":
        return (kind in MEDIA_KINDS or relative.suffix.lower() in MEDIA_SUFFIXES or
                len(relative.parts)>1 and relative.parts[0].lower() in {"dcim","thumbnails"} and
                not relative.name.endswith(SQLITE_SIDECARS))
    if target.name.lower()=="sms.db" or target.parent.name.lower()=="sms":
        return len(relative.parts)>1 and relative.parts[0].lower()=="attachments"
    if target.suffix.lower() not in {".json", ".jsonl", ".html", ".htm", ".csv", ".tsv", ".xlsx"}:
        # A bare file name is a lookup hint. Account roots and archive parents bound its scope.
        if any(re.fullmatch(r"(?:account|user)[_-]?\d+", p, re.I) for p in relative.parts[:-1]):
            return False
        if path.name.endswith(SQLITE_SIDECARS) or path.suffix.lower() in {".db", ".sqlite", ".sqlite3", ".rdb"}:
            return False
        return kind in MEDIA_KINDS or path.suffix.lower() in DOCUMENT_MEDIA or (len(relative.parts) > 1 and
                                                         relative.parts[0].lower() in CHAT_MEDIA_DIRS)
    if len(relative.parts) == 1:
        return path.suffix.lower() in DOCUMENT_MEDIA
    if target.suffix.lower()==".json":
        # A Desktop export can keep media under chats/chat_001/photos or a top-level video folder.
        folders = [p.lower() for p in relative.parts[:-1]]
        if len(folders)>=3 and folders[0] in ("chats","left_chats") and re.fullmatch(r"chat_?[0-9]+",folders[1]):
            folders = folders[2:]
        return folders[0] in CHAT_MEDIA_DIRS
    return relative.parts[0].lower() in ATTACHMENT_DIRS


def _uses_attachment(ws, uri, root, changed, check):
    """A late attachment only changes active reports that actually cite its local path."""
    incoming = {p.relative_to(root).as_posix() for p in changed if p.is_relative_to(root)}
    with ws.lock:
        run = ws.db.execute("SELECT run_id FROM mobile_runs WHERE source_uri=? AND active=1",(uri,)).fetchone()
        if not run:
            # No verified projection to consult, for example after replacement.
            return True
        for path, in ws.db.execute("SELECT json_extract(body,'$.path') FROM mobile_attachments WHERE run_id=?",
                                   (run[0],)):
            check()
            if isinstance(path,str) and PurePosixPath(path).as_posix() in incoming:
                return True
    return False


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


def _recycle_pairs(siblings):
    """Only registered siblings in one physical or container-local directory."""
    payloads = defaultdict(list)
    metadata = []
    for node in siblings:
        name = PurePosixPath(node["relative"]).name.casefold()
        if len(name) > 2 and name.startswith("$r"):
            payloads[name[2:]].append(node)
        elif len(name) > 2 and name.startswith("$i") and node["kind"] != "sqlite":
            metadata.append((node, name[2:]))
    for node, suffix in metadata:
        if suffix in payloads:
            # Preserve duplicate matches for the parser to diagnose.
            yield node, payloads[suffix]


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
        recycle = defaultdict(list)
        folders = set()
        for n in batch:
            p = Path(n["path"])
            if (p.suffix.lower() in CAN_EXT | {".dbc"} or n["kind"] == "blf" or p.name.lower() == "manifest.db"
                    or p.name.endswith(SQLITE_SIDECARS) or n["kind"] == "sqlite"
                    or p.name.lower().startswith(("$i", "$r"))):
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
                    OR name LIKE '%-journal' OR name LIKE '%-shm' OR kind='sqlite'
                    OR name LIKE '$I%' OR name LIKE '$R%')
                    ORDER BY path""", (prefix, upper)).fetchall()
            for row in rows:
                check()
                p = Path(row["path"])
                item = dict(row)
                if p.parent == folder:
                    if p.name.lower().startswith(("$i", "$r")) and include(item):
                        recycle[folder].append(item)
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

        for group in recycle.values():
            for metadata, matches in _recycle_pairs(group):
                link(metadata, matches)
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

        # A store need not have a suffix. Look up only the exact registered
        # neighbour, also when the companion arrives in a later import.
        for node in batch:
            check()
            with ws.lock:
                if node["path"].endswith(".crc"):
                    for owner in mmkv_owners(ws, node):
                        if owner["uri"] not in self.nodes:
                            link(owner, [node])
                elif node["kind"] in MMKV_KINDS:
                    if sides := registered_siblings(ws, node, (".crc",)):
                        link(node, sides)
        self._mobile(ws, check, include, link)
        self._prepare()

    def _mobile(self, ws, check, include, link):
        # Only the case index is consulted. A late relative file also invalidates
        # its registered report or Photos.sqlite, including an existing WAL group.
        changed = {Path(n["path"]): n for n in self.nodes.values()}
        if not any(mobile_root(p, n) is not None or mobile_attachment(p,n["kind"]) for p, n in changed.items()):
            return
        with ws.lock:
            targets = ws.db.execute("""SELECT n.*,d.body AS hint FROM nodes n
                LEFT JOIN docs d ON d.topic='report_hint' AND d.id=n.uri
                WHERE n.is_current=1 AND n.area='raw_evidence'
                AND (d.id IS NOT NULL OR kind='sqlite' OR lower(name) LIKE '%.json' OR lower(name) LIKE '%.jsonl'
                OR lower(name) LIKE '%.html' OR lower(name) LIKE '%.htm' OR lower(name) LIKE '%.csv'
                OR lower(name) LIKE '%.tsv' OR lower(name) LIKE '%.xlsx')""").fetchall()
        folders = {}
        for row in targets:
            check()
            target = Path(row["path"])
            row = dict(row)
            hint = row.pop("hint")
            if hint:
                row["report_hint"] = json.loads(hint)
            root = mobile_root(target,row)
            if root is None:
                continue
            if target not in changed:
                if not any(attachment_for(target,root,p,item["kind"]) for p,item in changed.items()):
                    continue
                if row["kind"]!="sqlite" and not _uses_attachment(ws,row["uri"],root,changed,check):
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
                if ref["kind"] != "sqlite" and attachment_for(target, root, path, ref["kind"]) and include(ref):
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
            crc_files = defaultdict(list)
            for item in items:
                if item["relative"].endswith(".crc"):
                    crc_files[item["relative"][:-4]].append(item)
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
                if node["kind"] in MMKV_KINDS and not node["relative"].endswith(".crc"):
                    self.inputs[node["uri"]].extend(crc_files.get(node["relative"], ()))
            for metadata, matches in _recycle_pairs(items):
                self.inputs[metadata["uri"]].extend(matches)

        for node in batch:
            path = PurePosixPath(node["relative"])
            if (root := mobile_root(path, node)) is not None:
                self.inputs[node["uri"]].extend(n for n in batch if n["source"] == node["source"]
                                                 and n["kind"] != "sqlite" and attachment_for(path, root, PurePosixPath(n["relative"]), n["kind"]))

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


def registered_siblings(ws, node, suffixes=SQLITE_SIDECARS):
    """Exact lookup by original path or by (parent URI, logical member path). No filesystem search."""
    if node["source"]:
        query, args = "source=? AND relative", [node["source"]]
        path = node["relative"]
    else:
        query, args = "area='raw_evidence' AND path", []
        path = node["path"]
    marks = ",".join("?" for _ in suffixes)
    rows = ws.db.execute(f"SELECT * FROM nodes WHERE is_current=1 AND {query} IN ({marks}) ORDER BY uri",
                         (*args, *(path + suffix for suffix in suffixes)))
    return [dict(row) for row in rows]


def mmkv_owners(ws, side):
    field = "relative" if side["source"] else "path"
    path = side[field]
    if not path.endswith(".crc") or path[:-4].endswith(".crc"):
        return []
    return [n for n in registered_siblings(ws, {**side, field: path[:-4]}, ("",)) if n["kind"] in MMKV_KINDS]


def sqlite_owners(ws, side):
    field = "relative" if side["source"] else "path"
    path = side[field]
    if not path.endswith(SQLITE_SIDECARS):
        return []
    base = path.rsplit("-", 1)[0]
    return [n for n in registered_siblings(ws, {**side, field: base}, ("",)) if n["kind"] == "sqlite"]


def sqlite_companions(ws, node):
    if node["kind"] != "sqlite":
        return []
    sides = registered_siblings(ws, node)
    roles = [(s["relative"] if s["source"] else s["path"]).rsplit("-", 1)[1] for s in sides]
    if len(set(roles)) != len(roles):
        raise Fault("同一逻辑位置存在重复 SQLite 伴随件，无法确定快照")
    return sides


def check_sqlite_inputs(ws, node, inputs, *, require_snapshot=True):
    """Compare against the registered set, including companions absent from an earlier run."""
    if node["kind"] != "sqlite":
        return
    actual = {i["uri"]: i for i in inputs}
    sides = sqlite_companions(ws, node)
    expected = {s["uri"] for s in sides}
    for side in sides:
        ref = actual.get(side["uri"])
        role = (side["relative"] if side["source"] else side["path"]).rsplit("-", 1)[1]
        if (not ref or ref["sha256"] != side["sha256"] or ref.get("role", role) != role):
            raise Fault(f"SQLite 伴随件已变化，需重新解析 {node['relative']} ({role})")
        if require_snapshot and role == "journal" and side["size"]:
            raise Fault("已登记非空回滚日志，无法确认一致快照")
    for item in inputs:
        if item["uri"] == node["uri"] or item["uri"] in expected:
            continue
        if item.get("role") in {"wal", "shm", "journal"} or item.get("name", "").endswith(SQLITE_SIDECARS):
            raise Fault("SQLite 伴随件不属于当前来源组")
