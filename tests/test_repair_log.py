"""Tests for compact repair evidence records."""
from __future__ import annotations

import json
import multiprocessing
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_v2.repair_log import build_repair_event, record_repair_tool_event, record_repair_execution, read_repair_history, read_repair_recovery, find_repair_experience, find_repair_patterns, record_experience_feedback, read_experience_feedback_stats, record_repair_approval_decision, record_repair_batch_event, read_repair_batch_recovery, _events
from jarvis_v2.app import format_repair_recovery


def _record_concurrent_repair_failure(home: str, barrier, index: int) -> None:
    os.environ["JARVIS_HOME"] = home
    barrier.wait(timeout=10)
    report = json.dumps({
        "status": "failed", "target": "tests/test_concurrent.py",
        "duration_seconds": 0.1, "exit_code": 1,
        "failed_test_ids": ["test_concurrent_failure"], "error_summary": "AssertionError",
    })
    record_repair_tool_event("run_tests", {}, report)


class RepairLogTests(unittest.TestCase):
    def test_concurrent_repair_events_preserve_all_occurrences(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            context = multiprocessing.get_context("spawn")
            worker_count = 5
            barrier = context.Barrier(worker_count)
            processes = [
                context.Process(target=_record_concurrent_repair_failure, args=(temp, barrier, index))
                for index in range(worker_count)
            ]
            for process in processes:
                process.start()
            for process in processes:
                process.join(20)
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join()
            self.assertEqual([process.exitcode for process in processes], [0] * worker_count)
            with patch.dict(os.environ, {"JARVIS_HOME": temp}):
                events = [item for item in _events() if item.get("event") == "issue_observed"]
            self.assertEqual(len(events), worker_count)
            self.assertEqual(sorted(item["occurrence"] for item in events), list(range(1, worker_count + 1)))

    def test_batch_recovery_exposes_bounded_lifecycle_timeline_and_verification_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": str(Path(temp) / "home")}):
            root = Path(temp) / "workspace"
            root.mkdir()
            original, proposed = b"before", b"after"
            (root / "sample.py").write_bytes(proposed)
            expected, proposed_hash = hashlib.sha256(original).hexdigest(), hashlib.sha256(proposed).hexdigest()
            record_repair_batch_event("timeline-batch", "batch_started", test_target="tests/test_sample.py")
            record_repair_batch_event("timeline-batch", "file_planned", path="sample.py", operation="replace", expected_sha256=expected, proposed_sha256=proposed_hash)
            record_repair_batch_event("timeline-batch", "file_write_started", path="sample.py", operation="replace", expected_sha256=expected, proposed_sha256=proposed_hash)
            record_repair_batch_event("timeline-batch", "file_write_completed", path="sample.py", operation="replace", expected_sha256=expected, proposed_sha256=proposed_hash, result_sha256=proposed_hash)
            record_repair_batch_event("timeline-batch", "verification_started", test_target="tests/test_sample.py", status="running")
            record_repair_batch_event("timeline-batch", "verification_completed", test_target="tests/test_sample.py", status="failed", exit_code=1, duration_seconds=2.5, timeout_seconds=300, failed_test_ids=["test_sample.TestSample.test_case"], error_summary="AssertionError")
            batch = read_repair_batch_recovery(workspace=root)[0]
            self.assertEqual([item["batch_event"] for item in batch["timeline"]], ["batch_started", "file_planned", "file_write_started", "file_write_completed", "verification_started", "verification_completed"])
            self.assertEqual(batch["verification"]["status"], "failed")
            self.assertEqual(batch["verification"]["exit_code"], 1)
            self.assertEqual(batch["verification"]["failed_test_ids"], ["test_sample.TestSample.test_case"])
            report = format_repair_recovery({"recovery_status": "open_work_found", "open_issue_count": 0, "interrupted_batch_count": 1, "interrupted_batches": [batch]})
            self.assertIn("生命周期时间线", report)
            self.assertIn("verification_completed", report)
            self.assertIn("最近验证：failed", report)
            self.assertIn("AssertionError", report)
            self.assertEqual((root / "sample.py").read_bytes(), proposed)

    def test_batch_recovery_timeline_is_bounded_to_latest_100_events(self) -> None:
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": str(Path(temp) / "home")}):
            root = Path(temp) / "workspace"
            root.mkdir()
            record_repair_batch_event("bounded-timeline", "batch_started", test_target="all")
            for index in range(105):
                record_repair_batch_event("bounded-timeline", "file_write_failed", path=f"file{index}.py", error="test")
            batch = read_repair_batch_recovery(workspace=root)[0]
            self.assertEqual(len(batch["timeline"]), 100)
            self.assertEqual(batch["timeline"][0]["path"], "file5.py")
            self.assertEqual(batch["timeline"][-1]["path"], "file104.py")

    def test_batch_recovery_reconciles_current_hash_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            old_bytes = b"VALUE = 1\\n"
            proposed = b"VALUE = 2\\n"
            expected = hashlib.sha256(old_bytes).hexdigest()
            proposed_hash = hashlib.sha256(proposed).hexdigest()
            (root / "written.py").write_bytes(proposed)
            (root / "unchanged.py").write_bytes(old_bytes)
            (root / "conflict.py").write_bytes(b"VALUE = 3\\n")
            large_content = b"# streamed hash\\n" * 140_000
            (root / "large.py").write_bytes(large_content)
            large_hash = hashlib.sha256(large_content).hexdigest()
            with patch.dict(os.environ, {"JARVIS_HOME": str(root / "home")}):
                for name in ("written.py", "unchanged.py", "conflict.py", "missing.py"):
                    record_repair_batch_event("hash-check", "file_planned", path=name,
                        operation="replace", expected_sha256=expected, proposed_sha256=proposed_hash)
                record_repair_batch_event("hash-check", "batch_started", test_target="all")
                result = read_repair_batch_recovery(workspace=root)[0]
                states = {item["path"]: item["reconciliation"] for item in result["files"]}
                self.assertEqual(states, {
                    "written.py": "matches_proposed",
                    "unchanged.py": "matches_expected",
                    "conflict.py": "conflict",
                    "missing.py": "missing",
                })
                self.assertEqual((root / "unchanged.py").read_bytes(), old_bytes)

                record_repair_batch_event("large-hash-check", "file_planned", path="large.py",
                    operation="replace", expected_sha256=expected, proposed_sha256=large_hash)
                record_repair_batch_event("large-hash-check", "batch_started", test_target="all")
                large_result = read_repair_batch_recovery(workspace=root)[0]
                self.assertEqual(large_result["files"][0]["reconciliation"], "matches_proposed")
                self.assertEqual(large_result["files"][0]["current_sha256"], large_hash)




    def test_file_review_is_bound_to_current_file_snapshot_and_detects_later_change(self) -> None:
        from jarvis_v2.repair_log import record_repair_batch_file_review

        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": str(Path(temp) / "home")}):
            root = Path(temp) / "workspace"
            root.mkdir()
            current = b"VALUE = 2"
            (root / "sample.py").write_bytes(current)
            expected = hashlib.sha256(b"VALUE = 1").hexdigest()
            proposed = hashlib.sha256(current).hexdigest()
            record_repair_batch_event(
                "file-review-batch", "file_planned", path="sample.py",
                operation="replace", expected_sha256=expected, proposed_sha256=proposed,
            )
            record_repair_batch_event("file-review-batch", "batch_started", test_target="all")
            result = record_repair_batch_file_review(
                "file-review-batch", "sample.py", "accept_current", "已核对当前文件内容与提案哈希。", workspace=root
            )
            self.assertEqual(result["reconciliation"], "matches_proposed")
            recovered = read_repair_batch_recovery(workspace=root)[0]["files"][0]
            self.assertEqual(recovered["owner_review"]["decision"], "accept_current")
            self.assertTrue(recovered["owner_review"]["snapshot_current"])
            self.assertEqual(recovered["owner_review"]["snapshot_sha256"], result["snapshot_sha256"])
            self.assertEqual((root / "sample.py").read_bytes(), current)
            (root / "sample.py").write_bytes(b"CHANGED")
            recovered = read_repair_batch_recovery(workspace=root)[0]["files"][0]
            self.assertFalse(recovered["owner_review"]["snapshot_current"])
            self.assertEqual(recovered["reconciliation"], "conflict")

    def test_file_review_rejects_conflict_for_acceptance_and_unknown_paths(self) -> None:
        from jarvis_v2.repair_log import record_repair_batch_file_review

        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": str(Path(temp) / "home")}):
            root = Path(temp) / "workspace"
            root.mkdir()
            (root / "conflict.py").write_bytes(b"external")
            record_repair_batch_event(
                "conflict-review", "file_planned", path="conflict.py",
                operation="replace", expected_sha256=hashlib.sha256(b"old").hexdigest(),
                proposed_sha256=hashlib.sha256(b"new").hexdigest(),
            )
            record_repair_batch_event("conflict-review", "batch_started", test_target="all")
            with self.assertRaisesRegex(ValueError, "不能接受"):
                record_repair_batch_file_review(
                    "conflict-review", "conflict.py", "accept_current", "核对冲突", workspace=root
                )
            with self.assertRaisesRegex(ValueError, "不属于"):
                record_repair_batch_file_review(
                    "conflict-review", "other.py", "investigate", "不属于批次", workspace=root
                )
            result = record_repair_batch_file_review(
                "conflict-review", "conflict.py", "investigate", "需人工调查外部修改。", workspace=root
            )
            self.assertEqual(result["decision"], "investigate")
            self.assertEqual((root / "conflict.py").read_bytes(), b"external")

    def test_owner_review_is_append_only_and_bound_to_recovery_snapshot(self) -> None:
        from jarvis_v2.repair_log import record_repair_batch_review

        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": str(Path(temp) / "home")}):
            root = Path(temp) / "workspace"
            root.mkdir()
            content = b"VALUE = 1"
            (root / "sample.py").write_bytes(content)
            digest = hashlib.sha256(content).hexdigest()
            record_repair_batch_event(
                "review-batch", "file_planned", path="sample.py",
                operation="replace", expected_sha256=digest,
                proposed_sha256=hashlib.sha256(b"VALUE = 2").hexdigest(),
            )
            record_repair_batch_event("review-batch", "batch_started", test_target="all")
            result = record_repair_batch_review(
                "review-batch", "accept_snapshot", "已核对文件哈希和当前内容。", workspace=root
            )
            self.assertEqual(result["decision"], "accept_snapshot")
            self.assertEqual(len(result["snapshot_sha256"]), 64)
            recovery = read_repair_batch_recovery(workspace=root)[0]
            self.assertEqual(recovery["owner_review"]["decision"], "accept_snapshot")
            self.assertEqual(recovery["owner_review"]["snapshot_sha256"], result["snapshot_sha256"])
            self.assertEqual(recovery["owner_review"]["evidence"], "已核对文件哈希和当前内容。")
            self.assertEqual(recovery["owner_review"]["reviewed_at"], result["reviewed_at"])
            from jarvis_v2.repair_log import format_repair_recovery
            report = format_repair_recovery({
                "recovery_status": "open_work_found",
                "open_issue_count": 0,
                "interrupted_batch_count": 1,
                "interrupted_batches": [recovery],
            })
            self.assertIn("主人最近核对：accept_snapshot", report)
            self.assertIn("已核对文件哈希和当前内容", report)
            self.assertIn("文件状态可能已变化", report)
            self.assertEqual(recovery["files"][0]["reconciliation"], "matches_expected")
            self.assertEqual((root / "sample.py").read_bytes(), content)
            self.assertEqual(len(read_repair_batch_recovery(workspace=root)), 1)

    def test_owner_review_rejects_unknown_batch_and_invalid_decision(self) -> None:
        from jarvis_v2.repair_log import record_repair_batch_review

        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": temp}):
            with self.assertRaisesRegex(ValueError, "仅允许"):
                record_repair_batch_review("missing", "retry_now", "核对")
            with self.assertRaisesRegex(ValueError, "未找到"):
                record_repair_batch_review("missing", "hold", "核对")

    def test_recovery_analysis_classifies_files_and_prioritizes_conflicts_read_only(self) -> None:
        from jarvis_v2.repair_log import analyze_repair_recovery_changes

        batch = {"files": [
            {"path": "written.py", "reconciliation": "matches_proposed",
             "current_sha256": "p", "expected_sha256": "e", "proposed_sha256": "p",
             "state": "written"},
            {"path": "unchanged.py", "reconciliation": "matches_expected",
             "current_sha256": "e", "expected_sha256": "e", "proposed_sha256": "p",
             "state": "planned_not_started"},
            {"path": "new.py", "reconciliation": "matches_expected_absent",
             "current_sha256": None, "expected_sha256": "NEW_FILE", "proposed_sha256": "p",
             "state": "planned_not_started"},
            {"path": "conflict.py", "reconciliation": "conflict",
             "current_sha256": "x", "expected_sha256": "e", "proposed_sha256": "p",
             "state": "write_started_unconfirmed"},
            {"path": "missing.py", "reconciliation": "missing",
             "current_sha256": None, "expected_sha256": "e", "proposed_sha256": "p",
             "state": "written"},
            {"path": "unsafe.py", "reconciliation": "unreadable_or_unsafe_path",
             "current_sha256": None, "expected_sha256": "e", "proposed_sha256": "p",
             "state": "write_started_unconfirmed"},
        ]}
        before = json.dumps(batch, sort_keys=True)
        result = analyze_repair_recovery_changes(batch)
        self.assertEqual(result["priority"], "high")
        self.assertEqual(result["counts"], {
            "matches_proposed": 1, "matches_expected": 1,
            "matches_expected_absent": 1, "conflict": 1, "missing": 1,
            "unreadable_or_unsafe_path": 1,
        })
        findings = {item["path"]: item for item in result["files"]}
        self.assertIn("不能证明整个批次成功", findings["written.py"]["finding"])
        self.assertIn("可能尚未写入", findings["unchanged.py"]["finding"])
        self.assertIn("外部变化", findings["conflict.py"]["finding"])
        self.assertIn("缺失", findings["missing.py"]["finding"])
        self.assertIn("无法安全读取", findings["unsafe.py"]["finding"])
        self.assertTrue(result["read_only"])
        self.assertFalse(result["write_authorized"])
        self.assertFalse(result["automatic_retry"])
        self.assertEqual(json.dumps(batch, sort_keys=True), before)

    def test_recovery_analysis_does_not_infer_batch_success_from_all_proposed(self) -> None:
        from jarvis_v2.repair_log import analyze_repair_recovery_changes

        result = analyze_repair_recovery_changes({"files": [
            {"path": "a.py", "reconciliation": "matches_proposed"},
            {"path": "b.py", "reconciliation": "matches_proposed"},
        ]})
        self.assertEqual(result["priority"], "medium")
        self.assertIn("不是批次成功", result["summary"])
        self.assertIn("测试结果", result["next_action"])
        self.assertFalse(result["write_authorized"])

    def test_recovery_formatter_shows_batch_file_hashes_and_read_only_boundary(self) -> None:
        from jarvis_v2.repair_log import format_repair_recovery

        report = format_repair_recovery({
            "recovery_status": "open_work_found",
            "open_issue_count": 0,
            "interrupted_batch_count": 1,
            "interrupted_batches": [{
                "batch_id": "batch-123",
                "last_event": "file_write_started",
                "last_event_at": "2026-12-23T08:00:00Z",
                "test_target": "python -m unittest",
                "task_context": {"task_id": "task-9", "step_index": 2},
                "automatic_retry": False,
                "files": [{
                    "path": "src/example.py", "operation": "replace",
                    "state": "write_started_unconfirmed",
                    "reconciliation": "matches_expected",
                    "current_sha256": "current-hash",
                    "expected_sha256": "expected-hash",
                    "proposed_sha256": "proposed-hash",
                }],
                "recommended_action": "人工核对，不自动重试。",
            }],
        })
        for expected in (
            "batch-123", "file_write_started", "python -m unittest",
            "task-9 / 步骤 2", "src/example.py", "write_started_unconfirmed",
            "matches_expected", "current-hash", "expected-hash", "proposed-hash",
            "自动重试：禁止", "不会自动重试",
        ):
            self.assertIn(expected, report)

    def test_recovery_formatter_handles_empty_batches(self) -> None:
        from jarvis_v2.repair_log import format_repair_recovery

        report = format_repair_recovery({
            "recovery_status": "no_open_repair",
            "open_issue_count": 0,
            "interrupted_batch_count": 0,
            "interrupted_batches": [],
        })
        self.assertIn("没有发现未完成的文件修复批次", report)
        self.assertIn("未完成批次：0", report)


    def test_event_reader_ignores_only_a_truncated_final_record(self) -> None:
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": temp}):
            record_repair_batch_event("survives-tail", "batch_started", test_target="all")
            journal = Path(temp) / "repair-records.jsonl"
            with journal.open("ab") as stream:
                stream.write(b'{"event":"repair_batch_lifecycle"')
            events = _events()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["batch_id"], "survives-tail")

    def test_event_reader_rejects_corruption_before_the_final_record(self) -> None:
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": temp}):
            journal = Path(temp) / "repair-records.jsonl"
            newline = bytes([10])
            journal.write_bytes(
                b'{"event":"first"}' + newline
                + b'{not-json}' + newline
                + b'{"event":"last"}' + newline
            )
            with self.assertRaisesRegex(ValueError, "第 2 行损坏"):
                _events()

    def test_batch_recovery_scans_past_history_tail_and_handles_duplicate_events(self) -> None:
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": temp}):
            root = Path(temp) / "workspace"
            root.mkdir()
            (root / "planned.py").write_bytes(b"VALUE = 1")
            digest = hashlib.sha256(b"VALUE = 1").hexdigest()
            proposed_digest = hashlib.sha256(b"VALUE = 2").hexdigest()
            record_repair_batch_event("old-open-batch", "batch_started", test_target="all")
            for _ in range(2):
                record_repair_batch_event(
                    "old-open-batch", "file_planned", path="planned.py",
                    operation="replace", expected_sha256=digest, proposed_sha256=proposed_digest,
                )
                record_repair_batch_event(
                    "old-open-batch", "file_write_started", path="planned.py",
                    operation="replace", expected_sha256=digest, proposed_sha256=proposed_digest,
                )
                record_repair_batch_event(
                    "old-open-batch", "file_write_completed", path="planned.py",
                    operation="replace", expected_sha256=digest, proposed_sha256=proposed_digest,
                    result_sha256=digest,
                )
            journal = Path(temp) / "repair-records.jsonl"
            with journal.open("ab") as stream:
                for index in range(2005):
                    stream.write((json.dumps({"event": "unrelated", "index": index}) + chr(10)).encode("utf-8"))
            recovery = read_repair_batch_recovery(workspace=root)
            self.assertEqual(len(recovery), 1)
            self.assertEqual(recovery[0]["batch_id"], "old-open-batch")
            self.assertEqual(recovery[0]["files"][0]["state"], "written")
            self.assertEqual(recovery[0]["files"][0]["reconciliation"], "matches_expected")

            record_repair_batch_event(
                "old-open-batch", "verification_completed", test_target="all",
                status="passed", exit_code=0,
            )
            record_repair_batch_event("old-open-batch", "batch_completed", status="passed")
            self.assertEqual(read_repair_batch_recovery(workspace=root), [])

    def test_event_reader_rejects_malformed_final_record_without_newline(self) -> None:
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": temp}):
            journal = Path(temp) / "repair-records.jsonl"
            journal.write_bytes(b'{"event":"valid"}' + bytes([10]) + b'{not-json')
            with self.assertRaisesRegex(ValueError, "第 2 行损坏"):
                _events()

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

    def test_failure_inspection_write_and_passing_retest_share_session(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {"JARVIS_HOME": temp}):
                failed = {"status": "failed", "target": "test_app.py::AppTests::test_bad",
                          "failed_test_ids": ["test_app.AppTests.test_bad"], "error_summary": "AssertionError"}
                record_repair_tool_event("run_tests", {"target": failed["target"]}, "report: " + json.dumps(failed))
                record_repair_tool_event("inspect_file", {"path": "src/app.py"}, f"SHA-256：{'a' * 64}")
                record_repair_tool_event("write_file", {"path": "src/app.py", "expected_sha256": "a" * 64},
                                         f"备份：backup.py\n新文件 SHA-256：{'b' * 64}")
                passed = {"status": "passed", "target": failed["target"], "failed_test_ids": [], "exit_code": 0}
                record_repair_tool_event("run_tests", {"target": passed["target"]}, "report: " + json.dumps(passed))
                events = [json.loads(line) for line in (Path(temp) / "repair-records.jsonl").read_text(encoding="utf-8").splitlines()]
                session_ids = {item.get("repair_session_id") for item in events}
                self.assertEqual(len(session_ids), 1)
                self.assertEqual(events[-1]["event"], "issue_resolved")
                self.assertIn("resolved", find_repair_experience("AssertionError"))

    def test_timeout_remains_open_and_repeated_fingerprint_is_counted(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {"JARVIS_HOME": temp}):
                report = {"status": "timeout", "target": "test_slow.py::Slow::test_wait",
                          "failed_test_ids": [], "error_summary": "execution exceeded 300 seconds"}
                for _ in range(2):
                    record_repair_tool_event("run_tests", {"target": report["target"]}, "report: " + json.dumps(report))
                experience = json.loads(find_repair_experience("test_slow"))
                self.assertEqual(experience[0]["occurrences"], 2)
                self.assertEqual(experience[0]["status"], "unverified/open")

    def test_active_repair_context_survives_between_tool_calls(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {"JARVIS_HOME": temp}):
                report = {"status": "failed", "target": "test_x.py::T::test_x",
                          "failed_test_ids": ["test_x.T.test_x"], "error_summary": "ValueError"}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(report))
                record_repair_tool_event("inspect_file", {"path": "src/x.py"}, f"SHA-256：{'f' * 64}")
                events = [json.loads(line) for line in (Path(temp) / "repair-records.jsonl").read_text(encoding="utf-8").splitlines()]
                self.assertEqual(events[-1]["repair_session_id"], events[0]["repair_session_id"])


    def test_recovery_rebuilds_open_issue_after_process_restart(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {"JARVIS_HOME": temp}):
                report = {"status": "failed", "target": "test_restart.py::Restart::test_case",
                          "failed_test_ids": ["test_restart.Restart.test_case"], "error_summary": "RuntimeError"}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(report))
                first = json.loads(read_repair_recovery())
                self.assertEqual(first["recovery_status"], "open_work_found")
                self.assertEqual(first["open_issue_count"], 1)
                session_id = first["open_issues"][0]["repair_session_id"]
                # A fresh read reconstructs state only from disk; no in-memory session is required.
                second = json.loads(read_repair_recovery())
                self.assertEqual(second["open_issues"][0]["repair_session_id"], session_id)
                self.assertTrue(second["active_session_file_consistent"])
                self.assertFalse(second["write_authorized"])
                self.assertFalse(second["execution_performed"])

    def test_recovery_marks_issue_resolved_after_passing_retest(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {"JARVIS_HOME": temp}):
                failed = {"status": "failed", "target": "test_resume.py::Resume::test_case",
                          "failed_test_ids": ["test_resume.Resume.test_case"], "error_summary": "AssertionError"}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(failed))
                passed = {"status": "passed", "target": failed["target"],
                          "failed_test_ids": [], "exit_code": 0}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(passed))
                recovered = json.loads(read_repair_recovery())
                self.assertEqual(recovered["recovery_status"], "no_open_repair")
                self.assertEqual(recovered["open_issue_count"], 0)
                self.assertEqual(recovered["recent_repair_executions"], [])

    def test_repair_summary_links_to_issue_session_and_survives_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {"JARVIS_HOME": temp}):
                failed = {"status": "failed", "target": "test_link.py::Link::test_case",
                          "failed_test_ids": ["test_link.Link.test_case"], "error_summary": "ValueError"}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(failed))
                active = json.loads((Path(temp) / "active-repair.json").read_text(encoding="utf-8"))
                record_repair_execution(
                    "src/module.py", "a" * 64,
                    f"备份：backup/module.py\n新文件 SHA-256：{'b' * 64}",
                    failed["target"], {"status": "failed", "exit_code": 1},
                    "verification_failed",
                )
                recovered = json.loads(read_repair_recovery())
                self.assertEqual(recovered["recent_repair_executions"][0]["repair_session_id"],
                                 active["repair_session_id"])
                self.assertEqual(recovered["recent_repair_executions"][0]["status"], "verification_failed")
                self.assertEqual(recovered["open_issues"][0]["steps_since_latest_observation"][-1]["event"],
                                 "repair_execution_completed")

    def test_only_resolved_occurrence_exposes_verified_solution(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {"JARVIS_HOME": temp}):
                failed = {"status": "failed", "target": "test_demo.py::Demo::test_case",
                          "failed_test_ids": ["test_demo.Demo.test_case"], "error_summary": "AssertionError"}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(failed))
                record_repair_tool_event("inspect_file", {"path": "src/demo.py"}, f"SHA-256：{'1' * 64}")
                record_repair_tool_event("write_file", {"path": "src/demo.py", "expected_sha256": "1" * 64},
                                         f"备份：backup.py\n新文件 SHA-256：{'2' * 64}")
                passed = {"status": "passed", "target": failed["target"], "failed_test_ids": [], "exit_code": 0}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(passed))
                experience = json.loads(find_repair_experience("AssertionError"))[0]
                self.assertEqual(experience["status"], "resolved")
                self.assertEqual(experience["verified_solution"]["verification"]["status"], "passed")
                self.assertEqual(experience["verified_solution"]["verification"]["verification_scope"], "targeted")
                self.assertFalse(experience["verified_solution"]["verification"]["full_suite_verified"])
                self.assertEqual(experience["verified_solution"]["verification"]["regression_assessment"], "not_assessed")
                self.assertEqual(experience["verified_solution"]["steps"][-1]["event"], "file_written")

    def test_full_suite_resolution_preserves_scope_in_reusable_experience(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {"JARVIS_HOME": temp}):
                failed = {"status": "failed", "target": "all",
                          "failed_test_ids": ["test_demo.Demo.test_case"], "error_summary": "AssertionError"}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(failed))
                record_repair_tool_event("inspect_file", {"path": "src/demo.py"}, f"SHA-256：{'1' * 64}")
                record_repair_tool_event("write_file", {"path": "src/demo.py", "expected_sha256": "1" * 64},
                                         f"备份：backup.py\\n新文件 SHA-256：{'2' * 64}")
                passed = {"status": "passed", "target": "all", "failed_test_ids": [], "exit_code": 0}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(passed))
                experience = json.loads(find_repair_experience("AssertionError"))[0]
                verification = experience["verified_solution"]["verification"]
                self.assertEqual(verification["verification_scope"], "full_suite")
                self.assertTrue(verification["full_suite_verified"])
                self.assertEqual(verification["baseline_status"], "not_run")
                self.assertEqual(verification["regression_assessment"], "not_assessed")

    def test_open_issue_never_returns_verified_solution(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {"JARVIS_HOME": temp}):
                failed = {"status": "failed", "target": "test_demo.py::Demo::test_case",
                          "failed_test_ids": ["test_demo.Demo.test_case"], "error_summary": "AssertionError"}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(failed))
                experience = json.loads(find_repair_experience("AssertionError"))[0]
                self.assertEqual(experience["status"], "unverified/open")
                self.assertNotIn("verified_solution", experience)


    def test_new_failure_occurrence_invalidates_old_verified_playbook(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {"JARVIS_HOME": temp}):
                failed = {"status": "failed", "target": "test_demo.py::Demo::test_case",
                          "failed_test_ids": ["test_demo.Demo.test_case"], "error_summary": "AssertionError"}
                passed = {"status": "passed", "target": failed["target"], "failed_test_ids": [], "exit_code": 0}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(failed))
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(passed))
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(failed))
                experience = json.loads(find_repair_experience("AssertionError"))[0]
                self.assertEqual(experience["occurrences"], 2)
                self.assertEqual(experience["status"], "unverified/open")
                self.assertNotIn("verified_solution", experience)

    def test_knowledge_patterns_aggregate_only_verified_repair_steps(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {"JARVIS_HOME": temp}):
                failed = {"status": "failed", "target": "test_demo.py::Demo::test_case",
                          "failed_test_ids": ["test_demo.Demo.test_case"], "error_summary": "AssertionError"}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(failed))
                record_repair_tool_event("inspect_file", {"path": "src/demo.py"}, f"SHA-256：{'1' * 64}")
                record_repair_tool_event("write_file", {"path": "src/demo.py", "expected_sha256": "1" * 64},
                                         f"备份：backup.py\\n新文件 SHA-256：{'2' * 64}")
                passed = {"status": "passed", "target": failed["target"], "failed_test_ids": [], "exit_code": 0}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(passed))
                patterns = json.loads(find_repair_patterns("AssertionError"))
                self.assertEqual(patterns[0]["occurrences"], 1)
                self.assertEqual(patterns[0]["latest_status"], "resolved")
                self.assertEqual(len(patterns[0]["verified_solutions"]), 1)
                self.assertEqual(patterns[0]["verified_solutions"][0]["verification"]["exit_code"], 0)

    def test_knowledge_patterns_do_not_invent_steps_for_open_issues(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {"JARVIS_HOME": temp}):
                failed = {"status": "timeout", "target": "test_slow.py::Slow::test_wait",
                          "failed_test_ids": [], "error_summary": "execution exceeded 300 seconds"}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(failed))
                patterns = json.loads(find_repair_patterns("test_slow"))
                self.assertEqual(patterns[0]["latest_status"], "unverified/open")
                self.assertEqual(patterns[0]["verified_solutions"], [])
                self.assertIn("不得猜测", patterns[0]["lesson"])

    def test_pattern_status_tracks_latest_of_distinct_matching_issues(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {"JARVIS_HOME": temp}):
                first = {"status": "failed", "target": "test_a.py::A::test_a",
                         "failed_test_ids": ["test_a.A.test_a"], "error_summary": "AssertionError"}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(first))
                record_repair_tool_event("inspect_file", {"path": "src/a.py"}, f"SHA-256：{'a' * 64}")
                record_repair_tool_event("write_file", {"path": "src/a.py", "expected_sha256": "a" * 64},
                                         f"备份：backup.py\\n新文件 SHA-256：{'b' * 64}")
                passed = {"status": "passed", "target": first["target"], "failed_test_ids": [], "exit_code": 0}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(passed))

                second = {"status": "failed", "target": "test_b.py::B::test_b",
                          "failed_test_ids": ["test_b.B.test_b"], "error_summary": "AssertionError"}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(second))
                pattern = json.loads(find_repair_patterns("AssertionError"))[0]
                self.assertEqual(pattern["occurrences"], 2)
                self.assertEqual(pattern["resolved_occurrences"], 1)
                self.assertEqual(pattern["open_occurrences"], 1)
                self.assertEqual(pattern["latest_status"], "unverified/open")
                self.assertEqual(len(pattern["verified_solutions"]), 1)

                passed_again = {"status": "passed", "target": second["target"],
                                "failed_test_ids": [], "exit_code": 0}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(passed_again))
                pattern = json.loads(find_repair_patterns("AssertionError"))[0]
                self.assertEqual(pattern["latest_status"], "resolved")
                self.assertEqual(pattern["resolved_occurrences"], 2)
                self.assertEqual(pattern["open_occurrences"], 0)

    def test_nonzero_exit_cannot_resolve_issue_even_if_status_says_passed(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {"JARVIS_HOME": temp}):
                failed = {"status": "failed", "target": "test_demo.py::Demo::test_case",
                          "failed_test_ids": ["test_demo.Demo.test_case"], "error_summary": "AssertionError"}
                false_pass = {"status": "passed", "target": failed["target"], "failed_test_ids": [], "exit_code": 1}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(failed))
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(false_pass))
                experience = json.loads(find_repair_experience("AssertionError"))[0]
                self.assertEqual(experience["status"], "unverified/open")
                self.assertNotIn("verified_solution", experience)


    def test_experience_feedback_uses_recorded_current_test_result(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {"JARVIS_HOME": temp}):
                failed = {"status": "failed", "target": "test_current.py::Current::test_case",
                          "failed_test_ids": ["test_current.Current.test_case"], "error_summary": "AssertionError"}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(failed))
                fingerprint = json.loads(find_repair_experience("AssertionError"))[0]["fingerprint"]
                passed = {"status": "passed", "target": failed["target"],
                          "failed_test_ids": [], "exit_code": 0}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(passed))
                record_experience_feedback(fingerprint, failed["target"], "applied", "当前源码已重新核对")
                events = [json.loads(line) for line in (Path(temp) / "repair-records.jsonl").read_text(encoding="utf-8").splitlines()]
                feedback = events[-1]
                self.assertEqual(feedback["event"], "repair_experience_feedback")
                self.assertEqual(feedback["decision"], "applied")
                self.assertEqual(feedback["current_test_status"], "passed")
                self.assertTrue(feedback["current_application_verified"])

    def test_experience_feedback_rejects_missing_test_evidence_and_ambiguous_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {"JARVIS_HOME": temp}):
                failed = {"status": "failed", "target": "test_current.py::Current::test_case",
                          "failed_test_ids": ["test_current.Current.test_case"], "error_summary": "AssertionError"}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(failed))
                fingerprint = json.loads(find_repair_experience("AssertionError"))[0]["fingerprint"]
                with self.assertRaises(ValueError):
                    record_experience_feedback(fingerprint, "test_other.py::Other::test_case", "applied")
                with self.assertRaises(ValueError):
                    record_experience_feedback("bad", failed["target"], "applied")


    def test_experience_feedback_stats_separate_verified_unverified_and_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {"JARVIS_HOME": temp}):
                observed = {"status": "failed", "target": "test_current.py::Current::test_case",
                            "failed_test_ids": ["test_current.Current.test_case"], "error_summary": "AssertionError"}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(observed))
                fingerprint = json.loads(find_repair_experience("AssertionError"))[0]["fingerprint"]
                record_experience_feedback(fingerprint, observed["target"], "applied")
                record_experience_feedback(fingerprint, observed["target"], "ignored", "不适用")
                passed = {"status": "passed", "target": observed["target"], "failed_test_ids": [], "exit_code": 0}
                record_repair_tool_event("run_tests", {}, "report: " + json.dumps(passed))
                record_experience_feedback(fingerprint, observed["target"], "applied", "重新验证")
                stats = json.loads(read_experience_feedback_stats())
                self.assertEqual(stats["summary"]["feedback_records"], 3)
                self.assertEqual(stats["summary"]["applied"], 2)
                self.assertEqual(stats["summary"]["ignored"], 1)
                self.assertEqual(stats["summary"]["applied_verified"], 1)
                self.assertEqual(stats["summary"]["applied_unverified"], 1)
                self.assertEqual(stats["experiences"][0]["feedback_records"], 3)
                self.assertIn("只有 current_application_verified=true", stats["interpretation"])



    def test_owner_repair_approval_decisions_are_persisted(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"JARVIS_HOME": directory}):
            record_repair_approval_decision("approval-1", "src/app.py", "all", "rejected",
                                            {"task_id": "task-1", "step_index": 2})
            events = [json.loads(line) for line in (Path(directory) / "repair-records.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(events[0]["event"], "owner_repair_approval_decision")
            self.assertEqual(events[0]["decision"], "rejected")
            self.assertEqual(events[0]["task_context"], {"task_id": "task-1", "step_index": 2})


    def test_batch_review_summary_requires_every_file_to_be_accepted_and_current(self) -> None:
        from jarvis_v2.repair_log import record_repair_batch_file_review
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": str(Path(temp) / "home")}):
            root = Path(temp) / "workspace"
            root.mkdir()
            for name, value in (("one.py", b"ONE"), ("two.py", b"TWO")):
                (root / name).write_bytes(value)
                record_repair_batch_event("summary-batch", "file_planned", path=name, operation="replace",
                    expected_sha256=hashlib.sha256(b"OLD").hexdigest(),
                    proposed_sha256=hashlib.sha256(value).hexdigest())
            record_repair_batch_event("summary-batch", "batch_started", test_target="all")
            record_repair_batch_file_review("summary-batch", "one.py", "accept_current", "已核对", workspace=root)
            batch = read_repair_batch_recovery(workspace=root)[0]
            self.assertEqual(batch["review_summary"]["status"], "review_required")
            self.assertEqual(batch["review_summary"]["accepted_current_count"], 1)
            record_repair_batch_file_review("summary-batch", "two.py", "accept_current", "已核对", workspace=root)
            batch = read_repair_batch_recovery(workspace=root)[0]
            self.assertEqual(batch["review_summary"]["status"], "all_files_accepted_current")
            (root / "one.py").write_bytes(b"CHANGED")
            batch = read_repair_batch_recovery(workspace=root)[0]
            self.assertEqual(batch["review_summary"]["status"], "review_required")
            self.assertEqual(batch["review_summary"]["unreviewed_or_stale_count"], 1)


    def test_corrupt_active_repair_state_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": temp}):
            (Path(temp) / "active-repair.json").write_text('{"broken":', encoding="utf-8")
            report = {
                "status": "failed", "target": "tests/test_active.py",
                "failed_test_ids": ["test_active"], "error_summary": "AssertionError",
            }
            with self.assertRaisesRegex(ValueError, "活动状态文件 JSON 损坏"):
                record_repair_tool_event("run_tests", {}, json.dumps(report))


    def test_resolution_append_failure_preserves_active_repair_state(self) -> None:
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": temp}):
            failed = {
                "status": "failed", "target": "tests/test_recovery.py",
                "failed_test_ids": ["test_recovery"], "error_summary": "AssertionError",
            }
            record_repair_tool_event("run_tests", {}, json.dumps(failed))
            active_path = Path(temp) / "active-repair.json"
            original_active = json.loads(active_path.read_text(encoding="utf-8"))
            passed = {
                "status": "passed", "target": failed["target"],
                "failed_test_ids": [], "exit_code": 0,
            }
            with patch("jarvis_v2.repair_log._append", side_effect=OSError("simulated journal failure")):
                with self.assertRaisesRegex(OSError, "simulated journal failure"):
                    record_repair_tool_event("run_tests", {}, json.dumps(passed))
            self.assertEqual(json.loads(active_path.read_text(encoding="utf-8")), original_active)

    def test_resolution_is_recoverable_if_active_state_cleanup_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": temp}):
            failed = {
                "status": "failed", "target": "tests/test_cleanup.py",
                "failed_test_ids": ["test_cleanup"], "error_summary": "AssertionError",
            }
            record_repair_tool_event("run_tests", {}, json.dumps(failed))
            active_path = Path(temp) / "active-repair.json"
            original_unlink = Path.unlink

            def fail_active_cleanup(path, *args, **kwargs):
                if path == active_path:
                    raise OSError("simulated active-state cleanup failure")
                return original_unlink(path, *args, **kwargs)

            passed = {
                "status": "passed", "target": failed["target"],
                "failed_test_ids": [], "exit_code": 0,
            }
            with patch.object(Path, "unlink", fail_active_cleanup):
                with self.assertRaisesRegex(OSError, "simulated active-state cleanup failure"):
                    record_repair_tool_event("run_tests", {}, json.dumps(passed))

            events = [json.loads(line) for line in
                      (Path(temp) / "repair-records.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual(events[-1]["event"], "issue_resolved")
            self.assertTrue(active_path.exists())
            recovered = json.loads(read_repair_recovery())
            self.assertEqual(recovered["open_issue_count"], 0)
            self.assertFalse(recovered["active_session_file_consistent"])

    def test_atomic_active_state_write_preserves_previous_file_on_replace_failure(self) -> None:
        from jarvis_v2.repair_log import _write_json_atomic
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "active-repair.json"
            path.write_text('{"session":"old"}', encoding="utf-8")
            with patch("jarvis_v2.repair_log.os.replace", side_effect=OSError("simulated replace failure")):
                with self.assertRaisesRegex(OSError, "simulated replace failure"):
                    _write_json_atomic(path, {"session": "new"})
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"session": "old"})
            self.assertEqual(list(Path(temp).glob(".active-repair.json.*.tmp")), [])



    def test_recovery_finds_open_issue_older_than_default_event_window(self) -> None:
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": temp}):
            failed = {
                "status": "failed", "target": "tests/test_old_issue.py",
                "failed_test_ids": ["test_old_issue"], "error_summary": "OldAssertion",
            }
            record_repair_tool_event("run_tests", {}, json.dumps(failed))
            from jarvis_v2.repair_log import _append
            for index in range(2105):
                _append({"event": "unrelated_audit_event", "sequence": index})
            recovery = json.loads(read_repair_recovery())
            self.assertEqual(recovery["open_issue_count"], 1)
            self.assertEqual(recovery["open_issues"][0]["target"], failed["target"])
            self.assertEqual(recovery["open_issues"][0]["error_summary"], "OldAssertion")

    def test_recovery_tracks_resolution_and_reopened_issue_across_full_history(self) -> None:
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": temp}):
            failed = {
                "status": "failed", "target": "tests/test_reopen.py",
                "failed_test_ids": ["test_reopen"], "error_summary": "ReopenAssertion",
            }
            passed = {
                "status": "passed", "target": failed["target"],
                "failed_test_ids": [], "exit_code": 0,
            }
            record_repair_tool_event("run_tests", {}, json.dumps(failed))
            record_repair_tool_event("run_tests", {}, json.dumps(passed))
            from jarvis_v2.repair_log import _append
            for index in range(2105):
                _append({"event": "unrelated_audit_event", "sequence": index})
            record_repair_tool_event("run_tests", {}, json.dumps(failed))
            recovery = json.loads(read_repair_recovery())
            self.assertEqual(recovery["open_issue_count"], 1)
            self.assertEqual(recovery["open_issues"][0]["occurrences"], 2)
            self.assertEqual(recovery["open_issues"][0]["target"], failed["target"])


    def test_experience_search_and_feedback_include_history_beyond_default_window(self) -> None:
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": temp}):
            from jarvis_v2.repair_log import _append
            failed = {
                "status": "failed", "target": "tests/test_historical.py",
                "failed_test_ids": ["test_historical"], "error_summary": "HistoricalAssertion",
            }
            record_repair_tool_event("run_tests", {}, json.dumps(failed))
            fingerprint = json.loads(find_repair_experience("HistoricalAssertion"))[0]["fingerprint"]
            for index in range(2105):
                _append({"event": "unrelated_audit_event", "sequence": index})
            found = json.loads(find_repair_experience("HistoricalAssertion"))
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["target"], failed["target"])
            record_experience_feedback(fingerprint, failed["target"], "ignored", "历史记录仍可定位")
            stats = json.loads(read_experience_feedback_stats())
            self.assertEqual(stats["summary"]["feedback_records"], 1)
            self.assertEqual(stats["summary"]["ignored"], 1)


    def test_repair_execution_links_issue_after_more_than_default_event_window(self) -> None:
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": temp}):
            failed = {
                "status": "failed", "target": "tests/test_old_session.py::test_case",
                "failed_test_ids": ["test_old_session.test_case"],
                "error_summary": "OldSessionAssertion",
            }
            record_repair_tool_event("run_tests", {}, "report: " + json.dumps(failed))
            active = json.loads((Path(temp) / "active-repair.json").read_text(encoding="utf-8"))
            from jarvis_v2.repair_log import _append
            for index in range(2105):
                _append({"event": "unrelated_audit_event", "sequence": index})
            record_repair_execution(
                "src/old_session.py", "a" * 64,
                f"备份：backup/old_session.py\n新文件 SHA-256：{'b' * 64}",
                failed["target"], {"status": "passed", "exit_code": 0},
                "verified",
            )
            recovery = json.loads(read_repair_recovery())
            latest = recovery["recent_repair_executions"][0]
            self.assertEqual(latest["repair_session_id"], active["repair_session_id"])
            self.assertEqual(latest["status"], "verified")
            experience = json.loads(find_repair_experience("OldSessionAssertion"))[0]
            self.assertEqual(experience["status"], "resolved")
            self.assertEqual(experience["steps"][-1]["event"], "file_written")

    def test_active_repair_consistency_requires_fingerprint_and_target_match(self) -> None:
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": temp}):
            failed = {
                "status": "failed", "target": "tests/test_active_identity.py",
                "failed_test_ids": ["test_active_identity"], "error_summary": "IdentityAssertion",
            }
            record_repair_tool_event("run_tests", {}, json.dumps(failed))
            active_path = Path(temp) / "active-repair.json"
            active = json.loads(active_path.read_text(encoding="utf-8"))
            active["issue_fingerprint"] = "f" * 64
            active_path.write_text(json.dumps(active), encoding="utf-8")
            recovery = json.loads(read_repair_recovery())
            self.assertFalse(recovery["active_session_file_consistent"])

    def test_recovery_holds_one_lock_across_journal_and_active_state_reads(self) -> None:
        import threading
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": temp}):
            writer_done = threading.Event()
            worker_holder = {}
            def start_concurrent_writer(limit):
                def write_event():
                    failed = {"status": "failed", "target": "tests/test_snapshot.py",
                              "failed_test_ids": ["test_snapshot"], "error_summary": "SnapshotError"}
                    record_repair_tool_event("run_tests", {}, json.dumps(failed))
                    writer_done.set()
                worker = threading.Thread(target=write_event)
                worker_holder["thread"] = worker
                worker.start()
                self.assertFalse(writer_done.wait(0.05))
                return []
            with patch("jarvis_v2.repair_log.read_repair_batch_recovery", side_effect=start_concurrent_writer):
                recovery = json.loads(read_repair_recovery())
            worker_holder["thread"].join(5)
            self.assertFalse(worker_holder["thread"].is_alive())
            self.assertTrue(writer_done.is_set())
            self.assertEqual(recovery["open_issue_count"], 0)
            self.assertEqual(json.loads(read_repair_recovery())["open_issue_count"], 1)

    def test_inflight_write_cannot_be_accepted_even_when_old_hash_still_matches(self) -> None:
        from jarvis_v2.repair_log import record_repair_batch_file_review
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": str(Path(temp) / "home")}):
            root = Path(temp) / "workspace"
            root.mkdir()
            original = b"ORIGINAL"
            (root / "sample.py").write_bytes(original)
            record_repair_batch_event(
                "inflight-review", "file_planned", path="sample.py", operation="replace",
                expected_sha256=hashlib.sha256(original).hexdigest(),
                proposed_sha256=hashlib.sha256(b"PROPOSED").hexdigest(),
            )
            record_repair_batch_event("inflight-review", "batch_started", test_target="all")
            record_repair_batch_event(
                "inflight-review", "file_write_started", path="sample.py", operation="replace",
                expected_sha256=hashlib.sha256(original).hexdigest(),
                proposed_sha256=hashlib.sha256(b"PROPOSED").hexdigest(),
            )
            with self.assertRaisesRegex(ValueError, "写入已开始"):
                record_repair_batch_file_review(
                    "inflight-review", "sample.py", "accept_current", "写入期间不应接受",
                    workspace=root,
                )
            self.assertEqual((root / "sample.py").read_bytes(), original)

    def test_batch_completed_event_without_verification_does_not_hide_incomplete_batch(self) -> None:
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": str(Path(temp) / "home")}):
            root = Path(temp) / "workspace"
            root.mkdir()
            original = b"ORIGINAL"
            (root / "sample.py").write_bytes(original)
            record_repair_batch_event(
                "false-completion", "file_planned", path="sample.py", operation="replace",
                expected_sha256=hashlib.sha256(original).hexdigest(),
                proposed_sha256=hashlib.sha256(b"PROPOSED").hexdigest(),
            )
            record_repair_batch_event("false-completion", "batch_started", test_target="all")
            record_repair_batch_event(
                "false-completion", "file_write_started", path="sample.py", operation="replace",
                expected_sha256=hashlib.sha256(original).hexdigest(),
                proposed_sha256=hashlib.sha256(b"PROPOSED").hexdigest(),
            )
            record_repair_batch_event(
                "false-completion", "batch_completed", test_target="all", status="verified",
            )
            recovered = read_repair_batch_recovery(workspace=root)
            self.assertEqual(len(recovered), 1)
            self.assertEqual(recovered[0]["batch_id"], "false-completion")
            self.assertEqual(recovered[0]["files"][0]["state"], "write_started_unconfirmed")
            self.assertEqual(recovered[0]["status"], "interrupted_or_incomplete")

    def test_batch_completion_cannot_reuse_verification_from_before_last_write(self) -> None:
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"JARVIS_HOME": str(Path(temp) / "home")}):
            root = Path(temp) / "workspace"
            root.mkdir()
            proposed = b"PROPOSED"
            (root / "sample.py").write_bytes(proposed)
            record_repair_batch_event(
                "stale-verification", "file_planned", path="sample.py", operation="replace",
                expected_sha256=hashlib.sha256(b"ORIGINAL").hexdigest(),
                proposed_sha256=hashlib.sha256(proposed).hexdigest(),
            )
            record_repair_batch_event("stale-verification", "batch_started", test_target="all")
            record_repair_batch_event(
                "stale-verification", "verification_completed", test_target="all",
                status="passed", exit_code=0,
            )
            record_repair_batch_event(
                "stale-verification", "file_write_started", path="sample.py", operation="replace",
                expected_sha256=hashlib.sha256(b"ORIGINAL").hexdigest(),
                proposed_sha256=hashlib.sha256(proposed).hexdigest(),
            )
            record_repair_batch_event(
                "stale-verification", "file_write_completed", path="sample.py", operation="replace",
                expected_sha256=hashlib.sha256(b"ORIGINAL").hexdigest(),
                proposed_sha256=hashlib.sha256(proposed).hexdigest(),
                result_sha256=hashlib.sha256(proposed).hexdigest(),
            )
            record_repair_batch_event(
                "stale-verification", "batch_completed", test_target="all", status="verified",
            )
            recovered = read_repair_batch_recovery(workspace=root)
            self.assertEqual(len(recovered), 1)
            self.assertIsNone(recovered[0]["verification"])
            self.assertEqual(recovered[0]["files"][0]["state"], "written")


if __name__ == "__main__":
    unittest.main()
