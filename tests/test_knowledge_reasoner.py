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

    def test_surfaces_related_facts_and_possible_conflict_without_mutation(self):
        self.memory.remember_fact("windows_project_goal", "Build the Windows Jarvis brain", "goal")
        self.memory.remember_fact("windows_project_goal_old", "Build the Ubuntu Jarvis brain", "goal")
        before = self.memory.get_fact("windows_project_goal")
        result = self.reasoner.analyze("Windows")
        self.assertGreaterEqual(len(result["facts"]), 2)
        self.assertTrue(result["fact_conflicts"])
        self.assertEqual(self.memory.get_fact("windows_project_goal"), before)
        self.assertIn("可能", result["fact_conflicts"][0]["reason"])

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

    def test_invalid_query_and_limit_are_rejected(self):
        for query, limit in (("", 5), ("Windows", 0), ("Windows", True)):
            with self.assertRaises(ValueError):
                self.reasoner.analyze(query, limit)


if __name__ == "__main__":
    unittest.main()
