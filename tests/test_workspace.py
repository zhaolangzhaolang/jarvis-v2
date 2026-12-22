"""Focused tests for read-only workspace access."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_v2.workspace import read_workspace_file, search_workspace, describe_workspace


class WorkspaceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "src").mkdir()
        (self.root / "src" / "sample.py").write_text("JARVIS workspace test\n", encoding="utf-8")
        self.env = patch.dict(os.environ, {"JARVIS_WORKSPACE": str(self.root)})
        self.env.start()

    def tearDown(self) -> None:
        self.env.stop()
        self.temp.cleanup()

    def test_reads_relative_utf8_file(self) -> None:
        self.assertIn("JARVIS workspace test", read_workspace_file("src/sample.py"))

    def test_rejects_parent_traversal(self) -> None:
        with self.assertRaises(ValueError):
            read_workspace_file("../outside.txt")

    def test_search_finds_text(self) -> None:
        self.assertIn("src/sample.py:1", search_workspace("workspace"))

    def test_workspace_overview_shows_project_entries(self) -> None:
        self.assertIn("src/", describe_workspace())


if __name__ == "__main__":
    unittest.main()
