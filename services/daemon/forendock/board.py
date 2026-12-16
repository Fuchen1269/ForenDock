"""Shared annotations and a non-executing queue for manual evidence review."""
import unicodedata

from .protocol import BUDGET, Fault, encode, result
from .evidence import reference
from .workspace import key, now

PASSWORD_TAGS = {"password", "passwd", "pwd", "zip_password", "archive_password", "密码", "口令", "解压密码"}


def clean_note(text, size=640, *, verbatim=False, multiline=True):
    if not isinstance(text, str) or not text.strip() or len(text.encode()) > size:
        raise Fault(f"请填写非空内容，最多 {size} 字节")
    if any(unicodedata.category(c) == "Cc" and (not multiline or c not in "\r\n\t") for c in text):
        raise Fault("线索不能含控制字符")
    return text if verbatim else text.strip()


class Blackboard:
    def __init__(self, ws, on_password=None):
        self.ws = ws
        self.on_password = on_password

    def add(self, text, uri=None, tag="note", **locator):
        clue = {"id": key(), "text": clean_note(text, 3200, verbatim=True),
                "tag": clean_note(tag, 48, verbatim=True, multiline=False), "ts": now()}
        with self.ws.transaction():
            clue.update(reference(self.ws, uri, **locator))
            if len(encode(clue)) > BUDGET - 180:
                raise Fault("线索和定位合计超过控制面单条预算，请分段钉入")
            self.ws.put("clue", clue["id"], clue)
            self.ws.emit("CLUE_ADDED", clue if len(encode(clue)) <= 3200 else {"id": clue["id"], "paged": True})
        unlocked = []
        if self.on_password and clue["tag"].strip().lower() in PASSWORD_TAGS:
            unlocked = self.on_password(clue["text"].strip(), uri=clue.get("uri"))
        data = dict(clue, unlocked_jobs=unlocked) if unlocked else clue
        return result("已钉入线索黑板", data)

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
            if len(encode(doc)) > BUDGET - 180:
                raise Fault("复核内容与位置超过控制面单条预算，请分段记录")
            self.ws.put("review", id, doc)
            self.ws.emit("REVIEW_UPDATED", doc if len(encode(doc)) <= 3200 else {"id": doc["id"], "paged": True})
            return doc

    def reviews(self, cursor=0):
        return result("人工复核队列", self.ws.listing("review", cursor, newest=True))

    def extracted(self, uri, count):
        """Record the outcome, retaining the examiner's original note."""
        ident = uri.split("/")[3]
        with self.ws.transaction():
            self.ws.resolve(uri)
            doc = self.ws.get("review", ident)
            if doc:
                doc.update(status="reviewed", extracted=count, ts=now())
                self.ws.put("review", ident, doc)
                self.ws.emit("REVIEW_UPDATED", doc if len(encode(doc)) <= 3200 else {"id": doc["id"], "paged": True})

    def update(self, id, status, note=""):
        if status not in ("pending", "reviewed", "deferred"):
            raise Fault("无效复核状态")
        with self.ws.transaction():
            doc = self.ws.require("review", id)
            doc.update(status=status, note=clean_note(note, 3200, verbatim=True) if note else "", ts=now())
            if len(encode(doc)) > BUDGET - 180:
                raise Fault("复核内容与位置超过控制面单条预算，请分段记录")
            self.ws.put("review", id, doc)
            self.ws.emit("REVIEW_UPDATED", doc if len(encode(doc)) <= 3200 else {"id": doc["id"], "paged": True})
        return result("已更新复核状态", doc)
