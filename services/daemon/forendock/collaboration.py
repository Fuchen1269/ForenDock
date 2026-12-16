"""Case-local focus and durable interactive review. IPC carries only references."""
import time
from urllib.parse import parse_qsl, urlsplit

from .board import clean_note
from .protocol import Fault, encode, result
from .evidence import location
from .workspace import digest, key, now


class Collaboration:
    def __init__(self, ws, board):
        self.ws, self.board = ws, board

    def focus(self, uri, **locator):
        parts = urlsplit(uri)
        if parts.scheme == "vm":
            if parts.query or parts.fragment or parts.path or locator:
                raise Fault("仿真深链接应为 vm://节点名")
            vm = self.ws.require("vm", parts.netloc)
            self.ws.resolve(vm["uri"])
            doc = {"uri": uri, "node": vm["node"], "view": "vm"}
        else:
            if parts.fragment:
                raise Fault("定位请使用 offset、line、table")
            for name, value in parse_qsl(parts.query, keep_blank_values=True, strict_parsing=True):
                if name in locator or name not in ("offset", "line", "table") or not value:
                    raise Fault("无效或重复的定位参数")
                if name != "table":
                    if not value.isdecimal() or int(value) >= 2**53:
                        raise Fault("定位要求非负整数")
                    value = int(value)
                locator[name] = value
            pointer = parts._replace(query="").geturl()
            self.ws.resolve(pointer)
            node = self.ws.node(pointer)
            kind = node["kind"]
            if ((parts.scheme == "db" and kind != "sqlite")
                    or (parts.scheme == "pcap" and kind not in ("pcap", "pcapng"))):
                raise Fault("视图与文件类型不符")
            view = ("hex" if "offset" in locator and not locator.get("table") else
                    "sqlite" if kind == "sqlite" else "pcap" if kind in ("pcap", "pcapng") else
                    "image" if kind in ("jpeg", "png", "bmp", "gif") else
                    "text" if kind in ("text", "xml", "jsonl") or (kind == "unknown" and "line" in locator) else "hex")
            doc = {"uri": node["uri"], "view": view, **location(node, **locator)}
        self.ws.emit("FOCUS_ARTIFACT", doc)
        return result("已向工作台发送定位", doc, hints=["是否跳转由工作台的视角跟随开关决定"])

    def _record(self, doc):
        text_review = doc.get("kind")=="text"
        completed = doc["state"] != "WAITING_HUMAN"
        job = {"id": doc["id"], "origin": "human", "name": doc["question"][:80],
               "state": ("SUCCEEDED" if doc["state"] == "RESOLVED" else doc["state"]),
               "stage": "review" if text_review else "vision", "progress": 100 if completed else 0, "files": len(doc["uris"]),
               "done": len(doc["uris"]) if completed else 0, "created": doc["ts"],
               "updated": now(), "stages": {}, "cached": 0, "warnings": 0}
        self.ws.put("human", doc["id"], doc)
        self.ws.put("job", doc["id"], job)
        self.ws.emit("JOB_PROGRESS", job)
        self.ws.emit("HUMAN_RESOLVED" if completed else "ASK_HUMAN_TEXT" if text_review else "ASK_HUMAN_VISION", doc)
        if doc.get("qid"):
            q = self.ws.require("question", doc["qid"])
            restored = "STALE" if q.get("stale_reason") else "SUBMITTED" if q.get("answer_id") else "OPEN"
            q["state"] = restored if completed else "WAITING_HUMAN"
            self.ws.put("question", q["qid"], q)
            self.ws.emit("QUESTIONS_CHANGED", {"qid": q["qid"], "state": q["state"]})

    def ask(self, question, uris, qid=None):
        if not 1 <= len(uris) <= 4:
            raise Fault("请选择 1 至 4 张本案图片")
        images, digests = [], []
        for uri in uris:
            self.ws.resolve(uri)
            node = self.ws.node(uri)
            if node["kind"] not in ("jpeg", "png", "bmp", "gif") or node["uri"] in images:
                raise Fault("请选择不同的 JPEG、PNG、BMP 或 GIF 图片")
            if node["size"] > 32*1024**2 or "repair" in self.ws.get("analysis", node["uri"], {}).get("badges", []):
                raise Fault("协查图片须为 32 MiB 内的可预览图片，头部破损时请选择修复派生件")
            images.append(node["uri"])
            digests.append(node["sha256"])
        doc = {"id": key(), "question": clean_note(question), "uris": images, "qid": qid,
               "image_sha256": digests, "state": "WAITING_HUMAN", "ts": now()}
        if len(encode(doc)) > 2200:
            raise Fault("请缩短问题或减少图片数量")
        with self.ws.transaction():
            if qid and self.ws.require("question", qid)["state"] == "WAITING_HUMAN":
                raise Fault("本题已有未完成的协查")
            self._record(doc)
        return result("等待人工识图", doc)

    def review(self, question, uris=None, qid=None, *, investigation=None, task_id=None):
        with self.ws.transaction():
            if qid and self.ws.require("question",qid)["state"]=="WAITING_HUMAN":
                raise Fault("本题已有未完成的协查")
            sources = [self.ws.node(uri) for uri in uris or ()]
            pointers = [node["uri"] for node in sources]
            if len(set(pointers))!=len(pointers):
                raise Fault("请勿重复指定来源")
            for uri in pointers:
                self.ws.resolve(uri)
            doc = dict(id=key(),kind="text",question=clean_note(question),uris=pointers,qid=qid,
                       source_sha256=[node["sha256"] for node in sources],state="WAITING_HUMAN",ts=now())
            if investigation:
                doc.update(investigation=investigation,task_id=task_id)
            if len(encode(doc))>2200:
                raise Fault("协查指针超出事件容量，请从调查回执查看完整来源")
            self._record(doc)
        return result("等待人工文字复核",doc)

    def list(self, cursor=0, state=None):
        return result("协查记录", self.ws.listing("human", cursor, state=state, newest=True))

    def get(self, id, timeout=0):
        until = time.monotonic() + min(timeout, 20)
        with self.ws.changed:
            while True:
                doc = self.ws.require("human", id)
                left = until-time.monotonic()
                if doc["state"] != "WAITING_HUMAN" or left <= 0:
                    return result("协查状态", doc)
                self.ws.changed.wait(left)

    def respond(self, id, text=None):
        with self.ws.transaction():
            doc = self.ws.require("human", id)
            if doc["state"] != "WAITING_HUMAN":
                raise Fault("协查已经结束")
            if text is not None:
                doc.update(state="RESOLVED", text=clean_note(text, 480))
                for uri,sha in zip(doc["uris"],doc.get("source_sha256",doc.get("image_sha256",())),strict=True):
                    if digest(self.ws.resolve(uri))!=sha:
                        raise Fault("人工复核的来源已改变，请取消后重新发起")
                tag = "人工文字复核" if doc.get("kind")=="text" else "人工识图"
                clue = self.board.add(doc["text"], next(iter(doc["uris"]),None),tag=tag,qid=doc.get("qid"))
                doc["clue"] = clue["data"]["id"]
            else:
                doc.update(state="CANCELLED")
            doc["ended"] = now()
            self._record(doc)
        return result("协查已结束", doc)
