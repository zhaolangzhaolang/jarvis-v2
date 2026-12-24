"""Tests for one-time owner-approved repair execution and verification."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_v2 import repair_execution


class RepairExecutionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "sample.py").write_bytes(b"value = 1\n")
        (self.root / "tests").mkdir()
        (self.root / "tests" / "test_sample.py").write_text(
            "import unittest\nclass SampleTests(unittest.TestCase):\n    def test_value(self):\n        self.assertTrue(True)\n",
            encoding="utf-8",
        )
        self.workspace = patch.dict(os.environ, {
            "JARVIS_WORKSPACE": str(self.root),
            "JARVIS_HOME": str(self.root / ".jarvis-home"),
        })
        self.workspace.start()
        repair_execution._PENDING.clear()

    def tearDown(self) -> None:
        repair_execution._PENDING.clear()
        self.workspace.stop()
        self.temp.cleanup()

    def _prepare(self, target: str = "test_sample.py::SampleTests::test_value") -> tuple[str, str]:
        original = (self.root / "sample.py").read_bytes()
        digest = hashlib.sha256(original).hexdigest()
        result = json.loads(repair_execution.prepare_repair_change(
            "sample.py", "value = 2\n", digest, target
        ))
        self.assertEqual(result["status"], "awaiting_owner_approval")
        self.assertFalse(result["write_performed"])
        self.assertEqual(result["test_target"], target)
        self.assertIn("-value = 1", result["diff"])
        return result["approval_id"], digest

    @staticmethod
    def _report(status: str, exit_code: int | None) -> str:
        return "结构化测试故障报告（JSON）：\n" + json.dumps({
            "status": status, "target": "test_sample.py::SampleTests::test_value",
            "exit_code": exit_code, "duration_seconds": 0.1, "timeout_seconds": 300,
            "failed_test_ids": [], "error_summary": "",
        })

    def test_task_context_is_returned_after_owner_approved_repair(self) -> None:
        approval_id, _ = self._prepare()
        repair_execution.attach_repair_task_context(approval_id, "task-123", 2)
        with patch("jarvis_v2.repair_execution.run_workspace_tests", return_value=self._report("passed", 0)):
            result = json.loads(repair_execution.execute_approved_repair(approval_id))
        self.assertEqual(result["task_context"], {"task_id": "task-123", "step_index": 2})


    def test_pending_repair_preview_is_listed_and_owner_can_reject_without_writing(self) -> None:
        approval_id, _ = self._prepare()
        pending = repair_execution.list_pending_repair_approvals()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["approval_id"], approval_id)
        self.assertIn("-value = 1", pending[0]["diff"])
        self.assertEqual(pending[0]["approval_command"], f"/approve-repair {approval_id}")
        rejected = repair_execution.reject_pending_repair_approval(approval_id)
        self.assertEqual(rejected["status"], "rejected")
        self.assertEqual(repair_execution.list_pending_repair_approvals(), [])
        self.assertEqual((self.root / "sample.py").read_text(encoding="utf-8"), "value = 1\n")
        journal = self.root / ".jarvis-home" / "repair-records.jsonl"
        event = json.loads(journal.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(event["event"], "owner_repair_approval_decision")
        self.assertEqual(event["decision"], "rejected")

    def test_stale_repair_preview_is_visible_but_not_executable_from_snapshot(self) -> None:
        approval_id, _ = self._prepare()
        (self.root / "sample.py").write_text("value = 9\n", encoding="utf-8")
        pending = repair_execution.list_pending_repair_approvals()
        self.assertEqual(pending[0]["approval_id"], approval_id)
        self.assertEqual(pending[0]["status"], "stale_or_unavailable")

    def test_preview_does_not_write_without_owner_approval(self) -> None:
        self._prepare()
        self.assertEqual((self.root / "sample.py").read_text(encoding="utf-8"), "value = 1\n")

    def test_approval_executes_once_backs_up_and_records_passing_test(self) -> None:
        approval_id, original_digest = self._prepare()
        with patch("jarvis_v2.repair_execution.run_workspace_tests", return_value=self._report("passed", 0)) as run_tests:
            result = json.loads(repair_execution.execute_approved_repair(approval_id))
        self.assertEqual(result["status"], "verified")
        self.assertTrue(result["approval_consumed"])
        self.assertTrue(result["write_performed"])
        self.assertEqual(result["verification"]["status"], "passed")
        self.assertEqual(result["verification_scope"], "targeted")
        self.assertFalse(result["full_suite_verified"])
        self.assertEqual(result["baseline_status"], "not_run")
        self.assertEqual(result["regression_assessment"], "not_assessed")
        journal = self.root / ".jarvis-home" / "repair-records.jsonl"
        events = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([event["event"] for event in events], ["owner_repair_approval_decision", "file_written", "tests_executed", "repair_execution_completed"])
        self.assertEqual(events[-1]["status"], "verified")
        self.assertEqual(events[-1]["test_target"], "test_sample.py::SampleTests::test_value")
        self.assertEqual(events[-1]["verification_scope"], "targeted")
        self.assertFalse(events[-1]["full_suite_verified"])
        self.assertEqual(events[-1]["baseline_status"], "not_run")
        self.assertEqual(events[-1]["regression_assessment"], "not_assessed")
        self.assertEqual(events[-1]["previous_sha256"], original_digest)
        self.assertEqual(events[-1]["new_sha256"], hashlib.sha256(b"value = 2\n").hexdigest())
        self.assertTrue(events[-1]["backup"].endswith("sample.py"))
        self.assertEqual(result["repair_record"]["status"], "saved")
        self.assertIsNone(result["follow_up_plan"])
        run_tests.assert_called_once_with("test_sample.py::SampleTests::test_value")
        self.assertEqual((self.root / "sample.py").read_text(encoding="utf-8"), "value = 2\n")
        backups = list((self.root / ".jarvis-home" / "backups").rglob("sample.py"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "value = 1\n")
        with self.assertRaisesRegex(ValueError, "不存在、已使用"):
            repair_execution.execute_approved_repair(approval_id)

    def test_all_target_marks_full_suite_verified(self) -> None:
        approval_id, _ = self._prepare("all")
        with patch("jarvis_v2.repair_execution.run_workspace_tests", return_value=self._report("passed", 0)):
            result = json.loads(repair_execution.execute_approved_repair(approval_id))
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["verification_scope"], "full_suite")
        self.assertTrue(result["full_suite_verified"])
        journal = self.root / ".jarvis-home" / "repair-records.jsonl"
        events = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(events[-1]["verification_scope"], "full_suite")
        self.assertTrue(events[-1]["full_suite_verified"])

    def test_real_bounded_test_runner_result_is_parsed_and_verified(self) -> None:
        approval_id, _ = self._prepare()
        result = json.loads(repair_execution.execute_approved_repair(approval_id))
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["verification"]["status"], "passed")
        self.assertEqual(result["verification"]["exit_code"], 0)
        self.assertLessEqual(result["verification"]["timeout_seconds"], 300)

    def test_failed_verification_keeps_change_and_reports_failure(self) -> None:
        approval_id, _ = self._prepare()
        with patch("jarvis_v2.repair_execution.run_workspace_tests", return_value=self._report("failed", 1)):
            result = json.loads(repair_execution.execute_approved_repair(approval_id))
        self.assertEqual(result["status"], "verification_failed")
        self.assertEqual((self.root / "sample.py").read_text(encoding="utf-8"), "value = 2\n")
        self.assertIn("保留现场", result["next_step"])
        self.assertEqual(result["follow_up_plan"]["plan_status"], "investigation_required")
        self.assertFalse(result["follow_up_plan"]["write_authorized"])
        self.assertFalse(result["follow_up_plan"]["execution_performed"])

    def test_timeout_verification_is_not_success(self) -> None:
        approval_id, _ = self._prepare()
        with patch("jarvis_v2.repair_execution.run_workspace_tests", return_value=self._report("timeout", None)):
            result = json.loads(repair_execution.execute_approved_repair(approval_id))
        self.assertEqual(result["status"], "verification_timeout")
        self.assertNotEqual(result["status"], "verified")
        self.assertEqual(result["follow_up_plan"]["test_status"], "timeout")
        self.assertFalse(result["follow_up_plan"]["write_authorized"])

    def test_changed_file_invalidates_approval_and_consumes_token(self) -> None:
        approval_id, _ = self._prepare()
        (self.root / "sample.py").write_text("value = 3\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "文件已变化"):
            repair_execution.execute_approved_repair(approval_id)
        with self.assertRaisesRegex(ValueError, "不存在、已使用"):
            repair_execution.execute_approved_repair(approval_id)

    def test_new_file_creation_requires_owner_approval_and_runs_verification(self) -> None:
        result = json.loads(repair_execution.prepare_repair_change(
            "new_module.py", "VALUE = 42\n", "NEW_FILE",
            "test_sample.py::SampleTests::test_value"
        ))
        self.assertEqual(result["operation"], "create")
        self.assertFalse(result["write_performed"])
        self.assertFalse((self.root / "new_module.py").exists())
        pending = repair_execution.list_pending_repair_approvals()
        self.assertEqual(pending[0]["operation"], "create")
        self.assertEqual(pending[0]["status"], "awaiting_owner_approval")
        self.assertIn("+VALUE = 42", pending[0]["diff"])
        approval_id = result["approval_id"]
        with patch("jarvis_v2.repair_execution.run_workspace_tests", return_value=self._report("passed", 0)):
            executed = json.loads(repair_execution.execute_approved_repair(approval_id))
        self.assertEqual(executed["status"], "verified")
        self.assertEqual(executed["operation"], "create")
        self.assertEqual((self.root / "new_module.py").read_text(encoding="utf-8"), "VALUE = 42\n")
        self.assertIn("备份：无", executed["write_result"])
        self.assertEqual(executed["repair_record"]["status"], "saved")
        journal = self.root / ".jarvis-home" / "repair-records.jsonl"
        events = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
        self.assertIsNone(events[-1]["previous_sha256"])
        self.assertEqual(events[-1]["operation"], "create")
        self.assertIsNone(events[-1]["backup"])
        with self.assertRaisesRegex(ValueError, "不存在、已使用"):
            repair_execution.execute_approved_repair(approval_id)

    def test_new_file_creation_rejects_existing_target_before_staging(self) -> None:
        digest = hashlib.sha256((self.root / "sample.py").read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, "已存在"):
            repair_execution.prepare_repair_change("sample.py", "new", "NEW_FILE")

    def test_approval_audit_failure_blocks_write_and_consumes_token(self) -> None:
        for error in (OSError("disk unavailable"), ValueError("invalid audit record")):
            with self.subTest(error=type(error).__name__):
                repair_execution._PENDING.clear()
                approval_id, _ = self._prepare()
                with patch(
                    "jarvis_v2.repair_execution.record_repair_approval_decision",
                    side_effect=error,
                ), patch(
                    "jarvis_v2.repair_execution.run_workspace_tests"
                ) as run_tests:
                    with self.assertRaises(type(error)):
                        repair_execution.execute_approved_repair(approval_id)
                self.assertEqual(
                    (self.root / "sample.py").read_text(encoding="utf-8"),
                    "value = 1\\n",
                )
                run_tests.assert_not_called()
                with self.assertRaisesRegex(ValueError, "不存在、已使用"):
                    repair_execution.execute_approved_repair(approval_id)

    def test_approval_audit_failure_blocks_write_and_consumes_token(self) -> None:
        for error in (OSError("disk unavailable"), ValueError("invalid audit record")):
            with self.subTest(error=type(error).__name__):
                repair_execution._PENDING.clear()
                approval_id, _ = self._prepare()
                with patch(
                    "jarvis_v2.repair_execution.record_repair_approval_decision",
                    side_effect=error,
                ), patch(
                    "jarvis_v2.repair_execution.run_workspace_tests"
                ) as run_tests:
                    with self.assertRaises(type(error)):
                        repair_execution.execute_approved_repair(approval_id)
                self.assertEqual(
                    (self.root / "sample.py").read_text(encoding="utf-8"),
                    "value = 1\\n",
                )
                run_tests.assert_not_called()
                with self.assertRaisesRegex(ValueError, "不存在、已使用"):
                    repair_execution.execute_approved_repair(approval_id)

    def test_unknown_approval_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "不存在、已使用"):
            repair_execution.execute_approved_repair("not-a-token")

    def test_invalid_verification_target_is_rejected_before_staging(self) -> None:
        digest = hashlib.sha256((self.root / "sample.py").read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, "仅允许"):
            repair_execution.prepare_repair_change("sample.py", "value = 2\n", digest, "../bad.py")

    def test_noop_change_is_not_staged(self) -> None:
        digest = hashlib.sha256((self.root / "sample.py").read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, "完全相同"):
            repair_execution.prepare_repair_change("sample.py", "value = 1\n", digest)


if __name__ == "__main__":
    unittest.main()
