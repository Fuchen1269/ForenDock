"""Transport-neutral RPC method router."""
from .board import Blackboard
from .gate import AnswerGate
from .native.database import DatabaseService
from .protocol import Fault, validate
from .tools import ToolRegistry
from .workspace import CaseWorkspace


class Service:
    def __init__(self, root, **tool_options):
        self.ws = CaseWorkspace(root)
        self.board = Blackboard(self.ws)
        self.tools = ToolRegistry(self.ws, **tool_options)
        self.database = DatabaseService(self.ws)
        self.gate = AnswerGate(self.ws)
        self.handlers = {
            "sql.query": self.database.query,
            "sql.finance": self.database.finance,
            "gate.compute": self.gate.compute,
            "case.status": self.ws.status,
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
            "review.update": self.board.update,
        }

    def call(self, method, params=None):
        params = {} if params is None else params
        validate(method, params)
        if method not in self.handlers:
            raise Fault("方法未启用", -32601)
        return self.handlers[method](**params)

    def close(self):
        self.ws.close()
