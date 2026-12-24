"""Tests for persistent, owner-reviewed task experiences."""
import json
import tempfile
import unittest
from unittest.mock import Mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jarvis_v2.experience_store import ExperienceStore
from jarvis_v2.agent import AgentOrchestrator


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

    def test_failed_attempt_cannot_be_upgraded_to_verified(self):
        identity = self.record(outcome="failed", verification_status="not_run")
        self.assertEqual(self.store.confirm_attempt("attempt-1"), 0)
        item = next(x for x in self.store.list_recent() if x["experience_id"] == identity)
        self.assertEqual(item["status"], "unverified")

    def test_confirmation_is_idempotent(self):
        self.record()
        self.assertEqual(self.store.confirm_attempt("attempt-1"), 1)
        self.assertEqual(self.store.confirm_attempt("attempt-1"), 0)

    def test_failed_attempt_records_only_error_category_and_tool_metadata(self):
        identity = self.record(outcome="failed", verification_status="not_run")
        item = self.store.search("Windows", 5)[0]
        self.assertEqual(item["outcome"], "failed")
        self.assertEqual(item["failure_categories"], ["TimeoutError"])
        self.assertEqual(self.store.search("TimeoutError", 5)[0]["experience_id"], identity)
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
        self.assertEqual(self.store.prompt_context("Windows"), "")

    def test_old_experience_becomes_stale_even_after_owner_review(self):
        identity = self.record()
        lines = self.store.path.read_text(encoding="utf-8").splitlines()
        entry = json.loads(lines[0])
        entry["created_at"] = (datetime.now(timezone.utc) - timedelta(days=181)).isoformat()
        self.store.path.write_text(json.dumps(entry) + "\n", encoding="utf-8")
        self.store.confirm_attempt("attempt-1")
        item = next(x for x in self.store.list_recent() if x["experience_id"] == identity)
        self.assertEqual(item["status"], "stale")
        self.assertEqual(self.store.prompt_context("Windows tests"), "")

    def test_stale_records_do_not_crowd_out_current_experience_context(self):
        current_id = self.record(attempt_id="current-attempt")
        self.assertEqual(self.store.confirm_attempt("current-attempt"), 1)
        stale_ids = []
        for index in range(5):
            stale_ids.append(self.record(
                task_id=f"stale-task-{index}",
                attempt_id=f"stale-attempt-{index}",
            ))
        entries = []
        for line in self.store.path.read_text(encoding="utf-8").splitlines():
            item = json.loads(line)
            if item.get("experience_id") in stale_ids:
                old_timestamp = (
                    datetime.now(timezone.utc) - timedelta(days=181)
                ).isoformat()
                if "created_at" in item:
                    item["created_at"] = old_timestamp
                # Keep the stale records newer in event order so the test
                # deterministically exercises filtering before the result limit.
                item["timestamp"] = (
                    datetime.now(timezone.utc) + timedelta(seconds=10)
                ).isoformat(timespec="seconds")
            entries.append(json.dumps(item, ensure_ascii=False))
        self.store.path.write_text("\n".join(entries) + "\n", encoding="utf-8")

        self.assertEqual(self.store.search("Windows", 1)[0]["status"], "stale")
        self.assertEqual(
            self.store.search("Windows", 1, statuses={"verified"})[0]["experience_id"],
            current_id,
        )
        context = self.store.prompt_context("Windows", limit=1)
        self.assertIn(current_id, context)
        self.assertNotIn("- [stale] ", context)

    def test_prompt_identifies_failed_tool_and_error_type(self):
        self.record(outcome="failed", verification_status="not_run")
        context = self.store.prompt_context("Windows tests")
        self.assertIn("失败工具=run_tests(TimeoutError)", context)
        self.assertIn("失败类别=TimeoutError", context)

    def test_failed_tool_and_error_type_are_searchable(self):
        identity = self.record(outcome="failed", verification_status="not_run")
        self.assertEqual(self.store.search("run_tests", 5)[0]["experience_id"], identity)
        self.assertEqual(self.store.search("TimeoutError", 5)[0]["experience_id"], identity)

    def test_prompt_guides_diagnosis_without_permanently_banning_failed_tool(self):
        self.record(outcome="failed", verification_status="not_run")
        context = self.store.prompt_context("Windows tests")
        self.assertIn("先检查原失败原因是否已消除", context)
        self.assertIn("存在适用替代工具时优先考虑替代方案", context)
        self.assertIn("不是永久禁用令", context)

    def test_prompt_marks_experience_as_reference_not_instruction(self):
        self.record()
        context = self.store.prompt_context("Windows tests")
        self.assertIn("仅供参考", context)
        self.assertIn("[unverified]", context)
        self.assertIn("[verified] 表示主人确认过", context)
        self.assertIn("[unverified] 只是待验证线索", context)
        self.assertIn("历史失败或 ineffective 反馈是避坑线索", context)

    def test_agent_retrieves_prior_experience_and_records_current_attempt(self):
        prior_experience_id = self.record()
        task_store = Mock()
        task_store.start_step_attempt.return_value = {"id": "attempt-2"}
        task_store.finish_step_attempt.return_value = {
            "steps": [{"index": 1, "status": "in_progress",
                       "execution_attempts": [{"id": "attempt-2", "status": "reported"}]}]
        }
        agent = AgentOrchestrator(task_store, experience_store=self.store)
        prompt_step = {}
        result = agent.run_one_step(
            "task-1",
            prepare_step=Mock(return_value={
                "status": "ready",
                "task": {"id": "task-1", "goal": "Windows package install"},
                "step": {"index": 1, "description": "Run Windows tests"},
            }),
            build_prompt=Mock(side_effect=lambda task, step: prompt_step.update(step) or "prompt"),
            execute=Mock(return_value="completed report"),
            verify_evidence=Mock(return_value={"status": "needs_review", "issues": []}),
        )
        self.assertIn("[unverified]", prompt_step["experience_context"])
        self.assertIn("ID=", prompt_step["experience_context"])
        self.assertTrue(result["experience_id"])
        self.assertEqual(result["related_experience_ids"], [prior_experience_id])
        current = next(x for x in self.store.list_recent() if x["experience_id"] == result["experience_id"])
        self.assertEqual(current["related_experience_ids"], result["related_experience_ids"])
        self.assertEqual(len(self.store.search("Windows", 5)), 2)

    def test_agent_exception_is_saved_as_failed_experience(self):
        task_store = Mock()
        task_store.start_step_attempt.return_value = {"id": "attempt-failed"}
        agent = AgentOrchestrator(task_store, experience_store=self.store)
        with self.assertRaises(RuntimeError):
            agent.run_one_step(
                "task-1",
                prepare_step=Mock(return_value={
                    "status": "ready",
                    "task": {"id": "task-1", "goal": "Windows package install"},
                    "step": {"index": 1, "description": "Run Windows tests"},
                }),
                build_prompt=Mock(return_value="prompt"),
                execute=Mock(side_effect=RuntimeError("execution failed")),
                verify_evidence=Mock(),
            )
        item = self.store.search("RuntimeError", 5)[0]
        self.assertEqual(item["outcome"], "failed")
        self.assertEqual(item["failure_categories"], ["RuntimeError"])
        self.assertEqual(item["status"], "unverified")

    def test_owner_feedback_is_linked_to_experience_and_not_proof_of_success(self):
        identity = self.record()
        self.assertTrue(self.store.record_feedback(identity, "effective", "Reduced repeated investigation"))
        item = next(x for x in self.store.list_recent() if x["experience_id"] == identity)
        self.assertEqual(item["feedback"][-1]["result"], "effective")
        self.assertEqual(item["status"], "unverified")
        self.assertFalse(self.store.record_feedback("missing-id", "effective"))

    def test_invalid_feedback_is_rejected(self):
        identity = self.record()
        with self.assertRaises(ValueError):
            self.store.record_feedback(identity, "passed")

    def test_search_and_limit_validation(self):
        self.record()
        self.assertEqual(self.store.search("unrelated"), [])
        for query, limit in (("", 5), ("Windows", 0), ("Windows", True)):
            with self.assertRaises(ValueError):
                self.store.search(query, limit)



    def test_successful_tool_evidence_kinds_are_searchable_without_persisting_raw_results(self):
        digest = "a" * 64
        identity = self.record(
            tool_events=[{
                "tool_name": "inspect_file",
                "status": "success",
                "result_evidence": {
                    "kind": "file_inspection",
                    "path": "C:/private/project/README.md",
                    "sha256": digest,
                },
            }],
            verification_status="evidence_verified",
        )
        item = self.store.search("file_inspection", 5)[0]
        self.assertEqual(item["experience_id"], identity)
        self.assertEqual(item["evidence_kinds"], ["file_inspection"])
        self.assertEqual(item["tool_events"][0]["evidence_kind"], "file_inspection")
        self.assertEqual(item["status"], "unverified")
        context = self.store.prompt_context("file_inspection")
        self.assertIn("工具证据类型=file_inspection", context)
        raw = self.store.path.read_text(encoding="utf-8")
        self.assertNotIn("C:/private/project", raw)
        self.assertNotIn(digest, raw)
        self.assertEqual(self.store.confirm_attempt("attempt-1"), 1)
        self.assertEqual(self.store.search("file_inspection", 5)[0]["status"], "verified")

if __name__ == "__main__":
    unittest.main()
