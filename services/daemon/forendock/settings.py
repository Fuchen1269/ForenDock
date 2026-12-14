"""Global defaults plus project-local overrides. Configuration never contacts endpoints."""
import json
import re
import threading
from pathlib import Path
from urllib.parse import urlsplit

from .protocol import Fault, encode, result
from .workspace import atomic_write

DEFAULTS = {"workers": 4, "timezone": "UTC+08:00", "export_format": "csv", "agent": "codex",
            "endpoint": "http://127.0.0.1:11434", "model": "", "watch_imports": True,
            "projects_dir": "projects", "follow_agent": True}
AGENTS = ("codex", "claude-code", "opencode", "pi")


def validate(patch, scope):
    if not isinstance(patch, dict) or patch.keys() - DEFAULTS.keys():
        raise Fault("不支持的设置项")
    for name, value in patch.items():
        if type(value) is not type(DEFAULTS[name]):
            raise Fault(f"设置类型有误 {name}")
        if isinstance(value, str) and (len(value.encode()) > 360 or (value and not value.isprintable())):
            raise Fault("设置内容无效")
        if name == "workers" and not 1 <= value <= 16:
            raise Fault("并发度范围 1–16")
        if name == "timezone" and not re.fullmatch(r"UTC[+-](?:(?:0\d|1[0-3]):(?:00|15|30|45)|14:00)", value):
            raise Fault("使用 UTC+08:00 形式的固定偏移量")
        if name == "agent" and value not in AGENTS:
            raise Fault("未知宿主")
        if name == "export_format" and value not in {"csv", "json", "txt"}:
            raise Fault("答案格式支持 csv、json 或 txt")
        if name == "endpoint":
            parsed = urlsplit(value)
            if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username
                    or parsed.password or parsed.query or parsed.fragment or "@" in parsed.netloc):
                raise Fault("端点必须为不含凭据和查询参数的 HTTP(S) URL")
            try:
                parsed.port
            except ValueError as exc:
                raise Fault("端点端口无效") from exc
        if name == "projects_dir" and (scope != "global" or not re.fullmatch(r"[\w-]{1,64}", value)
                                       or value in {"trash", "exports"}):
            raise Fault("项目根目录须为工作区内新建项目使用的单层目录名")


class GlobalSettings:
    def __init__(self, root):
        self.root = Path(root)
        self.path = self.root / "settings.json"
        self.lock = threading.RLock()
        if self.path.is_symlink():
            raise Fault("设置路径不能为链接")
        doc = json.loads(self.path.read_bytes()) if self.path.exists() else {}
        self.values, self.paths = doc.get("values", {}), doc.get("paths", {})
        validate(self.values, "global")

    def store(self, values=None, paths=None):
        with self.lock:
            doc = {"values": values if values is not None else self.values,
                   "paths": paths if paths is not None else self.paths}
            atomic_write(self.path, encode(doc))
            self.values, self.paths = doc["values"], doc["paths"]

    def current(self):
        with self.lock:
            return {**DEFAULTS, **self.values}


class SettingsCenter:
    def __init__(self, ws, shared=None):
        self.ws = ws
        self.shared = shared or GlobalSettings(ws.root)

    def current(self):
        return {**self.shared.current(), **self.ws.get("settings", "values", {})}

    def get(self, scope="case"):
        if scope not in ("global", "case"):
            raise Fault("设置范围应为 global 或 case")
        data = self.shared.current() if scope == "global" else self.current()
        return result("设置中心", {"scope": scope, "values": data, "root": str(self.shared.root),
                                "case_root": str(self.ws.root),
                                "overrides": list(self.ws.get("settings", "values", {}))})

    def update(self, patch, scope="case", *, reset=False):
        if scope not in ("global", "case"):
            raise Fault("无效设置范围")
        validate(patch, scope)
        if scope == "global":
            with self.shared.lock:
                self.shared.store({} if reset else {**self.shared.values, **patch},
                                  {} if reset else None)
        else:
            with self.ws.transaction():
                values = self.ws.get("settings", "values", {})
                self.ws.put("settings", "values", {} if reset else {**values, **patch})
                if reset:
                    self.ws.db.execute("DELETE FROM docs WHERE topic IN ('paths','probes')")
        self.ws.emit("SETTINGS_CHANGED", {"scope": scope, "fields": list(patch), "reset": reset})
        return self.get(scope)

    def reset(self, scope="case"):
        return self.update({}, scope, reset=True)
