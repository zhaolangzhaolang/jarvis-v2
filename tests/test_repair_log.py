"""Tests for compact repair evidence records."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_v2.repair_log import build_repair_event, record_repair_tool_event, read_repair_history, find_repair_experience


class RepairLogTests(unittest.TestCase):
    def test_inspection_event_records_digest_not_file_contents(self) -> None:
        secret_source = "SECRET_SOURCE_CONTENT"
        digest = "a" * 64
        event = build_repair_event(
            "inspect_file", {"path": "src/app.py"},
            f"文件：src/app.py\nSHA-256：{digest}\n--- 文件内容开始 ---\n{secret_source}",
        )
        self.assertEqual(event, {
            "event": "file_inspected", "path": "src/app.py", "sha256": digest
        })
        self.assertNotIn(secret_source, json.dumps(event))

    def test_write_event_keeps_before_and_after_hashes(self) -> None:
        old_digest, new_digest = "a" * 64, "b" * 64
        event = build_repair_event(
            "write_file",
            {"path": "src/app.py", "expected_sha256": old_digest},
            f"已修改：src/app.py\n备份：C:/backup/app.py\n原文件 SHA-256：{old_digest}\n新文件 SHA-256：{new_digest}",
        )
        self.assertEqual(event["previous_sha256"], old_digest)
        self.assertEqual(event["new_sha256"], new_digest)
        self.assertEqual(event["backup"], "C:/backup/app.py")

    def test_test_event_records_status_and_failed_test_ids(self) -> None:
        report = {
            "status": "failed", "target": "test_app.py::AppTests::test_bad",
            "duration_seconds": 1.2, "timeout_seconds": 300, "exit_code": 1,
            "failed_test_ids": ["test_app.AppTests.test_bad"],
            "error_summary": "AssertionError",
        }
        event = build_repair_event(
            "run_tests", {"target": report["target"]},
            "structured report: " + json.dumps(report),
        )
        self.assertEqual(event["event"], "tests_executed")
        self.assertEqual(event["status"], "failed")
        self.assertEqual(event["failed_test_ids"], ["test_app.AppTests.test_bad"])

    def test_history_returns_newest_records_and_validates_limit(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {"JARVIS_HOME": temp}):
                for index in range(3):
                    record_repair_tool_event(
                        "inspect_file", {"path": f"src/file{index}.py"},
                        f"文件：src/file{index}.py\nSHA-256：{'d' * 64}\n",
                    )
                history = read_repair_history(2)
                self.assertIn("file1.py", history)
                self.assertIn("file2.py", history)
                self.assertNotIn("file0.py", history)
                with self.assertRaises(ValueError):
                    read_repair_history(0)

    def test_journal_appends_one_json_record_without_source_content(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {"JARVIS_HOME": temp}):
                path = record_repair_tool_event(
                    "inspect_file", {"path": "src/app.py"},
                    f"文件：src/app.py\nSHA-256：{'c' * 64}\n--- 文件内容开始 ---\nprivate source",
                )
            self.assertEqual(path, Path(temp) / "repair-records.jsonl")
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            event = json.loads(lines[0])
            self.assertEqual(event["event"], "file_inspected")
            self.assertNotIn("private source", lines[0])


if __name__ == "__main__":
    unittest.main()
