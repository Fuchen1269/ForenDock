"""Case registry and scoped local capabilities. One active desktop, many independent cases."""
from __future__ import annotations

import json
import re
import secrets
import threading
from collections import Counter
from pathlib import Path

from .board import clean_note
from .case_package import export_case
from . import delivery
from .engine import demo_catalog
from .questions import DEMO_QUESTIONS
from .ipc import DESCRIPTOR
from .protocol import ROOT, Fault, encode, page, result, validate
from .service import Service
from .settings import GlobalSettings
from .workspace import atomic_write, key, now, private_dir

SCOPED_DENY = {"media.process", "media.record", "media.review", "tools.finish", "investigation.sign", "settings.update", "settings.reset", "tools.set_path", "tools.launch", "archive.unlock",
               "tools.run", "human.respond", "human.cancel", "agent.setup", "tools.all", "tools.probe"}


class ProjectHub:
    def __init__(self, root, *, watch=True):
        root = Path(root).expanduser()
        if root.is_symlink():
            raise Fault("项目中心不能使用符号链接")
        self.root = private_dir(root.resolve())
        self.registry = self.root / "projects.json"
        self.global_settings = GlobalSettings(self.root)
        self.lock = threading.RLock()
        self.services, self.tokens, self.connections = {}, {}, Counter()
        self.channel = None
        self.watch = watch
        if self.registry.is_symlink():
            raise Fault("项目清单路径无效")
        doc = json.loads(self.registry.read_bytes()) if self.registry.exists() else {}
        self.records, self.active = doc.get("records", {}), doc.get("active")
        for id in self.records:
            self._path(id)
        self.management = {"project.list": self.list, "project.create": self.create,
                           "project.open": self.open, "project.edit": self.edit,
                           "project.archive": self.archive, "project.delete": self.delete,
                           "project.export": export_case, "project.demo": self.demo,
                           "project.packages": delivery.packages, "project.verify": delivery.verify}
        if not self.records:
            self.create("本地案件")
        else:
            self._service(self.active)

    def _path(self, id):
        if id not in self.records or not re.fullmatch(r"[0-9a-f]{16}", id):
            raise Fault("项目不存在")
        folder = self.records[id]["folder"]
        if not re.fullmatch(r"[\w-]{1,64}", folder):
            raise Fault("项目位置异常")
        path = self.root / folder / id
        if path.resolve() != path or path.is_symlink():
            raise Fault("项目位置异常")
        return path

    def _save(self):
        atomic_write(self.registry, encode({"active": self.active, "records": self.records}))

    def _bind(self, id):
        if self.channel:
            token = self.tokens.setdefault(id, secrets.token_hex(32))
            atomic_write(self._path(id) / DESCRIPTOR, encode({**self.channel, "auth": token, "scope": "case"}))

    def bind_channel(self, descriptor):
        with self.lock:
            self.channel = {k: v for k, v in descriptor.items() if k != "auth"}
            for id in self.services:
                self._bind(id)

    def _service(self, id):
        path = self._path(id)
        if self.records[id]["archived"]:
            raise Fault("案件已封存，请先解除封存")
        if id not in self.services:
            if not path.is_dir():
                raise Fault("案件目录缺失，拒绝创建空库")
            self.services[id] = Service(path, shared=self.global_settings, watch=self.watch)
            self._bind(id)
        return self.services[id]

    def _release(self, id):
        service = self.services.get(id)
        if self.connections[id] or (service and service.engine.busy):
            raise Fault("案件仍有活动请求或任务，请在完成后再封存")
        self.tokens.pop(id, None)
        if service:
            self.services.pop(id).close()
        if self.channel:
            (self._path(id) / DESCRIPTOR).unlink(missing_ok=True)

    def close(self):
        with self.lock:
            for id, service in list(self.services.items()):
                service.close()
                if self.channel:
                    (self._path(id) / DESCRIPTOR).unlink(missing_ok=True)
            self.tokens.clear()
            self.services.clear()

    def call(self, method, params=None, *, capability=None, project=None):
        params = {} if params is None else params
        validate(method, params)
        with self.lock:
            case_id = self.active
            if capability is not None:
                case_id = next((i for i, token in self.tokens.items()
                                if secrets.compare_digest(token.encode(), capability.encode())), None)
                if (not case_id or method.startswith("project.") or method in SCOPED_DENY
                        or (method == "vm.control" and params.get("actor") != "agent")):
                    raise Fault("案件授权不允许此操作", -32003)
            if project is not None and project != case_id:
                raise Fault("案件已切换，请刷新后重试", -32005)
            if method in ("project.export","project.packages","project.verify"):
                # Pin only the selected service for this potentially large snapshot.
                case_id = params["id"]
            elif method in self.management:
                return self.management[method](**params)
            service = self._service(case_id)
            if capability is not None and method == "case.import":
                source = service.ws.import_root(params["path"])
                if not (source.is_relative_to(service.ws.raw) or source.is_relative_to(service.ws.imports)):
                    raise Fault("案件会话仅可导入本案原件或回流目录", -32003)
            if capability is not None and method == "job.retry":
                if service.ws.get("tool_source", params["id"]):
                    raise Fault("外部操作需由工作台发起", -32003)
                source = service.ws.get("job_source", params["id"])
                if source:
                    path = service.ws.import_root(source)
                    if not (path.is_relative_to(service.ws.raw) or path.is_relative_to(service.ws.imports)):
                        raise Fault("案件会话不能重试外部路径导入", -32003)
            record = self.records[case_id].copy()
            self.connections[case_id] += 1
        try:
            if method in ("project.export","project.packages","project.verify"):
                return self.management[method](self.root,service,record,**{k:v for k,v in params.items() if k!="id"})
            reply = service.call(method, params)
            if method == "case.status":
                reply["data"].update(project=case_id, name=record["name"])
            return reply
        finally:
            with self.lock:
                self.connections[case_id] -= 1

    def list(self, cursor=0, archived=True):
        rows = [item for item in self.records.values() if archived or not item["archived"]]
        return result("项目列表", dict(page(rows[cursor:], cursor), active=self.active))

    def create(self, name, description=""):
        id = key()
        folder = self.global_settings.current()["projects_dir"]
        record = {"id": id, "folder": folder, "name": clean_note(name, 120),
                  "description": clean_note(description, 480) if description else "",
                  "created": now(), "archived": False}
        base = private_dir(self.root / folder)
        (base / id).mkdir(mode=0o700)
        self.records[id] = record
        return self.open(id)

    def open(self, id):
        service = self._service(id)
        self.active = id
        self._save()
        service.ws.emit("CASE_CHANGED", {"id": id})
        return result("已切换案件", self.records[id], service.ws.root)

    def edit(self, id, name, description=None):
        self._path(id)
        changes = {"name": clean_note(name, 120)}
        if description is not None:
            changes["description"] = clean_note(description, 480) if description else ""
        self.records[id].update(changes)
        self._save()
        return result("项目信息已更新", self.records[id])

    def archive(self, id, restore=False):
        self._path(id)
        if self.active == id and not restore:
            raise Fault("请先切换至其他案件再封存")
        if not restore:
            self._release(id)
        self.records[id]["archived"] = not restore
        self._save()
        return result("已解除封存" if restore else "已封存", self.records[id])

    def delete(self, id, confirm):
        src = self._path(id)
        record = self.records[id]
        if id == self.active or not record["archived"] or confirm != record["name"]:
            raise Fault("仅可移除已封存案件，并须提供准确案件名")
        self._release(id)
        dest = private_dir(self.root / "trash") / id
        if dest.exists() or dest.is_symlink():
            raise Fault("回收位置冲突")
        src.rename(dest)
        del self.records[id]
        try:
            self._save()
        except BaseException:
            dest.rename(src)
            self.records[id] = record
            raise
        return result("已移入回收目录，原件未改动", {"id": id}, dest)

    def demo(self):
        source = ROOT / "tests/fixtures/sample"
        catalog = demo_catalog(source)
        demo = next((r for r in self.records.values() if r.get("demo") and not r["archived"]), None)
        if demo:
            # A local .app and a source checkout ship the same synthetic inputs at
            # different absolute paths. Reopening must preserve the registered URIs.
            old = self._service(demo["id"]).ws.get("demo", "source")
            if old and old != str(source):
                prior = Path(old)
                if demo_catalog(prior) != catalog:
                    raise Fault("已有演示案件与当前样本版本不同，请先封存旧演示案件")
                source = prior
            self.open(demo["id"])
        else:
            self.create("数证杯 · 七赛道演示", "本地合成检材，可重复导入")
            self.records[self.active]["demo"] = True
            self._save()
        service = self._service(self.active)
        if not service.ws.docs("question", limit=1):
            service.questions.ingest(DEMO_QUESTIONS)
        job = service.engine.submit(str(source), origin="demo", catalog=catalog)
        service.ws.put("demo", "source", str(source))
        return result("已打开演示案件", {"project": self.active, "job": job["data"]})
