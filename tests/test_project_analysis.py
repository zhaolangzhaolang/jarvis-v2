"""Tests for lightweight project analysis."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_v2.project_analysis import analyze_project


class ProjectAnalysisTests(unittest.TestCase):
    def test_reports_python_symbols_and_syntax_errors(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "sample.py").write_text("class Example:\n    def run(self):\n        pass\n", encoding="utf-8")
            (root / "broken.py").write_text("def broken(:\n", encoding="utf-8")
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertIn("sample.py", report)
            self.assertIn("Example", report)
            self.assertIn("语法错误", report)
            self.assertIn("不代表运行测试", report)


if __name__ == "__main__":
    unittest.main()
