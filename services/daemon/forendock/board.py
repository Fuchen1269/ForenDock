"""Shared annotations and a non-executing queue for manual evidence review."""
import re

from .protocol import Fault, result
from .evidence import reference
from .workspace import key, now

SENSITIVE = re.compile(r"(?i)(?:pass(?:word|wd)?|secret|cookie|token|api[_-]?key|authorization|口令|密[码钥])\s*[:=：]|BEGIN .*PRIVATE KEY")


def clean_note(text, size=640):
    text = text.strip()
    if not text or len(text.encode()) > size:
        raise Fault(f"请填写非空内容，最多 {size} 字节")
    if SENSITIVE.search(text):
        raise Fault("仅记录非敏感线索或资料位置，请勿填写凭据")
    return text


class Blackboard:
    def __init__(self, ws):
        self.ws = ws

    def add(self, text, uri=None, tag="note", **locator):
        clue = {"id": key(), "text": clean_note(text), "tag": clean_note(tag, 48), "ts": now()}
        with self.ws.transaction():
            clue.update(reference(self.ws, uri, **locator))
            self.ws.put("clue", clue["id"], clue)
            self.ws.emit("CLUE_ADDED", clue)
        return result("已钉入线索黑板", clue)

    def list(self, cursor=0, filter="", qid=None):
        return result("共享线索", self.ws.listing("clue", cursor, text=filter, qid=qid, newest=True))

    def delete(self, id):
        with self.ws.transaction():
            self.ws.delete("clue", id)
            self.ws.emit("CLUE_DELETED", {"id": id})
        return result("已移除线索", {"id": id})

    def flag(self, uri, reason):
        node = self.ws.node(uri)
        id = node["uri"].split("/")[3]
        with self.ws.transaction():
            if existing := self.ws.get("review", id):
                return existing
            doc = {"id": id, "uri": node["uri"], "reason": reason,
                   "status": "pending", "ts": now()}
            self.ws.put("review", id, doc)
            self.ws.emit("REVIEW_UPDATED", doc)
            return doc

    def reviews(self, cursor=0):
        return result("人工复核队列", self.ws.listing("review", cursor, newest=True))

    def update(self, id, status, note=""):
        if status not in ("pending", "reviewed", "deferred"):
            raise Fault("无效复核状态")
        with self.ws.transaction():
            doc = self.ws.require("review", id)
            doc.update(status=status, note=clean_note(note) if note else "", ts=now())
            self.ws.put("review", id, doc)
            self.ws.emit("REVIEW_UPDATED", doc)
        return result("已更新复核状态", doc)
