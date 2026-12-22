"""Tests for the bounded test runner."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_v2.test_runner import TEST_TIMEOUT_SECONDS, run_workspace_tests


class TestRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "tests").mkdir()
        (self.root / "tests" / "test_sample.py").write_text("import unittest\nclass Sample(unittest.TestCase):\n def test_ok(self): self.assertTrue(True)\n", encoding="utf-8")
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
        import subprocess
        with patch("jarvis_v2.test_runner.subprocess.run", side_effect=subprocess.TimeoutExpired("python", 300)):
            result = run_workspace_tests("test_sample.py")
        self.assertIn("测试状态：timeout", result)
        self.assertNotIn("测试状态：passed", result)
        self.assertIn("300 秒（5 分钟）", result)


if __name__ == "__main__":
    unittest.main()
