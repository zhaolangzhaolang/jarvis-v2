"""Tests for evidence-led, non-executing repair plans."""
from __future__ import annotations

import json
import unittest

from jarvis_v2.repair_planner import build_repair_plan


class RepairPlannerTests(unittest.TestCase):
    def test_builds_read_only_plan_from_failure_evidence(self) -> None:
        report = {
            "status": "failed",
            "target": "test_sample.py::Sample::test_broken",
            "test_file": "tests/test_sample.py",
            "failed_test_ids": ["test_sample.Sample.test_broken"],
            "error_summary": "AssertionError",
            "source_locations": [{"path": "src/sample.py", "line": 18, "function": "run"}],
            "evidence": ["assertion expected 2 but received 1"],
            "possible_causes": ["业务计算边界可能错误"],
        }
        history = [{"pattern": "AssertionError", "latest_status": "resolved",
                    "verified_solutions": [{"steps": [{"path": "src/old.py"}],
                                            "verification": {"status": "passed", "target": "tests/test_old.py", "exit_code": 0, "baseline_status": "not_run", "regression_assessment": "not_assessed"}}],
                    "lesson": "历史方案需重新验证"}]
        plan = json.loads(build_repair_plan(json.dumps(report), json.dumps(history)))
        self.assertEqual(plan["plan_status"], "investigation_required")
        self.assertFalse(plan["write_authorized"])
        self.assertFalse(plan["execution_performed"])
        self.assertEqual(plan["source_locations"][0]["path"], "src/sample.py")
        self.assertEqual(plan["historical_knowledge"][0]["verified_solutions"][0]["verification"]["exit_code"], 0)
        self.assertTrue(any(step["action"] == "inspect" and step["path"] == "tests/test_sample.py"
                            for step in plan["steps"]))
        self.assertTrue(any(step["action"] == "verify" for step in plan["steps"]))
        self.assertEqual(plan["historical_guidance"][0]["relevance"], "weak_similarity_only")
        self.assertEqual(plan["historical_guidance"][0]["verification"]["baseline_status"], "not_run")
        self.assertIn("候选调查线索", plan["historical_guidance"][0]["required_recheck"])

    def test_historical_guidance_requires_verified_solution_and_current_match(self) -> None:
        report = {"status": "failed", "target": "tests/test_current.py::Case::test_now",
                  "test_file": "tests/test_current.py",
                  "source_locations": [{"path": "src/current.py", "line": 12}]}
        history = [
            {"pattern": "similar", "latest_status": "resolved",
             "verified_solutions": [{"steps": [{"event": "file_written", "path": "src/old.py"}],
                                     "verification": {"status": "passed", "target": "tests/test_old.py",
                                                      "verification_scope": "targeted"}}]},
            {"pattern": "open", "latest_status": "unverified/open",
             "verified_solutions": [{"steps": [{"path": "src/current.py"}],
                                     "verification": {"status": "passed", "target": report["target"]}}]},
        ]
        plan = json.loads(build_repair_plan(json.dumps(report), json.dumps(history)))
        self.assertEqual(len(plan["historical_guidance"]), 1)
        self.assertEqual(plan["historical_guidance"][0]["relevance"], "weak_similarity_only")
        self.assertEqual(plan["historical_guidance"][0]["matched_paths"], [])
        self.assertFalse(plan["historical_guidance"][0]["verification"]["full_suite_verified"])
        self.assertEqual(plan["historical_guidance"][0]["verification"]["regression_assessment"], "unknown")

    def test_historical_guidance_marks_shared_path_without_claiming_same_issue(self) -> None:
        report = {"status": "failed", "target": "tests/test_new.py", "test_file": "tests/test_new.py",
                  "source_locations": [{"path": "src/shared.py", "line": 30}]}
        history = [{"pattern": "similar", "latest_status": "resolved",
                    "verified_solutions": [{"steps": [{"path": "src/shared.py"}],
                                            "verification": {"status": "passed", "target": "tests/test_old.py",
                                                             "verification_scope": "full_suite",
                                                             "full_suite_verified": True}}]}]
        plan = json.loads(build_repair_plan(json.dumps(report), json.dumps(history)))
        guidance = plan["historical_guidance"][0]
        self.assertEqual(guidance["relevance"], "shared_file_path")
        self.assertEqual(guidance["matched_paths"], ["src/shared.py"])
        self.assertTrue(guidance["verification"]["full_suite_verified"])
        self.assertEqual(guidance["verification"]["regression_assessment"], "unknown")

    def test_plan_includes_feedback_as_observations_not_confidence(self) -> None:
        report = {"status": "failed", "target": "tests/test_current.py::Case::test_now",
                  "test_file": "tests/test_current.py",
                  "source_locations": [{"path": "src/current.py", "line": 12}]}
        history = [{"pattern": "similar", "latest_status": "resolved",
                    "verified_solutions": [{"fingerprint": "abcdef123456",
                                            "steps": [{"path": "src/current.py"}],
                                            "verification": {"status": "passed",
                                                             "target": "tests/test_current.py::Case::test_now"}}]}]
        feedback = {"summary": {"feedback_records": 2, "applied": 1, "ignored": 1,
                                "applied_verified": 1, "applied_unverified": 0},
                    "experiences": [{"fingerprint": "abcdef123456", "feedback_records": 2,
                                     "applied": 1, "ignored": 1, "applied_verified": 1,
                                     "applied_unverified": 0, "latest_test_status": "passed"}]}
        plan = json.loads(build_repair_plan(json.dumps(report), json.dumps(history), json.dumps(feedback)))
        observation = plan["historical_guidance"][0]["feedback_observations"]
        self.assertEqual(observation["applied"], 1)
        self.assertEqual(observation["ignored"], 1)
        self.assertEqual(plan["historical_feedback_summary"]["feedback_records"], 2)
        self.assertNotIn("confidence", observation)
        self.assertFalse(plan["write_authorized"])

    def test_preserves_typed_test_runner_evidence_and_error_summary(self) -> None:
        report = {
            "status": "failed",
            "target": "test_sample.py",
            "error_summary": "AssertionError: expected 2",
            "evidence": [
                {"type": "failed_tests", "items": ["test_sample.Sample.test_bad"]},
                {"type": "error_summary", "value": "AssertionError: expected 2"},
                {"type": "traceback_locations", "items": [{"path": "src/sample.py", "line": 8}]},
            ],
            "possible_causes": ["断言结果与预期不一致"],
        }
        feedback = {"summary": {"feedback_records": 3}, "experiences": []}

        plan = json.loads(build_repair_plan(
            json.dumps(report), historical_feedback=json.dumps(feedback)
        ))

        self.assertEqual(plan["error_summary"], "AssertionError: expected 2")
        self.assertEqual(plan["evidence"], report["evidence"])
        self.assertEqual(plan["historical_feedback_summary"]["feedback_records"], 3)
        self.assertEqual(plan["possible_causes_are_hypotheses"], report["possible_causes"])

    def test_plan_preserves_test_identity_and_bounded_source_context(self) -> None:
        report = {
            "status": "failed",
            "target": "test_sample.py::Sample::test_broken",
            "test_file": "tests/test_sample.py",
            "test_class": "Sample",
            "test_method": "test_broken",
            "failed_test_ids": ["test_sample.Sample.test_broken"],
            "failed_tests": ["FAIL: test_broken (test_sample.Sample.test_broken)"],
            "source_context": "src/sample.py:18 (run)\\n18: raise RuntimeError('bad')",
        }
        plan = json.loads(build_repair_plan(json.dumps(report)))
        self.assertEqual(plan["test_identity"], {
            "file": "tests/test_sample.py", "class": "Sample", "method": "test_broken"
        })
        self.assertEqual(plan["failed_tests"], report["failed_tests"])
        self.assertEqual(plan["source_context"], report["source_context"])
        self.assertIn("不能单独证明根因", plan["source_context_note"])

    def test_ignores_malformed_evidence_container(self) -> None:
        report = {"status": "failed", "evidence": "not-a-list", "possible_causes": None}
        plan = json.loads(build_repair_plan(json.dumps(report)))
        self.assertEqual(plan["evidence"], [])
        self.assertEqual(plan["possible_causes_are_hypotheses"], [])

    def test_timeout_plan_keeps_timeout_as_unresolved(self) -> None:
        report = {"status": "timeout", "target": "test_slow.py", "timeout_seconds": 300,
                  "last_progress": "test_slow.Slow.test_wait"}
        plan = json.loads(build_repair_plan(json.dumps(report)))
        self.assertEqual(plan["test_status"], "timeout")
        self.assertEqual(plan["timeout_seconds"], 300)
        self.assertIn("timeout", " ".join(plan["guardrails"]))

    def test_plan_preserves_timeout_progress_and_runner_metadata(self) -> None:
        report = {
            "status": "timeout",
            "target": "all",
            "timeout_seconds": 300,
            "last_progress": "test_slow.Slow.test_wait ...",
            "last_visible_test": "test_slow.Slow.test_wait",
            "last_visible_test_state": "running_or_output_truncated",
            "duration_seconds": 300.0,
            "exit_code": None,
            "next_steps": ["单独运行慢测试", "检查等待和循环"],
        }
        plan = json.loads(build_repair_plan(json.dumps(report)))
        self.assertEqual(plan["timeout_seconds"], 300)
        self.assertEqual(plan["last_progress"], report["last_progress"])
        self.assertEqual(plan["last_visible_test"], report["last_visible_test"])
        self.assertEqual(plan["last_visible_test_state"], "running_or_output_truncated")
        self.assertEqual(plan["duration_seconds"], 300.0)
        self.assertIsNone(plan["exit_code"])
        self.assertEqual(plan["runner_next_steps"], report["next_steps"])

    def test_duration_metadata_rejects_non_finite_and_invalid_values(self) -> None:
        for value in (float("inf"), float("-inf"), float("nan"), -0.1, True, "12"):
            with self.subTest(duration_seconds=value):
                report = {"status": "failed", "duration_seconds": value}
                plan = json.loads(build_repair_plan(json.dumps(report)))
                self.assertIsNone(plan["duration_seconds"])

        report = {"status": "failed", "duration_seconds": 12.5}
        plan = json.loads(build_repair_plan(json.dumps(report)))
        self.assertEqual(plan["duration_seconds"], 12.5)

    def test_passed_report_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "只接受"):
            build_repair_plan(json.dumps({"status": "passed"}))

    def test_rejects_invalid_report_and_unsafe_paths(self) -> None:
        with self.assertRaisesRegex(ValueError, "有效 JSON"):
            build_repair_plan("not-json")
        report = {"status": "failed", "test_file": "../outside.py",
                  "source_locations": [{"path": "C:\\\\outside.py", "line": 1}]}
        plan = json.loads(build_repair_plan(json.dumps(report)))
        self.assertEqual(plan["source_locations"], [])
        self.assertFalse(any(step.get("path") == "../outside.py" for step in plan["steps"]))


    def test_test_identity_requires_a_test_module_under_tests_directory(self) -> None:
        for invalid_path in (
            "src/test_sample.py",
            "tests/sample.py",
            "tests/subpackage/helper.py",
            "test_sample.py",
        ):
            with self.subTest(path=invalid_path):
                report = {"status": "failed", "test_file": invalid_path}
                plan = json.loads(build_repair_plan(json.dumps(report)))
                self.assertIsNone(plan["test_identity"]["file"])
                self.assertFalse(any(
                    step.get("action") == "inspect" and step.get("path") == invalid_path
                    for step in plan["steps"]
                ))

        report = {"status": "failed", "test_file": "tests/subpackage/test_sample.py"}
        plan = json.loads(build_repair_plan(json.dumps(report)))
        self.assertEqual(plan["test_identity"]["file"], "tests/subpackage/test_sample.py")

    def test_rejects_noncanonical_and_windows_drive_paths(self) -> None:
        report = {
            "status": "failed",
            "test_file": "tests/./test_sample.py",
            "failed_test_ids": "not-a-list",
            "failed_tests": None,
            "source_locations": None,
            "primary_source_location": {"path": "C:/outside.py", "line": 12},
        }
        plan = json.loads(build_repair_plan(json.dumps(report)))
        self.assertIsNone(plan["test_identity"]["file"])
        self.assertEqual(plan["failed_test_ids"], [])
        self.assertEqual(plan["failed_tests"], [])
        self.assertEqual(plan["source_locations"], [])
        self.assertFalse(any(step.get("path") == "C:/outside.py" for step in plan["steps"]))

    def test_rejects_windows_reserved_and_stream_paths(self) -> None:
        for unsafe_path in (
            "src/file.py:stream",
            "src/CON.txt",
            "src/LPT1",
            "src/trailing./file.py",
            "src/trailing /file.py",
        ):
            with self.subTest(path=unsafe_path):
                report = {
                    "status": "failed",
                    "source_locations": [{"path": unsafe_path, "line": 4}],
                }
                plan = json.loads(build_repair_plan(json.dumps(report)))
                self.assertEqual(plan["source_locations"], [])

    def test_rejects_repeated_separator_in_workspace_path(self) -> None:
        report = {
            "status": "failed",
            "test_file": "tests//test_sample.py",
            "source_locations": [{"path": "src//sample.py", "line": 4}],
        }
        plan = json.loads(build_repair_plan(json.dumps(report)))
        self.assertIsNone(plan["test_identity"]["file"])
        self.assertEqual(plan["source_locations"], [])


if __name__ == "__main__":
    unittest.main()
