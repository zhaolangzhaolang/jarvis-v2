"""Tests for persistent, owner-reviewed task experiences."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jarvis_v2.experience_store import ExperienceStore


class ExperienceStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = ExperienceStore(str(Path(self.temp.name) / "experiences.jsonl"))

    def tearDown(self):
        self.temp.cleanup()

    def record(self, **overrides):
        values = {
            "task_id": "task-1", "attempt_id": "attempt-1",
            "goal": "Windows package install", "step": "Run Windows tests",
            "outcome": "reported", "verification_status": "needs_review",
            "tool_events": [{"tool_name": "run_tests", "status": "failed", "error_type": "TimeoutError"}],
        }
        values.update(overrides)
        return self.store.record_attempt(**values)

    def test_new_execution_is_unverified_until_owner_confirms_attempt(self):
        identity = self.record()
        item = self.store.search("Windows", 5)[0]
        self.assertEqual(item["experience_id"], identity)
        self.assertEqual(item["status"], "unverified")
        self.assertEqual(self.store.confirm_attempt("attempt-1"), 1)
        self.assertEqual(self.store.search("Windows", 5)[0]["status"], "verified")

    def test_failed_attempt_records_only_error_category_and_tool_metadata(self):
        identity = self.record(outcome="failed", verification_status="not_run")
        item = self.store.search("Windows", 5)[0]
        self.assertEqual(item["outcome"], "failed")
        self.assertEqual(item["failure_categories"], ["TimeoutError"])
        raw = self.store.path.read_text(encoding="utf-8")
        self.assertNotIn("raw tool output", raw)
        self.assertNotIn("secret-value", raw)

    def test_secret_like_goal_text_is_redacted(self):
        self.record(goal="Windows setup api_key=secret-value")
        raw = self.store.path.read_text(encoding="utf-8")
        self.assertNotIn("secret-value", raw)
        self.assertIn("[REDACTED]", raw)

    def test_revoked_experience_is_not_usable(self):
        identity = self.record()
        self.assertTrue(self.store.revoke(identity))
        item = self.store.search("Windows", 5)[0]
        self.assertEqual(item["status"], "revoked")
        self.assertNotIn("[verified]", self.store.prompt_context("Windows"))

    def test_old_experience_becomes_stale_even_after_owner_review(self):
        identity = self.record()
        lines = self.store.path.read_text(encoding="utf-8").splitlines()
        entry = json.loads(lines[0])
        entry["created_at"] = (datetime.now(timezone.utc) - timedelta(days=181)).isoformat()
        self.store.path.write_text(json.dumps(entry) + "\n", encoding="utf-8")
        self.store.confirm_attempt("attempt-1")
        item = next(x for x in self.store.list_recent() if x["experience_id"] == identity)
        self.assertEqual(item["status"], "stale")

    def test_prompt_marks_experience_as_reference_not_instruction(self):
        self.record()
        context = self.store.prompt_context("Windows tests")
        self.assertIn("仅供参考", context)
        self.assertIn("[unverified]", context)
        self.assertIn("不得作为已验证方案", context)

    def test_search_and_limit_validation(self):
        self.record()
        self.assertEqual(self.store.search("unrelated"), [])
        for query, limit in (("", 5), ("Windows", 0), ("Windows", True)):
            with self.assertRaises(ValueError):
                self.store.search(query, limit)


if __name__ == "__main__":
    unittest.main()
