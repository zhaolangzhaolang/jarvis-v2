"""Tests for one-time owner-approved repair execution."""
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
        (self.root / "sample.py").write_text("value = 1\n", encoding="utf-8")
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

    def _prepare(self) -> tuple[str, str]:
        original = (self.root / "sample.py").read_bytes()
        digest = hashlib.sha256(original).hexdigest()
        result = json.loads(repair_execution.prepare_repair_change(
            "sample.py", "value = 2\n", digest
        ))
        self.assertEqual(result["status"], "awaiting_owner_approval")
        self.assertFalse(result["write_performed"])
        self.assertIn("-value = 1", result["diff"])
        return result["approval_id"], digest

    def test_preview_does_not_write_without_owner_approval(self) -> None:
        self._prepare()
        self.assertEqual((self.root / "sample.py").read_text(encoding="utf-8"), "value = 1\n")

    def test_approval_executes_once_and_creates_backup(self) -> None:
        approval_id, _ = self._prepare()
        result = json.loads(repair_execution.execute_approved_repair(approval_id))
        self.assertEqual(result["status"], "executed")
        self.assertTrue(result["approval_consumed"])
        self.assertEqual((self.root / "sample.py").read_text(encoding="utf-8"), "value = 2\n")
        backups = list((self.root / ".jarvis-home" / "backups").rglob("sample.py"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "value = 1\n")
        with self.assertRaisesRegex(ValueError, "不存在、已使用"):
            repair_execution.execute_approved_repair(approval_id)

    def test_changed_file_invalidates_approval_and_consumes_token(self) -> None:
        approval_id, _ = self._prepare()
        (self.root / "sample.py").write_text("value = 3\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "文件已变化"):
            repair_execution.execute_approved_repair(approval_id)
        with self.assertRaisesRegex(ValueError, "不存在、已使用"):
            repair_execution.execute_approved_repair(approval_id)

    def test_unknown_approval_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "不存在、已使用"):
            repair_execution.execute_approved_repair("not-a-token")

    def test_noop_change_is_not_staged(self) -> None:
        digest = hashlib.sha256((self.root / "sample.py").read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, "完全相同"):
            repair_execution.prepare_repair_change("sample.py", "value = 1\n", digest)


if __name__ == "__main__":
    unittest.main()
