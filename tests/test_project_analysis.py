"""Tests for lightweight project analysis and local dependency mapping."""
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
            (root / "sample.py").write_text("class Example:\\n    def run(self):\\n        pass\\n", encoding="utf-8")
            (root / "broken.py").write_text("def broken(:\\n", encoding="utf-8")
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()
            self.assertIn("sample.py", report)
            self.assertIn("Example", report)
            self.assertIn("语法错误", report)
            self.assertIn("不代表运行测试", report)

    def test_resolves_local_relative_absolute_and_reverse_import_dependencies(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "src" / "samplepkg"
            package.mkdir(parents=True)
            (package / "__init__.py").write_text("", encoding="utf-8")
            (package / "app.py").write_text(
                "from . import core\\nfrom samplepkg import helpers\\n", encoding="utf-8"
            )
            (package / "core.py").write_text("VALUE = 1\\n", encoding="utf-8")
            (package / "helpers.py").write_text("VALUE = 2\\n", encoding="utf-8")
            (root / "consumer.py").write_text("import samplepkg.app\\n", encoding="utf-8")
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(root)}):
                report = analyze_project()

            self.assertIn("src/samplepkg/app.py -> src/samplepkg/core.py, src/samplepkg/helpers.py", report)
            self.assertIn("src/samplepkg/app.py <- consumer.py", report)
            self.assertIn("反向依赖", report)
            self.assertIn("静态 import 语句", report)


if __name__ == "__main__":
    unittest.main()
