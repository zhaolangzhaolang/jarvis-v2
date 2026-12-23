"""Tests for the read-only development-cycle lifecycle evaluator."""
from __future__ import annotations
import copy
import unittest
from jarvis_v2.development_cycle import evaluate_development_cycle


class DevelopmentCycleTests(unittest.TestCase):
    def test_plan_and_approval_are_not_execution(self):
        step = {"status": "pending"}
        self.assertEqual(evaluate_development_cycle(step)["status"], "planned")
        self.assertEqual(evaluate_development_cycle(step, approval_status="awaiting_owner_approval")["status"], "awaiting_owner_approval")
        approved = evaluate_development_cycle(step, approval_status="approved")
        self.assertEqual(approved["status"], "approved")
        self.assertFalse(approved["automatic_execution"])

    def test_running_reported_and_interrupted_attempts(self):
        self.assertEqual(evaluate_development_cycle({"execution_attempts": [{"status": "running"}]})["status"], "executing")
        self.assertEqual(evaluate_development_cycle({"execution_attempts": [{"status": "reported"}]})["status"], "verifying")
        self.assertEqual(evaluate_development_cycle({"execution_attempts": [{"status": "blocked"}]})["status"], "blocked")
        self.assertEqual(evaluate_development_cycle({"execution_attempts": [{"status": "failed"}]})["status"], "needs_recovery")
        self.assertEqual(evaluate_development_cycle({"execution_attempts": [{"status": "interrupted"}]})["status"], "needs_recovery")

    def test_verified_repair_requires_passed_test_and_zero_exit(self):
        step = {"owner_approved_repairs": [{"status": "verified", "verification_status": "passed", "exit_code": 0}]}
        self.assertEqual(evaluate_development_cycle(step)["status"], "verified")
        legacy = {"owner_approved_repairs": [{"status": "success", "verification_status": "passed", "exit_code": 0}]}
        self.assertEqual(evaluate_development_cycle(legacy)["status"], "verified")
        legacy["owner_approved_repairs"][0].pop("verification_status")
        self.assertEqual(evaluate_development_cycle(legacy)["status"], "needs_recovery")
        step["owner_approved_repairs"][0]["exit_code"] = 1
        self.assertEqual(evaluate_development_cycle(step)["status"], "needs_recovery")
        step["owner_approved_repairs"][0]["exit_code"] = 0
        step["owner_approved_repairs"][0].pop("verification_status")
        self.assertEqual(evaluate_development_cycle(step)["status"], "needs_recovery")

    def test_failure_timeout_partial_write_and_missing_evidence(self):
        cases = [
            ({"status": "verification_failed", "verification_status": "failed"}, "verification_failed"),
            ({"status": "verification_timeout", "verification_status": "timeout"}, "verification_timeout"),
            ({"status": "partial_write_failure", "verification_status": "not_run"}, "partial_write"),
            ({"status": "verification_error", "verification_status": "error"}, "needs_recovery"),
        ]
        for record, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(evaluate_development_cycle({"owner_approved_repairs": [record]})["status"], expected)

    def test_incomplete_recovery_batch_never_becomes_verified(self):
        batch = {"files": [{"state": "written", "reconciliation": "matches_proposed"}], "verification": {"status": "passed", "exit_code": 0}}
        self.assertEqual(evaluate_development_cycle({"status": "in_progress"}, [batch])["status"], "needs_recovery")
        self.assertEqual(evaluate_development_cycle({"status": "in_progress"}, [{"files": []}])["status"], "needs_recovery")

    def test_conflicting_or_mixed_file_states_are_partial_write(self):
        batch = {"files": [
            {"state": "written", "reconciliation": "matches_proposed"},
            {"state": "planned_not_started", "reconciliation": "matches_expected"},
        ], "verification": {"status": "passed", "exit_code": 0}}
        self.assertEqual(evaluate_development_cycle({"status": "in_progress"}, [batch])["status"], "partial_write")

    def test_reported_attempt_requires_persisted_verification(self):
        attempt = {"status": "reported"}
        self.assertEqual(evaluate_development_cycle({"execution_attempts": [attempt]})["status"], "verifying")
        attempt["verification"] = {"status": "evidence_verified", "ready_for_owner_review": True}
        result = evaluate_development_cycle({"execution_attempts": [attempt]})
        self.assertEqual(result["status"], "verifying")
        self.assertIn("持久化", result["reason"])
        attempt["verification"] = {"status": "needs_review", "ready_for_owner_review": False}
        self.assertEqual(evaluate_development_cycle({"execution_attempts": [attempt]})["status"], "needs_recovery")

    def test_blocked_step_takes_precedence(self):
        self.assertEqual(evaluate_development_cycle({"status": "blocked", "block_reason": "等待输入"})["status"], "blocked")

    def test_evaluator_is_read_only(self):
        step = {"status": "in_progress", "execution_attempts": [{"status": "running"}]}
        batch = {"files": [{"state": "written", "reconciliation": "matches_proposed"}], "verification": {"status": "passed", "exit_code": 0}}
        before = copy.deepcopy((step, batch))
        result = evaluate_development_cycle(step, [batch])
        self.assertEqual((step, batch), before)
        self.assertTrue(result["read_only"])
        self.assertFalse(result["task_mutation"])
        self.assertFalse(result["automatic_retry"])

    def test_invalid_inputs_are_rejected(self):
        with self.assertRaises(ValueError):
            evaluate_development_cycle("not-a-step")
        with self.assertRaises(ValueError):
            evaluate_development_cycle({"status": "pending"}, approval_status="executed")


if __name__ == "__main__":
    unittest.main()
