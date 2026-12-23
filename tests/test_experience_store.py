"""Tests for persistent, owner-reviewed task experiences."""
import json
import multiprocessing
import tempfile
import unittest
from unittest.mock import Mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jarvis_v2.experience_store import ExperienceStore
from jarvis_v2.agent import AgentOrchestrator


def _record_experience_in_process(path: str, barrier, index: int) -> None:
    store = ExperienceStore(path)
    barrier.wait(timeout=10)
    store.record_attempt(
        task_id=f"task-{index}", attempt_id=f"attempt-{index}",
        goal="Concurrent persistence", step="Record experience",
        outcome="reported", verification_status="needs_review",
        tool_events=[],
    )


class ExperienceStoreMultiprocessTests(unittest.TestCase):
    def test_concurrent_process_appends_preserve_all_experiences(self):
        with tempfile.TemporaryDirectory() as temp:
            path = str(Path(temp) / "experiences.jsonl")
            context = multiprocessing.get_context("spawn")
            count = 5
            barrier = context.Barrier(count)
            processes = [
                context.Process(target=_record_experience_in_process, args=(path, barrier, i))
                for i in range(count)
            ]
            for process in processes:
                process.start()
            for process in processes:
                process.join(20)
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join()
            self.assertEqual([process.exitcode for process in processes], [0] * count)
            items = ExperienceStore(path).list_recent(limit=20)
            self.assertEqual({item["source_attempt_id"] for item in items},
                             {f"attempt-{i}" for i in range(count)})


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

    def test_prompt_marks_experience_as_reference_not_instruction(self):
        self.record()
        context = self.store.prompt_context("Windows tests")
        self.assertIn("仅供参考", context)
        self.assertIn("[unverified]", context)
        self.assertIn("不得作为已验证方案", context)

    def test_agent_retrieves_prior_experience_and_records_current_attempt(self):
        prior_experience_id = self.record()
        task_store = Mock()
        task_store.start_step_attempt.return_value = {"id": "attempt-2"}
        task_store.finish_step_attempt.return_value = {
            "steps": [{"index": 1, "status": "in_progress",
                       "execution_attempts": [{"id": "attempt-2", "status": "reported"}]}]
        }
        task_store.record_step_verification.return_value = {
            "steps": [{"index": 1, "status": "in_progress",
                       "execution_attempts": [{
                           "id": "attempt-2", "status": "reported",
                           "verification": {"status": "needs_review", "issues": []},
                       }]}]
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


    def test_corrupt_interior_journal_record_fails_closed(self):
        self.record()
        with self.store.path.open("ab") as handle:
            handle.write(b'{"event": broken}\\n')
        self.record(attempt_id="attempt-2")
        with self.assertRaisesRegex(ValueError, "第 2 行 JSON 损坏"):
            self.store.list_recent()

    def test_incomplete_final_append_is_ignored_but_not_rewritten(self):
        identity = self.record()
        with self.store.path.open("ab") as handle:
            handle.write(b'{"event":"attempt_recorded"')
        before = self.store.path.read_bytes()
        items = self.store.list_recent()
        self.assertEqual([item["experience_id"] for item in items], [identity])
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_history_older_than_5000_events_remains_available(self):
        identity = self.record()
        records = [
            json.dumps({
                "event": "feedback_recorded",
                "experience_id": identity,
                "feedback_result": "uncertain",
                "feedback_note": str(index),
            }, separators=(",", ":")) + "\\n"
            for index in range(5000)
        ]
        with self.store.path.open("a", encoding="utf-8") as handle:
            handle.writelines(records)
        item = next(x for x in self.store.list_recent() if x["experience_id"] == identity)
        self.assertEqual(item["status"], "unverified")
        self.assertEqual(item["feedback"][-1]["note"], "4999")


if __name__ == "__main__":
    unittest.main()
