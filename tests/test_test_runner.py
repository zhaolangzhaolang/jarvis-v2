"""Tests for bounded test execution and failure diagnostics."""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_v2.test_runner import (
    TEST_TIMEOUT_SECONDS,
    _source_context,
    diagnose_test_output,
    run_workspace_tests,
)


class TestRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "tests").mkdir()
        (self.root / "tests" / "test_sample.py").write_text(
            "import unittest\nclass Sample(unittest.TestCase):\n def test_ok(self): self.assertTrue(True)\n",
            encoding="utf-8",
        )
        self.env = patch.dict(os.environ, {"JARVIS_WORKSPACE": str(self.root)})
        self.env.start()

    def tearDown(self) -> None:
        self.env.stop()
        self.temp.cleanup()

    def test_timeout_is_five_minutes(self) -> None:
        self.assertEqual(TEST_TIMEOUT_SECONDS, 300)

    def test_rejects_shell_and_path_injection_targets(self) -> None:
        for target in (";whoami", "../test_secret.py", "test_x.py --help", "C:\\test_x.py"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                run_workspace_tests(target)

    def test_missing_test_file_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            run_workspace_tests("test_missing.py")

    def test_timeout_is_reported_as_anomaly_not_pass(self) -> None:
        with patch("jarvis_v2.test_runner.subprocess.run", side_effect=subprocess.TimeoutExpired("python", 300)):
            result = run_workspace_tests("test_sample.py")
        self.assertIn("测试状态：timeout", result)
        self.assertNotIn("测试状态：passed", result)
        self.assertIn("300 秒（5 分钟）", result)

    def test_failure_diagnostic_extracts_test_and_source_line(self) -> None:
        output = (
            "ERROR: test_broken (test_sample.Sample.test_broken)\n"
            '  File "src/sample.py", line 2, in run\n'
            "    raise RuntimeError()\n"
        )
        diagnosis = diagnose_test_output(output, "failed", self.root)
        self.assertIn("test_broken", diagnosis)
        self.assertIn("tests/test_sample.py:2", diagnosis)
        self.assertIn("class Sample", diagnosis)

    def test_source_context_ignores_paths_outside_workspace(self) -> None:
        outside = Path(self.temp.name).parent / "not_in_workspace.py"
        self.assertEqual(_source_context(self.root, [(str(outside), "1", "run")]), "")

    def test_timeout_diagnostic_reports_last_visible_test(self) -> None:
        output = "test_first (test_sample.Sample.test_first) ...\n"
        diagnosis = diagnose_test_output(output, "timeout", self.root)
        self.assertIn("最后可见测试进度", diagnosis)
        self.assertIn("test_first", diagnosis)


if __name__ == "__main__":
    unittest.main()
