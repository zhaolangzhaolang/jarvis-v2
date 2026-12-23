import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

from jarvis_v2 import app



class TestReportedAttemptRecoveryGate(unittest.TestCase):
    def test_reported_attempt_is_never_reexecuted_when_verification_is_missing_or_persisted(self):
        for verification in (None, {"status": "needs_review", "ready_for_owner_review": False}):
            with self.subTest(verification=verification):
                step = {
                    "index": 1,
                    "description": "执行并核验当前步骤",
                    "status": "in_progress",
                    "execution_attempts": [{
                        "id": "attempt-1",
                        "status": "reported",
                        **({"verification": verification} if verification is not None else {}),
                    }],
                }
                store = Mock()
                store.resume.return_value = {"id": "task-1", "next_step": step}
                result = app.prepare_task_step(store, "task-1")
                self.assertEqual(result["status"], "needs_review")
                self.assertIs(result["step"], step)
                store.update_step.assert_not_called()
                store.start_step_attempt.assert_not_called()


class TestRepairBatchTaskConsistency(unittest.TestCase):
    def _batch(self, **overrides):
        batch = {"batch_id": "batch-1", "task_context": {"task_id": "task-1", "step_index": 1},
                 "verification": {"status": "passed", "exit_code": 0, "failed_test_ids": []},
                 "files": [{"path": "src/example.py", "state": "written", "reconciliation": "matches_proposed",
                            "owner_review": {"decision": "accept_current", "snapshot_current": True}}]}
        batch.update(overrides)
        return batch

    def _task(self, **overrides):
        task = {"id": "task-1", "steps": [{"index": 1, "status": "in_progress", "owner_approved_repairs": []}]}
        task.update(overrides)
        return task

    def test_missing_verification_is_reported_without_mutation(self):
        result = app.evaluate_repair_batch_task_consistency(self._batch(verification=None), self._task())
        self.assertEqual(result["status"], "verification_missing")
        self.assertTrue(result["read_only"])
        self.assertFalse(result["task_mutation"])

    def test_failed_and_timed_out_verification_are_distinguished(self):
        failed = self._batch(verification={"status": "failed", "exit_code": 1, "failed_test_ids": ["test_x"]})
        timeout = self._batch(verification={"status": "verification_timeout", "exit_code": -1})
        self.assertEqual(app.evaluate_repair_batch_task_consistency(failed, self._task())["status"], "verification_failed")
        self.assertEqual(app.evaluate_repair_batch_task_consistency(timeout, self._task())["status"], "verification_timeout")

    def test_mixed_write_is_partial_write(self):
        batch = self._batch(files=[{"path": "a.py", "state": "written", "reconciliation": "matches_proposed"},
                                   {"path": "b.py", "state": "planned_not_started", "reconciliation": "matches_expected"}])
        self.assertEqual(app.evaluate_repair_batch_task_consistency(batch, self._task())["status"], "partial_write")

    def test_stale_review_and_missing_task_link_are_detected(self):
        stale = self._batch(files=[{"path": "a.py", "state": "written", "reconciliation": "matches_proposed",
                                    "owner_review": {"decision": "accept_current", "snapshot_current": False}}])
        missing = self._batch(task_context={"task_id": "other-task", "step_index": 1})
        self.assertEqual(app.evaluate_repair_batch_task_consistency(stale, self._task())["status"], "review_stale")
        self.assertEqual(app.evaluate_repair_batch_task_consistency(missing, self._task())["status"], "task_link_missing")

    def test_completed_step_without_valid_evidence_is_flagged(self):
        task = self._task(steps=[{"index": 1, "status": "completed", "owner_approved_repairs": []}])
        self.assertEqual(app.evaluate_repair_batch_task_consistency(self._batch(), task)["status"],
                         "task_step_already_completed_without_valid_evidence")

    def test_consistent_evidence_is_read_only(self):
        result = app.evaluate_repair_batch_task_consistency(self._batch(), self._task())
        self.assertEqual(result["status"], "consistent")
        self.assertFalse(result["automatic_retry"])
        self.assertFalse(result["task_mutation"])


class TestTaskRepairRecovery(unittest.TestCase):
    def test_task_recovery_includes_only_batches_linked_to_requested_task(self):
        snapshot = {
            "recovery_status": "open_work_found",
            "open_issue_count": 0,
            "interrupted_batch_count": 2,
            "interrupted_batches": [
                {
                    "batch_id": "batch-for-task-a",
                    "task_context": {"task_id": "task-a", "step_index": 2},
                    "last_event": "file_write_started",
                    "test_target": "python -m unittest",
                    "automatic_retry": False,
                    "files": [{
                        "path": "src/a.py", "operation": "replace",
                        "state": "write_started_unconfirmed",
                        "reconciliation": "matches_expected",
                        "current_sha256": "current",
                        "expected_sha256": "expected",
                        "proposed_sha256": "proposed",
                    }],
                    "recommended_action": "人工核对。",
                },
                {
                    "batch_id": "batch-for-task-b",
                    "task_context": {"task_id": "task-b", "step_index": 1},
                    "files": [],
                    "automatic_retry": False,
                },
            ],
        }
        report = app.format_task_repair_recovery("task-a", snapshot)
        self.assertIn("batch-for-task-a", report)
        self.assertIn("src/a.py", report)
        self.assertIn("自动重试：禁止", report)
        self.assertIn("不会自动重试", report)
        self.assertNotIn("batch-for-task-b", report)

    def test_task_recovery_returns_none_when_task_has_no_interrupted_batch(self):
        snapshot = {"interrupted_batches": [{
            "batch_id": "other-task",
            "task_context": {"task_id": "task-b", "step_index": 1},
        }]}
        self.assertIsNone(app.format_task_repair_recovery("task-a", snapshot))


