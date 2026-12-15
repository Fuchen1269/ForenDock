"""Browser-independent display continuity and view lifecycle checks."""
import subprocess
import unittest
from pathlib import Path


class DesktopViewer(unittest.TestCase):
    def test_text_windows_and_view_changes(self):
        subprocess.run(["node", "tests/viewer.mjs"], shell=False, timeout=20, check=True,
                       cwd=Path(__file__).resolve().parents[1])
