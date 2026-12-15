"""One capability catalog for CLI parsing and MCP discovery."""
from __future__ import annotations

import time

from .ipc import call
from .protocol import METHODS, Fault, result, validate

GROUPS = {
    "project": ("项目管理，案件会话不可切换项目", "project"),
    "case": ("案件状态、检材导入、清单、回流及事件轮询", "case manifest imports events"),
    "job": ("查看导入进度、取消或重试", "job"),
    "analyze": ("赛道统计、实体检索和时间线。timeline 的 since 和 until 均含端点，使用 Unix 或带时区的 ISO 时间", "analysis"),
    "vfs": ("只读文件索引及本案指针", "vfs"),
    "tools": ("工具目录及可用性", "tools"),
    "settings": ("全局与本案设置", "settings"),
    "micro": ("编码、时钟、摘要与嵌套结构。background 强制后台复算文件摘要，返回 job 时用 job.get 查看", "micro"),
    "sql": ("同案只读 SELECT 汇总或按整数分核算资金", "sql"),
    "focus": ("向桌面发送文件定位，offset 从 0 开始，line 从 1 开始", "focus"),
    "clue": ("钉入、检索普通线索及其来源", "clue"),
    "review": ("查看或标记人工复核项", "review"),
    "archive": ("对选定 ZIP 使用已知口令，口令仅在交互提示中输入", "archive"),
    "disk": ("按本案 FAT 目录项的字节偏移提取成员并索引", "disk"),
    "ask-human": ("以本案图片 URI 发起人工协查，wait 默认真，timeout 单位秒", "human.ask"),
    "human": ("查看人工协查及结果", "human"),
    "mobile": ("移动来源覆盖、消息检索、WAL 历史、多源对账、溯源、裁决、模板、资金精算与五路评测", "mobile"),
    "questions": ("导入或按赛道筛选赛题，每行一题", "questions"),
    "gate": ("复算哈希、北京时间、秒差与金额", "gate"),
    "answer": ("验证或提交答案，规则来自题干，提交时提供来源与方法", "answer"),
    "agent": ("按宿主读取协同队列、领取或完成任务", "agent"),
    "skills": ("浏览本地竞赛技能", "skills"),
    "vm": ("差分仿真预演与互斥控制", "vm"),
    "report": ("分页查看解题记录，导出 md、csv、txt 或 json", "report"),
}
ACTIONS = {name: {} for name in GROUPS}
for group, (_, categories) in GROUPS.items():
    for method in METHODS:
        family, _, action = method.partition(".")
        if method == "human.ask" and group == "human":
            continue
        if method in categories.split() or family in categories.split():
            label = {"manifest.get": "manifest", "imports.scan": "scan",
                     "events.poll": "events", "focus": "open"}.get(method, action)
            ACTIONS[group][label] = method

# Project administration, host execution and human judgements remain explicit desktop/CLI actions.
MCP_EXCLUDE = {"project.delete", "project.archive", "project.export", "settings.reset", "settings.update",
               "tools.set_path", "tools.probe", "tools.all", "tools.launch", "tools.run", "agent.command", "agent.setup",
               "human.respond", "human.cancel", "archive.unlock"}
SIMPLE = {"gate", "micro", "focus", "ask-human"}


def fields(method):
    spec = METHODS[method].copy()
    if method == "archive.unlock":
        # The CLI prompts on the controlling terminal. Never put passwords in argv.
        spec.pop("password")
    if method == "human.ask":
        spec.update({"wait?": "boolean", "timeout?": "integer"})
    return spec


def execute(root, method, params, *, project=None, cancelled=None):
    params = params.copy()
    if method == "human.ask":
        wait = params.pop("wait", True)
        timeout = params.pop("timeout", 240)
        if type(wait) is not bool or type(timeout) is not int or not 0 <= timeout <= 86400:
            raise Fault("等待方式或超时秒数无效")
        if project is None:
            project = call(root, "case.status")["data"].get("project")
    validate(method, params)
    if cancelled and cancelled.is_set():
        raise Fault("已取消本地等待", -32800)
    reply = call(root, method, params, timeout=90, project=project)
    if method != "human.ask" or not wait:
        return reply
    ident = reply["data"]["id"]
    deadline = time.monotonic()+timeout
    while reply["data"]["state"] == "WAITING_HUMAN":
        if cancelled and cancelled.is_set():
            raise Fault("已停止等待，协查记录保留在本案", -32800)
        left = deadline-time.monotonic()
        if left <= 0:
            return result("等待超时，协查仍在队列中", reply["data"],
                          hints=[f"使用 fdock human get {ident} 查看后续回复"])
        reply = call(root, "human.get", {"id": ident, "timeout": min(2, int(left)+1)}, project=project)
    return reply


def failure(exc):
    return result(str(exc)[:280] if isinstance(exc, Fault) else "参数或输入格式错误",
                  {"error": getattr(exc, "code", -32602)}, hints=["运行 fdock help 查看命令"])
