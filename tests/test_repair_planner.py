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
                                            "verification": {"exit_code": 0}}],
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

    def test_timeout_plan_keeps_timeout_as_unresolved(self) -> None:
        report = {"status": "timeout", "target": "test_slow.py", "timeout_seconds": 300,
                  "last_progress": "test_slow.Slow.test_wait"}
        plan = json.loads(build_repair_plan(json.dumps(report)))
        self.assertEqual(plan["test_status"], "timeout")
        self.assertEqual(plan["timeout_seconds"], 300)
        self.assertIn("timeout", " ".join(plan["guardrails"]))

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


if __name__ == "__main__":
    unittest.main()
