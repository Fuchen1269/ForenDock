"""Transport-neutral RPC method router."""
from .agents import AgentBridge
from .investigation import Investigation
from .builtins import catalog
from .board import Blackboard
from .questions import Questions
from .collaboration import Collaboration
from .reports import Reports
from .engine import ProcessingCore
from .settings import SettingsCenter
from .structure import Inspection
from .microtools import Microtools
from .mobile.service import MobileService
from .mobile.activity import Activity
from .mobile.handoff import Handoff
from .mobile.ledger_proof import LedgerProof
from .gate import AnswerGate
from .native.database import DatabaseService
from .protocol import Fault, validate
from .audiovisual.jobs import MediaJobs
from .tool_hub import ToolHub
from .tool_order import Orders
from .simulation import Simulation
from .workspace import CaseWorkspace


class Service:
    def __init__(self, root, *, shared=None, watch=False, **tool_options):
        self.ws = CaseWorkspace(root, shared.root if shared else None)
        self.settings = SettingsCenter(self.ws, shared)
        self.board = Blackboard(self.ws)
        self.tools = ToolHub(self.ws, settings=self.settings, **tool_options)
        self.engine = ProcessingCore(self.ws, self.board, self.settings, watch, tools=self.tools)
        self.orders = Orders(self.ws)
        self.tools.process_output = lambda node:self.engine._parse(node,[],lambda:None)[1]
        self.board.on_password = self.engine.unlock_pending
        self.mobile = MobileService(self.ws, self.engine)
        from .mobile.template_jobs import TemplateJobs
        self.mapping = TemplateJobs(self.mobile)
        self.inspection = Inspection(self.ws,self.mobile.store)
        self.activity = Activity(self.ws,self.mobile.store,self.settings)
        self.ledger = LedgerProof(self.ws, self.mobile.store)
        self.handoff = Handoff(self.ws, self.mobile.store)
        self.database = DatabaseService(self.ws)
        self.gate = AnswerGate(self.ws, self.engine.file_hash)
        self.vm = Simulation(self.ws, self.tools)
        self.micro = Microtools(self.ws, self.settings, self.engine.file_hash)
        self.questions = Questions(self.ws, self.gate)
        self.reports = Reports(self.ws)
        self.collab = Collaboration(self.ws, self.board)
        self.agents = AgentBridge(self.ws, self.tools)
        self.media = MediaJobs(self.engine)
        self.engine.resumable["media"] = self.media
        self.investigation = Investigation(self)
        self.engine.resumable["investigation"] = self.investigation
        self.handlers = {
            "investigation.list": self.investigation.list,
            "investigation.verify": self.investigation.verify,
            "investigation.start": self.investigation.start,
            "investigation.get": self.investigation.get,
            "investigation.review": self.investigation.review,
            "investigation.sign": self.investigation.sign,
            "human.review": self.collab.review,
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
            "answer.evidence": self.questions.evidence,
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
            "tools.orders": self.orders.list,
            "tools.order": self.orders.get,
            "tools.finish": self.orders.finish,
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
            "job.pause": self.engine.pause,
            "job.resume": self.engine.resume,
            "job.cancel": self.engine.cancel,
            "job.retry": self.engine.retry,
            "imports.scan": self.engine.scan,
            "manifest.get": self.engine.index.manifest,
            "analysis.structure": self.inspection.read,
            "analysis.stats": self.engine.index.stats,
            "analysis.progress": self.mobile.progress,
            "analysis.coverage": self.mobile.coverage,
            "analysis.find": self.engine.search.start,
            "analysis.found": self.engine.search.results,
            "analysis.search": self.engine.index.search,
            "analysis.detail": self.engine.index.detail,
            "activity.groups": self.activity.groups,
            "activity.events": self.activity.events,
            "activity.roster": self.activity.roster,
            "activity.get": self.activity.get,
            "analysis.timeline": self.engine.index.timeline.search,
            "ledger.certify": self.ledger.certify,
            "ledger.inspect": self.ledger.inspect,
            "handoff.inspect": self.handoff.inspect,
            "handoff.apply": self.handoff.apply,
            "handoff.revert": self.handoff.revert,
            "handoff.list": self.handoff.list,
            "handoff.contribution": self.handoff.contribution,
            "mobile.inventory": self.mobile.inventory,
            "mobile.threads": self.mobile.threads,
            "mobile.messages": self.mobile.messages,
            "mobile.history": self.mobile.history,
            "mobile.diff": self.mobile.diff,
            "mobile.links": self.mobile.links,
            "mobile.trace": self.mobile.trace,
            "mobile.decide": self.mobile.decide_rpc,
            "mobile.template": self.mobile.template,
            "mobile.ledger": self.mobile.ledger,
            "mobile.benchmark": self.mobile.benchmark,
            "sql.recover": self.engine.recovery.start,
            "sql.recovered": self.engine.recovery.results,
            "sql.integrity": self.database.integrity,
            "sql.commits": self.database.commits,
            "sql.snapshot": self.database.snapshot,
            "sql.extract": self.database.extract,
            "sql.locate": self.database.locate,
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
            "archive.extract": self.engine.expand,
            "archive.unlock": self.engine.unlock,
            "disk.extract": self.engine.extract,
            "media.status": self.media.status,
            "media.inspect": self.media.store.inspect,
            "media.process": self.media.process,
            "media.attach": self.media.attach,
            "media.record": self.media.store.record,
            "media.review": self.media.store.review,
            "media.search": self.media.store.search,
            "media.similar": self.media.store.similar,
            "media.places": self.media.places,
            "disk.plan": self.engine.images.plan,
            "disk.scan": self.engine.images.scan,
            "disk.contents": self.engine.images.contents,
            "disk.materialize": self.engine.images.materialize,
            "review.update": self.board.update,
        }

    def call(self, method, params=None):
        params = {} if params is None else params
        validate(method, params)
        if method not in self.handlers:
            raise Fault("方法未启用", -32601)
        if method in {"questions.list", "answer.list", "answer.submit", "answer.verify", "answer.evidence", "report.preview", "report.export",
                      "media.places", "media.inspect", "analysis.search", "analysis.detail", "analysis.timeline", "analysis.stats", "manifest.get"}:
            from .mobile.validity import reconcile_inputs
            reconcile_inputs(self.ws)
        return self.handlers[method](**params)

    def close(self):
        self.engine.close()
        self.ws.close()
