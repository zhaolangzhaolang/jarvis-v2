import multiprocessing
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_v2.tasks import TaskStore
from jarvis_v2.app import format_task_step_context, prepare_task_step
from jarvis_v2.tools import ToolRegistry




def _create_task_in_process(home, barrier, index):
    store = TaskStore(home)
    barrier.wait(timeout=15)
    store.create(f"并发任务 {index}", [f"步骤 {index}"])


class TaskStoreTests(unittest.TestCase):
    def test_default_storage_uses_shared_jarvis_v2_home_directory(self):
        with tempfile.TemporaryDirectory() as home:
            with patch.dict(os.environ, {}, clear=True), patch(
                "pathlib.Path.home", return_value=Path(home)
            ):
                store = TaskStore()

        self.assertEqual(store.path, Path(home) / ".jarvis-v2" / "tasks.json")

    def test_legacy_default_tasks_are_read_and_preserved_on_first_write(self):
        import json

        with tempfile.TemporaryDirectory() as home:
            legacy_dir = Path(home) / ".jarvis"
            legacy_dir.mkdir()
            legacy_file = legacy_dir / "tasks.json"
            legacy_task = {
                "id": "legacy123456",
                "goal": "旧目录中的任务",
                "status": "pending",
                "steps": [{"index": 1, "description": "继续旧任务", "status": "pending"}],
            }
            legacy_file.write_text(
                json.dumps([legacy_task], ensure_ascii=False), encoding="utf-8"
            )
            with patch.dict(os.environ, {}, clear=True), patch(
                "pathlib.Path.home", return_value=Path(home)
            ):
                store = TaskStore()
                self.assertEqual(store.list_tasks()[0]["id"], "legacy123456")
                store.update_step("legacy123456", 1, "in_progress")
                self.assertTrue(store.path.exists())
                self.assertEqual(json.loads(store.path.read_text(encoding="utf-8"))[0]["steps"][0]["status"], "in_progress")
                self.assertEqual(json.loads(legacy_file.read_text(encoding="utf-8"))[0]["steps"][0]["status"], "pending")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = TaskStore(Path(self.temp.name))

    def tearDown(self):
        self.temp.cleanup()

    def test_pending_plan_can_be_revised_and_previous_version_is_persisted(self):
        task = self.store.create("旧目标", ["旧步骤"])
        revised = self.store.revise_pending_task(
            task["id"], "新目标", ["调查", "实施"], priority="high",
            step_dependencies={2: [1]},
        )
        self.assertEqual(revised["goal"], "新目标")
        self.assertEqual(revised["priority"], "high")
        self.assertEqual(revised["steps"][1]["depends_on"], [1])
        self.assertEqual(len(revised["plan_revision_history"]), 1)
        previous = revised["plan_revision_history"][0]
        self.assertEqual(previous["goal"], "旧目标")
        self.assertEqual(previous["steps"][0]["description"], "旧步骤")
        reopened = TaskStore(Path(self.temp.name)).get(task["id"])
        self.assertEqual(reopened["plan_revision_history"], revised["plan_revision_history"])

    def test_plan_revision_rejects_started_or_attempted_tasks(self):
        task = self.store.create("已开始", ["步骤"])
        self.store.update_step(task["id"], 1, "in_progress")
        with self.assertRaisesRegex(ValueError, "尚未开始"):
            self.store.revise_pending_task(task["id"], "新目标", ["新步骤"])

        untouched = self.store.create("已有尝试", ["步骤"])
        self.store.update_step(untouched["id"], 1, "in_progress")
        attempt = self.store.start_step_attempt(untouched["id"], 1)
        self.store.finish_step_attempt(
            untouched["id"], 1, attempt["id"], "reported", "已返回报告"
        )
        with self.assertRaisesRegex(ValueError, "尚未开始"):
            self.store.revise_pending_task(untouched["id"], "新目标", ["新步骤"])

    def test_plan_revision_rejects_invalid_dependencies_without_mutation(self):
        task = self.store.create("原目标", ["原步骤"])
        with self.assertRaisesRegex(ValueError, "循环"):
            self.store.revise_pending_task(
                task["id"], "新目标", ["步骤一", "步骤二"],
                step_dependencies={1: [2], 2: [1]},
            )
        saved = self.store.get(task["id"])
        self.assertEqual(saved["goal"], "原目标")
        self.assertNotIn("plan_revision_history", saved)

    def test_owner_approved_repair_result_is_persisted_without_completing_step(self):
        task = self.store.create("完成修复", ["实现并验证修复"])
        self.store.update_step(task["id"], 1, "in_progress")
        record = {
            "approval_id": "approval-123", "path": "src/example.py",
            "verification_target": "test_example.py", "status": "verified",
            "verification_status": "passed", "proposed_sha256": "a" * 64,
            "exit_code": 0, "duration_seconds": 1.25,
        }
        self.store.record_approved_repair_result(task["id"], 1, record)
        reopened = TaskStore(Path(self.temp.name))
        step = reopened.get(task["id"])["steps"][0]
        self.assertEqual(step["owner_approved_repairs"][0]["approval_id"], "approval-123")
        self.assertEqual(step["status"], "in_progress")
        self.assertNotIn("completion_evidence", step)
        with self.assertRaisesRegex(ValueError, "重复记录"):
            self.store.record_approved_repair_result(task["id"], 1, record)

    def test_non_successful_batch_outcomes_never_complete_task_steps(self):
        outcomes = (
            ("preflight_failed", "not_run"),
            ("partial_write_failure", "not_run"),
            ("write_failed", "not_run"),
            ("verification_timeout", "timeout"),
            ("verification_failed", "failed"),
            ("verification_error", "error"),
        )
        for index, (status, verification_status) in enumerate(outcomes, start=1):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as home:
                store = TaskStore(home)
                task = store.create("批次结果必须等待主人确认", ["执行获批批次"])
                store.update_step(task["id"], 1, "in_progress")
                store.record_approved_repair_result(
                    task["id"], 1,
                    {
                        "approval_id": f"approval-{index}",
                        "path": "batch (0 files)",
                        "verification_target": "all",
                        "status": status,
                        "verification_status": verification_status,
                    },
                    files=[],
                )
                step = TaskStore(home).get(task["id"])["steps"][0]
                self.assertEqual(step["status"], "in_progress")
                self.assertNotIn("completion_evidence", step)
                self.assertNotIn("completion_confirmed_at", step)
                confirmed = store.confirm_step(
                    task["id"], 1, "主人已独立检查实际结果并确认本步骤完成"
                )
                self.assertEqual(confirmed["steps"][0]["status"], "completed")
                reopened_after_confirmation = TaskStore(home).get(task["id"])["steps"][0]
                self.assertEqual(reopened_after_confirmation["status"], "completed")
                self.assertEqual(
                    reopened_after_confirmation["completion_evidence"],
                    "主人已独立检查实际结果并确认本步骤完成",
                )
                self.assertTrue(reopened_after_confirmation["completion_confirmed_at"])

    def test_task_persists_and_resumes_after_reopening(self):
        task = self.store.create("完成Windows版大脑", ["整理任务", "实现状态保存"])
        self.store.confirm_step(task["id"], 1, "测试核验后确认完成")
        reopened = TaskStore(Path(self.temp.name))
        resumed = reopened.resume(task["id"])
        self.assertEqual(resumed["status"], "in_progress")
        self.assertEqual(resumed["next_step"]["index"], 2)
        self.assertEqual(resumed["steps"][0]["status"], "completed")

    def test_task_context_persists_across_restart_and_is_size_limited(self):
        context = {"type": "capability_proposal", "proposal_id": "proposal-123", "proposal_text": "目标：Windows 能力"}
        task = self.store.create("开发能力", ["检查提案"], context=context)
        reopened = TaskStore(Path(self.temp.name))
        self.assertEqual(reopened.get(task["id"])["context"], context)
        with self.assertRaisesRegex(ValueError, "16000 字符"):
            self.store.create("超长上下文", ["检查"], context={"text": "x" * 16001})
        with self.assertRaisesRegex(ValueError, "可序列化"):
            self.store.create("无效上下文", ["检查"], context={"value": object()})

    def test_task_becomes_completed_only_when_all_steps_complete(self):
        task = self.store.create("交付功能", ["实现", "验证"])
        self.store.confirm_step(task["id"], 1, "测试核验后确认完成")
        self.assertEqual(self.store.get(task["id"])["status"], "in_progress")
        result = self.store.confirm_step(task["id"], 2, "第二步测试核验完成")
        self.assertEqual(result["status"], "completed")

    def test_invalid_step_and_status_are_rejected(self):
        task = self.store.create("测试边界", ["第一步"])
        with self.assertRaises(ValueError):
            self.store.update_step(task["id"], 2, "completed")
        with self.assertRaises(ValueError):
            self.store.update_step(task["id"], 1, "running")


    def test_brain_tools_create_list_and_update_persistent_tasks(self):
        registry = ToolRegistry(task_store=self.store)
        created = registry.call_from_model("create_task", {
            "goal": "完成主循环",
            "steps": ["拆解目标", "验证结果"],
        })
        import json
        task = json.loads(created)
        listed = json.loads(registry.call_from_model("list_tasks", {"limit": 5}))
        self.assertEqual(listed[0]["id"], task["id"])
        updated = json.loads(registry.call_from_model("update_task_step", {
            "task_id": task["id"], "step_index": 1, "status": "in_progress",
        }))
        self.assertEqual(updated["steps"][0]["status"], "in_progress")
        names = {item["function"]["name"] for item in registry.model_tool_specs()}
        self.assertTrue({"create_task", "update_task_step", "list_tasks"}.issubset(names))

    def test_update_step_cannot_mark_completed_without_evidence(self):
        task = self.store.create("禁止无证据完成", ["执行步骤"])

        with self.assertRaisesRegex(ValueError, "步骤完成必须通过 confirm_step"):
            self.store.update_step(task["id"], 1, "completed")

        self.assertEqual(self.store.get(task["id"])["steps"][0]["status"], "pending")

    def test_owner_confirmation_requires_and_persists_completion_evidence(self):
        task = self.store.create("核验后完成", ["执行并检查"])

        with self.assertRaisesRegex(ValueError, "完成确认必须提供非空的执行证据"):
            self.store.confirm_step(task["id"], 1, "  ")

        confirmed = self.store.confirm_step(task["id"], 1, "已检查目标文件存在且内容符合要求")
        step = confirmed["steps"][0]
        self.assertEqual(step["status"], "completed")
        self.assertEqual(step["completion_evidence"], "已检查目标文件存在且内容符合要求")
        self.assertTrue(step["completion_confirmed_at"])
        self.assertEqual(confirmed["status"], "completed")

    def test_reopening_completed_step_clears_stale_completion_evidence(self):
        task = self.store.create("重新打开已完成步骤", ["执行步骤"])
        completed = self.store.confirm_step(task["id"], 1, "首次执行已核验")
        self.assertIn("completion_evidence", completed["steps"][0])

        reopened = self.store.update_step(task["id"], 1, "pending")

        step = reopened["steps"][0]
        self.assertEqual(step["status"], "pending")
        self.assertNotIn("completion_evidence", step)
        self.assertNotIn("completion_confirmed_at", step)
        self.assertEqual(step["status_history"][-1]["from"], "completed")
        self.assertEqual(step["status_history"][-1]["to"], "pending")

    def test_model_can_record_task_step_block_reason(self):
        task = self.store.create("记录模型阻塞原因", ["等待主人提供文件"])
        registry = ToolRegistry(task_store=self.store)

        import json
        updated = json.loads(registry.call_from_model("update_task_step", {
            "task_id": task["id"], "step_index": 1, "status": "blocked",
            "reason": "需要主人提供项目配置文件",
        }))

        step = updated["steps"][0]
        self.assertEqual(step["status"], "blocked")
        self.assertEqual(step["block_reason"], "需要主人提供项目配置文件")
        self.assertEqual(step["status_history"][-1]["reason"], "需要主人提供项目配置文件")

    def test_model_task_step_rejects_non_text_block_reason(self):
        task = self.store.create("拒绝错误原因类型", ["等待处理"])
        registry = ToolRegistry(task_store=self.store)

        with self.assertRaisesRegex(ValueError, "reason 必须是文本"):
            registry.call_from_model("update_task_step", {
                "task_id": task["id"], "step_index": 1, "status": "blocked",
                "reason": 123,
            })

    def test_model_cannot_mark_task_step_completed_without_owner_review(self):
        task = self.store.create("主人核验完成", ["执行并检查"])
        registry = ToolRegistry(task_store=self.store)

        with self.assertRaisesRegex(ValueError, "模型不能自行确认步骤完成"):
            registry.call_from_model("update_task_step", {
                "task_id": task["id"], "step_index": 1, "status": "completed",
            })

        self.assertEqual(self.store.get(task["id"])["steps"][0]["status"], "pending")

    def test_execution_attempt_records_start_and_finish_without_completing_step(self):
        task = self.store.create("记录执行尝试", ["执行当前步骤"])
        self.store.update_step(task["id"], 1, "in_progress")

        attempt = self.store.start_step_attempt(task["id"], 1)
        self.assertEqual(attempt["status"], "running")
        self.assertTrue(attempt["started_at"])

        updated = self.store.finish_step_attempt(
            task["id"], 1, attempt["id"], "reported", "模型已返回执行报告，等待主人核验"
        )
        step = updated["steps"][0]
        saved_attempt = step["execution_attempts"][-1]
        self.assertEqual(saved_attempt["status"], "reported")
        self.assertTrue(saved_attempt["ended_at"])
        self.assertEqual(saved_attempt["summary"], "模型已返回执行报告，等待主人核验")
        self.assertEqual(step["status"], "in_progress")
        self.assertEqual(step["status_history"][-1]["type"], "attempt_finished")

    def test_unfinished_execution_attempt_remains_visible_after_reopen(self):
        task = self.store.create("中断恢复", ["执行步骤"])
        self.store.update_step(task["id"], 1, "in_progress")
        attempt = self.store.start_step_attempt(task["id"], 1)

        reopened = TaskStore(Path(self.temp.name)).get(task["id"])
        saved = reopened["steps"][0]["execution_attempts"][-1]
        self.assertEqual(saved["id"], attempt["id"])
        self.assertEqual(saved["status"], "running")
        self.assertNotIn("ended_at", saved)

    def test_execution_attempt_rejects_duplicate_running_attempt(self):
        task = self.store.create("避免重复并发尝试", ["执行步骤"])
        self.store.update_step(task["id"], 1, "in_progress")
        self.store.start_step_attempt(task["id"], 1)

        with self.assertRaisesRegex(ValueError, "已有未结束的执行尝试"):
            self.store.start_step_attempt(task["id"], 1)

    def test_execution_attempt_rejects_invalid_outcome(self):
        task = self.store.create("拒绝非法结果", ["执行步骤"])
        self.store.update_step(task["id"], 1, "in_progress")
        attempt = self.store.start_step_attempt(task["id"], 1)

        with self.assertRaisesRegex(ValueError, "执行尝试结果"):
            self.store.finish_step_attempt(task["id"], 1, attempt["id"], "completed", "不允许")

    def test_unfinished_attempts_are_listed_without_mutation(self):
        task = self.store.create("启动后检查遗留执行", ["核对外部副作用"])
        self.store.update_step(task["id"], 1, "in_progress")
        attempt = self.store.start_step_attempt(task["id"], 1)

        found = self.store.list_unfinished_attempts(task["id"])

        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["attempt_id"] if "attempt_id" in found[0] else found[0]["id"], attempt["id"])
        self.assertEqual(found[0]["status"], "running")
        self.assertEqual(self.store.get(task["id"])["steps"][0]["execution_attempts"][0]["status"], "running")

    def test_interrupted_attempt_requires_explicit_resolution_before_retry(self):
        task = self.store.create("显式处理意外退出", ["先核对再继续"])
        self.store.update_step(task["id"], 1, "in_progress")
        attempt = self.store.start_step_attempt(task["id"], 1)

        with self.assertRaisesRegex(ValueError, "已有未结束的执行尝试"):
            self.store.start_step_attempt(task["id"], 1)

        resolved = self.store.interrupt_step_attempt(
            task["id"], 1, attempt["id"], "主人已核对外部状态，确认上次进程中断"
        )
        saved = resolved["steps"][0]["execution_attempts"][0]
        self.assertEqual(saved["status"], "interrupted")
        self.assertEqual(saved["summary"], "主人已核对外部状态，确认上次进程中断")
        self.assertEqual(self.store.list_unfinished_attempts(task["id"]), [])

        next_attempt = self.store.start_step_attempt(task["id"], 1)
        self.assertEqual(next_attempt["status"], "running")

    def test_task_recovery_context_includes_block_reason_and_recent_report(self):
        details = format_task_step_context({
            "block_reason": "等待主人提供配置文件",
            "last_result": "已检查目录，尚未找到配置文件",
            "result_updated_at": "2026-12-22T08:00:00+00:00",
        })

        self.assertEqual(len(details), 2)
        self.assertIn("当前阻塞原因：等待主人提供配置文件", details[0])
        self.assertIn("最近执行报告", details[1])
        self.assertIn("已检查目录，尚未找到配置文件", details[1])
        self.assertIn("2026-12-22T08:00:00+00:00", details[1])

    def test_task_recovery_context_omits_missing_optional_details(self):
        self.assertEqual(format_task_step_context({"status": "pending"}), [])

    def test_prepare_task_step_marks_only_next_pending_step_in_progress(self):
        task = self.store.create("继续任务", ["已完成步骤", "当前步骤", "后续步骤"])
        self.store.confirm_step(task["id"], 1, "测试核验后确认完成")

        prepared = prepare_task_step(self.store, task["id"])

        self.assertEqual(prepared["status"], "ready")
        self.assertEqual(prepared["step"]["index"], 2)
        self.assertEqual(prepared["step"]["status"], "in_progress")
        saved = self.store.get(task["id"])
        self.assertEqual(saved["steps"][2]["status"], "pending")

    def test_prepare_task_step_requires_review_before_repeating_reported_attempt(self):
        task = self.store.create("避免重复执行副作用", ["发送或修改操作"])
        self.store.update_step(task["id"], 1, "in_progress")
        attempt = self.store.start_step_attempt(task["id"], 1)
        self.store.finish_step_attempt(
            task["id"], 1, attempt["id"], "reported", "上次执行已返回结果，等待主人核验"
        )

        prepared = prepare_task_step(self.store, task["id"])

        self.assertEqual(prepared["status"], "needs_review")
        self.assertEqual(prepared["step"]["status"], "in_progress")
        self.assertEqual(
            self.store.get(task["id"])["steps"][0]["execution_attempts"][-1]["status"],
            "reported",
        )

    def test_owner_can_explicitly_reset_step_before_retry(self):
        task = self.store.create("主人明确允许重试", ["重新执行当前步骤"])
        self.store.update_step(task["id"], 1, "in_progress")
        attempt = self.store.start_step_attempt(task["id"], 1)
        self.store.finish_step_attempt(
            task["id"], 1, attempt["id"], "failed", "上次执行失败，需主人判断是否重试"
        )
        self.store.update_step(task["id"], 1, "pending")

        prepared = prepare_task_step(self.store, task["id"])

        self.assertEqual(prepared["status"], "ready")
        self.assertEqual(prepared["step"]["status"], "in_progress")

    def test_prepare_task_step_does_not_skip_blocked_step(self):
        task = self.store.create("存在阻塞", ["需要主人处理", "后续步骤"])
        self.store.update_step(task["id"], 1, "blocked")

        prepared = prepare_task_step(self.store, task["id"])

        self.assertEqual(prepared["status"], "blocked")
        self.assertEqual(prepared["step"]["index"], 1)
        self.assertEqual(self.store.get(task["id"])["steps"][1]["status"], "pending")

    def test_prepare_task_step_reports_fully_completed_task(self):
        task = self.store.create("已完成任务", ["唯一步骤"])
        self.store.confirm_step(task["id"], 1, "测试核验后确认完成")

        prepared = prepare_task_step(self.store, task["id"])

        self.assertEqual(prepared["status"], "completed")
        self.assertIsNone(prepared["step"])

    def test_step_execution_report_persists_without_marking_step_completed(self):
        task = self.store.create("执行并复核", ["执行当前步骤", "后续步骤"])
        self.store.update_step(task["id"], 1, "in_progress")

        updated = self.store.record_step_result(task["id"], 1, "已检查现有工具，当前步骤尚待主人确认。")

        self.assertEqual(updated["steps"][0]["status"], "in_progress")
        self.assertEqual(updated["steps"][0]["last_result"], "已检查现有工具，当前步骤尚待主人确认。")
        reopened = TaskStore(Path(self.temp.name)).get(task["id"])
        self.assertEqual(reopened["steps"][0]["last_result"], "已检查现有工具，当前步骤尚待主人确认。")
        self.assertEqual(reopened["status"], "in_progress")

    def test_step_execution_report_rejects_empty_result(self):
        task = self.store.create("结果不能为空", ["执行步骤"])
        with self.assertRaises(ValueError):
            self.store.record_step_result(task["id"], 1, "  ")

    def test_attempt_persists_bounded_input_summary_without_changing_step_state(self):
        task = self.store.create("记录执行输入", ["按计划检查指定模块"])
        self.store.update_step(task["id"], 1, "in_progress")

        attempt = self.store.start_step_attempt(task["id"], 1, input_summary="只读检查：核对模块状态")
        reopened = TaskStore(Path(self.temp.name)).get(task["id"])
        saved = reopened["steps"][0]["execution_attempts"][-1]

        self.assertEqual(saved["input_summary"], "只读检查：核对模块状态")
        self.assertEqual(saved["status"], "running")
        self.assertEqual(reopened["steps"][0]["status"], "in_progress")
        self.assertEqual(saved["id"], attempt["id"])

    def test_attempt_rejects_empty_input_summary(self):
        task = self.store.create("拒绝空输入摘要", ["检查步骤"])
        self.store.update_step(task["id"], 1, "in_progress")
        with self.assertRaisesRegex(ValueError, "输入摘要"):
            self.store.start_step_attempt(task["id"], 1, input_summary="  ")

    def test_step_cannot_be_confirmed_while_execution_attempt_is_running(self):
        task = self.store.create("执行中不能确认完成", ["等待执行结束"])
        self.store.update_step(task["id"], 1, "in_progress")
        attempt = self.store.start_step_attempt(task["id"], 1)

        with self.assertRaisesRegex(ValueError, "运行中的执行尝试"):
            self.store.confirm_step(task["id"], 1, "模型声称已经完成")

        saved = self.store.get(task["id"])
        self.assertEqual(saved["steps"][0]["status"], "in_progress")
        self.assertEqual(saved["steps"][0]["execution_attempts"][-1]["status"], "running")

        self.store.finish_step_attempt(
            task["id"], 1, attempt["id"], "reported", "执行已结束，等待核验"
        )
        completed = self.store.confirm_step(task["id"], 1, "执行结束后由主人核验")
        self.assertEqual(completed["steps"][0]["status"], "completed")

    def test_empty_goal_and_steps_are_rejected(self):
        with self.assertRaises(ValueError):
            self.store.create(" ", ["步骤"])
        with self.assertRaises(ValueError):
            self.store.create("目标", [])


    def test_long_step_result_uses_real_newline_when_truncated(self):
        task = self.store.create("截断报告", ["执行步骤"])
        updated = self.store.record_step_result(task["id"], 1, "甲" * 4100)
        result = updated["steps"][0]["last_result"]
        self.assertTrue(result.endswith("\n[结果已截断]"))
        self.assertNotIn("\\n[结果已截断]", result)
        self.assertLess(len(result), 4020)


    def test_owner_confirmation_exposes_next_step_without_starting_it(self):
        task = self.store.create("逐步推进", ["先完成当前步", "再执行下一步"])

        self.store.confirm_step(task["id"], 1, "当前步骤的执行结果已核验")
        resumed = self.store.resume(task["id"])

        self.assertEqual(resumed["next_step"]["index"], 2)
        self.assertEqual(resumed["next_step"]["status"], "pending")
        self.assertEqual(resumed["steps"][0]["status"], "completed")

    def test_unblocked_step_is_resumable_without_repeating_completed_steps(self):
        task = self.store.create("解除阻塞后恢复", ["已完成步骤", "等待解除阻塞", "后续步骤"])
        self.store.confirm_step(task["id"], 1, "第一步已核验")
        self.store.update_step(task["id"], 2, "blocked")

        blocked = self.store.resume(task["id"])
        self.assertEqual(blocked["next_step"]["index"], 2)
        self.store.update_step(task["id"], 2, "in_progress")
        resumed = self.store.resume(task["id"])

        self.assertEqual(resumed["next_step"]["index"], 2)
        self.assertEqual(resumed["next_step"]["status"], "in_progress")
        self.assertEqual(resumed["steps"][0]["status"], "completed")
        self.assertEqual(resumed["steps"][2]["status"], "pending")


    def test_step_status_history_records_transitions_and_completion_evidence(self):
        task = self.store.create("保留步骤轨迹", ["执行并核验"])
        step = task["steps"][0]
        self.assertEqual(step["status_history"][0]["to"], "pending")

        self.store.update_step(task["id"], 1, "in_progress")
        completed = self.store.confirm_step(task["id"], 1, "已核验执行产物")
        history = completed["steps"][0]["status_history"]

        self.assertEqual([event["to"] for event in history if event["type"] == "status"],
                         ["pending", "in_progress", "completed"])
        self.assertEqual(history[-1]["evidence"], "已核验执行产物")
        self.assertTrue(history[-1]["at"])

    def test_execution_report_is_recorded_in_step_history(self):
        task = self.store.create("记录执行过程", ["执行一步"])
        updated = self.store.record_step_result(task["id"], 1, "已完成检查，等待主人确认")

        history = updated["steps"][0]["status_history"]
        self.assertEqual(history[-1]["type"], "execution_report")
        self.assertTrue(history[-1]["at"])
        self.assertEqual(updated["steps"][0]["status"], "pending")


    def test_block_reason_is_saved_in_history_and_cleared_when_unblocked(self):
        task = self.store.create("记录阻塞原因", ["等待外部条件"])
        blocked = self.store.update_step(
            task["id"], 1, "blocked", reason="等待主人提供所需文件"
        )
        step = blocked["steps"][0]
        self.assertEqual(step["block_reason"], "等待主人提供所需文件")
        self.assertEqual(step["status_history"][-1]["reason"], "等待主人提供所需文件")

        resumed = self.store.update_step(task["id"], 1, "in_progress")
        self.assertNotIn("block_reason", resumed["steps"][0])
        self.assertEqual(resumed["steps"][0]["status_history"][-1]["from"], "blocked")
        self.assertEqual(resumed["steps"][0]["status_history"][-1]["to"], "in_progress")

    def test_empty_status_change_reason_is_rejected(self):
        task = self.store.create("拒绝空原因", ["步骤"])
        with self.assertRaisesRegex(ValueError, "状态变更原因"):
            self.store.update_step(task["id"], 1, "blocked", reason="  ")



    def test_tool_events_are_persisted_without_arguments_or_result_content(self):
        task = self.store.create("记录工具执行", ["调用工具并核验"])
        self.store.update_step(task["id"], 1, "in_progress")
        attempt = self.store.start_step_attempt(task["id"], 1)
        events = [
            {"tool_name": "read_file", "status": "success", "result_length": 128},
            {"tool_name": "run_tests", "status": "failed", "result_length": 24, "error_type": "TimeoutError"},
        ]

        saved = self.store.finish_step_attempt(
            task["id"], 1, attempt["id"], "reported", "工具调用已记录",
            tool_events=events,
        )
        reopened = TaskStore(Path(self.temp.name)).get(task["id"])
        recorded = reopened["steps"][0]["execution_attempts"][-1]["tool_events"]

        self.assertEqual(recorded, events)
        self.assertNotIn("arguments", recorded[0])
        self.assertNotIn("result", recorded[0])
        self.assertEqual(saved["steps"][0]["status"], "in_progress")

    def test_tool_events_are_bounded_and_validated(self):
        task = self.store.create("限制工具事件", ["执行工具"])
        self.store.update_step(task["id"], 1, "in_progress")
        attempt = self.store.start_step_attempt(task["id"], 1)
        events = [
            {"tool_name": "calc", "status": "success", "result_length": index}
            for index in range(25)
        ]

        saved = self.store.finish_step_attempt(
            task["id"], 1, attempt["id"], "reported", "已完成调用",
            tool_events=events,
        )
        self.assertEqual(len(saved["steps"][0]["execution_attempts"][-1]["tool_events"]), 20)

        task2 = self.store.create("拒绝无效工具事件", ["执行工具"])
        self.store.update_step(task2["id"], 1, "in_progress")
        attempt2 = self.store.start_step_attempt(task2["id"], 1)
        with self.assertRaisesRegex(ValueError, "状态仅允许"):
            self.store.finish_step_attempt(
                task2["id"], 1, attempt2["id"], "reported", "调用结束",
                tool_events=[{"tool_name": "calc", "status": "completed", "result_length": 0}],
            )


    def test_tool_call_assessment_records_later_success_without_claiming_recovery(self):
        task = self.store.create("区分工具调用结果", ["调用多个工具"])
        self.store.update_step(task["id"], 1, "in_progress")
        attempt = self.store.start_step_attempt(task["id"], 1)
        saved = self.store.finish_step_attempt(
            task["id"], 1, attempt["id"], "reported", "模型已返回摘要",
            tool_events=[
                {"tool_name": "read_file", "status": "failed", "result_length": 20, "error_type": "OSError"},
                {"tool_name": "search", "status": "success", "result_length": 80},
            ],
        )
        assessment = saved["steps"][0]["execution_attempts"][-1]["tool_call_assessment"]
        self.assertEqual(assessment, {
            "call_count": 2,
            "successful_returns": 1,
            "failed_calls": 1,
            "later_success_after_failure": True,
        })
        self.assertEqual(saved["steps"][0]["status"], "in_progress")

    def test_tool_call_assessment_marks_no_tool_calls_explicitly(self):
        task = self.store.create("没有调用工具", ["只回答问题"])
        self.store.update_step(task["id"], 1, "in_progress")
        attempt = self.store.start_step_attempt(task["id"], 1)
        saved = self.store.finish_step_attempt(
            task["id"], 1, attempt["id"], "reported", "纯文本回答",
        )
        self.assertEqual(
            saved["steps"][0]["execution_attempts"][-1]["tool_call_assessment"],
            {
                "call_count": 0,
                "successful_returns": 0,
                "failed_calls": 0,
                "later_success_after_failure": False,
            },
        )


    def test_tool_result_evidence_is_persisted_with_allowlisted_fields(self):
        task = self.store.create("保存可核验结果", ["运行测试"])
        self.store.update_step(task["id"], 1, "in_progress")
        attempt = self.store.start_step_attempt(task["id"], 1)
        saved = self.store.finish_step_attempt(
            task["id"], 1, attempt["id"], "reported", "测试工具已返回",
            tool_events=[{
                "tool_name": "run_tests",
                "status": "success",
                "result_length": 300,
                "result_evidence": {
                    "kind": "test_report",
                    "result_status": "passed",
                    "target": "all",
                    "exit_code": 0,
                    "duration_seconds": 3.2,
                    "output_tail": "must not be persisted",
                    "secret": "must not be persisted",
                },
            }],
        )
        event = saved["steps"][0]["execution_attempts"][-1]["tool_events"][0]
        self.assertEqual(event["result_evidence"], {
            "kind": "test_report",
            "result_status": "passed",
            "target": "all",
            "exit_code": 0,
            "duration_seconds": 3.2,
        })
        self.assertNotIn("must not be persisted", str(event))
        self.assertNotIn("secret", str(event))

    def test_extreme_or_non_finite_test_duration_is_persisted_as_rejected_value(self):
        for duration in (10 ** 1000, float("inf"), float("-inf"), -1.0):
            with self.subTest(duration=str(duration)[:30]):
                task = self.store.create("处理异常耗时", ["记录测试报告"])
                self.store.update_step(task["id"], 1, "in_progress")
                attempt = self.store.start_step_attempt(task["id"], 1)
                updated = self.store.finish_step_attempt(
                    task["id"], 1, attempt["id"], "reported", "测试报告已记录",
                    tool_events=[{
                        "tool_name": "run_tests",
                        "status": "success",
                        "result_length": 10,
                        "result_evidence": {
                            "kind": "test_report",
                            "result_status": "passed",
                            "target": "all",
                            "exit_code": 0,
                            "duration_seconds": duration,
                        },
                    }],
                )
                saved = updated["steps"][0]["execution_attempts"][-1]
                self.assertEqual(
                    saved["tool_events"][0]["result_evidence"]["duration_seconds"],
                    86400.0,
                )

    def test_tool_result_evidence_rejects_invalid_digest(self):
        task = self.store.create("拒绝无效证据", ["检查文件"])
        self.store.update_step(task["id"], 1, "in_progress")
        attempt = self.store.start_step_attempt(task["id"], 1)
        with self.assertRaisesRegex(ValueError, "必须是 SHA-256"):
            self.store.finish_step_attempt(
                task["id"], 1, attempt["id"], "reported", "检查返回",
                tool_events=[{
                    "tool_name": "inspect_file",
                    "status": "success",
                    "result_length": 10,
                    "result_evidence": {"kind": "file_inspection", "sha256": "not-a-hash"},
                }],
            )


    def test_step_evidence_requirements_are_persisted_and_audited(self):
        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            task = store.create("逐项核验", ["修改文件并运行测试"])
            updated = store.set_step_requirements(
                task["id"], 1, ["file_write", "test_report"],
            )
            step = updated["steps"][0]
            self.assertEqual(step["required_evidence"], ["file_write", "test_report"])
            self.assertEqual(
                step["status_history"][-1]["type"],
                "verification_requirements_updated",
            )
            reopened = TaskStore(home).get(task["id"])
            self.assertEqual(
                reopened["steps"][0]["required_evidence"],
                ["file_write", "test_report"],
            )

    def test_step_evidence_requirements_cannot_change_during_or_after_execution(self):
        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            running_task = store.create("执行中不可改要求", ["正在执行"])
            store.update_step(running_task["id"], 1, "in_progress")
            store.start_step_attempt(running_task["id"], 1)
            with self.assertRaisesRegex(ValueError, "正在执行"):
                store.set_step_requirements(
                    running_task["id"], 1, ["test_report"],
                )

            completed_task = store.create("完成后不可改要求", ["已经完成"])
            store.confirm_step(completed_task["id"], 1, "主人确认的完成证据")
            with self.assertRaisesRegex(ValueError, "已完成步骤"):
                store.set_step_requirements(
                    completed_task["id"], 1, ["file_write"],
                )

    def test_step_evidence_requirements_reject_invalid_values(self):
        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            task = store.create("拒绝无效要求", ["执行步骤"])
            for requirements in (
                [], ["unknown"], ["test_report", "test_report"], "test_report",
                [{"unexpected": "object"}], [None], [1],
            ):
                with self.subTest(requirements=requirements):
                    with self.assertRaises(ValueError):
                        store.set_step_requirements(task["id"], 1, requirements)
            with self.assertRaises(ValueError):
                store.set_step_requirements(task["id"], 2, ["test_report"])


