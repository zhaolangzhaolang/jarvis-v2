"""Tests for cross-source, explainable knowledge reasoning."""
import tempfile
import unittest
from pathlib import Path

from jarvis_v2.memory import Memory
from jarvis_v2.experience_store import ExperienceStore
from jarvis_v2.knowledge_reasoner import KnowledgeReasoner


class KnowledgeReasonerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.memory = Memory(str(root / "memory.sqlite3"))
        self.experiences = ExperienceStore(str(root / "experiences.jsonl"))
        self.reasoner = KnowledgeReasoner(
            self.memory, self.experiences,
            pattern_search=lambda query, limit: "工程记录：Windows 环境需检查依赖版本。",
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_revoked_facts_are_excluded_from_reasoning_and_prompt_context(self):
        self.memory.remember_fact("active_windows_goal", "Build the Windows Jarvis brain", "goal")
        self.memory.remember_fact("revoked_windows_goal", "Use an outdated platform", "goal")
        self.memory.revoke_fact("revoked_windows_goal", "No longer valid")
        result = self.reasoner.analyze("Windows")
        keys = {fact["key"] for fact in result["facts"]}
        self.assertIn("active_windows_goal", keys)
        self.assertNotIn("revoked_windows_goal", keys)
        context = self.reasoner.prompt_context("Windows")
        self.assertIn("active_windows_goal", context)
        self.assertNotIn("revoked_windows_goal", context)

    def test_surfaces_related_facts_and_possible_conflict_without_mutation(self):
        self.memory.remember_fact("windows_project_goal", "Build the Windows Jarvis brain", "goal")
        self.memory.remember_fact("windows_project_goal_old", "Build the Ubuntu Jarvis brain", "goal")
        before = self.memory.get_fact("windows_project_goal")
        result = self.reasoner.analyze("Windows")
        self.assertGreaterEqual(len(result["facts"]), 2)
        self.assertTrue(result["fact_conflicts"])
        self.assertEqual(self.memory.get_fact("windows_project_goal"), before)
        self.assertIn("可能", result["fact_conflicts"][0]["reason"])

    def test_owner_adjudicated_fact_conflict_is_not_repeated_and_snapshot_change_reopens_it(self):
        self.memory.remember_fact(
            "windows_project_goal", "Build the Windows Jarvis brain", "goal"
        )
        self.memory.remember_fact(
            "windows_project_goal_old", "Build the Ubuntu Jarvis brain", "goal"
        )
        candidates = self.memory.fact_review()
        candidate = next(
            item for item in candidates
            if item["kind"] == "potential_conflict"
            and {fact["key"] for fact in item["facts"]} == {
                "windows_project_goal", "windows_project_goal_old"
            }
        )
        self.memory.record_fact_review_decision(
            candidate["candidate_id"], "keep", "Both describe different development phases"
        )

        reviewed = self.reasoner.analyze("Windows")
        self.assertFalse(reviewed["fact_conflicts"])
        self.assertEqual(len(reviewed["fact_conflict_decisions"]), 1)
        context = self.reasoner.prompt_context("Windows")
        self.assertIn("主人已裁决记忆候选", context)
        self.assertNotIn("潜在记忆冲突 windows_project_goal", context)

        self.memory.remember_fact(
            "windows_project_goal_old", "Build a cross-platform Jarvis brain", "goal"
        )
        changed = self.reasoner.analyze("Windows")
        self.assertTrue(changed["fact_conflicts"])
        self.assertFalse(changed["fact_conflict_decisions"])

    def test_detects_divergent_experience_outcomes_for_same_step(self):
        common = {
            "task_id": "task-1", "goal": "Windows deployment",
            "step": "Install package", "verification_status": "needs_review",
        }
        self.experiences.record_attempt(attempt_id="attempt-a", outcome="reported", **common)
        self.experiences.record_attempt(attempt_id="attempt-b", outcome="failed", **common)
        result = self.reasoner.analyze("Windows")
        self.assertEqual(len(result["experience_conflicts"]), 1)
        self.assertEqual(set(result["experience_conflicts"][0]["outcomes"]), {"reported", "failed"})

    def test_surfaces_opposite_owner_feedback_as_a_review_signal(self):
        common = {
            "task_id": "task-1", "goal": "Windows deployment",
            "step": "Install package", "verification_status": "needs_review",
        }
        first = self.experiences.record_attempt(attempt_id="attempt-a", outcome="reported", **common)
        second = self.experiences.record_attempt(attempt_id="attempt-b", outcome="reported", **common)
        self.experiences.record_feedback(first, "effective")
        self.experiences.record_feedback(second, "ineffective")
        result = self.reasoner.analyze("Windows")
        self.assertEqual(len(result["experience_conflicts"]), 1)
        self.assertEqual(set(result["experience_conflicts"][0]["feedback"]), {"effective", "ineffective"})

    def test_prompt_context_labels_results_as_read_only_hints(self):
        self.memory.remember_fact("windows_goal", "Build Windows brain", "goal")
        context = self.reasoner.prompt_context("Windows")
        self.assertIn("只读线索", context)
        self.assertIn("长期记忆", context)
        self.assertIn("工程知识参考", context)
        self.assertIn("\n", context)


    def test_exposes_fact_provenance_and_does_not_call_old_memory_current_truth(self):
        self.memory.remember_fact("windows_policy", "Use Windows first", "preference")
        result = self.reasoner.analyze("Windows")
        fact = next(item for item in result["facts"] if item["key"] == "windows_policy")
        self.assertEqual(fact["source_type"], "owner_long_term_memory")
        self.assertEqual(fact["evidence_class"], "stored_fact_not_independently_verified")
        self.assertIn(fact["freshness"], {"recent_or_within_180_days", "unknown"})
        self.assertIn("不等于独立验证", result["interpretation"])

    def test_experience_evidence_includes_status_time_and_tool_provenance(self):
        identity = self.experiences.record_attempt(
            task_id="task-1", attempt_id="attempt-a", goal="Windows deployment",
            step="Install package", outcome="reported", verification_status="needs_review",
            tool_events=[{"tool_name": "run_tests", "status": "success"}],
        )
        result = self.reasoner.analyze("Windows")
        item = next(item for item in result["experiences"] if item["experience_id"] == identity)
        self.assertEqual(item["source_type"], "task_execution_experience")
        self.assertEqual(item["evidence_class"], "historical_outcome_unverified")
        self.assertTrue(item["created_at"])
        self.assertEqual(item["tool_events"][0]["tool"], "run_tests")

    def test_verified_experience_is_only_historical_confirmation(self):
        identity = self.experiences.record_attempt(
            task_id="task-1", attempt_id="attempt-a", goal="Windows deployment",
            step="Install package", outcome="reported", verification_status="evidence_verified",
        )
        self.experiences.confirm_attempt("attempt-a")
        result = self.reasoner.analyze("Windows")
        item = next(item for item in result["experiences"] if item["experience_id"] == identity)
        self.assertEqual(item["status"], "verified")
        self.assertIn("当次任务", item["confidence_basis"])
        self.assertNotIn("当前事实", item["confidence_basis"])

    def test_revoked_experiences_are_excluded_from_reasoning_and_conflicts(self):
        common = {
            "task_id": "task-1", "goal": "Windows deployment",
            "step": "Install package", "verification_status": "needs_review",
        }
        revoked = self.experiences.record_attempt(
            attempt_id="attempt-revoked", outcome="failed", **common
        )
        active = self.experiences.record_attempt(
            attempt_id="attempt-active", outcome="reported", **common
        )
        self.assertTrue(self.experiences.revoke(revoked))
        result = self.reasoner.analyze("Windows")
        ids = {item["experience_id"] for item in result["experiences"]}
        self.assertEqual(ids, {active})
        self.assertEqual(result["revoked_experiences_excluded"], 1)
        self.assertEqual(result["experience_conflicts"], [])
        self.assertNotIn(revoked, self.reasoner.prompt_context("Windows"))

    def test_owner_freshness_review_refreshes_reasoning_age_without_editing_fact(self):
        self.memory.remember_fact("windows_policy", "Use Windows first", "preference")
        with self.memory._connection() as db:
            db.execute(
                "UPDATE facts SET updated_at = '2020-01-01 00:00:00' WHERE key = ?",
                ("windows_policy",),
            )
        old = self.reasoner.analyze("Windows")
        old_fact = next(item for item in old["facts"] if item["key"] == "windows_policy")
        self.assertEqual(old_fact["freshness"], "aged_over_180_days")

        self.memory.review_fact_freshness(
            "windows_policy", "verified_current", "Owner rechecked the current policy"
        )
        current = self.reasoner.analyze("Windows")
        current_fact = next(item for item in current["facts"] if item["key"] == "windows_policy")
        self.assertNotEqual(current_fact["freshness"], "stale")
        self.assertEqual(current_fact["content"], "Use Windows first")
        self.assertIn("主人复核=", self.reasoner.prompt_context("Windows"))

    def test_owner_flagged_fact_is_marked_for_update_in_reasoning(self):
        self.memory.remember_fact("windows_policy", "Old deployment policy", "preference")
        self.memory.review_fact_freshness(
            "windows_policy", "needs_update", "Owner says this must be corrected"
        )
        result = self.reasoner.analyze("Windows")
        fact = next(item for item in result["facts"] if item["key"] == "windows_policy")
        self.assertEqual(fact["freshness"], "needs_owner_update")
        self.assertIn("新鲜度=needs_owner_update", self.reasoner.prompt_context("Windows"))

    def test_stale_experience_is_labeled_as_historical_not_current_evidence(self):
        identity = self.experiences.record_attempt(
            task_id="task-1", attempt_id="attempt-old", goal="Windows deployment",
            step="Install package", outcome="reported", verification_status="needs_review",
        )
        events = self.experiences._events()
        recorded = next(item for item in events if item.get("experience_id") == identity)
        recorded["created_at"] = "2020-01-01T00:00:00+00:00"
        with self.experiences.path.open("w", encoding="utf-8") as handle:
            import json
            handle.write(json.dumps(recorded) + "\n")
        result = self.reasoner.analyze("Windows")
        item = next(item for item in result["experiences"] if item["experience_id"] == identity)
        self.assertEqual(item["status"], "stale")
        self.assertEqual(item["evidence_class"], "historical_outcome_stale")
        self.assertIn("已过时", item["confidence_basis"])

    def test_invalid_query_and_limit_are_rejected(self):
        for query, limit in (("", 5), ("Windows", 0), ("Windows", True)):
            with self.assertRaises(ValueError):
                self.reasoner.analyze(query, limit)


if __name__ == "__main__":
    unittest.main()
