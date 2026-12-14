"""Check user-facing entry points against the actual catalog and local daemon."""
import re
import shlex
import unittest

from forendock.agents import local_skills
from forendock.builtins import CATALOG
from forendock.protocol import ROOT, SPEC
from forendock.tool_hub import CATEGORIES, DOMAINS, GUI, PREPARE_ONLY
from forendock.tools import CLI_FORMATS
from tests.live_session import LiveSession

DOCS = (ROOT / "README.md", ROOT / "docs/TOOLCHAIN.md", ROOT / "skills/README.md")


class Documentation(unittest.TestCase):
    def test_catalog_and_adapter_policies(self):
        toolchain = DOCS[1].read_text()
        names = set(re.findall(r"`([^`\n]+)`", toolchain))
        for name in [*CATEGORIES, *DOMAINS, *(item.id for item in CATALOG)]:
            self.assertIn(name, names)
        rows = [r.split("|") for r in toolchain.splitlines() if r.startswith("|")]
        for item in CATALOG:
            self.assertTrue(any(f"`{item.id}`" in r[3] and f"`{item.category}`" in r[1]
                                for r in rows if len(r) == 5))
        for tool_id in CLI_FORMATS:
            self.assertTrue(any(f"`{tool_id}`" in r[2] for r in rows if len(r) == 5))
        for tool_id in GUI:
            policy = {"vmware-workstation": "仅生成仿真方案", "veracrypt-passware": "仅登记人工复核"}.get(
                tool_id, "仅生成副本及投递清单" if tool_id in PREPARE_ONLY else "可打开工作副本")
            self.assertTrue(any(f"`{tool_id}`" in r[2] and r[1].strip() == policy for r in rows))

    def test_local_references_and_coverage(self):
        for path in DOCS:
            for link in re.findall(r"\[[^\]]+\]\(([^)#]+)\)", path.read_text()):
                if "://" not in link:
                    target = (path.parent/link).resolve()
                    self.assertTrue(target.is_relative_to(ROOT) and target.is_file(), link)
        for _, path, _ in local_skills():
            self.assertIn(f"({path.relative_to(ROOT/'skills')})", DOCS[2].read_text())
        for track in SPEC["tracks"]:
            self.assertIn(f"`{track}`", DOCS[0].read_text())


class GettingStarted(LiveSession):
    def test_documented_cli_commands(self):
        self.service.engine.submit(ROOT / "tests/fixtures/sample", wait=True)
        for path in DOCS:
            for line in re.findall(r"^\.\/fdock (.+)$", path.read_text(), re.M):
                with self.subTest(line=line):
                    args = shlex.split(line)
                    self.assertIn(args[0], {"case", "job", "analyze", "questions", "skills", "answer",
                                            "report", "tools", "micro", "help"})
                    data = self.cli(*args)["data"]
                    if args[0] == "analyze" and args[1] != "stats":
                        self.assertTrue(data["items"])
                    if args[:2] == ["micro", "crc64"]:
                        self.assertEqual(data["value"], "6c40df5f0b497347")
