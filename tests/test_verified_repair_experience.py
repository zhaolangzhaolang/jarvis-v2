"""Regression tests for promoting verified repair executions to experience."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest.mock import patch

from jarvis_v2 import repair_log


class VerifiedRepairExperienceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.home_patch = patch.dict(os.environ, {"JARVIS_HOME": self.temp_dir.name})
        self.home_patch.start()
        self.addCleanup(self.home_patch.stop)
        self.addCleanup(self.temp_dir.cleanup)

    def _seed_issue(self) -> str:
        fingerprint = "a" * 64
        repair_log._append({
            "event": "issue_observed",
            "issue_fingerprint": fingerprint,
            "repair_session_id": fingerprint[:20],
            "target": "tests/test_widget.py",
            "error_summary": "AssertionError widget result",
            "failed_test_ids": ["test_widget.WidgetTests.test_result"],
        })
        return fingerprint

    def _record_execution(self, status: str, test_status: str, exit_code: int) -> None:
        repair_log.record_repair_execution(
            path="src/widget.py",
            previous_sha256="b" * 64,
            write_result="写入成功\n新文件 SHA-256：" + "c" * 64 + "\n备份：.jarvis-backups/widget.bak",
            test_target="tests/test_widget.py",
            verification={"status": test_status, "exit_code": exit_code},
            execution_status=status,
        )

    def test_verified_execution_becomes_reusable_experience(self) -> None:
        self._seed_issue()
        self._record_execution("verified", "passed", 0)

        matches = json.loads(repair_log.find_repair_experience("test_widget"))
        self.assertEqual(len(matches), 1)
        experience = matches[0]
        self.assertEqual(experience["status"], "resolved")
        self.assertEqual(experience["verified_solution"]["verification"]["status"], "verified")
        self.assertEqual(experience["verified_solution"]["verification"]["target"], "tests/test_widget.py")
        self.assertEqual(experience["verified_solution"]["verification"]["exit_code"], 0)
        self.assertEqual(experience["verified_solution"]["steps"][0]["path"], "src/widget.py")

    def test_failed_or_timed_out_execution_is_never_promoted(self) -> None:
        self._seed_issue()
        self._record_execution("verification_timeout", "timeout", 1)

        matches = json.loads(repair_log.find_repair_experience("test_widget"))
        self.assertEqual(matches[0]["status"], "unverified/open")
        self.assertNotIn("verified_solution", matches[0])


if __name__ == "__main__":
    unittest.main()
