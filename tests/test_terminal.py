"""Case-local, typed right-panel queries with explicit current-file substitution."""
import tempfile
import unittest
from pathlib import Path

from forendock.project_hub import ProjectHub
from forendock.protocol import BUDGET, Fault, encode
from scripts.gen_fixtures import OUTPUT


class TerminalCommands(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.hub = ProjectHub(self.root/"cases", watch=False)
        self.addCleanup(self.hub.close)
        self.ws = self.hub.services[self.hub.active].ws
        self.db = self.ws.register(OUTPUT/"sample/ledger.sqlite", kind="sqlite")["uri"]

    def parse(self, text, current=None):
        args = {"text": text}
        if current is not None:
            args["current"] = current
        reply = self.hub.call("agent.command", args)
        self.assertLessEqual(len(encode(reply["data"])), BUDGET)
        return reply["data"]

    def test_help_lists_the_actual_typed_surface(self):
        commands = self.parse("fdock help")
        self.assertIn("disk", commands)
        self.assertIn("unlock", commands["archive"])
        self.assertNotIn("project", commands)
        self.assertNotIn("mcp", commands)
        for label, verbs in commands.items():
            help_entry = self.parse(f"{label} --help")
            self.assertEqual(list(help_entry), verbs)
        self.assertNotIn("launch", self.parse("tools --help"))
        self.assertNotIn("update", self.parse("fdock help settings"))
        self.assertNotIn("password", self.parse("help unlock")["unlock"])
        for text in ["help project", "agent command ping", "fdock tools run tsk @current", "fdock project list",
                     "fdock status | cat", "fdock search --filter 'broken", "focus @current --offset invalid",
                     "disk extract @current bad", "disk extract @current -1", "ask-human 识读 --uris null"]:
            with self.subTest(text=text), self.assertRaises(Fault):
                self.parse(text, self.db)

    def test_aliases_queries_quoted_literals_and_paging(self):
        for text, target in [("./fdock stats", "analysis.stats"), ("fdock jobs", "job.list"),
                             ("search --uri @current", "analysis.search"), ("timeline --uri @current", "analysis.timeline"),
                             ("fdock manifest --uri @current", "manifest.get"), ("schema @current", "sql.schema"),
                             ("fdock review list", "review.list"), ("vfs resolve @current", "vfs.resolve")]:
            with self.subTest(text=text):
                request = self.parse(text, self.db)
                self.assertEqual(request["method"], target)
                if "@current" in text:
                    self.assertEqual(request["params"]["uri"], self.db)
                self.assertLessEqual(len(encode(self.hub.call(target, request["params"])["data"])), BUDGET)
        sql = "SELECT count(*) AS n, '@current' AS label FROM transfers"
        query = self.parse(f'fdock sql query @current "{sql}"', self.db)
        self.assertEqual(query["params"], {"uri": self.db, "sql": sql})
        self.assertEqual(self.hub.call(query["method"], query["params"])["data"]["rows"], [[4, "@current"]])
        note = self.parse("clue add 'line 1; @current' --uri @current", self.db)
        self.assertEqual(note["params"], {"uri": self.db, "text": "line 1; @current"})
        self.assertFalse(self.ws.docs("clue"))
        self.assertEqual(self.parse("search --filter @current")["params"], {"filter": "@current"})
        self.assertEqual(self.parse("fdock ask-human 识读 @current", self.db)["params"]["uris"], [self.db])
        self.assertEqual(self.parse("disk extract @current 0x140", self.db)["params"]["offset"], 320)
        self.assertEqual(self.parse("focus @current --offset 0x20", self.db)["params"]["offset"], 32)
        self.assertEqual(self.parse("focus @current --offset 010", self.db)["params"]["offset"], 10)

    def test_explicit_archive_prompt_and_no_stale_binding(self):
        archive = self.ws.register(OUTPUT/"sample/sealed.zip", kind="zip")["uri"]
        for command in ("unlock @current", "fdock archive unlock @current"):
            self.assertEqual(self.parse(command, archive),
                             {"method": "archive.unlock", "params": {"uri": archive}})
        for text, current in (("unlock @current", None), ("archive unlock @current extra", archive),
                              ("unlock @current", self.db), ("schema @current", None),
                              ("vfs resolve @current", "file:///not-case"), ("schema @current", archive+"?invalid")):
            with self.assertRaises(Fault):
                self.parse(text, current)
        self.assertFalse(self.ws.docs("job"))
        self.hub.create("隔离终端")
        with self.assertRaises(Fault):
            self.parse("fdock search --uri @current", self.db)
        path = self.root/"fresh.csv"
        path.write_text("id,n\n1,16\n")
        current = self.hub.services[self.hub.active].ws.register(path)["uri"]
        path.write_text("id,n\n1,160\n")
        with self.assertRaises(Fault):
            self.parse("timeline --uri @current", current)