class TestTaskRepairReviewGate(unittest.TestCase):
    def _task(self, linked_reviews=None):
        return {
            "id": "task-a",
            "next_step": {
                "index": 2,
                "description": "修复步骤",
                "repair_batch_reviews": linked_reviews or [],
            },
        }

    def _batch(self, status="all_files_accepted_current", task_id="task-a", step_index=2):
        return {
            "batch_id": "batch-a",
            "task_context": {"task_id": task_id, "step_index": step_index},
            "review_summary": {
                "status": status, "accepted_current_count": 1, "file_count": 1,
            },
            "files": [{
                "path": "src/a.py",
                "owner_review": {
                    "decision": "accept_current",
                    "snapshot_sha256": "a" * 64,
                    "snapshot_current": True,
                },
            }],
        }

    def _linked_record(self, batch):
        import hashlib
        import json
        files = [{
            "path": item["path"],
            "decision": item["owner_review"]["decision"],
            "snapshot_sha256": item["owner_review"]["snapshot_sha256"],
            "snapshot_current": item["owner_review"]["snapshot_current"],
        } for item in batch["files"]]
        digest = hashlib.sha256(
            json.dumps(files, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        return {
            "batch_id": batch["batch_id"], "status": "all_files_accepted_current",
            "file_count": len(files), "snapshot_sha256": digest,
        }

    def test_task_repair_gate_requires_review_then_link_then_fresh_evidence(self):
        batch = self._batch("review_required")
        gate = app.evaluate_task_repair_review_gate(self._task(), {"interrupted_batches": [batch]})
        self.assertEqual(gate["status"], "review_required")

        batch = self._batch()
        gate = app.evaluate_task_repair_review_gate(self._task(), {"interrupted_batches": [batch]})
        self.assertEqual(gate["status"], "link_required")

        linked = self._linked_record(batch)
        gate = app.evaluate_task_repair_review_gate(
            self._task([linked]), {"interrupted_batches": [batch]}
        )
        self.assertEqual(gate["status"], "ready")

        stale_link = dict(linked, snapshot_sha256="f" * 64)
        gate = app.evaluate_task_repair_review_gate(
            self._task([stale_link]), {"interrupted_batches": [batch]}
        )
        self.assertEqual(gate["status"], "link_required")

    def test_task_repair_review_history_reports_current_and_stale_versions(self):
        batch = self._batch()
        task = self._task([dict(self._linked_record(batch), record_version=1, recorded_at="t1")])
        task["steps"] = [task["next_step"]]
        task["steps"][0]["repair_batch_reviews"].append(
            dict(self._linked_record(batch), record_version=2, snapshot_sha256="f" * 64, recorded_at="t2")
        )
        history = app.evaluate_task_repair_review_history(
            task, {"interrupted_batches": [batch]}
        )
        self.assertEqual([item["state"] for item in history], ["current", "stale"])
        self.assertEqual([item["record_version"] for item in history], [1, 2])
        self.assertEqual([item["latest_version"] for item in history], [2, 2])
        self.assertEqual([item["change_reason"] for item in history], [
            "legacy_record", "legacy_record",
        ])

    def test_task_repair_gate_never_falls_back_to_an_older_matching_version(self):
        batch = self._batch()
        linked = self._linked_record(batch)
        old_current = dict(linked, record_version=1, recorded_at="t1")
        newest_stale = dict(linked, record_version=2, snapshot_sha256="f" * 64, recorded_at="t2")
        gate = app.evaluate_task_repair_review_gate(
            self._task([old_current, newest_stale]),
            {"interrupted_batches": [batch]},
        )
        self.assertEqual(gate["status"], "link_required")
        self.assertEqual(gate["batches"][0]["latest_linked_version"], 2)

    def test_task_repair_gate_only_blocks_the_matching_task_step(self):
        batch = self._batch("review_required", task_id="task-b", step_index=2)
        other_step = self._batch("review_required", task_id="task-a", step_index=1)
        gate = app.evaluate_task_repair_review_gate(
            self._task(), {"interrupted_batches": [batch, other_step]}
        )
        self.assertEqual(gate["status"], "no_gate")


class TestStartupGuidance(unittest.TestCase):
    def test_unconfigured_startup_explains_demo_mode_and_model_setup(self):
        output = io.StringIO()
        with patch.object(app, "Brain") as brain_cls, \
             patch.object(app, "Memory"), \
             patch.object(app, "ToolRegistry"), \
             patch.object(app, "Evolution"), \
             patch("builtins.input", side_effect=EOFError), \
             redirect_stdout(output):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式（尚未配置模型）"
            brain.is_configured = False
            app.main()

        rendered = output.getvalue()
        self.assertIn("本地演示模式", rendered)
        self.assertIn("JARVIS_MODEL_BASE_URL", rendered)
        self.assertIn("JARVIS_MODEL_NAME", rendered)
        self.assertIn("JARVIS_MODEL_API_KEY", rendered)
        self.assertIn("无需 API Key", rendered)

    def test_configured_startup_does_not_show_first_run_setup(self):
        output = io.StringIO()
        with patch.object(app, "Brain") as brain_cls, \
             patch.object(app, "Memory"), \
             patch.object(app, "ToolRegistry"), \
             patch.object(app, "Evolution"), \
             patch("builtins.input", side_effect=EOFError), \
             redirect_stdout(output):
            brain = brain_cls.return_value
            brain.status.return_value = "已配置兼容模型：test-model（尚未验证连通性）"
            brain.is_configured = True
            app.main()

        rendered = output.getvalue()
        self.assertIn("运行模式：已配置兼容模型", rendered)
        self.assertNotIn("首次使用提示", rendered)

    def test_invalid_model_timeout_shows_friendly_configuration_error(self):
        output = io.StringIO()
        with patch.object(app, "Brain", side_effect=ValueError("JARVIS_MODEL_TIMEOUT 必须是数字")), \
             redirect_stdout(output):
            app.main()

        rendered = output.getvalue()
        self.assertIn("JARVIS 配置错误", rendered)
        self.assertIn("JARVIS_MODEL_TIMEOUT", rendered)
        self.assertNotIn("Traceback", rendered)


    def test_memory_initialization_error_shows_recovery_guidance(self):
        output = io.StringIO()
        with (
            patch.object(app, "Brain") as brain_cls,
            patch.object(app, "Memory", side_effect=OSError("access denied")),
            redirect_stdout(output),
        ):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式（尚未配置模型）"
            brain.is_configured = False
            app.main()

        rendered = output.getvalue()
        self.assertIn("JARVIS 记忆初始化失败", rendered)
        self.assertIn("JARVIS_HOME", rendered)
        self.assertIn("读写权限", rendered)


    def test_facts_command_filters_by_category(self):
        output = io.StringIO()
        with (
            patch.object(app, "Brain") as brain_cls,
            patch.object(app, "Memory") as memory_cls,
            patch.object(app, "ToolRegistry"),
            patch.object(app, "Evolution"),
            patch("builtins.input", side_effect=["/facts goal", "/exit"]),
            redirect_stdout(output),
        ):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式"
            brain.is_configured = False
            saved_facts = [
                {"key": "goal_one", "content": "Finish Windows brain", "category": "goal", "updated_at": "2026-12-22 00:00:00"},
                {"key": "pref_one", "content": "Use Windows first", "category": "preference", "updated_at": "2026-12-22 00:00:00"},
            ]
            memory_cls.return_value.list_facts.side_effect = (
                lambda limit, category=None: [
                    fact for fact in saved_facts
                    if category is None or fact["category"] == category
                ][:limit]
            )
            app.main()

        rendered = output.getvalue()
        self.assertIn("分类：goal", rendered)
        self.assertIn("goal_one", rendered)
        self.assertNotIn("pref_one", rendered)
        memory_cls.return_value.list_facts.assert_called_once_with(100, category="goal")


    def test_fact_propose_and_approve_commands_are_two_step(self):
        output = io.StringIO()
        with (
            patch.object(app, "Brain") as brain_cls,
            patch.object(app, "Memory") as memory_cls,
            patch.object(app, "ToolRegistry"),
            patch.object(app, "Evolution"),
            patch("builtins.input", side_effect=[
                "/fact-propose project_goal goal Finish Windows brain",
                "/fact-approve approval-code",
                "/exit",
            ]),
            redirect_stdout(output),
        ):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式"
            brain.is_configured = False
            memory_cls.return_value.prepare_fact_update.return_value = {
                "approval_id": "approval-code",
                "current": {"key": "project_goal", "content": "Start mobile", "category": "goal"},
                "proposed": {"key": "project_goal", "content": "Finish Windows brain", "category": "goal"},
            }
            memory_cls.return_value.approve_fact_update.return_value = {
                "status": "updated", "key": "project_goal",
                "content": "Finish Windows brain", "category": "goal",
            }
            app.main()

        rendered = output.getvalue()
        self.assertIn("事实更新预览（尚未写入）", rendered)
        self.assertIn("/fact-approve approval-code", rendered)
        self.assertIn("已按主人确认更新 project_goal", rendered)
        memory_cls.return_value.prepare_fact_update.assert_called_once_with(
            "project_goal", "Finish Windows brain", "goal"
        )
        memory_cls.return_value.approve_fact_update.assert_called_once_with("approval-code")

    def test_fact_review_mark_command_records_owner_decision(self):
        output = io.StringIO()
        with (
            patch.object(app, "Brain") as brain_cls,
            patch.object(app, "Memory") as memory_cls,
            patch.object(app, "ToolRegistry"),
            patch.object(app, "Evolution"),
            patch("builtins.input", side_effect=["/fact-review-mark abcdef123456 keep both valid", "/fact-review-history", "/exit"]),
            redirect_stdout(output),
        ):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式"
            brain.is_configured = False
            memory_cls.return_value.record_fact_review_decision.return_value = {
                "candidate_id": "abcdef123456", "status": "keep", "note": "both valid"}
            memory_cls.return_value.fact_review_decisions.return_value = [{
                "candidate_id": "abcdef123456", "status": "keep", "note": "both valid",
                "reviewed_at": "2026-12-22 00:00:00"}]
            app.main()
        rendered = output.getvalue()
        self.assertIn("已记录审查结果：保留", rendered)
        self.assertIn("已处理 1 项", rendered)
        memory_cls.return_value.record_fact_review_decision.assert_called_once_with(
            "abcdef123456", "keep", "both valid")

    def test_fact_review_command_displays_candidates_read_only(self):
        output = io.StringIO()
        with (
            patch.object(app, "Brain") as brain_cls,
            patch.object(app, "Memory") as memory_cls,
            patch.object(app, "ToolRegistry"),
            patch.object(app, "Evolution"),
            patch("builtins.input", side_effect=["/fact-review", "/exit"]),
            redirect_stdout(output),
        ):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式"
            brain.is_configured = False
            memory_cls.return_value.fact_review.return_value = [{
                "kind": "potential_conflict",
                "label": "同主题潜在冲突",
                "candidate_id": "abcdef123456",
                "reason": "需要主人判断",
                "facts": [
                    {"key": "project_goal", "content": "Finish Windows", "category": "goal"},
                    {"key": "project_goal_old", "content": "Start mobile", "category": "goal"},
                ],
            }]
            app.main()

        rendered = output.getvalue()
        self.assertIn("记忆审查发现 1 项候选", rendered)
        self.assertIn("project_goal", rendered)
        self.assertIn("project_goal_old", rendered)
        self.assertIn("不会修改或删除", rendered)
        memory_cls.return_value.fact_review.assert_called_once_with()

    def test_fact_compare_command_displays_potential_conflict(self):
        output = io.StringIO()
        with (
            patch.object(app, "Brain") as brain_cls,
            patch.object(app, "Memory") as memory_cls,
            patch.object(app, "ToolRegistry"),
            patch.object(app, "Evolution"),
            patch("builtins.input", side_effect=["/fact-compare work_mode work_mode_old", "/exit"]),
            redirect_stdout(output),
        ):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式"
            brain.is_configured = False
            memory_cls.return_value.compare_facts.return_value = {
                "first": {"key": "work_mode", "content": "Use Windows", "category": "preference"},
                "second": {"key": "work_mode_old", "content": "Use Ubuntu", "category": "preference"},
                "missing": [],
                "potential_conflict": True,
            }
            app.main()

        rendered = output.getvalue()
        self.assertIn("两条长期事实对照", rendered)
        self.assertIn("Use Windows", rendered)
        self.assertIn("Use Ubuntu", rendered)
        self.assertIn("潜在冲突候选", rendered)
        memory_cls.return_value.compare_facts.assert_called_once_with("work_mode", "work_mode_old")

    def test_fact_duplicates_command_displays_groups_without_deleting(self):
        output = io.StringIO()
        with (
            patch.object(app, "Brain") as brain_cls,
            patch.object(app, "Memory") as memory_cls,
            patch.object(app, "ToolRegistry"),
            patch.object(app, "Evolution"),
            patch("builtins.input", side_effect=["/fact-duplicates", "/exit"]),
            redirect_stdout(output),
        ):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式"
            brain.is_configured = False
            memory_cls.return_value.find_fact_duplicates.return_value = [[
                {"key": "goal_a", "content": "Finish Windows brain", "category": "goal"},
                {"key": "goal_b", "content": "Finish Windows brain", "category": "goal"},
            ]]
            app.main()

        rendered = output.getvalue()
        self.assertIn("发现 1 组", rendered)
        self.assertIn("goal_a", rendered)
        self.assertIn("goal_b", rendered)
        self.assertIn("不会自动删除", rendered)
        memory_cls.return_value.find_fact_duplicates.assert_called_once_with()

    def test_fact_stats_command_displays_category_counts(self):
        output = io.StringIO()
        with (
            patch.object(app, "Brain") as brain_cls,
            patch.object(app, "Memory") as memory_cls,
            patch.object(app, "ToolRegistry"),
            patch.object(app, "Evolution"),
            patch("builtins.input", side_effect=["/fact-stats", "/exit"]),
            redirect_stdout(output),
        ):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式"
            brain.is_configured = False
            memory_cls.return_value.fact_stats.return_value = {
                "total": 3, "goal": 1, "preference": 1, "experience": 1,
                "person": 0, "other": 0, "history_total": 2,
            }
            app.main()

        rendered = output.getvalue()
        self.assertIn("长期事实统计", rendered)
        self.assertIn("当前事实总数：3", rendered)
        self.assertIn("goal: 1", rendered)
        self.assertIn("已归档历史版本：2", rendered)
        memory_cls.return_value.fact_stats.assert_called_once_with()

    def test_fact_search_command_displays_matching_facts(self):
        output = io.StringIO()
        with (
            patch.object(app, "Brain") as brain_cls,
            patch.object(app, "Memory") as memory_cls,
            patch.object(app, "ToolRegistry"),
            patch.object(app, "Evolution"),
            patch("builtins.input", side_effect=["/fact-search Windows", "/exit"]),
            redirect_stdout(output),
        ):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式"
            brain.is_configured = False
            memory_cls.return_value.search_facts.return_value = [{
                "key": "project_goal",
                "content": "Finish the Windows brain first",
                "category": "goal",
                "updated_at": "2026-12-22 01:00:00",
            }]
            app.main()

        rendered = output.getvalue()
        self.assertIn("长期事实搜索结果", rendered)
        self.assertIn("[goal] project_goal: Finish the Windows brain first", rendered)
        memory_cls.return_value.search_facts.assert_called_once_with("Windows")


    def test_fact_timeline_command_shows_current_and_archived_versions(self):
        output = io.StringIO()
        with (
            patch.object(app, "Brain") as brain_cls,
            patch.object(app, "Memory") as memory_cls,
            patch.object(app, "ToolRegistry"),
            patch.object(app, "Evolution"),
            patch("builtins.input", side_effect=["/fact-timeline project_goal", "/exit"]),
            redirect_stdout(output),
        ):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式"
            brain.is_configured = False
            memory_cls.return_value.fact_timeline.return_value = [
                {
                    "event": "current_fact",
                    "occurred_at": "2026-12-22 01:00:00",
                    "content": "Complete Windows brain first",
                    "category": "goal",
                    "note": "当前有效版本",
                },
                {
                    "event": "archived_version",
                    "occurred_at": "2026-12-22 01:00:00",
                    "content": "Start with mobile",
                    "category": "goal",
                    "note": "原更新时间=2026-12-21 00:00:00",
                },
            ]
            app.main()

        rendered = output.getvalue()
        self.assertIn("事实时间线", rendered)
        self.assertIn("[当前]", rendered)
        self.assertIn("分类：goal", rendered)
        self.assertIn("Complete Windows brain first", rendered)
        self.assertIn("[历史]", rendered)
        self.assertIn("Start with mobile", rendered)
        self.assertLess(
            rendered.index("Complete Windows brain first"),
            rendered.index("Start with mobile"),
        )
        memory_cls.return_value.fact_timeline.assert_called_once_with("project_goal")


    def test_fact_history_command_displays_archived_versions(self):
        output = io.StringIO()
        with (
            patch.object(app, "Brain") as brain_cls,
            patch.object(app, "Memory") as memory_cls,
            patch.object(app, "ToolRegistry"),
            patch.object(app, "Evolution"),
            patch("builtins.input", side_effect=["/fact-history project_goal", "/exit"]),
            redirect_stdout(output),
        ):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式"
            brain.is_configured = False
            memory_cls.return_value.fact_history.return_value = [{
                "key": "project_goal",
                "content": "Start with mobile",
                "category": "goal",
                "updated_at": "2026-12-21 00:00:00",
                "archived_at": "2026-12-22 00:00:00",
            }]
            app.main()

        rendered = output.getvalue()
        self.assertIn("历史版本", rendered)
        self.assertIn("Start with mobile", rendered)
        memory_cls.return_value.fact_history.assert_called_once_with("project_goal")


    def test_fact_command_displays_one_persisted_fact(self):
        output = io.StringIO()
        with (
            patch.object(app, "Brain") as brain_cls,
            patch.object(app, "Memory") as memory_cls,
            patch.object(app, "ToolRegistry"),
            patch.object(app, "Evolution"),
            patch("builtins.input", side_effect=["/fact project_goal", "/exit"]),
            redirect_stdout(output),
        ):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式"
            brain.is_configured = False
            memory_cls.return_value.get_fact.return_value = {
                "key": "project_goal",
                "content": "Finish Windows brain",
                "category": "goal",
                "updated_at": "2026-12-22 00:00:00",
            }
            app.main()

        rendered = output.getvalue()
        self.assertIn("长期事实详情", rendered)
        self.assertIn("project_goal", rendered)
        self.assertIn("Finish Windows brain", rendered)
        memory_cls.return_value.get_fact.assert_called_once_with("project_goal")


    def test_facts_command_lists_persisted_long_term_facts(self):
        output = io.StringIO()
        with (
            patch.object(app, "Brain") as brain_cls,
            patch.object(app, "Memory") as memory_cls,
            patch.object(app, "ToolRegistry"),
            patch.object(app, "Evolution"),
            patch("builtins.input", side_effect=["/facts", "/exit"]),
            redirect_stdout(output),
        ):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式"
            brain.is_configured = False
            memory_cls.return_value.list_facts.return_value = [
                {"key": "project_goal", "content": "Finish Windows brain", "category": "goal", "updated_at": "2026-12-22 00:00:00"}
            ]
            app.main()

        rendered = output.getvalue()
        self.assertIn("已保存的长期事实", rendered)
        self.assertIn("[goal] project_goal: Finish Windows brain", rendered)
        memory_cls.return_value.list_facts.assert_called_once_with(20)


class TestUpgradePlanMemoryContext(unittest.TestCase):
    def test_upgrade_plan_includes_verified_repair_experience(self):
        class FakeBrain:
            is_configured = False
        class FakeTools:
            def call(self, name):
                return "static analysis"
        class FakeEvolution:
            def plan(self, goal, analysis, plan_text):
                self.analysis = analysis
                return "saved-plan"
        history = '[{"latest_status":"resolved","verified_solutions":[{"verification":{"status":"verified"}}]}]'
        with patch.object(app, "find_repair_patterns", return_value=history) as search:
            evolution = FakeEvolution()
            result = app.create_upgrade_plan(FakeBrain(), FakeTools(), evolution, "Improve Windows startup")
        self.assertEqual(result, "saved-plan")
        self.assertIn("历史修复经验", evolution.analysis)
        self.assertIn('"latest_status": "resolved"', evolution.analysis)
        search.assert_called_once_with("Improve Windows startup", limit=5)

    def test_upgrade_plan_ignores_empty_repair_experience(self):
        class FakeBrain:
            is_configured = False
        class FakeTools:
            def call(self, name):
                return "static analysis"
        class FakeEvolution:
            def plan(self, goal, analysis, plan_text):
                self.analysis = analysis
                return "saved-plan"
        with patch.object(app, "find_repair_patterns", return_value="没有找到匹配的历史修复经验。"):
            evolution = FakeEvolution()
            app.create_upgrade_plan(FakeBrain(), FakeTools(), evolution, "Improve startup")
        self.assertEqual(evolution.analysis, "static analysis")


class TestUpgradePlanMemoryContext(unittest.TestCase):
    def test_upgrade_plan_includes_relevant_memory_in_analysis_and_prompt(self):
        class FakeBrain:
            is_configured = True
            def reply(self, messages):
                self.messages = messages
                return "plan"
        class FakeTools:
            def call(self, name):
                return "static analysis"
        class FakeEvolution:
            def plan(self, goal, analysis, plan_text):
                self.analysis = analysis
                self.plan_text = plan_text
                return "saved-plan"
        class FakeMemory:
            def search_facts(self, goal, limit):
                return [{"key": "project_goal", "content": "Finish Windows brain first", "category": "goal"}]
            def related_facts(self, key, limit):
                return [{"key": "windows_setup", "content": "Support Windows startup", "category": "experience"}]
        brain, evolution = FakeBrain(), FakeEvolution()
        result = app.create_upgrade_plan(brain, FakeTools(), evolution, "Improve Windows setup", memory=FakeMemory())
        self.assertEqual(result, "saved-plan")
        self.assertIn("project_goal", evolution.analysis)
        self.assertIn("windows_setup", evolution.analysis)
        self.assertIn("需结合当前代码验证", evolution.analysis)
        self.assertIn("区分已确认事实与历史经验", brain.messages[1]["content"])

    def test_upgrade_plan_still_works_without_memory(self):
        class FakeBrain:
            is_configured = False
        class FakeTools:
            def call(self, name):
                return "static analysis"
        class FakeEvolution:
            def plan(self, goal, analysis, plan_text):
                self.analysis = analysis
                return "saved-plan"
        evolution = FakeEvolution()
        result = app.create_upgrade_plan(FakeBrain(), FakeTools(), evolution, "Improve startup")
        self.assertEqual(result, "saved-plan")
        self.assertEqual(evolution.analysis, "static analysis")


class TestKnowledgeAdvisoryFormatting(unittest.TestCase):
    def test_formats_only_present_review_signals_and_preserves_advisory_boundary(self):
        lines = app.format_knowledge_advisory({
            "status": "review_signal",
            "fact_conflict_count": 1,
            "experience_conflict_count": 0,
            "aged_fact_count": 2,
            "stale_experience_count": 0,
            "unverified_experience_count": 1,
            "message": "请核对原始记录和当前环境。",
        })
        rendered = "\\n".join(lines)
        self.assertIn("记忆冲突 1 条", rendered)
        self.assertIn("超过 180 天的记忆 2 条", rendered)
        self.assertIn("未确认经验 1 条", rendered)
        self.assertNotIn("经验结果分歧", rendered)
        self.assertIn("不改变任务状态", rendered)

    def test_omits_advisory_when_no_review_signal_exists(self):
        self.assertEqual(app.format_knowledge_advisory(None), [])
        self.assertEqual(app.format_knowledge_advisory({"status": "clear"}), [])


class TestTaskShowEvidenceStatus(unittest.TestCase):
    def test_task_show_displays_requirements_and_missing_evidence(self):
        output = io.StringIO()
        task_store = Mock()
        task_store.list_unfinished_attempts.return_value = []
        task_store.get.return_value = {
            "id": "task123",
            "goal": "完成 Windows 大脑",
            "status": "in_progress",
            "steps": [{
                "index": 1,
                "description": "实现并验证任务证据",
                "status": "in_progress",
                "required_evidence": ["test_report", "file_write"],
                "execution_attempts": [],
            }],
        }
        with (
            patch.object(app, "Brain") as brain_cls,
            patch.object(app, "Memory"),
            patch.object(app, "TaskStore", return_value=task_store),
            patch.object(app, "ToolRegistry"),
            patch.object(app, "Evolution"),
            patch("builtins.input", side_effect=[
                "/task-show task123", EOFError,
            ]),
            redirect_stdout(output),
        ):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式"
            brain.is_configured = False
            app.main()

        rendered = output.getvalue()
        self.assertIn("必需证据：test_report、file_write", rendered)
        self.assertIn("证据不足，需要复核", rendered)
        self.assertIn("test_report", rendered)
        self.assertIn("file_write", rendered)


class TestTaskEvidenceRequirementCommand(unittest.TestCase):
    def test_task_require_command_persists_selected_evidence_types(self):
        output = io.StringIO()
        task_store = Mock()
        task_store.list_unfinished_attempts.return_value = []
        task_store.set_step_requirements.return_value = {
            "steps": [{
                "index": 1,
                "required_evidence": ["test_report", "file_write"],
            }],
        }
        with patch.object(app, "Brain") as brain_cls, \
             patch.object(app, "Memory"), \
             patch.object(app, "TaskStore", return_value=task_store), \
             patch.object(app, "ToolRegistry"), \
             patch.object(app, "Evolution"), \
             patch("builtins.input", side_effect=[
                 "/task-require task123 1 | test_report,file_write", EOFError,
             ]), \
             redirect_stdout(output):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式"
            brain.is_configured = False
            app.main()

        task_store.set_step_requirements.assert_called_once_with(
            "task123", 1, ["test_report", "file_write"],
        )
        self.assertIn("已为第 1 步设置必需证据", output.getvalue())

class TestTaskPlanCommand(unittest.TestCase):
    def test_task_plan_command_saves_model_plan_without_executing_it(self):
        output = io.StringIO()
        task_store = Mock()
        task_store.list_unfinished_attempts.return_value = []
        task_store.list_tasks.return_value = []
        task_store.create.return_value = {
            "id": "planned-123", "priority": "high",
            "steps": [
                {"index": 1, "description": "检查现状", "depends_on": []},
                {"index": 2, "description": "制定方案", "depends_on": [1]},
            ],
        }
        with (
            patch.object(app, "Brain") as brain_cls,
            patch.object(app, "Memory"),
            patch.object(app, "TaskStore", return_value=task_store),
            patch.object(app, "ToolRegistry"),
            patch.object(app, "Evolution"),
            patch("builtins.input", side_effect=[
                "/task-plan 完成 Windows 桌面端任务规划能力", EOFError,
            ]),
            redirect_stdout(output),
        ):
            brain = brain_cls.return_value
            brain.status.return_value = "模型已连接"
            brain.is_configured = True
            brain.reply.return_value = (
                '{"priority":"high","steps":['
                '{"description":"检查现状","depends_on":[]},'
                '{"description":"制定方案","depends_on":[1]}]}'
            )
            app.main()
        task_store.create.assert_called_once_with(
            "完成 Windows 桌面端任务规划能力",
            ["检查现状", "制定方案"],
            priority="high",
            step_dependencies={2: [1]},
        )
        self.assertIn("尚未执行任何步骤", output.getvalue())
        self.assertIn("依赖步骤 1", output.getvalue())

    def test_task_plan_command_rejects_blank_goal(self):
        output = io.StringIO()
        task_store = Mock()
        task_store.list_unfinished_attempts.return_value = []
        with (
            patch.object(app, "Brain") as brain_cls,
            patch.object(app, "Memory"),
            patch.object(app, "TaskStore", return_value=task_store),
            patch.object(app, "ToolRegistry"),
            patch.object(app, "Evolution"),
            patch("builtins.input", side_effect=["/task-plan   ", EOFError]),
            redirect_stdout(output),
        ):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式"
            brain.is_configured = False
            app.main()
        task_store.create.assert_not_called()
        self.assertIn("用法：/task-plan", output.getvalue())


if __name__ == "__main__":
    unittest.main()


class TestTaskRecoveryPrompt(unittest.TestCase):
    def test_prompt_includes_previous_execution_report_and_attempt_summary(self):
        task = {"goal": "完成 Windows 大脑", "id": "task123"}
        step = {
            "index": 2,
            "description": "完善任务恢复",
            "status": "in_progress",
            "last_result": "上次已完成代码检查，尚未执行写入",
            "result_updated_at": "2026-12-22T10:00:00+00:00",
            "execution_attempts": [{
                "id": "attempt123", "status": "reported",
                "summary": "检查了相关模块，没有修改文件",
            }],
        }

        prompt = app.build_task_step_prompt(task, step)

        self.assertIn("上次已完成代码检查，尚未执行写入", prompt)
        self.assertIn("没有修改文件", prompt)
        self.assertIn("不能视为当前完成证据", prompt)
        self.assertIn("只处理第 2 步", prompt)

    def test_prompt_includes_bounded_live_project_analysis(self):
        task = {"goal": "完善项目开发流程", "id": "task-project-context"}
        step = {"index": 1, "description": "检查当前开发模块", "status": "pending"}
        context = "项目模块：src/jarvis_v2/app.py"
        prompt = app.build_task_step_prompt(task, step, project_context=context)
        self.assertIn(context, prompt)
        self.assertIn("只读结构证据", prompt)
        self.assertIn("不要臆造文件、类或工具", prompt)

    def test_prompt_truncates_live_project_analysis(self):
        task = {"goal": "目标", "id": "task-project-context-bounded"}
        step = {"index": 1, "description": "检查", "status": "pending"}
        prompt = app.build_task_step_prompt(task, step, project_context="X" * 13000)
        self.assertIn("X" * 12000, prompt)
        self.assertNotIn("X" * 12001, prompt)

    def test_task_step_prompt_guides_owner_reviewed_multi_file_development(self):
        task = {"goal": "实现多文件代码开发能力", "id": "task-multi-file"}
        step = {"index": 2, "description": "检查模块并提出跨文件修复", "status": "pending"}
        prompt = app.build_task_step_prompt(task, step, project_context="模块：src/jarvis_v2")
        self.assertIn("inspect_file", prompt)
        self.assertIn("SHA-256", prompt)
        self.assertIn("prepare_repair_batch", prompt)
        self.assertIn("反向依赖", prompt)
        self.assertIn("A -> B 表示 A 导入 B", prompt)
        self.assertIn("不得仅因存在 import", prompt)
        self.assertIn("不得把静态 import 图误称为函数调用图", prompt)
        self.assertIn("跨文件符号引用候选", prompt)
        self.assertIn("不得把候选引用当作确定调用链", prompt)
        self.assertIn("核对 import alias、作用域、类继承", prompt)
        self.assertIn("/approve-repair-batch", prompt)
        self.assertIn("禁止调用 write_file", prompt)
    def test_non_development_task_prompt_omits_code_repair_instructions(self):
        task = {"goal": "整理今天的会议安排", "id": "task-calendar"}
        step = {"index": 1, "description": "列出待办事项", "status": "pending"}
        prompt = app.build_task_step_prompt(task, step)
        self.assertNotIn("prepare_repair_batch", prompt)
        self.assertNotIn("inspect_file", prompt)
        file_task = {"goal": "整理项目文件并归档文档", "id": "task-files"}
        file_step = {"index": 1, "description": "列出需要归档的文件", "status": "pending"}
        file_prompt = app.build_task_step_prompt(file_task, file_step)
        self.assertNotIn("prepare_repair_batch", file_prompt)
        self.assertNotIn("inspect_file", file_prompt)
    def test_prompt_includes_required_evidence_and_rejects_self_report_as_proof(self):
        task = {"goal": "验证文件修改", "id": "task123"}
        step = {
            "index": 1,
            "description": "修改并验证配置文件",
            "status": "pending",
            "required_evidence": ["test_report", "file_write"],
        }

        prompt = app.build_task_step_prompt(task, step)

        self.assertIn("test_report、file_write", prompt)
        self.assertIn("真实工具调用", prompt)
        self.assertIn("不能用模型自述", prompt)
        self.assertIn("不得伪造或降低要求", prompt)

    def test_prompt_includes_relevant_durable_facts(self):
        task = {"goal": "完成 Windows 大脑", "id": "task123"}
        step = {"index": 1, "description": "恢复任务上下文", "status": "pending"}
        memory = Mock()
        memory.search_facts.return_value = [{
            "key": "windows_first", "content": "优先支持 Windows",
            "category": "preference",
        }]
        memory.related_facts.return_value = [{
            "key": "jarvis_goal", "content": "打造长期成长的私人智能体",
            "category": "goal",
        }]

        prompt = app.build_task_step_prompt(task, step, memory)

        self.assertIn("windows_first", prompt)
        self.assertIn("优先支持 Windows", prompt)
        self.assertIn("jarvis_goal", prompt)
        memory.search_facts.assert_called_once_with("完成 Windows 大脑", limit=5)


class TestTaskModelFailureClassification(unittest.TestCase):
    def test_task_mode_propagates_model_runtime_error(self):
        brain = Mock()
        brain.complete.side_effect = RuntimeError("模型服务暂时不可用")
        memory = Mock()
        memory.recent_context.return_value = []
        tools = Mock()

        with self.assertRaisesRegex(RuntimeError, "模型服务暂时不可用"):
            app.ask_jarvis(
                brain, memory, tools, "继续任务",
                raise_model_errors=True,
            )

        memory.add.assert_called_once_with("user", "继续任务")

    def test_interactive_mode_keeps_friendly_model_error_text(self):
        brain = Mock()
        brain.complete.side_effect = RuntimeError("模型服务暂时不可用")
        memory = Mock()
        memory.recent_context.return_value = []
        tools = Mock()

        answer = app.ask_jarvis(brain, memory, tools, "你好")

        self.assertEqual(answer, "模型服务暂时不可用")
        memory.add.assert_any_call("assistant", "模型服务暂时不可用")

    def test_task_tool_events_distinguish_success_from_failure(self):
        brain = Mock()
        brain.complete.side_effect = [
            {
                "tool_calls": [
                    {"id": "call-1", "function": {"name": "read_file", "arguments": "{\"path\":\"secret.txt\"}"}},
                    {"id": "call-2", "function": {"name": "run_tests", "arguments": "{\"target\":\"all\"}"}},
                ]
            },
            {"content": "已检查工具返回结果"},
        ]
        memory = Mock()
        memory.recent_context.return_value = []
        tools = Mock()
        tools.call_from_model.side_effect = ["file contents", ValueError("sensitive path detail")]
        events = []

        answer = app.ask_jarvis(
            brain, memory, tools, "执行任务",
            raise_model_errors=True, tool_events=events,
        )

        self.assertEqual(answer, "已检查工具返回结果")
        self.assertEqual([item["status"] for item in events], ["success", "failed"])
        self.assertEqual([item["tool_name"] for item in events], ["read_file", "run_tests"])
        self.assertEqual(events[1]["error_type"], "ValueError")
        self.assertNotIn("secret.txt", str(events))
        self.assertNotIn("sensitive path detail", str(events))

    def test_tool_call_assessment_explains_no_tool_calls(self):
        message = app.format_tool_call_assessment({
            "status": "reported",
            "tool_events": [],
            "tool_call_assessment": {
                "call_count": 0,
                "successful_returns": 0,
                "failed_calls": 0,
                "later_success_after_failure": False,
            },
        })
        self.assertIn("没有记录到工具调用", message)
        self.assertIn("不能证明", message)

    def test_tool_call_assessment_distinguishes_later_tool_success(self):
        message = app.format_tool_call_assessment({
            "status": "reported",
            "tool_call_assessment": {
                "call_count": 2,
                "successful_returns": 1,
                "failed_calls": 1,
                "later_success_after_failure": True,
            },
        })
        self.assertIn("发生过工具失败", message)
        self.assertIn("之后有其他工具调用成功返回", message)
        self.assertIn("不代表任务目标已完成", message)

    def test_tool_result_summary_extracts_test_status_without_raw_output(self):
        raw = "结构化测试故障报告：\\n" + __import__("json").dumps({
            "status": "failed",
            "target": "test_app.py",
            "exit_code": 1,
            "duration_seconds": 2.5,
            "output_tail": "private test output",
        })
        summary = app.summarize_tool_result("run_tests", raw)
        self.assertEqual(summary["kind"], "test_report")
        self.assertEqual(summary["result_status"], "failed")
        self.assertEqual(summary["exit_code"], 1)
        self.assertNotIn("private test output", str(summary))

    def test_tool_result_summary_normalizes_extreme_or_non_finite_durations(self):
        for duration in (10 ** 1000, float("inf"), float("-inf"), -1.0):
            with self.subTest(duration=str(duration)[:30]):
                raw = "结构化测试故障报告：\\n" + __import__("json").dumps({
                    "status": "passed",
                    "target": "all",
                    "exit_code": 0,
                    "duration_seconds": duration,
                })
                summary = app.summarize_tool_result("run_tests", raw)
                self.assertEqual(summary["duration_seconds"], 86400.0)

    def test_tool_result_summary_extracts_file_hashes_only(self):
        digest_before = "a" * 64
        digest_after = "b" * 64
        raw = (
            "已修改：src/example.py\\n备份：C:/private/backup\\n"
            f"原文件 SHA-256：{digest_before}\\n新文件 SHA-256：{digest_after}"
        )
        summary = app.summarize_tool_result("write_file", raw)
        self.assertEqual(summary["kind"], "file_write")
        self.assertEqual(summary["before_sha256"], digest_before)
        self.assertEqual(summary["after_sha256"], digest_after)
        self.assertNotIn("private/backup", str(summary))

    def test_tool_result_evidence_formatter_shows_test_verification_fields(self):
        message = app.format_tool_result_evidence({
            "result_length": 120,
            "result_evidence": {
                "kind": "test_report",
                "result_status": "passed",
                "target": "all",
                "exit_code": 0,
                "duration_seconds": 4.5,
            },
        })
        self.assertIn("测试结果：passed", message)
        self.assertIn("退出码：0", message)
        self.assertIn("耗时：4.5 秒", message)

    def test_tool_result_evidence_formatter_does_not_claim_preview_was_written(self):
        message = app.format_tool_result_evidence({
            "result_length": 90,
            "result_evidence": {
                "kind": "file_change_preview",
                "result_status": "awaiting_owner_approval",
                "path": "src/example.py",
                "write_performed": False,
            },
        })
        self.assertIn("实际写入：否", message)


class TestAskJarvisToolRouting(unittest.TestCase):
    def test_task_allowlist_filters_model_tool_schemas(self):
        brain = Mock()
        brain.complete.return_value = {"content": "完成"}
        memory = Mock()
        memory.recent_context.return_value = []
        tools = Mock()
        tools.model_tool_specs.return_value = [
            {"type": "function", "function": {"name": "inspect_file"}},
            {"type": "function", "function": {"name": "run_tests"}},
            {"type": "function", "function": {"name": "write_file"}},
        ]

        result = app.ask_jarvis(
            brain, memory, tools, "检查并测试",
            tool_names=["inspect_file", "run_tests"],
        )

        self.assertEqual(result, "完成")
        offered = brain.complete.call_args.args[1]
        self.assertEqual(
            [item["function"]["name"] for item in offered],
            ["inspect_file", "run_tests"],
        )

    def test_task_allowlist_blocks_unoffered_tool_calls(self):
        brain = Mock()
        brain.complete.side_effect = [
            {"tool_calls": [{
                "id": "call-1",
                "function": {"name": "write_file", "arguments": "{}"},
            }]},
            {"content": "未执行未开放工具"},
        ]
        memory = Mock()
        memory.recent_context.return_value = []
        tools = Mock()
        tools.model_tool_specs.return_value = [
            {"type": "function", "function": {"name": "inspect_file"}},
            {"type": "function", "function": {"name": "write_file"}},
        ]
        result = app.ask_jarvis(brain, memory, tools, "只检查文件", tool_names=["inspect_file"])
        self.assertEqual(result, "未执行未开放工具")
        tools.call_from_model.assert_not_called()
        self.assertIn("当前任务路由未开放工具：write_file", brain.complete.call_args_list[1].args[0][-1]["content"])
    def test_interactive_chat_keeps_all_registered_tools(self):
        brain = Mock()
        brain.complete.return_value = {"content": "你好"}
        memory = Mock()
        memory.recent_context.return_value = []
        tools = Mock()
        tools.model_tool_specs.return_value = [
            {"type": "function", "function": {"name": "inspect_file"}},
            {"type": "function", "function": {"name": "run_tests"}},
        ]

        app.ask_jarvis(brain, memory, tools, "你好")

        self.assertEqual(len(brain.complete.call_args.args[1]), 2)




class TestCapabilityVerificationTaskReport(unittest.TestCase):
    def test_capability_verification_persists_summary_to_linked_task_without_completing_step(self):
        import json

        output = io.StringIO()
        task_store = Mock()
        task_store.list_unfinished_attempts.return_value = []
        task_store.get.return_value = {
            "id": "task-123",
            "status": "in_progress",
            "context": {"capability_verification_step_index": 6},
            "steps": [{"index": 6, "status": "in_progress"}],
        }
        registry = Mock()
        registry.get.side_effect = [
            {
                "capability_id": "windows_core",
                "name": "Windows Core",
                "version": "1.0",
                "development_task_id": "task-123",
                "acceptance_checks": ["tests/test_core.py"],
            },
            {
                "capability_id": "windows_core",
                "status": "planned",
                "verification_status": "passed",
            },
        ]
        registry.record_verification.return_value = {
            "verification_status": "passed",
            "verification": {
                "duration_seconds": 2.5,
                "exit_code": 0,
                "summary": "all tests passed",
            },
        }
        tools = Mock()
        tools.call.return_value = json.dumps({
            "status": "passed",
            "target": "tests/test_core.py",
            "exit_code": 0,
            "duration_seconds": 2.5,
            "summary": "all tests passed",
        })
        with (
            patch.object(app, "Brain") as brain_cls,
            patch.object(app, "Memory"),
            patch.object(app, "TaskStore", return_value=task_store),
            patch.object(app, "CapabilityRegistry", return_value=registry),
            patch.object(app, "ToolRegistry", return_value=tools),
            patch.object(app, "Evolution"),
            patch.object(app, "ExperienceStore"),
            patch.object(app, "KnowledgeReasoner"),
            patch.object(app, "AgentOrchestrator"),
            patch("builtins.input", side_effect=["/capability-verify windows_core", EOFError]),
            redirect_stdout(output),
        ):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式"
            brain.is_configured = False
            app.main()

        task_store.record_step_result.assert_called_once()
        args = task_store.record_step_result.call_args.args
        self.assertEqual(args[:2], ("task-123", 6))
        self.assertIn("tests/test_core.py: passed", args[2])
        self.assertIn("all tests passed", args[2])
        self.assertIn("不是步骤完成证明", args[2])
        self.assertIn("/task-confirm", args[2])
        self.assertIn("未更改步骤状态", output.getvalue())

    def test_capability_verification_without_linked_task_does_not_write_task_report(self):
        import json

        output = io.StringIO()
        task_store = Mock()
        task_store.list_unfinished_attempts.return_value = []
        registry = Mock()
        registry.get.side_effect = [
            {
                "capability_id": "windows_core",
                "name": "Windows Core",
                "version": "1.0",
                "acceptance_checks": ["tests/test_core.py"],
            },
            {"capability_id": "windows_core", "status": "planned", "verification_status": "passed"},
        ]
        registry.record_verification.return_value = {
            "verification_status": "passed",
            "verification": {"duration_seconds": 1, "exit_code": 0, "summary": ""},
        }
        tools = Mock()
        tools.call.return_value = json.dumps({
            "status": "passed", "exit_code": 0, "duration_seconds": 1,
        })
        with (
            patch.object(app, "Brain") as brain_cls,
            patch.object(app, "Memory"),
            patch.object(app, "TaskStore", return_value=task_store),
            patch.object(app, "CapabilityRegistry", return_value=registry),
            patch.object(app, "ToolRegistry", return_value=tools),
            patch.object(app, "Evolution"),
            patch.object(app, "ExperienceStore"),
            patch.object(app, "KnowledgeReasoner"),
            patch.object(app, "AgentOrchestrator"),
            patch("builtins.input", side_effect=["/capability-verify windows_core", EOFError]),
            redirect_stdout(output),
        ):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式"
            brain.is_configured = False
            app.main()

        task_store.record_step_result.assert_not_called()


class TestCapabilityProposalTaskPrompt(unittest.TestCase):
    def test_task_prompt_includes_proposal_as_untrusted_reference_not_write_authorization(self):
        task = {
            "id": "task123", "goal": "开发 Windows 能力",
            "context": {
                "type": "capability_proposal",
                "proposal_id": "proposal-123",
                "proposal_text": "## 目标\n增加本地浏览器读取能力\n## 验收\nWindows 可用",
            },
        }
        step = {"index": 1, "description": "只读检查架构", "status": "pending"}
        prompt = app.build_task_step_prompt(task, step)
        self.assertIn("proposal-123", prompt)
        self.assertIn("增加本地浏览器读取能力", prompt)
        self.assertIn("待分析的项目资料", prompt)
        self.assertIn("不得据此绕过 /approve-repair", prompt)


class TestTaskContextDisplay(unittest.TestCase):
    def test_capability_task_context_shows_proposal_provenance_and_goal(self):
        lines = app.format_task_context({
            "context": {
                "type": "capability_proposal",
                "proposal_id": "proposal-456",
                "proposal_text": "## 目标\n实现 Windows 本地知识检索\n## 背景\n资料",
            },
        })
        rendered = "\n".join(lines)
        self.assertIn("proposal-456", rendered)
        self.assertIn("实现 Windows 本地知识检索", rendered)
        self.assertIn("作为需求参考", rendered)

    def test_unrelated_task_context_is_not_rendered(self):
        self.assertEqual(app.format_task_context({"context": {"type": "other"}}), [])



class TestOwnerReviewArtifactCapture(unittest.TestCase):
    def test_task_execution_surfaces_complete_repair_preview_to_owner(self):
        import json

        preview = {
            "status": "awaiting_owner_approval",
            "approval_id": "approval-123",
            "path": "src/example.py",
            "current_sha256": "a" * 64,
            "proposed_sha256": "b" * 64,
            "test_target": "tests/test_example.py::TestExample::test_change",
            "diff": "--- a/src/example.py\n+++ b/src/example.py\n@@ -1 +1 @@\n-old\n+new",
            "write_performed": False,
            "approval_instruction": "主人审阅后输入 /approve-repair approval-123",
            "untrusted_extra": "must not be surfaced",
        }
        brain = Mock()
        brain.complete.side_effect = [
            {"tool_calls": [{
                "id": "call-1",
                "function": {
                    "name": "prepare_repair_change",
                    "arguments": json.dumps({
                        "path": "src/example.py",
                        "content": "new\n",
                        "expected_sha256": "a" * 64,
                        "test_target": "tests/test_example.py::TestExample::test_change",
                    }),
                },
            }]},
            {"content": "已准备变更预览，等待主人审阅。"},
        ]
        memory = Mock()
        memory.recent_context.return_value = []
        tools = Mock()
        tools.model_tool_specs.return_value = [{
            "type": "function",
            "function": {"name": "prepare_repair_change"},
        }]
        tools.call_from_model.return_value = json.dumps(preview, ensure_ascii=False)
        artifacts = []

        answer = app.ask_jarvis(
            brain, memory, tools, "准备代码变更预览",
            tool_names=["prepare_repair_change"],
            owner_review_artifacts=artifacts,
        )

        self.assertIn("等待主人审阅", answer)
        self.assertEqual(len(artifacts), 1)
        self.assertEqual(artifacts[0]["approval_id"], "approval-123")
        self.assertEqual(artifacts[0]["diff"], preview["diff"])
        self.assertFalse(artifacts[0]["write_performed"])
        self.assertNotIn("untrusted_extra", artifacts[0])

    def test_invalid_or_write_performed_preview_is_not_exposed(self):
        artifacts = []
        for value in (
            "not json",
            '{"status":"awaiting_owner_approval","write_performed":true}',
            '{"status":"failed","write_performed":false}',
        ):
            brain = Mock()
            brain.complete.side_effect = [
                {"tool_calls": [{
                    "id": "call-1",
                    "function": {"name": "prepare_repair_change", "arguments": "{}"},
                }]},
                {"content": "结束"},
            ]
            memory = Mock()
            memory.recent_context.return_value = []
            tools = Mock()
            tools.model_tool_specs.return_value = [{
                "type": "function", "function": {"name": "prepare_repair_change"},
            }]
            tools.call_from_model.return_value = value
            app.ask_jarvis(
                brain, memory, tools, "准备预览",
                tool_names=["prepare_repair_change"],
                owner_review_artifacts=artifacts,
            )
        self.assertEqual(artifacts, [])


class TestTaskPriorityCommand(unittest.TestCase):
    def test_task_priority_command_persists_priority(self):
        output = io.StringIO()
        task_store = Mock()
        task_store.list_unfinished_attempts.return_value = []
        task_store.set_priority.return_value = {"id": "task123", "priority": "urgent"}
        with (
            patch.object(app, "Brain") as brain_cls,
            patch.object(app, "Memory"),
            patch.object(app, "TaskStore", return_value=task_store),
            patch.object(app, "ToolRegistry"),
            patch.object(app, "Evolution"),
            patch("builtins.input", side_effect=[
                "/task-priority task123 urgent", EOFError,
            ]),
            redirect_stdout(output),
        ):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式"
            brain.is_configured = False
            app.main()
        task_store.set_priority.assert_called_once_with("task123", "urgent")
        self.assertIn("优先级设为 urgent", output.getvalue())

    def test_task_priority_command_rejects_invalid_syntax(self):
        output = io.StringIO()
        task_store = Mock()
        task_store.list_unfinished_attempts.return_value = []
        with (
            patch.object(app, "Brain") as brain_cls,
            patch.object(app, "Memory"),
            patch.object(app, "TaskStore", return_value=task_store),
            patch.object(app, "ToolRegistry"),
            patch.object(app, "Evolution"),
            patch("builtins.input", side_effect=[
                "/task-priority task123", EOFError,
            ]),
            redirect_stdout(output),
        ):
            brain = brain_cls.return_value
            brain.status.return_value = "本地演示模式"
            brain.is_configured = False
            app.main()
        task_store.set_priority.assert_not_called()
        self.assertIn("用法：/task-priority", output.getvalue())



class TestApprovedBatchTaskFileSummaries(unittest.TestCase):
    def test_preflight_failure_does_not_falsely_record_a_failed_write(self):
        summaries = app.approved_batch_file_summaries({
            "status": "preflight_failed",
            "written_files": [],
            "failed_path": "src/changed.py",
        })
        self.assertEqual(summaries, [])

    def test_partial_write_failure_records_written_and_failed_files(self):
        summaries = app.approved_batch_file_summaries({
            "status": "partial_write_failure",
            "written_files": [{
                "path": "src/first.py",
                "operation": "replace",
                "previous_sha256": "a" * 64,
                "proposed_sha256": "b" * 64,
            }],
            "failed_path": "src/second.py",
        })
        self.assertEqual(
            [(item["path"], item["write_status"]) for item in summaries],
            [("src/first.py", "written"), ("src/second.py", "failed")],
        )


class TestApprovedBatchTaskLinking(unittest.TestCase):
    def test_preflight_failure_links_task_context_without_recording_file_writes(self):
        task_store = Mock()
        linked = app.link_approved_batch_task_result(task_store, "approval-preflight", {
            "status": "preflight_failed",
            "task_context": {"task_id": "task-1", "step_index": 2},
            "verification_target": "tests/test_repair.py",
            "verification": {"status": "not_run"},
            "written_files": [],
            "failed_path": "src/changed.py",
        })
        self.assertTrue(linked)
        task_store.record_approved_repair_result.assert_called_once_with(
            "task-1", 2,
            {
                "approval_id": "approval-preflight",
                "path": "batch (0 files)",
                "verification_target": "tests/test_repair.py",
                "status": "preflight_failed",
                "verification_status": "not_run",
                "exit_code": None,
                "duration_seconds": None,
            },
            files=[],
        )

    def test_partial_write_links_only_actual_written_and_failed_files(self):
        task_store = Mock()
        linked = app.link_approved_batch_task_result(task_store, "approval-partial", {
            "status": "partial_write_failure",
            "task_context": {"task_id": "task-2", "step_index": 1},
            "verification_target": "tests/test_repair.py",
            "verification": {"status": "not_run"},
            "written_files": [{
                "path": "src/first.py", "operation": "replace",
                "previous_sha256": "a" * 64, "proposed_sha256": "b" * 64,
            }],
            "failed_path": "src/second.py",
        })
        self.assertTrue(linked)
        args, kwargs = task_store.record_approved_repair_result.call_args
        self.assertEqual(args[0:2], ("task-2", 1))
        self.assertEqual(args[2]["status"], "partial_write_failure")
        self.assertEqual(
            [(item["path"], item["write_status"]) for item in kwargs["files"]],
            [("src/first.py", "written"), ("src/second.py", "failed")],
        )

    def test_batch_without_task_context_is_not_linked(self):
        task_store = Mock()
        self.assertFalse(app.link_approved_batch_task_result(
            task_store, "approval-unlinked", {"status": "verified"}
        ))
        task_store.record_approved_repair_result.assert_not_called()
