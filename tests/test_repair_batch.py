"""Tests for one-approval multi-file repair batches."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_v2 import repair_batch


class RepairBatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "existing.py").write_bytes(b"VALUE = 1\n")
        (self.root / "tests").mkdir()
        (self.root / "tests" / "test_sample.py").write_text(
            "import unittest\nclass SampleTests(unittest.TestCase):\n"
            "    def test_value(self): self.assertTrue(True)\n", encoding="utf-8"
        )
        self.env = patch.dict(os.environ, {
            "JARVIS_WORKSPACE": str(self.root),
            "JARVIS_HOME": str(self.root / ".jarvis-home"),
        })
        self.env.start()
        repair_batch._PENDING_BATCHES.clear()

    def tearDown(self) -> None:
        repair_batch._PENDING_BATCHES.clear()
        self.env.stop()
        self.temp.cleanup()

    def _changes(self):
        digest = hashlib.sha256(b"VALUE = 1\n").hexdigest()
        return [
            {"path": "existing.py", "content": "VALUE = 2\n", "expected_sha256": digest},
            {"path": "new_module.py", "content": "NEW_VALUE = 3\n", "expected_sha256": "NEW_FILE"},
        ]

    @staticmethod
    def _report():
        return json.dumps({
            "status": "passed", "exit_code": 0, "target": "test_sample.py",
            "duration_seconds": 0.1, "timeout_seconds": 300,
            "failed_test_ids": [], "error_summary": "",
        })

    def test_batch_preview_is_read_only_and_has_one_approval(self):
        proposal = json.loads(repair_batch.prepare_repair_batch(
            self._changes(), "test_sample.py"
        ))
        self.assertEqual(proposal["status"], "awaiting_owner_approval")
        self.assertEqual(proposal["file_count"], 2)
        self.assertEqual([item["operation"] for item in proposal["files"]], ["replace", "create"])
        self.assertIn("-VALUE = 1", proposal["files"][0]["diff"])
        self.assertIn("+NEW_VALUE = 3", proposal["files"][1]["diff"])
        self.assertFalse(proposal["write_performed"])
        self.assertEqual((self.root / "existing.py").read_text(encoding="utf-8"), "VALUE = 1\n")
        self.assertFalse((self.root / "new_module.py").exists())
        self.assertIn("/approve-repair-batch ", proposal["approval_instruction"])

    def test_batch_preflights_every_file_before_any_write(self):
        proposal = json.loads(repair_batch.prepare_repair_batch(
            self._changes(), "test_sample.py"
        ))
        (self.root / "existing.py").write_text("VALUE = external\n", encoding="utf-8")
        repair_batch.attach_repair_batch_task_context(
            proposal["approval_id"], "task-preflight", 1
        )
        result = json.loads(repair_batch.execute_approved_repair_batch(proposal["approval_id"]))
        self.assertEqual(result["status"], "preflight_failed")
        self.assertEqual(result["written_files"], [])
        self.assertEqual(result["failed_path"], "existing.py")
        self.assertEqual(result["verification"]["status"], "not_run")
        self.assertEqual(result["task_context"], {"task_id": "task-preflight", "step_index": 1})
        self.assertIn("未写入", result["next_step"])
        self.assertFalse((self.root / "new_module.py").exists())
        self.assertEqual((self.root / "existing.py").read_text(encoding="utf-8"), "VALUE = external\n")

    def test_changed_approved_diff_returns_preflight_failure_with_task_context(self):
        proposal = json.loads(repair_batch.prepare_repair_batch(
            self._changes(), "test_sample.py"
        ))
        repair_batch.attach_repair_batch_task_context(
            proposal["approval_id"], "task-diff-change", 1
        )
        original_preview = repair_batch._preview
        calls = 0

        def changed_preview(change):
            nonlocal calls
            calls += 1
            preview = original_preview(change)
            if calls == 1:
                preview["diff"] += "\n# external diff change"
            return preview

        with patch("jarvis_v2.repair_batch._preview", side_effect=changed_preview):
            result = json.loads(
                repair_batch.execute_approved_repair_batch(proposal["approval_id"])
            )

        self.assertEqual(result["status"], "preflight_failed")
        self.assertEqual(result["written_files"], [])
        self.assertEqual(result["failed_path"], "existing.py")
        self.assertEqual(result["verification"]["status"], "not_run")
        self.assertEqual(
            result["task_context"],
            {"task_id": "task-diff-change", "step_index": 1},
        )
        self.assertFalse((self.root / "new_module.py").exists())
        self.assertEqual(
            (self.root / "existing.py").read_text(encoding="utf-8"),
            "VALUE = 1" + chr(10),
        )

    def test_batch_task_context_is_returned_after_approved_execution(self):
        proposal = json.loads(repair_batch.prepare_repair_batch(
            self._changes(), "test_sample.py"
        ))
        repair_batch.attach_repair_batch_task_context(proposal["approval_id"], "task-123", 2)
        with patch("jarvis_v2.repair_batch.run_workspace_tests", return_value=self._report()):
            result = json.loads(repair_batch.execute_approved_repair_batch(proposal["approval_id"]))
        self.assertEqual(result["task_context"], {"task_id": "task-123", "step_index": 2})

    def test_batch_executes_all_files_after_one_approval_and_verifies_once(self):
        proposal = json.loads(repair_batch.prepare_repair_batch(
            self._changes(), "test_sample.py"
        ))
        with patch("jarvis_v2.repair_batch.run_workspace_tests", return_value=self._report()) as run:
            result = json.loads(repair_batch.execute_approved_repair_batch(proposal["approval_id"]))
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["file_count"], 2)
        self.assertEqual(result["verification_target"], "test_sample.py")
        self.assertEqual((self.root / "existing.py").read_text(encoding="utf-8"), "VALUE = 2\n")
        self.assertEqual((self.root / "new_module.py").read_text(encoding="utf-8"), "NEW_VALUE = 3\n")
        self.assertEqual([item["status"] for item in result["repair_records"]], ["saved", "saved"])
        run.assert_called_once_with("test_sample.py")
        with self.assertRaisesRegex(ValueError, "不存在、已使用"):
            repair_batch.execute_approved_repair_batch(proposal["approval_id"])

    def test_process_interruption_leaves_durable_batch_file_level_recovery(self):
        proposal = json.loads(repair_batch.prepare_repair_batch(
            self._changes(), "test_sample.py"
        ))
        repair_batch.attach_repair_batch_task_context(
            proposal["approval_id"], "task-interrupted", 1
        )
        with patch(
            "jarvis_v2.repair_batch.create_workspace_file",
            side_effect=KeyboardInterrupt("simulated process interruption"),
        ):
            with self.assertRaises(KeyboardInterrupt):
                repair_batch.execute_approved_repair_batch(proposal["approval_id"])

        from jarvis_v2.repair_log import read_repair_batch_recovery
        recovered = read_repair_batch_recovery()
        self.assertEqual(len(recovered), 1)
        self.assertEqual(recovered[0]["task_context"], {
            "task_id": "task-interrupted", "step_index": 1,
        })
        self.assertEqual(
            [(item["path"], item["state"]) for item in recovered[0]["files"]],
            [("existing.py", "written"), ("new_module.py", "write_started_unconfirmed")],
        )
        self.assertEqual(
            (self.root / "existing.py").read_text(encoding="utf-8"),
            "VALUE = 2" + chr(10),
        )
        self.assertFalse((self.root / "new_module.py").exists())
        self.assertFalse(recovered[0]["automatic_retry"])

    def test_recovery_lists_planned_files_before_first_write(self):
        proposal = json.loads(repair_batch.prepare_repair_batch(
            self._changes(), "test_sample.py"
        ))
        original = repair_batch.record_repair_batch_event
        calls = 0

        def fail_during_plan(batch_id, event, **fields):
            nonlocal calls
            if event == "file_planned":
                calls += 1
                if calls == 2:
                    raise OSError("simulated audit storage failure")
            return original(batch_id, event, **fields)

        with patch("jarvis_v2.repair_batch.record_repair_batch_event", side_effect=fail_during_plan):
            result = json.loads(repair_batch.execute_approved_repair_batch(proposal["approval_id"]))

        self.assertEqual(result["status"], "audit_log_failed")
        self.assertEqual(result["written_files"], [])
        self.assertEqual((self.root / "existing.py").read_text(encoding="utf-8"), "VALUE = 1" + chr(10))
        self.assertFalse((self.root / "new_module.py").exists())

        from jarvis_v2.repair_log import read_repair_batch_recovery
        recovered = read_repair_batch_recovery()
        self.assertEqual(len(recovered), 1)
        self.assertEqual(
            [(item["path"], item["state"]) for item in recovered[0]["files"]],
            [("existing.py", "planned_not_started")],
        )

    def test_batch_reports_partial_write_without_automatic_rollback(self):
        proposal = json.loads(repair_batch.prepare_repair_batch(
            self._changes(), "test_sample.py"
        ))
        with patch("jarvis_v2.repair_batch.create_workspace_file", side_effect=OSError("simulated disk error")):
            result = json.loads(repair_batch.execute_approved_repair_batch(proposal["approval_id"]))
        self.assertEqual(result["status"], "partial_write_failure")
        self.assertEqual([item["path"] for item in result["written_files"]], ["existing.py"])
        self.assertEqual((self.root / "existing.py").read_text(encoding="utf-8"), "VALUE = 2\n")
        self.assertFalse((self.root / "new_module.py").exists())
        self.assertEqual(result["verification"], "not_run")

    def test_batch_rejects_duplicate_paths_and_empty_proposals(self):
        changes = self._changes()
        with self.assertRaisesRegex(ValueError, "重复路径"):
            repair_batch.prepare_repair_batch([changes[0], changes[0]], "test_sample.py")
        with self.assertRaisesRegex(ValueError, "1 到 20"):
            repair_batch.prepare_repair_batch([], "test_sample.py")


if __name__ == "__main__":
    unittest.main()
