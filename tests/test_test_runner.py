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
    build_test_failure_report,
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

    def test_runs_only_requested_test_method(self) -> None:
        completed = subprocess.CompletedProcess([], 0, "", "")
        with patch("jarvis_v2.test_runner.subprocess.run", return_value=completed) as run:
            result = run_workspace_tests("test_sample.py::Sample::test_ok")
        command = run.call_args.args[0]
        self.assertIn("-k", command)
        self.assertEqual(command[command.index("-k") + 1], "test_sample.Sample.test_ok")
        self.assertIn('"status": "passed"', result)

    def test_unknown_method_does_not_report_empty_run_as_passed(self) -> None:
        completed = subprocess.CompletedProcess([], 0, "", "Ran 0 tests in 0.000s\n\nOK\n")
        with patch("jarvis_v2.test_runner.subprocess.run", return_value=completed):
            result = run_workspace_tests("test_sample.py::Sample::test_missing")
        self.assertIn('"status": "failed"', result)
        self.assertIn("未匹配到任何测试方法", result)

    def test_rejects_invalid_test_method_target(self) -> None:
        for target in (
            "test_sample.py::Sample::test_ok;whoami",
            "test_sample.py::../Sample::test_ok",
            "test_sample.py::Sample::test_ok --help",
            "test_sample.py::Sample::other_method",
        ):
            with self.subTest(target=target), self.assertRaises(ValueError):
                run_workspace_tests(target)

    def test_missing_test_file_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            run_workspace_tests("test_missing.py")

    def test_timeout_is_reported_as_anomaly_not_pass(self) -> None:
        with patch("jarvis_v2.test_runner.subprocess.run", side_effect=subprocess.TimeoutExpired("python", 300)):
            result = run_workspace_tests("test_sample.py")
        self.assertIn('"status": "timeout"', result)
        self.assertNotIn('"status": "passed"', result)
        self.assertIn('"timeout_seconds": 300', result)

    def test_failure_diagnostic_extracts_test_and_source_line(self) -> None:
        source = self.root / "src"
        source.mkdir()
        (source / "sample.py").write_text(
            "def run():\n    raise RuntimeError()\n", encoding="utf-8"
        )
        output = (
            "ERROR: test_broken (test_sample.Sample.test_broken)\n"
            '  File "src/sample.py", line 2, in run\n'
            "    raise RuntimeError()\n"
        )
        diagnosis = diagnose_test_output(output, "failed", self.root)
        self.assertIn("test_broken", diagnosis)
        self.assertIn("src/sample.py:2", diagnosis)
        self.assertIn("raise RuntimeError()", diagnosis)

    def test_structured_failure_report_contains_evidence_and_hypotheses(self) -> None:
        output = (
            "ERROR: test_broken (test_sample.Sample.test_broken)\n"
            '  File "tests/test_sample.py", line 3, in test_broken\n'
            "ModuleNotFoundError: No module named 'missing'\n"
        )
        report = build_test_failure_report(output, "failed", "test_sample.py", 1.25, 1, self.root)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["failed_tests"], ["test_broken (test_sample.Sample.test_broken)"])
        self.assertEqual(report["source_locations"][0]["path"], "tests/test_sample.py")
        self.assertIn("导入或依赖缺失", report["possible_causes"][0])
        self.assertTrue(report["evidence"])
        import json
        self.assertEqual(json.loads(json.dumps(report, ensure_ascii=False))["status"], "failed")

    def test_report_ignores_directory_traceback_frames(self) -> None:
        directory = self.root / "src" / "package"
        directory.mkdir(parents=True)
        output = (
            "ERROR: test_broken (test_sample.Sample.test_broken)\\n"
            '  File "src/package", line 1, in run\\n'
        )
        report = build_test_failure_report(
            output, "failed", "test_sample.py", 0.1, 1, self.root
        )
        self.assertEqual(report["source_locations"], [])
        self.assertIsNone(report["primary_source_location"])
        self.assertEqual(report["source_context"], "")

    def test_report_links_failure_to_test_id_and_primary_source(self) -> None:
        source = self.root / "src"
        source.mkdir()
        (source / "service.py").write_text("def run():\n    raise RuntimeError('bad')\n", encoding="utf-8")
        output = (
            "ERROR: test_broken (test_sample.Sample.test_broken)\n"
            '  File "tests/test_sample.py", line 3, in test_broken\n'
            '  File "src/service.py", line 2, in run\n'
            "RuntimeError: bad\n"
        )
        report = build_test_failure_report(output, "failed", "test_sample.py", 0.2, 1, self.root)
        self.assertEqual(report["failed_test_ids"], ["test_sample.Sample.test_broken"])
        self.assertEqual(report["test_file"], "tests/test_sample.py")
        self.assertEqual(report["test_class"], "Sample")
        self.assertEqual(report["test_method"], "test_broken")
        self.assertEqual(report["primary_source_location"]["path"], "src/service.py")

    def test_report_resolves_package_qualified_unittest_id(self) -> None:
        report = build_test_failure_report(
            "ERROR: test_broken (subpackage.test_sample.Sample.test_broken)\n",
            "failed", "all", 0.2, 1, self.root,
        )
        self.assertEqual(report["test_file"], "tests/subpackage/test_sample.py")
        self.assertEqual(report["test_class"], "Sample")
        self.assertEqual(report["test_method"], "test_broken")

    def test_report_resolves_tests_prefixed_unittest_id(self) -> None:
        report = build_test_failure_report(
            "ERROR: test_broken (tests.subpackage.test_sample.Sample.test_broken)\n",
            "failed", "all", 0.2, 1, self.root,
        )
        self.assertEqual(report["test_file"], "tests/subpackage/test_sample.py")

    def test_report_rejects_malformed_unittest_id_for_file_mapping(self) -> None:
        report = build_test_failure_report(
            "ERROR: test_broken (not-a-module.Sample.test_broken)\n",
            "failed", "all", 0.2, 1, self.root,
        )
        self.assertIsNone(report["test_file"])
        self.assertIsNone(report["test_class"])
        self.assertIsNone(report["test_method"])

    def test_exception_summary_recognizes_exception_class(self) -> None:
        report = build_test_failure_report("RuntimeError: sample failure\n", "failed", "test_sample.py", 0.1, 1, self.root)
        self.assertEqual(report["error_summary"], "RuntimeError: sample failure")

    def test_timeout_report_labels_cause_as_unconfirmed(self) -> None:
        report = build_test_failure_report(
            "test_wait (test_sample.Sample.test_wait) ...\n", "timeout",
            "all", 300.0, None, self.root,
        )
        self.assertEqual(report["timeout_seconds"], 300)
        self.assertIsNone(report["exit_code"])
        self.assertIn("尚未证实具体根因", report["possible_causes"][0])
        self.assertEqual(report["last_visible_test"], "test_wait (test_sample.Sample.test_wait) ...")
        self.assertEqual(report["last_visible_test_state"], "running_or_output_truncated")

    def test_source_context_ignores_paths_outside_workspace(self) -> None:
        outside = Path(self.temp.name).parent / "not_in_workspace.py"
        self.assertEqual(_source_context(self.root, [(str(outside), "1", "run")]), "")

    def test_timeout_detects_unterminated_running_test_marker(self) -> None:
        output = "test_stuck (test_sample.Sample.test_stuck) ... "
        report = build_test_failure_report(output, "timeout", "all", 300.0, None, self.root)
        self.assertEqual(report["last_visible_test"], "test_stuck (test_sample.Sample.test_stuck) ...")
        self.assertEqual(report["last_visible_test_state"], "running_or_output_truncated")

    def test_timeout_diagnostic_reports_last_visible_test(self) -> None:
        output = "test_first (test_sample.Sample.test_first) ...\n"
        diagnosis = diagnose_test_output(output, "timeout", self.root)
        self.assertIn("最后可见测试标记", diagnosis)
        self.assertIn("test_first", diagnosis)


if __name__ == "__main__":
    unittest.main()