class TestTaskPriorityAndDependencies(unittest.TestCase):
    def test_priority_and_step_dependencies_are_persisted_with_legacy_defaults(self):
        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            task = store.create("依赖调度", ["先准备", "再执行", "最后复核"],
                                priority="high", step_dependencies={2: [1], 3: [1, 2]})
            self.assertEqual(task["priority"], "high")
            self.assertEqual([step["depends_on"] for step in task["steps"]], [[], [1], [1, 2]])
            reopened = TaskStore(home).get(task["id"])
            self.assertEqual(reopened["priority"], "high")
            self.assertEqual(reopened["steps"][1]["depends_on"], [1])
            legacy = store.create("旧格式兼容", ["单步"])
            self.assertEqual(legacy["priority"], "normal")
            self.assertEqual(legacy["steps"][0]["depends_on"], [])

    def test_priority_can_be_changed_and_invalid_priorities_are_rejected(self):
        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            task = store.create("调整优先级", ["执行"])
            updated = store.set_priority(task["id"], "urgent")
            self.assertEqual(updated["priority"], "urgent")
            self.assertEqual(updated["priority_history"][-1]["to"], "urgent")
            for value in ("", "critical", None, 1):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    store.set_priority(task["id"], value)

    def test_invalid_or_cyclic_step_dependencies_are_rejected(self):
        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            invalid = (
                {1: [1]}, {1: [1, 1]},
                {1: "2"}, {True: [2]}, {1: [True]},
                {1: [2], 2: [1]}, {1: [2], 2: [3], 3: [1]},
            )
            for dependencies in invalid:
                with self.subTest(dependencies=dependencies), self.assertRaises(ValueError):
                    store.create("无效依赖", ["一步", "二步", "三步"],
                                 step_dependencies=dependencies)
            with self.assertRaises(ValueError):
                store.create("无效优先级", ["执行"], priority="critical")


