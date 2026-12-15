"""Transport-neutral RPC method router."""
from .agents import AgentBridge
from .builtins import catalog
from .board import Blackboard
from .questions import Questions
from .collaboration import Collaboration
from .reports import Reports
from .engine import ProcessingCore
from .settings import SettingsCenter
from .microtools import Microtools
from .mobile.service import MobileService
from .gate import AnswerGate
from .native.database import DatabaseService
from .protocol import Fault, validate
from .tool_hub import ToolHub
from .simulation import Simulation
from .workspace import CaseWorkspace


class Service:
    def __init__(self, root, *, shared=None, watch=False, **tool_options):
        self.ws = CaseWorkspace(root, shared.root if shared else None)
        self.settings = SettingsCenter(self.ws, shared)
        self.board = Blackboard(self.ws)
        self.tools = ToolHub(self.ws, settings=self.settings, **tool_options)
        self.engine = ProcessingCore(self.ws, self.board, self.settings, watch, tools=self.tools)
        self.board.on_password = self.engine.unlock_pending
        self.mobile = MobileService(self.ws, self.engine)
        self.database = DatabaseService(self.ws)
        self.gate = AnswerGate(self.ws, self.engine.file_hash)
        self.vm = Simulation(self.ws, self.tools)
        self.micro = Microtools(self.ws, self.settings, self.engine.file_hash)
        self.questions = Questions(self.ws, self.gate)
        self.reports = Reports(self.ws)
        self.collab = Collaboration(self.ws, self.board)
        self.agents = AgentBridge(self.ws, self.tools)
        self.handlers = {
            "skills.list": self.agents.skills,
            "skills.get": self.agents.skill,
            "agent.command": self.agents.command,
            "agent.setup": self.agents.setup,
            "agent.task": self.agents.task,
            "agent.list": self.agents.list,
            "agent.update": self.agents.update,
            "questions.list": self.questions.list,
            "questions.import": self.questions.ingest,
            "answer.verify": self.questions.verify,
            "answer.submit": self.questions.submit,
            "answer.list": self.questions.answers,
            "report.preview": self.reports.preview,
            "report.export": self.reports.export,
            "human.ask": self.collab.ask,
            "human.get": self.collab.get,
            "human.list": self.collab.list,
            "human.respond": self.collab.respond,
            "human.cancel": self.collab.respond,
            "focus": self.collab.focus,
            "micro.run": self.micro.run,
            "vm.detail": self.vm.detail,
            "vm.plan": self.vm.plan,
            "vm.list": self.vm.list,
            "vm.control": self.vm.control,
            "tools.native": catalog,
            "tools.all": self.tools.probe_all,
            "tools.run": lambda **kw: self.engine.external("run", **kw),
            "tools.launch": lambda **kw: self.engine.external("launch", **kw),
            "settings.get": self.settings.get,
            "settings.update": self.settings.update,
            "settings.reset": self.settings.reset,
            "case.import": self.engine.submit,
            "job.get": self.engine.get,
            "job.list": self.engine.list,
            "job.cancel": self.engine.cancel,
            "job.retry": self.engine.retry,
            "imports.scan": self.engine.scan,
            "manifest.get": self.engine.index.manifest,
            "analysis.stats": self.engine.index.stats,
            "analysis.search": self.engine.index.search,
            "analysis.detail": self.engine.index.detail,
            "analysis.timeline": self.engine.index.timeline.search,
            "mobile.inventory": self.mobile.inventory,
            "mobile.messages": self.mobile.messages,
            "mobile.history": self.mobile.history,
            "mobile.diff": self.mobile.diff,
            "mobile.trace": self.mobile.trace,
            "mobile.decide": self.mobile.decide_rpc,
            "mobile.template": self.mobile.template,
            "mobile.ledger": self.mobile.ledger,
            "mobile.benchmark": self.mobile.benchmark,
            "sql.schema": self.database.describe,
            "sql.query": self.database.query,
            "sql.finance": self.database.finance,
            "gate.compute": self.gate.compute,
            "case.status": lambda: self.ws.status(self.settings.current()["timezone"]),
            "vfs.list": self.ws.nodes,
            "vfs.resolve": self.ws.resolve_rpc,
            "events.poll": self.ws.poll,
            "tools.list": self.tools.list,
            "tools.probe": self.tools.probe,
            "tools.set_path": self.tools.set_path,
            "clue.add": self.board.add,
            "clue.list": self.board.list,
            "clue.delete": self.board.delete,
            "review.list": self.board.reviews,
            "archive.unlock": self.engine.unlock,
            "disk.extract": self.engine.extract,
            "review.update": self.board.update,
        }

    def call(self, method, params=None):
        params = {} if params is None else params
        validate(method, params)
        if method not in self.handlers:
            raise Fault("方法未启用", -32601)
        return self.handlers[method](**params)

    def close(self):
        self.engine.close()
        self.ws.close()
