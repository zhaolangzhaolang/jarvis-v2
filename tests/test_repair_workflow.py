"""Tests for the one-command test-to-repair-plan workflow."""
from __future__ import annotations

import json
import unittest
from unittest.mock import Mock

from jarvis_v2.repair_workflow import create_repair_plan_from_test_run


class RepairWorkflowTests(unittest.TestCase):
    def test_failed_test_builds_plan_and_queries_history(self) -> None:
        report = {"status": "failed", "target": "test_x.py", "error_summary": "AssertionError",
                  "test_file": "tests/test_x.py", "failed_test_ids": ["test_x.C.test_bad"]}
        tools = Mock()
        tools.call.side_effect = [
            "结构化测试故障报告（JSON）：\\n" + json.dumps(report),
            "[]",
        ]
        plan = json.loads(create_repair_plan_from_test_run(tools, "test_x.py"))
        self.assertEqual(plan["test_status"], "failed")
        self.assertFalse(plan["write_authorized"])
        self.assertEqual(tools.call.call_count, 2)
        tools.call.assert_any_call("find_repair_patterns", "AssertionError")

    def test_end_to_end_keeps_test_identity_and_source_evidence(self) -> None:
        report = {
            "status": "failed",
            "target": "test_sample.py::Sample::test_broken",
            "test_file": "tests/subpackage/test_sample.py",
            "test_class": "Sample",
            "test_method": "test_broken",
            "failed_test_ids": ["subpackage.test_sample.Sample.test_broken"],
            "failed_tests": ["FAIL: test_broken (subpackage.test_sample.Sample.test_broken)"],
            "error_summary": "AssertionError: expected 2, got 1",
            "source_locations": [
                {"path": "src/jarvis_v2/engine.py", "line": 42, "function": "calculate"}
            ],
            "source_context": "src/jarvis_v2/engine.py:42 (calculate)\\n42: return value",
            "evidence": [
                {"type": "traceback_locations", "items": [
                    {"path": "src/jarvis_v2/engine.py", "line": 42, "function": "calculate"}
                ]}
            ],
        }
        tools = Mock()
        tools.call.side_effect = [
            "结构化测试故障报告（JSON）：\\n" + json.dumps(report),
            "[]",
        ]

        plan = json.loads(create_repair_plan_from_test_run(
            tools, "test_sample.py::Sample::test_broken"
        ))

        self.assertEqual(plan["test_identity"], {
            "file": "tests/subpackage/test_sample.py",
            "class": "Sample",
            "method": "test_broken",
        })
        self.assertEqual(plan["failed_test_ids"], report["failed_test_ids"])
        self.assertEqual(plan["source_locations"], report["source_locations"])
        self.assertEqual(plan["source_context"], report["source_context"])
        self.assertEqual(plan["evidence"], report["evidence"])
        self.assertFalse(plan["write_authorized"])
        self.assertFalse(plan["execution_performed"])

    def test_passed_test_does_not_create_plan_or_query_history(self) -> None:
        tools = Mock()
        tools.call.return_value = "报告：\\n" + json.dumps({"status": "passed"})
        result = json.loads(create_repair_plan_from_test_run(tools))
        self.assertEqual(result["workflow_status"], "tests_passed")
        self.assertFalse(result["repair_plan_created"])
        tools.call.assert_called_once_with("run_tests", "all")

    def test_timeout_stays_unresolved(self) -> None:
        tools = Mock()
        tools.call.side_effect = [
            "报告：\\n" + json.dumps({"status": "timeout", "target": "test_slow.py",
                                       "last_visible_test": "test_slow.C.test_wait"}),
            "[]",
        ]
        plan = json.loads(create_repair_plan_from_test_run(tools, "test_slow.py"))
        self.assertEqual(plan["test_status"], "timeout")
        self.assertEqual(plan["plan_status"], "investigation_required")

    def test_parser_ignores_braces_in_logs_and_trailing_text(self) -> None:
        report = {"status": "failed", "target": "test_x.py",
                  "error_summary": "AssertionError: {expected: 2}"}
        tools = Mock()
        tools.call.side_effect = [
            "startup log {not-json}\\n结构化测试故障报告（JSON）：\\n"
            + json.dumps(report) + "\\ntrailing log {also-not-json}",
            "[]",
        ]
        plan = json.loads(create_repair_plan_from_test_run(tools, "test_x.py"))
        self.assertEqual(plan["test_status"], "failed")
        self.assertEqual(plan["error_summary"], "AssertionError: {expected: 2}")

    def test_parser_rejects_output_without_structured_report(self) -> None:
        tools = Mock()
        tools.call.return_value = "startup failed: {not-json}"
        with self.assertRaisesRegex(ValueError, "结构化 JSON 测试报告"):
            create_repair_plan_from_test_run(tools)


if __name__ == "__main__":
    unittest.main()