class TestTaskDependencyExecutionGate(unittest.TestCase):
    def test_step_cannot_start_or_be_confirmed_before_dependencies_complete(self):
        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            task = store.create("依赖执行门禁", ["准备输入", "执行分析"],
                                step_dependencies={2: [1]})
            with self.assertRaisesRegex(ValueError, "前置步骤"):
                store.update_step(task["id"], 2, "in_progress")
            with self.assertRaisesRegex(ValueError, "前置步骤"):
                store.confirm_step(task["id"], 2, "尝试提前确认")
            store.update_step(task["id"], 1, "in_progress")
            store.confirm_step(task["id"], 1, "主人核验准备步骤")
            store.update_step(task["id"], 2, "in_progress")
            attempt = store.start_step_attempt(task["id"], 2)
            self.assertEqual(attempt["status"], "running")

    def test_start_attempt_fails_closed_for_legacy_in_progress_step_with_missing_dependency(self):
        import json
        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            task = store.create("旧数据防护", ["先决条件", "后续步骤"],
                                step_dependencies={2: [1]})
            data = store._read()
            data[0]["steps"][1]["status"] = "in_progress"
            store._write(data)
            with self.assertRaisesRegex(ValueError, "前置步骤"):
                store.start_step_attempt(task["id"], 2)
            self.assertEqual(store.get(task["id"])["steps"][1].get("execution_attempts", []), [])



    def test_approved_batch_file_summaries_are_persisted_without_file_contents(self):
        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            task = store.create("持久化批次文件结果", ["执行多文件修复"])
            digest = "a" * 64
            saved = store.record_approved_repair_result(
                task["id"], 1,
                {
                    "approval_id": "approval-123",
                    "path": "batch (2 files)",
                    "verification_target": "all",
                    "status": "partial_write_failure",
                    "verification_status": "not_run",
                },
                files=[
                    {
                        "path": "src/one.py", "operation": "replace",
                        "write_status": "written", "previous_sha256": digest,
                        "proposed_sha256": "b" * 64, "content": "must not persist",
                    },
                    {
                        "path": "src/two.py", "operation": "unknown",
                        "write_status": "failed", "secret": "must not persist",
                    },
                ],
            )
            repair = saved["steps"][0]["owner_approved_repairs"][0]
            self.assertEqual(len(repair["files"]), 2)
            self.assertEqual(repair["files"][0]["path"], "src/one.py")
            self.assertEqual(repair["files"][0]["write_status"], "written")
            self.assertEqual(repair["files"][1]["write_status"], "failed")
            self.assertNotIn("content", str(repair))
            self.assertNotIn("secret", str(repair))
            reopened = TaskStore(home).get(task["id"])
            self.assertEqual(reopened["steps"][0]["owner_approved_repairs"][0]["files"], repair["files"])

    def test_approved_batch_file_summaries_reject_invalid_data(self):
        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            task = store.create("拒绝无效批次摘要", ["执行修复"])
            base = {
                "approval_id": "approval-invalid",
                "path": "batch (1 files)",
                "verification_target": "all",
                "status": "write_failed",
                "verification_status": "not_run",
            }
            for files in (
                "not-a-list",
                [{"path": "x.py", "operation": "delete", "write_status": "written"}],
                [{"path": "x.py", "operation": "create", "write_status": "unknown"}],
                [{"path": "x.py", "operation": "create", "write_status": "written", "proposed_sha256": "bad"}],
            ):
                with self.subTest(files=files), self.assertRaises(ValueError):
                    store.record_approved_repair_result(task["id"], 1, base, files=files)


    def test_resume_selects_a_later_step_when_earlier_step_has_forward_dependency(self):
        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            task = store.create(
                "支持前向依赖调度",
                ["需要后续步骤先准备", "准备前置条件"],
                step_dependencies={1: [2]},
            )
            resumed = store.resume(task["id"])
            self.assertEqual(resumed["next_step"]["index"], 2)
            self.assertEqual(resumed["waiting_on_dependencies"][0]["index"], 1)
            store.update_step(task["id"], 2, "in_progress")
            store.confirm_step(task["id"], 2, "前置条件已核验")
            resumed = store.resume(task["id"])
            self.assertEqual(resumed["next_step"]["index"], 1)
            self.assertEqual(resumed["waiting_on_dependencies"], [])

    def test_resume_reports_waiting_dependencies_without_hiding_runnable_prerequisite(self):
        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            task = store.create(
                "等待运行中的前置步骤",
                ["后续步骤", "前置步骤"],
                step_dependencies={1: [2]},
            )
            store.update_step(task["id"], 2, "in_progress")
            resumed = store.resume(task["id"])
            self.assertEqual(resumed["next_step"]["index"], 2)
            self.assertEqual(resumed["waiting_on_dependencies"][0]["index"], 1)
            self.assertEqual(resumed["waiting_on_dependencies"][0]["unfinished_dependencies"], [2])

    def test_repair_batch_review_summary_links_evidence_without_completing_task(self):
        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            task = store.create("关联批次核对证据", ["复核修复批次"])
            saved = store.record_repair_batch_review_summary(task["id"], 1, "batch-123", {
                "status": "all_files_accepted_current", "snapshot_sha256": "c" * 64,
                "files": [{"path": "src/one.py", "decision": "accept_current",
                           "snapshot_sha256": "a" * 64, "snapshot_current": True}],
            })
            step = saved["steps"][0]
            self.assertEqual(step["repair_batch_reviews"][0]["batch_id"], "batch-123")
            self.assertEqual(step["status"], "pending")
            self.assertNotIn("completion_evidence", step)
            reopened = TaskStore(home).get(task["id"])
            self.assertEqual(reopened["steps"][0]["repair_batch_reviews"], step["repair_batch_reviews"])

    def test_repair_batch_review_links_are_append_only_versioned(self):
        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            task = store.create("保留核对版本历史", ["复核批次"])
            summary = {
                "status": "all_files_accepted_current", "snapshot_sha256": "c" * 64,
                "files": [{"path": "src/a.py", "decision": "accept_current",
                           "snapshot_sha256": "a" * 64, "snapshot_current": True}],
            }
            first = store.record_repair_batch_review_summary(task["id"], 1, "batch-123", summary)
            second = store.record_repair_batch_review_summary(
                task["id"], 1, "batch-123", dict(summary, snapshot_sha256="d" * 64)
            )
            versions = second["steps"][0]["repair_batch_reviews"]
            self.assertEqual([item["record_version"] for item in versions], [1, 2])
            self.assertEqual([item["snapshot_sha256"] for item in versions], ["c" * 64, "d" * 64])
            self.assertEqual([item["change_reason"] for item in versions], [
                "initial_review", "snapshot_changed",
            ])
            self.assertEqual(versions[1]["supersedes_version"], 1)
            self.assertEqual(
                [item["record_version"] for item in TaskStore(home).get(task["id"])["steps"][0]["repair_batch_reviews"]],
                [1, 2],
            )
            self.assertEqual(first["steps"][0]["status"], "pending")
            self.assertEqual(second["steps"][0]["status"], "pending")


    def test_repair_batch_review_summary_rejects_stale_or_incomplete_evidence(self):
        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            task = store.create("拒绝不完整核对", ["复核"])
            invalid = [
                {"status": "review_required", "files": []},
                {"status": "all_files_accepted_current", "files": [{"path": "a.py", "decision": "investigate", "snapshot_sha256": "a" * 64, "snapshot_current": True}]},
                {"status": "all_files_accepted_current", "files": [{"path": "a.py", "decision": "accept_current", "snapshot_sha256": "bad", "snapshot_current": False}]},
            ]
            for summary in invalid:
                with self.subTest(summary=summary), self.assertRaises(ValueError):
                    store.record_repair_batch_review_summary(task["id"], 1, "batch-x", summary)



