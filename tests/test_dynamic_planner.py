import unittest

from jarvis_v2.dynamic_planner import DynamicExecutionPlanner


class DynamicExecutionPlannerTests(unittest.TestCase):
    def setUp(self):
        self.planner = DynamicExecutionPlanner()
        self.task = {"steps": [
            {"index": 1, "description": "当前步骤"},
            {"index": 2, "description": "下一步骤"},
        ]}
        self.step = {"index": 1, "execution_attempts": [{"status": "reported", "tool_events": []}]}

    def test_verified_evidence_requests_owner_review_before_next_step(self):
        result = self.planner.review(
            self.task, self.step,
            {"status": "evidence_verified", "ready_for_owner_review": True, "issues": []},
        )
        self.assertEqual(result["decision"], "owner_review")
        self.assertFalse(result["may_advance"])
        self.assertEqual(result["next_step_after_owner_confirmation"]["index"], 2)

    def test_missing_evidence_recommends_gathering_evidence(self):
        result = self.planner.review(
            self.task, self.step,
            {"status": "needs_review", "ready_for_owner_review": False, "issues": ["缺少测试报告"]},
        )
        self.assertEqual(result["decision"], "gather_evidence")
        self.assertFalse(result["may_advance"])
        self.assertIsNone(result["next_step_after_owner_confirmation"])

    def test_failed_tool_takes_priority_over_evidence_state(self):
        step = {"index": 1, "execution_attempts": [{
            "status": "reported", "tool_events": [{"tool_name": "run_tests", "status": "failed"}],
        }]}
        result = self.planner.review(
            self.task, step,
            {"status": "needs_review", "ready_for_owner_review": False, "issues": []},
        )
        self.assertEqual(result["decision"], "investigate_tool_failure")
        self.assertIsNone(result["next_step_after_owner_confirmation"])

    def test_knowledge_conflicts_are_advisory_only(self):
        result = self.planner.review(
            self.task, self.step,
            {"status": "needs_review", "ready_for_owner_review": False, "issues": ["缺少证据"]},
            None,
            {"fact_conflicts": [{"keys": ["a", "b"]}], "experience_conflicts": [{"experience_ids": ["x", "y"]}]},
        )
        self.assertEqual(result["decision"], "gather_evidence")
        self.assertFalse(result["may_advance"])
        self.assertEqual(result["knowledge_advisory"]["status"], "review_signal")
        self.assertEqual(result["knowledge_advisory"]["fact_conflict_count"], 1)
        self.assertEqual(result["knowledge_advisory"]["experience_conflict_count"], 1)

    def test_stale_and_unverified_experiences_raise_advisory_without_changing_decision(self):
        result = self.planner.review(
            self.task, self.step,
            {"status": "needs_review", "ready_for_owner_review": False, "issues": ["缺少证据"]},
            None,
            {"fact_conflicts": [], "experience_conflicts": [], "experiences": [
                {"status": "stale"}, {"status": "unverified"}, {"status": "verified"},
            ]},
        )
        self.assertEqual(result["decision"], "gather_evidence")
        self.assertFalse(result["may_advance"])
        self.assertEqual(result["knowledge_advisory"]["stale_experience_count"], 1)
        self.assertEqual(result["knowledge_advisory"]["unverified_experience_count"], 1)

    def test_aged_memory_raises_advisory_without_changing_execution_decision(self):
        result = self.planner.review(
            self.task, self.step,
            {"status": "needs_review", "ready_for_owner_review": False, "issues": ["缺少证据"]},
            None,
            {"fact_conflicts": [], "experience_conflicts": [], "experiences": [],
             "facts": [{"freshness": "aged_over_180_days"}]},
        )
        self.assertEqual(result["decision"], "gather_evidence")
        self.assertFalse(result["may_advance"])
        self.assertEqual(result["knowledge_advisory"]["aged_fact_count"], 1)

    def test_capability_gap_is_reported_without_retry(self):
        result = self.planner.review(
            self.task, self.step,
            {"status": "needs_review", "ready_for_owner_review": False, "issues": []},
            {"capability_gaps": ["browser"]},
        )
        self.assertEqual(result["decision"], "capability_gap")
        self.assertIn("browser", result["reason"])
        self.assertIsNone(result["next_step_after_owner_confirmation"])

    def test_next_step_advice_respects_parallel_dependencies_not_numeric_order(self):
        task = {"steps": [
            {"index": 1, "description": "当前步骤", "status": "in_progress", "depends_on": []},
            {"index": 2, "description": "依赖当前步骤", "status": "pending", "depends_on": [1]},
            {"index": 3, "description": "独立调查", "status": "pending", "depends_on": []},
            {"index": 4, "description": "汇总", "status": "pending", "depends_on": [2, 3]},
        ]}
        result = self.planner.review(
            task, self.step,
            {"status": "evidence_verified", "ready_for_owner_review": True, "issues": []},
        )
        self.assertEqual(result["next_step_after_owner_confirmation"]["index"], 2)

    def test_next_step_advice_skips_completed_and_unmet_dependencies(self):
        task = {"steps": [
            {"index": 1, "description": "当前步骤", "status": "in_progress", "depends_on": []},
            {"index": 2, "description": "已完成", "status": "completed", "depends_on": []},
            {"index": 3, "description": "等待未完成步骤", "status": "pending", "depends_on": [4]},
            {"index": 4, "description": "可执行独立步骤", "status": "pending", "depends_on": []},
        ]}
        result = self.planner.review(
            task, self.step,
            {"status": "evidence_verified", "ready_for_owner_review": True, "issues": []},
        )
        self.assertEqual(result["next_step_after_owner_confirmation"]["index"], 4)

    def test_verified_but_not_ready_for_owner_review_does_not_recommend_next_step(self):
        result = self.planner.review(
            self.task, self.step,
            {"status": "evidence_verified", "ready_for_owner_review": False, "issues": ["验收条件未满足"]},
        )
        self.assertEqual(result["decision"], "gather_evidence")
        self.assertIsNone(result["next_step_after_owner_confirmation"])

    def test_capability_gap_blocks_next_step_even_if_evidence_is_verified(self):
        result = self.planner.review(
            self.task, self.step,
            {"status": "evidence_verified", "ready_for_owner_review": True, "issues": []},
            {"capability_gaps": ["browser"]},
        )
        self.assertEqual(result["decision"], "capability_gap")
        self.assertIsNone(result["next_step_after_owner_confirmation"])


if __name__ == "__main__":
    unittest.main()
