"""Publish bounded, verified container members without mapping untrusted paths onto the host."""
from __future__ import annotations

import hashlib
import re
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import PurePosixPath

from ..protocol import Fault
from ..workspace import reader
from .headers import identify


@dataclass(frozen=True)
class Member:
    path: str
    data: bytes
    details: dict


@contextmanager
def verified_stream(ws, node, check):
    def verify(stream):
        check()
        stream.seek(0)
        sha = hashlib.sha256()
        while block := stream.read(1024**2):
            check()
            sha.update(block)
        if sha.hexdigest() != node["sha256"]:
            raise Fault("容器 SHA-256 与登记值不一致")
        stream.seek(0)

    with reader(ws.resolve(node["uri"])) as stream:
        verify(stream)
        yield stream
        verify(stream)
    ws.resolve(node["uri"])


def publish(ws, node, operation, members, check):
    """All contents, sizes and paths have been checked before this atomic VFS registration."""
    children = []
    with ws.transaction():
        for member in members:
            check()
            path = PurePosixPath(member.path)
            namespace = hashlib.sha256((operation+"\0"+member.path).encode()).hexdigest()[:32]
            name = path.name
            if len(name.encode()) > 180:
                suffix = path.suffix if re.fullmatch(r"\.[A-Za-z0-9]{1,16}", path.suffix) else ""
                name = "member-"+namespace+suffix
            body = member.data
            match = identify(body[:65536], body[-65557:], path.suffix)
            kind = match.kind
            if kind == "unknown" and path.suffix.lower() in (".csv", ".txt", ".json", ".xml", ".log"):
                kind = path.suffix[1:].lower()
            child = ws.derive(node["uri"], name, lambda out: out.write(body), kind,
                              namespace=namespace, relative=member.path,
                              metadata={**member.details, "operation": operation, "member": member.path})
            children.append(child)
        for child in children:
            check()
            ws.resolve(child["uri"])
        ws.resolve(node["uri"])
    return children