class TestTaskStoreMultiprocessSerialization(unittest.TestCase):
    def test_concurrent_process_creates_do_not_lose_tasks(self):
        with tempfile.TemporaryDirectory() as home:
            context = multiprocessing.get_context("spawn")
            worker_count = 6
            barrier = context.Barrier(worker_count)
            processes = [
                context.Process(
                    target=_create_task_in_process,
                    args=(home, barrier, index),
                )
                for index in range(worker_count)
            ]
            for process in processes:
                process.start()
            for process in processes:
                process.join(timeout=25)
            still_running = [process for process in processes if process.is_alive()]
            for process in still_running:
                process.terminate()
                process.join(timeout=5)
            self.assertEqual(still_running, [], "并发任务写入进程未能及时结束")
            self.assertEqual([process.exitcode for process in processes], [0] * worker_count)
            tasks = TaskStore(home).list_tasks(limit=20)
            self.assertEqual(len(tasks), worker_count)
            self.assertEqual(
                {task["goal"] for task in tasks},
                {f"并发任务 {index}" for index in range(worker_count)},
            )

    def test_nested_task_store_mutations_share_one_reentrant_transaction(self):
        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            task = store.create("嵌套事务", ["确认步骤"])
            result = store.confirm_step(task["id"], 1, "主人检查后确认")
            self.assertEqual(result["steps"][0]["status"], "completed")

if __name__ == "__main__":
    unittest.main()
