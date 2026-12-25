import unittest
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

from jarvis_v2 import desktop
from jarvis_v2.capability_registry import CapabilityRegistry
from jarvis_v2.tasks import TaskStore


class TestDesktopStartupMessage(unittest.TestCase):
    def test_configured_runtime_shows_model_and_memory_location(self):
        brain = Mock()
        brain.status.return_value = "已配置兼容模型：test-model"
        brain.is_configured = True
        memory = Mock()
        memory.path = "C:/Users/Owner/.jarvis-v2/memory.db"

        rendered = desktop.startup_message(brain, memory)

        self.assertIn("JARVIS V2", rendered)
        self.assertIn("test-model", rendered)
        self.assertIn("memory.db", rendered)
        self.assertNotIn("JARVIS_MODEL_API_KEY", rendered)

    def test_unconfigured_runtime_explains_windows_setup_without_auto_connecting(self):
        brain = Mock()
        brain.status.return_value = "本地演示模式"
        brain.is_configured = False
        memory = Mock()
        memory.path = "memory.db"

        rendered = desktop.startup_message(brain, memory)

        self.assertIn("本地演示模式", rendered)
        self.assertIn("PowerShell", rendered)
        self.assertIn("JARVIS_MODEL_BASE_URL", rendered)
        self.assertIn("JARVIS_MODEL_NAME", rendered)
        self.assertIn("JARVIS_MODEL_API_KEY", rendered)
        self.assertIn("不会自动选择供应商", rendered)


class TestDesktopRuntime(unittest.TestCase):
    def test_runtime_shares_persistent_memory_and_task_store_with_tools(self):
        with (
            patch.object(desktop, "Brain", return_value="brain") as brain,
            patch.object(desktop, "Memory", return_value="memory") as memory,
            patch.object(desktop, "TaskStore", return_value="tasks") as tasks,
            patch.object(desktop, "ToolRegistry", return_value="tools") as registry,
        ):
            result = desktop.create_runtime()

        self.assertEqual(result, ("brain", "memory", "tools"))
        brain.assert_called_once_with()
        memory.assert_called_once_with()
        tasks.assert_called_once_with()
        registry.assert_called_once_with(memory="memory", task_store="tasks")


class TestDesktopDashboardSnapshot(unittest.TestCase):
    def test_snapshot_uses_persistent_task_capability_and_memory_records(self):
        tasks = Mock()
        tasks.list_tasks.return_value = [{
            "goal": "完成 Windows HUD", "status": "in_progress",
            "steps": [
                {"status": "completed"},
                {"status": "blocked", "description": "接入 Windows HUD", "block_reason": "等待主人提供配置",
                 "last_result": "已完成只读接口检查\n后续等待配置"},
            ],
        }]
        capabilities = Mock()
        capabilities.list_capabilities.side_effect = [
            [{
                "capability_id": "memory-search", "name": "记忆检索",
                "status": "available", "verification_status": "passed",
                "verification": {
                    "target": "tests/test_memory.py::TestSearch",
                    "status": "failed",
                    "follow_up": {
                        "status": "investigation_required",
                        "next_action": "检查失败测试并确认根因。",
                        "investigation_task_id": "task-investigate-1",
                    },
                },
            }],
            [
                {"status": "available", "verification_status": "passed"},
                {"status": "planned", "verification_status": "not_verified"},
            ],
        ]
        memory = Mock()
        memory.fact_stats.return_value = {"total": 12, "history_total": 4}

        rendered = desktop.dashboard_snapshot(tasks, capabilities, memory)

        self.assertIn("完成 Windows HUD", rendered["tasks"])
        self.assertIn("STEPS 1/2", rendered["tasks"])
        self.assertIn("等待主人提供配置", rendered["tasks"])
        self.assertIn("NEXT: 接入 Windows HUD", rendered["tasks"])
        self.assertIn("REPORT: 已完成只读接口检查", rendered["tasks"])
        self.assertIn("REGISTERED 2", rendered["capabilities"])
        self.assertIn("记忆检索", rendered["capabilities"])
        self.assertIn("LAST CHECK: failed / tests/test_memory.py::TestSearch", rendered["capabilities"])
        self.assertIn("INVESTIGATION TASK: task-investigate-1", rendered["capabilities"])
        self.assertIn("NEXT ACTION: 检查失败测试并确认根因。", rendered["capabilities"])
        self.assertIn("LONG-TERM FACTS  12", rendered["memory"])
        self.assertIn("TASKS 1  /  STEPS 2", rendered["operations"])
        self.assertIn("ACTIVE 1", rendered["operations"])
        self.assertIn("OWNER REVIEW 0", rendered["operations"])
        tasks.list_tasks.assert_called_once_with(limit=100)
        memory.fact_stats.assert_called_once_with()

    def test_empty_stores_are_reported_without_invented_counts(self):
        tasks = Mock()
        tasks.list_tasks.return_value = []
        capabilities = Mock()
        capabilities.list_capabilities.side_effect = [[], []]
        memory = Mock()
        memory.fact_stats.return_value = {"total": 0, "history_total": 0}

        rendered = desktop.dashboard_snapshot(tasks, capabilities, memory)

        self.assertEqual(rendered["tasks"], "暂无持久化任务")
        self.assertIn("REGISTERED 0", rendered["capabilities"])
        self.assertIn("LONG-TERM FACTS  0", rendered["memory"])
        self.assertIn("OWNER REVIEW QUEUE  0", rendered["owner_queue"])
        self.assertIn("TASKS 0  /  STEPS 0", rendered["operations"])
        self.assertIn("暂无持久化事件", rendered["activity"])




    def test_snapshot_shows_live_owner_review_queue_counts(self):
        tasks = Mock()
        tasks.list_tasks.return_value = []
        capabilities = Mock()
        capabilities.list_capabilities.side_effect = [[], []]
        memory = Mock()
        memory.fact_stats.return_value = {"total": 2, "history_total": 1}
        tasks.list_tasks.return_value = [{
            "plan_proposals": [
                {"proposal_id": "p1", "status": "pending_review", "decision": "revise_plan"},
                {"proposal_id": "p2", "status": "advisory", "decision": "continue"},
                {"proposal_id": "p3", "status": "approved", "decision": "revise_plan"},
            ],
        }, {
            "plan_proposals": [
                {"proposal_id": "p4", "status": "pending_review", "decision": "revise_plan"},
                {"proposal_id": "p5", "status": "pending_review", "decision": "ask_owner"},
            ],
        }]
        memory.pending_fact_approvals.return_value = [{"approval_id": "memory-1"}]
        with patch.object(desktop, "list_pending_repair_approvals",
                          return_value=[{"approval_id": "repair-1"}, {"approval_id": "repair-2"}]):
            rendered = desktop.dashboard_snapshot(tasks, capabilities, memory)
        self.assertIn("OWNER REVIEW QUEUE  5", rendered["owner_queue"])
        self.assertIn("MEMORY 1", rendered["owner_queue"])
        self.assertIn("REPAIR 2", rendered["owner_queue"])
        self.assertIn("BRAIN PLAN 2", rendered["owner_queue"])


    def test_snapshot_exposes_running_attempts_reported_reviews_and_model_configuration(self):
        tasks = Mock()
        tasks.list_tasks.return_value = [{
            "id": "t1", "goal": "运行Windows测试", "status": "in_progress",
            "steps": [
                {"status": "in_progress", "execution_attempts": [
                    {"id": "a1", "status": "running"}]},
                {"status": "in_progress", "execution_attempts": [
                    {"id": "a2", "status": "reported"}]},
            ],
        }, {
            "id": "t2", "goal": "准备计划", "status": "blocked",
            "steps": [{"status": "blocked"}],
        }]
        capabilities = Mock()
        capabilities.list_capabilities.side_effect = [[], []]
        memory = Mock()
        memory.fact_stats.return_value = {"total": 0, "history_total": 0}
        memory.pending_fact_approvals.return_value = []
        brain = Mock()
        brain.is_configured = True
        brain.status.return_value = "remote model configured"
        with patch.object(desktop, "list_pending_repair_approvals", return_value=[]):
            rendered = desktop.dashboard_snapshot(tasks, capabilities, memory, brain)
        self.assertIn("TASKS 2  /  STEPS 3", rendered["operations"])
        self.assertIn("ACTIVE 1", rendered["operations"])
        self.assertIn("BLOCKED 1", rendered["operations"])
        self.assertIn("RUNNING ATTEMPTS 1", rendered["operations"])
        self.assertIn("OWNER REVIEW 1", rendered["operations"])
        self.assertIn("MODEL  CONFIGURED", rendered["model"])
        self.assertIn("CONFIGURATION ONLY", rendered["model"])



class TestDesktopGrowthAndToolTelemetry(unittest.TestCase):
    def test_tool_activity_uses_persisted_events_and_attempt_end_time(self):
        rendered = desktop.dashboard_tool_activity_snapshot([{
            "goal": "检查 Windows",
            "steps": [{"execution_attempts": [{
                "status": "reported", "ended_at": "2026-12-23T08:10:00Z",
                "tool_events": [
                    {"tool_name": "inspect_file", "status": "success"},
                    {"tool_name": "run_tests", "status": "failed"},
                ],
            }]}],
        }])
        self.assertIn("TOOL CALLS  2", rendered)
        self.assertIn("inspect_file / success", rendered)
        self.assertIn("run_tests / failed", rendered)
        self.assertIn("2026-12-23T08:10:00Z", rendered)
        self.assertIn("未记录独立调用时间", rendered)

    def test_tool_activity_shows_newest_attempts_not_task_input_order(self):
        tasks = [
            {"goal": "较新任务", "steps": [{"execution_attempts": [{
                "ended_at": "2026-12-23T10:00:00Z",
                "tool_events": [{"tool_name": "new_tool", "status": "success"}],
            }]}]},
            {"goal": "较旧任务", "steps": [{"execution_attempts": [{
                "ended_at": "2026-12-23T08:00:00Z",
                "tool_events": [{"tool_name": "old_tool", "status": "success"}],
            }]}]},
            {"goal": "最新任务", "steps": [{"execution_attempts": [{
                "ended_at": "2026-12-23T11:00:00Z",
                "tool_events": [{"tool_name": "latest_tool", "status": "success"}],
            }]}]},
        ]
        rendered = desktop.dashboard_tool_activity_snapshot(tasks)
        self.assertLess(rendered.index("latest_tool / success"), rendered.index("new_tool / success"))
        self.assertLess(rendered.index("new_tool / success"), rendered.index("old_tool / success"))
        self.assertLess(rendered.index("11:00:00Z"), rendered.index("10:00:00Z"))

    def test_tool_activity_places_unknown_timestamps_after_recorded_times(self):
        tasks = [
            {"goal": "无时间", "steps": [{"execution_attempts": [{
                "tool_events": [{"tool_name": "unknown_time", "status": "success"}],
            }]}]},
            {"goal": "有时间", "steps": [{"execution_attempts": [{
                "ended_at": "2026-12-23T09:00:00Z",
                "tool_events": [{"tool_name": "recorded_time", "status": "success"}],
            }]}]},
        ]
        rendered = desktop.dashboard_tool_activity_snapshot(tasks)
        self.assertLess(rendered.index("recorded_time / success"), rendered.index("unknown_time / success"))

    def test_tool_activity_handles_empty_and_malformed_events(self):
        self.assertIn("暂无持久化工具调用", desktop.dashboard_tool_activity_snapshot([]))
        rendered = desktop.dashboard_tool_activity_snapshot([{
            "steps": [{"execution_attempts": [{"tool_events": [None, "invalid"]}]}],
        }])
        self.assertIn("暂无持久化工具调用", rendered)

    def test_capability_growth_shows_only_recorded_verification_and_approval(self):
        rendered = desktop.capability_growth_snapshot([{
            "capability_id": "memory-search", "name": "记忆检索",
            "status": "available", "owner_approved_at": "2026-12-23T08:00:00Z",
            "verification_history": [{
                "version": "1.2", "status": "passed",
                "verified_at": "2026-12-23T07:59:00Z",
            }],
        }])
        self.assertIn("OWNER-ACTIVATED  1", rendered)
        self.assertIn("OWNER APPROVED  记忆检索", rendered)
        self.assertIn("VERIFY PASSED  记忆检索 v1.2", rendered)

    def test_capability_growth_connects_proposal_development_task_and_verification(self):
        rendered = desktop.capability_growth_snapshot(
            [{
                "capability_id": "browser", "name": "浏览器能力", "status": "planned",
                "proposal_id": "proposal-001",
                "proposal_history": ["proposal-old", "proposal-001"],
                "development_task_id": "task-browser",
                "development_task_history": ["task-browser-old", "task-browser"],
                "verification_history": [{
                    "version": "0.2", "status": "failed",
                    "verified_at": "2026-12-23T10:00:00Z",
                    "task_id": "task-browser", "step_index": 2,
                }],
            }],
            [{
                "id": "task-browser", "goal": "实现浏览器能力", "status": "in_progress",
                "steps": [{"status": "completed"}, {"status": "in_progress"}],
            }],
        )
        self.assertIn("PROPOSAL  浏览器能力  /  proposal-001", rendered)
        self.assertIn("PROPOSAL HISTORY  浏览器能力", rendered)
        self.assertIn("DEVELOPMENT TASK  浏览器能力  /  task-browser  /  in_progress  /  STEPS 1/2", rendered)
        self.assertIn("VERIFY FAILED  浏览器能力 v0.2  /  TASK task-browser STEP 2", rendered)
        self.assertNotIn("OWNER APPROVED  浏览器能力", rendered)

    def test_capability_growth_marks_unavailable_task_history_without_inference(self):
        rendered = desktop.capability_growth_snapshot([{
            "capability_id": "calendar", "name": "日历能力", "status": "planned",
            "development_task_id": "task-not-loaded",
        }], [])
        self.assertIn("not in recent task window", rendered)
        self.assertNotIn("OWNER APPROVED", rendered)

    def test_capability_growth_does_not_infer_missing_lifecycle_events(self):
        rendered = desktop.capability_growth_snapshot([{
            "capability_id": "planned", "name": "待开发", "status": "planned",
            "verification_history": [],
        }])
        self.assertIn("OWNER-ACTIVATED  0", rendered)
        self.assertIn("尚无已记录的验收或主人激活事件", rendered)



class TestDesktopTaskLifecycleSnapshot(unittest.TestCase):
    def test_lifecycle_snapshot_aggregates_tasks_steps_attempts_and_evidence(self):
        task_store = Mock()
        task_store.list_tasks.return_value = [
            {"id": "task-1", "goal": "Windows HUD", "status": "in_progress", "steps": [
                {"index": 1, "description": "检查架构", "status": "completed",
                 "completion_evidence": "主人核验完成"},
                {"index": 2, "description": "运行测试", "status": "blocked",
                 "block_reason": "等待修复CI", "browser_evidence": [
                     {"id": "browser-1", "recorded_at": "2026-12-23T09:00:00Z", "evidence": "页面复查成功"}
                 ], "execution_attempts": [
                     {"id": "attempt-1", "status": "failed", "summary": "测试断言失败",
                      "tool_events": [{"tool_name": "run_tests", "status": "failed"}]}
                 ]},
            ]},
            {"id": "task-2", "goal": "记忆中心", "status": "pending", "steps": [
                {"index": 1, "description": "增加检索", "status": "pending"},
            ]},
        ]
        rendered = desktop.task_lifecycle_snapshot(task_store)
        self.assertIn("TASKS  2", rendered)
        self.assertIn("IN_PROGRESS 1", rendered)
        self.assertIn("BLOCKED 1", rendered)
        self.assertIn("ATTEMPT attempt-1  FAILED", rendered)
        self.assertIn("TOOL run_tests / failed", rendered)
        self.assertIn("等待修复CI", rendered)
        self.assertIn("BROWSER REVIEWS 1", rendered)
        self.assertIn("2026-12-23T09:00:00Z", rendered)
        self.assertIn("NEXT STEP: 运行测试", rendered)
        self.assertIn("最终完成仍需主人确认", rendered)
        task_store.list_tasks.assert_called_once_with(limit=10)

    def test_lifecycle_snapshot_handles_empty_store_and_rejects_bad_limit(self):
        task_store = Mock()
        task_store.list_tasks.return_value = []
        self.assertEqual(desktop.task_lifecycle_snapshot(task_store), "暂无持久化任务。")
        with self.assertRaises(ValueError):
            desktop.task_lifecycle_snapshot(task_store, limit=0)



class TestBrainPlanProposalOwnerItems(unittest.TestCase):
    def test_owner_view_includes_pending_revisions_and_advisory_decisions(self):
        tasks = [
            {"id": "task-1", "goal": "真实任务", "plan_proposals": [
                {"proposal_id": "revise-1", "status": "pending_review", "decision": "revise_plan"},
                {"proposal_id": "advice-1", "status": "advisory", "decision": "gather_evidence"},
                {"proposal_id": "advice-2", "status": "advisory", "decision": "complete"},
                {"proposal_id": "old-1", "status": "rejected", "decision": "revise_plan"},
            ]},
            {"id": "task-2", "goal": "其他任务", "plan_proposals": [
                {"proposal_id": "advice-3", "status": "advisory", "decision": "ask_owner"},
                {"proposal_id": "answered-1", "status": "owner_responded", "decision": "ask_owner",
                 "owner_response": {"question": "范围？", "response": "只调查本地文件。"}},
            ]},
        ]
        items = desktop.brain_plan_proposal_owner_items(tasks)
        self.assertEqual(
            [item["proposal"]["proposal_id"] for item in items],
            ["revise-1", "advice-1", "advice-2", "advice-3", "answered-1"],
        )

    def test_advisory_snapshot_clearly_disclaims_approval_and_completion(self):
        rendered = desktop.task_plan_proposal_snapshot(
            {"id": "task-1", "goal": "核对工作结果"},
            {"proposal_id": "advice-1", "status": "advisory",
             "decision": "complete", "rationale": "证据看起来已经足够完整，可以准备主人复核。",
             "proposed_steps": [], "questions": []},
        )
        self.assertIn("BRAIN ADVISORY / INFORMATION ONLY", rendered)
        self.assertIn("不是主人批准", rendered)
        self.assertIn("仍须检查任务证据并由主人确认", rendered)


class TestGlobalReadyQueueCandidateSnapshot(unittest.TestCase):
    def test_candidate_snapshot_shows_dependencies_and_owner_execution_boundary(self):
        rendered = desktop.global_ready_queue_candidate_snapshot({
            "goal": "继续开发", "task_id": "task-7", "task_priority": "high",
            "task_status": "in_progress", "step_index": 4, "step_status": "pending",
            "step_description": "验证新增步骤", "depends_on": [2, 3],
            "latest_attempt_status": None, "retry_authorized": False,
            "last_started_at": "2026-12-24T10:00:00Z",
        })
        self.assertIn("TASK ID  task-7", rendered)
        self.assertIn("STEP  4 / PENDING", rendered)
        self.assertIn("DEPENDS ON  2, 3", rendered)
        self.assertIn("revalidated before execution", rendered)
        self.assertIn("limited to one step", rendered)

    def test_candidate_snapshot_rejects_malformed_item(self):
        with self.assertRaises(ValueError):
            desktop.global_ready_queue_candidate_snapshot(None)


class TestDesktopTaskSchedulerSnapshot(unittest.TestCase):
    def test_scheduler_distinguishes_owner_review_blocked_and_runnable_tasks(self):
        task_store = Mock()
        task_store.list_tasks.return_value = [
            {"id": "running", "goal": "检查遗留尝试", "status": "in_progress", "steps": [
                {"index": 1, "description": "核对执行", "status": "in_progress",
                 "execution_attempts": [{"id": "a1", "status": "running"}]},
            ]},
            {"id": "blocked", "goal": "等待输入", "status": "blocked", "steps": [
                {"index": 1, "description": "补充配置", "status": "blocked",
                 "block_reason": "等待主人提供文件"},
            ]},
            {"id": "ready", "goal": "继续开发", "status": "in_progress", "steps": [
                {"index": 1, "description": "执行单测", "status": "in_progress"},
            ]},
            {"id": "pending", "goal": "新任务", "status": "pending", "steps": [
                {"index": 1, "description": "开始分析", "status": "pending"},
            ]},
        ]
        rendered = desktop.task_scheduler_snapshot(task_store)
        self.assertIn("禁止自动重跑", rendered)
        self.assertIn("等待主人提供文件", rendered)
        self.assertIn("/task-work", rendered)
        self.assertIn("PLAN REVIEW", rendered)
        self.assertIn("不自动执行工具", rendered)
        task_store.list_tasks.assert_called_once_with(limit=20)

    def test_scheduler_requires_owner_review_after_reported_attempt(self):
        task_store = Mock()
        task_store.list_tasks.return_value = [
            {"id": "reported", "goal": "审阅报告", "status": "in_progress", "steps": [
                {"index": 1, "description": "核验交付", "status": "in_progress",
                 "execution_attempts": [{"id": "a1", "status": "reported",
                                         "summary": "已报告", "tool_events": []}]},
            ]},
        ]
        rendered = desktop.task_scheduler_snapshot(task_store)
        self.assertIn("已有执行报告但证据尚不完整", rendered)
        self.assertIn("不要自动重跑", rendered)
        self.assertIn("不等于目标完成", rendered)

    def test_scheduler_requires_external_state_review_before_interrupted_retry(self):
        task_store = Mock()
        task_store.list_tasks.return_value = [{
            "id": "interrupted", "goal": "恢复中断任务", "status": "in_progress",
            "steps": [{
                "index": 2, "description": "执行外部操作", "status": "in_progress",
                "execution_attempts": [{
                    "id": "attempt-9", "status": "interrupted",
                    "summary": "进程退出",
                }],
            }],
        }]
        rendered = desktop.task_scheduler_snapshot(task_store)
        self.assertIn("task-attempt-retry-authorize", rendered)
        self.assertIn("核对文件、网页和网络请求", rendered)
        self.assertIn("禁止直接重跑", rendered)
        self.assertNotIn("重置为 pending", rendered)

    def test_scheduler_handles_empty_store_and_invalid_limit(self):
        task_store = Mock()
        task_store.list_tasks.return_value = []
        self.assertIn("暂无持久化任务", desktop.task_scheduler_snapshot(task_store))
        with self.assertRaises(ValueError):
            desktop.task_scheduler_snapshot(task_store, limit=0)



class TestDesktopDetailSnapshots(unittest.TestCase):
    def test_task_detail_shows_attempts_evidence_and_owner_confirmation(self):
        task = {"id": "task-1", "goal": "HUD操作中枢", "status": "in_progress", "steps": [{
            "index": 1, "description": "实现详情", "status": "in_progress",
            "execution_attempts": [{"id": "attempt-1", "status": "reported", "summary": "检查完成",
                "tool_events": [{"tool_name": "run_tests", "status": "success"}]}],
            "completion_evidence": "主人核验通过",
        }]}
        rendered = desktop.task_detail_snapshot(task)
        self.assertIn("HUD操作中枢", rendered)
        self.assertIn("attempt-1", rendered)
        self.assertIn("run_tests", rendered)
        self.assertIn("主人核验通过", rendered)
        self.assertIn("goal_completed=False", rendered)

    def test_capability_detail_shows_acceptance_and_history(self):
        item = {"capability_id": "memory-search", "name": "记忆检索", "version": "0.2",
            "status": "planned", "verification_status": "failed", "proposal_id": "proposal-1",
            "development_task_id": "task-9", "acceptance_checks": ["检索结果可解释"],
            "verification_history": [{"status": "failed", "version": "0.2", "target": "tests",
                "exit_code": 1, "duration_seconds": 12, "summary": "断言失败"}]}
        rendered = desktop.capability_detail_snapshot(item)
        self.assertIn("记忆检索", rendered)
        self.assertIn("检索结果可解释", rendered)
        self.assertIn("proposal-1", rendered)
        self.assertIn("断言失败", rendered)

    def test_capability_detail_shows_proposal_history_and_owner_approval(self):
        rendered = desktop.capability_detail_snapshot({
            "capability_id": "browser", "name": "浏览器能力", "version": "0.3",
            "status": "available", "verification_status": "passed",
            "proposal_id": "proposal-new",
            "proposal_history": ["proposal-old", "proposal-new"],
            "owner_approved_at": "2026-12-23T10:00:00Z",
            "development_task_history": ["task-old", "task-current"],
            "verification_history": [],
        })
        self.assertIn("PROPOSAL HISTORY", rendered)
        self.assertIn("proposal-old", rendered)
        self.assertIn("proposal-new", rendered)
        self.assertIn("OWNER APPROVED AT  2026-12-23T10:00:00Z", rendered)
        self.assertIn("DEVELOPMENT TASK HISTORY: task-old", rendered)


class TestDesktopMemoryDetailSnapshot(unittest.TestCase):
    def test_memory_detail_shows_facts_versions_and_owner_review_queue(self):
        class MemoryFixture:
            def fact_stats(self):
                return {"total": 1, "history_total": 1, "goal": 1, "preference": 0,
                        "experience": 0, "person": 0, "other": 0}
            def list_facts(self, limit=30):
                return [{"key": "project_goal", "content": "Windows优先开发",
                         "category": "goal", "updated_at": "2026-12-22",
                         "review_status": "verified_current", "reviewed_at": "2026-12-21"}]
            def fact_history(self, key, limit=3):
                return [{"content": "先做跨平台原型", "category": "goal",
                         "archived_at": "2026-12-20"}]
            def fact_lifecycle_history(self, key, limit=3):
                return []
            def pending_fact_approvals(self):
                return [{"approval_id": "approval-1", "key": "project_goal",
                         "content": "Windows优先", "category": "goal"}]
            def fact_approval_history(self, limit=10):
                return [{"outcome": "updated", "key": "other_fact",
                         "reviewed_at": "2026-12-19"}]

        rendered = desktop.memory_detail_snapshot(MemoryFixture())
        self.assertIn("Windows优先开发", rendered)
        self.assertIn("先做跨平台原型", rendered)
        self.assertIn("verified_current", rendered)
        self.assertIn("approval-1", rendered)
        self.assertIn("RECENT OWNER APPROVAL OUTCOMES", rendered)


class TestDesktopOwnerApprovalSnapshot(unittest.TestCase):
    def test_owner_approval_snapshot_shows_proposal_and_expected_value(self):
        rendered = desktop.owner_approval_snapshot([{
            "approval_id": "approval-42", "operation": "update", "key": "project_goal",
            "category": "goal", "content": "Finish Windows brain",
            "expected_content": "Start mobile", "created_at": "2026-12-22",
        }])
        self.assertIn("approval-42", rendered)
        self.assertIn("project_goal", rendered)
        self.assertIn("Finish Windows brain", rendered)
        self.assertIn("Start mobile", rendered)


class TestDesktopRepairApprovalSnapshot(unittest.TestCase):
    def test_repair_snapshot_shows_diff_and_keeps_terminal_approval_boundary(self):
        rendered = desktop.repair_approval_snapshot([{
            "approval_id": "repair-1", "path": "src/app.py", "status": "awaiting_owner_approval",
            "test_target": "all", "approval_command": "/approve-repair repair-1",
            "diff": "-old\n+new",
        }])
        self.assertIn("repair-1", rendered)
        self.assertIn("-old", rendered)
        self.assertIn("/approve-repair repair-1", rendered)
        self.assertIn("不会直接执行修复", rendered)

    def test_owner_approval_history_combines_memory_and_repair_decisions(self):
        memory = Mock()
        memory.fact_approval_history.return_value = [{
            "reviewed_at": "2026-12-22", "outcome": "updated",
            "key": "project_goal", "approval_id": "memory-1",
        }]
        rendered = desktop.owner_approval_history_snapshot(memory, [{
            "event": "owner_repair_approval_decision", "timestamp": "2026-12-22",
            "decision": "rejected", "path": "src/app.py", "approval_id": "repair-1",
        }])
        self.assertIn("memory-1", rendered)
        self.assertIn("repair-1", rendered)
        self.assertIn("rejected", rendered)



class TestDesktopPriorityAwareScheduler(unittest.TestCase):
    def test_scheduler_displays_priority_and_waits_for_unfinished_dependencies(self):
        task_store = Mock()
        task_store.list_tasks.return_value = [{
            "id": "priority-task", "goal": "按依赖推进", "status": "in_progress",
            "priority": "urgent", "steps": [
                {"index": 1, "description": "准备资料", "status": "completed"},
                {"index": 2, "description": "执行分析", "status": "in_progress", "depends_on": [3]},
                {"index": 3, "description": "补充输入", "status": "pending"},
            ],
        }]
        rendered = desktop.task_scheduler_snapshot(task_store)
        self.assertIn("PRIORITY  URGENT", rendered)
        self.assertIn("DECISION  WAITING", rendered)
        self.assertIn("依赖步骤 3", rendered)
        self.assertIn("urgent > high > normal > low", rendered)

    def test_scheduler_uses_real_line_breaks_for_hud_rendering(self):
        task_store = Mock()
        task_store.list_tasks.return_value = [{
            "id": "line-breaks", "goal": "HUD 换行", "status": "in_progress",
            "steps": [{"index": 1, "description": "执行", "status": "in_progress"}],
        }]
        rendered = desktop.task_scheduler_snapshot(task_store)
        self.assertIn("\nMODE  READ-ONLY", rendered)

    def test_scheduler_preserves_normal_priority_for_legacy_tasks(self):
        task_store = Mock()
        task_store.list_tasks.return_value = [{
            "id": "legacy", "goal": "旧任务", "status": "in_progress",
            "steps": [{"index": 1, "description": "执行", "status": "in_progress"}],
        }]
        rendered = desktop.task_scheduler_snapshot(task_store)
        self.assertIn("PRIORITY  NORMAL", rendered)
        self.assertIn("READY TO RUN", rendered)


class TestDesktopGlobalTaskRecommendation(unittest.TestCase):
    def test_global_recommendation_prefers_actionable_work_over_higher_priority_waiting_task(self):
        task_store = Mock()
        task_store.list_tasks.return_value = [
            {
                "id": "urgent-wait", "goal": "等待前置条件", "status": "in_progress",
                "priority": "urgent", "created_at": "2026-12-22T10:00:00+00:00",
                "steps": [
                    {"index": 1, "description": "等待输入", "status": "pending"},
                    {"index": 2, "description": "执行", "status": "in_progress", "depends_on": [1]},
                ],
            },
            {
                "id": "normal-ready", "goal": "可立即推进", "status": "in_progress",
                "priority": "normal", "created_at": "2026-12-22T11:00:00+00:00",
                "steps": [{"index": 1, "description": "继续分析", "status": "in_progress"}],
            },
        ]
        rendered = desktop.task_scheduler_snapshot(task_store)
        recommendation = rendered.split("GLOBAL RECOMMENDATION", 1)[1]
        self.assertIn("可立即推进", recommendation)
        self.assertIn("READY TO RUN", recommendation)

    def test_global_recommendation_surfaces_owner_review_before_new_execution(self):
        task_store = Mock()
        task_store.list_tasks.return_value = [
            {
                "id": "ready", "goal": "可执行任务", "priority": "urgent",
                "created_at": "2026-12-22T10:00:00+00:00",
                "steps": [{"index": 1, "description": "执行", "status": "in_progress"}],
            },
            {
                "id": "review", "goal": "等待主人审阅", "priority": "normal",
                "created_at": "2026-12-22T09:00:00+00:00",
                "steps": [{
                    "index": 1, "description": "检查结果", "status": "in_progress",
                    "execution_attempts": [{"status": "running", "id": "attempt-1"}],
                }],
            },
        ]
        rendered = desktop.task_scheduler_snapshot(task_store)
        recommendation = rendered.split("GLOBAL RECOMMENDATION", 1)[1]
        self.assertIn("等待主人审阅", recommendation)
        self.assertIn("OWNER ACTION", recommendation)

    def test_scheduler_reports_missing_dependency_as_waiting(self):
        task_store = Mock()
        task_store.list_tasks.return_value = [{
            "id": "malformed", "goal": "数据不完整", "priority": "normal",
            "steps": [{"index": 1, "description": "执行", "status": "in_progress", "depends_on": [9]}],
        }]
        rendered = desktop.task_scheduler_snapshot(task_store)
        self.assertIn("依赖步骤 9", rendered)
        self.assertIn("WAITING", rendered)


class TestDesktopStructuredTaskRecommendations(unittest.TestCase):
    def test_recommendations_link_decision_to_task_step_and_suggested_action(self):
        task_store = Mock()
        task_store.list_tasks.return_value = [
            {"id": "task-ready", "goal": "继续Windows开发", "status": "in_progress",
             "priority": "high", "steps": [{"index": 1, "description": "实现推荐详情", "status": "in_progress"}]},
            {"id": "task-blocked", "goal": "等待输入", "status": "blocked", "priority": "urgent",
             "steps": [{"index": 1, "description": "读取配置", "status": "blocked", "block_reason": "等待主人提供文件"}]},
        ]
        result = desktop.task_scheduler_recommendations(task_store)
        self.assertEqual(result[0]["task_id"], "task-ready")  # actionable work outranks waiting
        self.assertEqual(result[0]["decision"], "READY TO RUN")
        self.assertEqual(result[0]["step_index"], 1)
        self.assertEqual(result[0]["suggested_action"], "/task-work task-ready")
        blocked = next(item for item in result if item["task_id"] == "task-blocked")
        self.assertEqual(blocked["decision"], "WAITING")
        self.assertIn("等待主人提供文件", blocked["reason"])

    def test_recommendations_keep_owner_review_ahead_of_execution(self):
        task_store = Mock()
        task_store.list_tasks.return_value = [
            {"id": "ready", "goal": "可以执行", "status": "in_progress", "priority": "urgent",
             "steps": [{"index": 1, "description": "继续", "status": "in_progress"}]},
            {"id": "review", "goal": "核对遗留操作", "status": "in_progress", "priority": "normal",
             "steps": [{"index": 1, "description": "检查副作用", "status": "in_progress",
                        "execution_attempts": [{"id": "attempt-7", "status": "running"}]}]},
        ]
        result = desktop.task_scheduler_recommendations(task_store)
        self.assertEqual(result[0]["task_id"], "review")
        self.assertEqual(result[0]["decision"], "OWNER ACTION")
        self.assertIn("禁止自动重跑", result[0]["reason"])
        self.assertIn("attempt-interrupt", result[0]["suggested_action"])

    def test_recommendations_expose_dependency_and_attempt_metadata(self):
        task_store = Mock()
        task_store.list_tasks.return_value = [{
            "id": "dependent", "goal": "等待前置步骤", "status": "in_progress",
            "priority": "normal", "steps": [
                {"index": 2, "description": "执行主步骤", "status": "in_progress",
                 "depends_on": [1]},
            ],
        }]
        result = desktop.task_scheduler_recommendations(task_store)
        item = result[0]
        self.assertEqual(item["task_status"], "in_progress")
        self.assertEqual(item["step_status"], "in_progress")
        self.assertEqual(item["depends_on"], [1])
        self.assertEqual(item["unfinished_dependencies"], [1])
        self.assertIsNone(item["latest_attempt_status"])

    def test_recommendations_include_blocked_dependency_indices(self):
        task_store = Mock()
        task_store.list_tasks.return_value = [{
            "id": "dependency", "goal": "前置未完成", "status": "in_progress",
            "steps": [
                {"index": 2, "description": "后续", "status": "in_progress", "depends_on": [9]},
            ],
        }]
        item = desktop.task_scheduler_recommendations(task_store)[0]
        self.assertEqual(item["decision"], "WAITING")
        self.assertEqual(item["depends_on"], [9])
        self.assertEqual(item["unfinished_dependencies"], [9])

    def test_recommendations_validate_limit_and_keep_completed_tasks_visible(self):
        task_store = Mock()
        task_store.list_tasks.return_value = [{"id": "done", "goal": "已完成", "status": "completed",
            "steps": [{"index": 1, "description": "结束", "status": "completed"}]}]
        result = desktop.task_scheduler_recommendations(task_store)
        self.assertEqual(result[0]["decision"], "DONE")
        with self.assertRaises(ValueError):
            desktop.task_scheduler_recommendations(task_store, limit=0)


class TestDesktopExecutionTimeline(unittest.TestCase):
    def test_timeline_uses_task_store_schema_and_does_not_invent_tool_times(self):
        task = {
            "id": "timeline-1", "goal": "检查执行过程", "status": "in_progress",
            "priority_history": [{"from": "normal", "to": "high", "at": "2026-12-22T09:59:00Z"}],
            "steps": [{
                "index": 1, "description": "读取并核验",
                "status_history": [
                    {"type": "status", "from": "pending", "to": "in_progress",
                     "at": "2026-12-22T10:00:00Z"},
                    {"type": "attempt_started", "attempt_id": "attempt-1",
                     "at": "2026-12-22T10:01:00Z"},
                    {"type": "execution_report", "at": "2026-12-22T10:04:00Z"},
                    {"type": "status", "from": "in_progress", "to": "blocked",
                     "at": "2026-12-22T10:05:00Z", "reason": "等待主人提供输入"},
                ],
                "last_result": "读取完成，等待主人核验",
                "result_updated_at": "2026-12-22T10:04:00Z",
                "execution_attempts": [{
                    "id": "attempt-1", "status": "reported",
                    "started_at": "2026-12-22T10:01:00Z",
                    "ended_at": "2026-12-22T10:03:00Z",
                    "input_summary": "只读检查目标文件",
                    "summary": "执行已报告，等待主人核验",
                    "tool_call_assessment": {
                        "call_count": 1, "successful_returns": 1,
                        "failed_calls": 0, "later_success_after_failure": False,
                    },
                    "tool_events": [{
                        "tool_name": "inspect_file", "status": "success",
                        "result_length": 42,
                        "result_evidence": {
                            "kind": "file_inspection", "path": "src/jarvis.py",
                            "sha256": "b" * 64,
                        },
                    }],
                }],
            }],
        }
        rendered = desktop.task_execution_timeline_snapshot(task)
        self.assertIn("normal -> high", rendered)
        self.assertIn("pending -> in_progress", rendered)
        self.assertIn("in_progress -> blocked", rendered)
        self.assertIn("等待主人提供输入", rendered)
        self.assertIn("读取完成，等待主人核验", rendered)
        self.assertIn("INPUT SUMMARY", rendered)
        self.assertIn("只读检查目标文件", rendered)
        self.assertIn("OUTPUT SUMMARY", rendered)
        self.assertIn("inspect_file", rendered)
        self.assertIn("TOOL CALL ASSESSMENT", rendered)
        self.assertIn("SUCCESS 1", rendered)
        self.assertIn("EVIDENCE file_inspection", rendered)
        self.assertIn("path=src/jarvis.py", rendered)
        self.assertIn("EVIDENCE REVIEW", rendered)
        self.assertIn("EVIDENCE ISSUE", rendered)
        self.assertIn("工具级时间未单独记录", rendered)
        self.assertNotIn("10:02:00", rendered)
        self.assertIn("READ-ONLY", rendered)
        self.assertIn("不执行工具", rendered)
        self.assertLess(rendered.index("10:00:00"), rendered.index("10:01:00"))
        self.assertLess(rendered.index("10:01:00"), rendered.index("10:03:00"))
        self.assertLess(rendered.index("10:03:00"), rendered.index("10:05:00"))

    def test_timeline_exposes_owner_decisions_repair_audit_and_plan_revision(self):
        rendered = desktop.task_execution_timeline_snapshot({
            "id": "lifecycle-1", "goal": "统一生命周期", "status": "in_progress",
            "plan_revision_history": [{
                "revision_id": "rev-old", "at": "2026-12-23T07:00:00Z",
                "goal": "旧目标", "priority": "low",
                "steps": [{"index": 1, "description": "旧步骤", "status": "pending", "depends_on": []}],
            }],
            "steps": [{
                "index": 1, "description": "主人核验与修复", "status": "completed",
                "status_history": [{
                    "type": "status", "from": "in_progress", "to": "completed",
                    "at": "2026-12-23T08:00:00Z", "evidence": "主人已核对最终输出",
                }],
                "owner_approved_repairs": [{
                    "approval_id": "repair-9", "recorded_at": "2026-12-23T07:30:00Z",
                    "status": "applied", "verification_status": "verified",
                    "path": "src/jarvis.py", "verification_target": "修复回归测试",
                    "exit_code": 0, "duration_seconds": 12.5, "proposed_sha256": "a" * 64,
                }],
            }],
        })
        self.assertIn("PLAN REVISION ARCHIVED  rev-old", rendered)
        self.assertIn("PRIOR GOAL=旧目标", rendered)
        self.assertIn("PLAN REVISION STEP 1", rendered)
        self.assertIn("OWNER DECISION: COMPLETION CONFIRMED", rendered)
        self.assertIn("主人已核对最终输出", rendered)
        self.assertIn("OWNER-APPROVED REPAIR RESULT  repair-9", rendered)
        self.assertIn("TARGET=修复回归测试", rendered)
        self.assertIn("EXIT=0", rendered)
        self.assertIn("DURATION=12.5s", rendered)
        self.assertIn("SHA256=" + "a" * 64, rendered)

    def test_timeline_handles_tasks_without_recorded_events(self):
        rendered = desktop.task_execution_timeline_snapshot({"id": "empty", "steps": []})
        self.assertIn("暂无可用的状态历史或执行事件", rendered)




class TestDesktopTimelineFilters(unittest.TestCase):
    def setUp(self):
        self.snapshot = (
            "JARVIS / EXECUTION TIMELINE\n"
            "TASK  检查任务\n"
            "ID  timeline-filter / IN_PROGRESS\n"
            "MODE  READ-ONLY / OWNER-DIRECTED\n\n"
            "2026-12-23T08:00:00Z  |  STEP 1  STATUS  pending -> in_progress\n"
            "2026-12-23T08:01:00Z  |  STEP 1  ATTEMPT STARTED  a-1\n"
            "2026-12-23T08:02:00Z  |  STEP 1  TOOL inspect_file / success\n"
            "2026-12-23T08:03:00Z  |  STEP 1  EVIDENCE REVIEW  evidence_verified\n"
            "2026-12-23T08:04:00Z  |  STEP 1  OWNER DECISION: COMPLETION CONFIRMED\n"
            "2026-12-23T08:05:00Z  |  PLAN REVISION ARCHIVED  rev-1\n\n"
            "说明：工具调用仅保存摘要，不含独立调用时间；时间线不会伪造时间戳。\n"
            "该视图只展示已持久化事件；不执行工具、不重试任务，也不代表目标已完成。"
        )

    def test_filter_selects_owner_events_and_preserves_timeline_header(self):
        rendered = desktop.filter_task_timeline_snapshot(self.snapshot, "owner")
        self.assertIn("JARVIS / EXECUTION TIMELINE", rendered)
        self.assertIn("OWNER DECISION: COMPLETION CONFIRMED", rendered)
        self.assertNotIn("ATTEMPT STARTED", rendered)

    def test_filter_searches_timestamp_or_event_text_and_category(self):
        rendered = desktop.filter_task_timeline_snapshot(
            self.snapshot, "all", "08:02:00",
        )
        self.assertIn("TOOL inspect_file", rendered)
        self.assertNotIn("EVIDENCE REVIEW", rendered)
        filtered = desktop.filter_task_timeline_snapshot(
            self.snapshot, "attempts", "a-1",
        )
        self.assertIn("ATTEMPT STARTED  a-1", filtered)

    def test_filter_handles_no_matches_and_rejects_invalid_filters(self):
        rendered = desktop.filter_task_timeline_snapshot(self.snapshot, "plans", "missing")
        self.assertIn("没有符合当前事件类型和搜索条件的记录", rendered)
        with self.assertRaises(ValueError):
            desktop.filter_task_timeline_snapshot(self.snapshot, "unknown")
        with self.assertRaises(ValueError):
            desktop.filter_task_timeline_snapshot(self.snapshot, "all", 42)


class TestDesktopTaskCommandCenterMetrics(unittest.TestCase):
    def test_metrics_unify_task_attempt_and_evidence_review_counts(self):
        tasks = [
            {"status": "pending", "steps": [
                {"status": "in_progress", "execution_attempts": [
                    {"status": "running", "summary": "still active"},
                ]},
                {"status": "in_progress", "execution_attempts": [
                    {"status": "failed", "summary": "needs owner review"},
                ]},
            ]},
            {"status": "completed", "steps": [
                {"status": "completed", "execution_attempts": []},
            ]},
        ]
        metrics = desktop.task_command_center_metrics(tasks)
        self.assertEqual(metrics["tasks"], 2)
        self.assertEqual(metrics["pending"], 1)
        self.assertEqual(metrics["completed"], 1)
        self.assertEqual(metrics["steps"], 3)
        self.assertEqual(metrics["running_attempts"], 1)
        self.assertEqual(metrics["owner_review"], 2)
        self.assertEqual(metrics["evidence_ready"], 0)

    def test_metrics_handle_empty_task_list(self):
        self.assertEqual(desktop.task_command_center_metrics([]), {
            "tasks": 0, "pending": 0, "in_progress": 0, "blocked": 0,
            "completed": 0, "steps": 0, "running_attempts": 0,
            "owner_review": 0, "evidence_ready": 0,
        })


class TestDesktopTaskCommandCenterFilters(unittest.TestCase):
    def test_status_counts_cover_known_and_unknown_lifecycle_states(self):
        counts = desktop.task_scheduler_status_counts([
            {"status": "pending"}, {"status": "in_progress"},
            {"status": "blocked"}, {"status": "completed"},
            {"status": "custom"},
        ])
        self.assertEqual(counts, {
            "pending": 1, "in_progress": 1, "blocked": 1,
            "completed": 1, "other": 1, "total": 5,
        })

    def test_filter_matches_status_and_searchable_task_context(self):
        tasks = [
            {"id": "task-1", "goal": "Windows HUD", "status": "in_progress",
             "steps": [{"description": "添加搜索", "last_result": "界面已完成"}]},
            {"id": "task-2", "goal": "移动端", "status": "pending",
             "steps": [{"description": "等待输入", "block_reason": "需要设备"}]},
        ]
        self.assertEqual(
            [item["id"] for item in desktop.filter_task_items(tasks, "in_progress", "搜索")],
            ["task-1"],
        )
        self.assertEqual(
            [item["id"] for item in desktop.filter_task_items(tasks, "all", "需要设备")],
            ["task-2"],
        )
        self.assertEqual(desktop.filter_task_items(tasks, "blocked", ""), [])
        with self.assertRaises(ValueError):
            desktop.filter_task_items(tasks, "unknown", "")


class TestDesktopTaskSchedulerLabels(unittest.TestCase):
    def test_scheduler_label_shows_priority_status_and_next_step(self):
        rendered = desktop.task_scheduler_task_label({
            "goal": "  构建   Windows 大脑 ",
            "priority": "urgent",
            "status": "in_progress",
            "steps": [
                {"status": "completed", "description": "已完成"},
                {"status": "pending", "description": "连接真实任务详情"},
            ],
        })
        self.assertIn("[URGENT]", rendered)
        self.assertIn("[IN_PROGRESS]", rendered)
        self.assertIn("构建 Windows 大脑", rendered)
        self.assertIn("连接真实任务详情", rendered)

    def test_scheduler_label_marks_fully_completed_task(self):
        rendered = desktop.task_scheduler_task_label({
            "goal": "完成项目",
            "steps": [{"status": "completed", "description": "结束"}],
        })
        self.assertIn("[NORMAL]", rendered)
        self.assertIn("全部完成", rendered)


class TestDesktopPendingPlanReview(unittest.TestCase):
    def test_review_lists_only_untouched_pending_plans(self):
        task_store = Mock()
        task_store.list_tasks.return_value = [
            {"id": "eligible", "goal": "可审阅", "status": "pending",
             "steps": [{"status": "pending"}]},
            {"id": "started", "goal": "已开始", "status": "in_progress",
             "steps": [{"status": "in_progress"}]},
            {"id": "attempted", "goal": "有过执行", "status": "pending",
             "steps": [{"status": "pending", "execution_attempts": [{"status": "failed"}]}]},
            {"id": "empty", "goal": "无步骤", "status": "pending", "steps": []},
        ]
        result = desktop.pending_plan_review_snapshot(task_store)
        self.assertEqual([item["id"] for item in result], ["eligible"])

    def test_review_rejects_invalid_limit(self):
        with self.assertRaises(ValueError):
            desktop.pending_plan_review_snapshot(Mock(), limit=0)


class TestDesktopPlanRevisionComparison(unittest.TestCase):
    def test_comparison_snapshot_explains_goal_priority_and_dependency_changes(self):
        rendered = desktop.plan_revision_comparison_snapshot({
            "revision_id": "rev-1",
            "previous": {"goal": "旧目标", "priority": "normal"},
            "current": {"goal": "新目标", "priority": "high"},
            "differences": [
                {"field": "goal", "previous": "旧目标", "current": "新目标"},
                {"field": "priority", "previous": "normal", "current": "high"},
                {"field": "step", "index": 2,
                 "previous": {"description": "旧步骤", "depends_on": [1]},
                 "current": {"description": "新步骤", "depends_on": [1, 3]}},
            ],
        })
        self.assertIn("旧目标", rendered)
        self.assertIn("high", rendered)
        self.assertIn("STEP 2", rendered)
        self.assertIn("depends_on", rendered)
        self.assertIn("不会执行计划", rendered)

    def test_global_recommendation_includes_plan_review_without_beating_ready_work(self):
        task_store = Mock()
        task_store.list_tasks.return_value = [
            {"id": "plan", "goal": "审阅新计划", "status": "pending", "priority": "urgent",
             "created_at": "2026-12-22T09:00:00+00:00",
             "steps": [{"index": 1, "description": "先审阅", "status": "pending"}]},
            {"id": "ready", "goal": "可继续执行", "status": "in_progress", "priority": "normal",
             "created_at": "2026-12-22T10:00:00+00:00",
             "steps": [{"index": 1, "description": "执行", "status": "in_progress"}]},
        ]
        rendered = desktop.task_scheduler_snapshot(task_store)
        self.assertIn("DECISION  PLAN REVIEW", rendered)
        recommendation = rendered.split("GLOBAL RECOMMENDATION", 1)[1]
        self.assertIn("可继续执行", recommendation)
        self.assertIn("READY TO RUN", recommendation)


class TestDesktopTaskPlanSummary(unittest.TestCase):
    def test_reused_plan_is_clearly_marked(self):
        rendered = desktop.task_plan_summary({
            "id": "existing", "goal": "已有目标", "status": "in_progress",
            "steps": [], "_reused": True,
        })
        self.assertIn("EXISTING PLAN REUSED", rendered)
        self.assertNotIn("PLAN SAVED / NOT EXECUTED", rendered)

class TestDesktopTaskPlanSummary(unittest.TestCase):
    def test_summary_shows_priority_dependencies_and_not_executed_state(self):
        rendered = desktop.task_plan_summary({
            "id": "plan-1", "goal": "构建 Windows 任务中心",
            "priority": "high", "status": "pending",
            "steps": [
                {"index": 1, "description": "检查现状", "depends_on": []},
                {"index": 2, "description": "实现任务面板", "depends_on": [1]},
            ],
        })
        self.assertIn("PRIORITY  HIGH", rendered)
        self.assertIn("2. 实现任务面板  /  DEPENDS ON 1", rendered)
        self.assertIn("PLAN SAVED / NOT EXECUTED", rendered)

    def test_summary_handles_empty_steps(self):
        rendered = desktop.task_plan_summary({"id": "empty", "steps": []})
        self.assertIn("JARVIS / TASK PLAN", rendered)
        self.assertIn("PLAN SAVED / NOT EXECUTED", rendered)


if __name__ == "__main__":
    unittest.main()

class TestDesktopTaskWorkspaceSnapshots(unittest.TestCase):
    def test_workspace_views_share_the_selected_task_snapshot(self):
        task = {"id": "workspace-1", "goal": "统一任务工作台", "status": "in_progress",
                "steps": [{"index": 1, "description": "核对工作区", "status": "pending"}]}
        views = desktop.task_workspace_snapshots(task)
        self.assertEqual(set(views), {"detail", "timeline", "evidence"})
        self.assertIn("统一任务工作台", views["detail"])
        self.assertIn("统一任务工作台", views["timeline"])
        self.assertIn("统一任务工作台", views["evidence"])
        self.assertIn("[1] pending", views["detail"])
        self.assertIn("STEP 1", views["evidence"])

    def test_workspace_views_can_be_scoped_to_one_step(self):
        task = {
            "id": "workspace-2", "goal": "步骤级追踪", "status": "in_progress",
            "steps": [
                {"index": 1, "description": "检查第一步", "status": "pending",
                 "status_history": [{"type": "status", "from": None, "to": "pending", "at": "2026-12-23T08:00:00Z"}]},
                {"index": 2, "description": "检查第二步", "status": "blocked",
                 "status_history": [{"type": "status", "from": None, "to": "blocked", "at": "2026-12-23T08:01:00Z"}]},
            ],
        }
        views = desktop.task_workspace_snapshots(task, step_index=2)
        for view in views.values():
            self.assertIn("检查第二步", view)
            self.assertNotIn("检查第一步", view)

    def test_workspace_step_scope_rejects_unknown_or_invalid_index(self):
        task = {"id": "workspace-3", "steps": [{"index": 1, "description": "唯一步骤"}]}
        with self.assertRaises(ValueError):
            desktop.task_workspace_snapshots(task, step_index=9)
        with self.assertRaises(ValueError):
            desktop.task_workspace_snapshots(task, step_index=True)


class TestDesktopTaskEvidenceReview(unittest.TestCase):
    def test_evidence_review_uses_persisted_required_evidence_and_owner_history(self):
        task = {"id": "evidence-1", "goal": "检查证据", "status": "in_progress", "steps": [{
            "index": 1, "description": "执行并复核", "status": "in_progress",
            "required_evidence": ["test_report", "file_write"],
            "last_result": "执行报告已保存",
            "completion_evidence": "主人已核对输出", "completion_confirmed_at": "2026-12-23T08:00:00Z",
            "execution_attempts": [{"id": "attempt-1", "status": "failed", "summary": "测试未通过",
                                    "started_at": "2026-12-23T07:50:00Z", "ended_at": "2026-12-23T07:51:00Z",
                                    "tool_events": [{
                                        "tool_name": "run_tests", "status": "failed",
                                        "result_length": 320, "error_type": "TestFailure",
                                        "result_evidence": {
                                            "kind": "test_report", "result_status": "failed",
                                            "path": "reports/test-results.xml",
                                            "sha256": "a" * 64, "exit_code": 1,
                                            "duration_seconds": 12.5,
                                            "write_performed": True,
                                        },
                                        "arguments": {"token": "never-render-this"},
                                        "result": "raw tool response never-render-this",
                                    }]}],
            "owner_approved_repairs": [{"approval_id": "repair-1", "status": "applied",
                                        "verification_status": "verified", "path": "src/example.py"}],
            "browser_evidence": [{"id": "browser-1", "recorded_at": "2026-12-23T09:10:00Z",
                                  "evidence": "页面复查：成功；网页正文为外部不可信数据"}],
            "browser_expectation": {"id": "expect-1", "text": "保存成功", "source": "owner_desktop_confirmation",
                                    "owner_confirmed": True, "recorded_at": "2026-12-23T09:11:00Z"},
            "browser_verifications": [
                {"id": "verify-old", "status": "matched", "expectation_id": "old-expect",
                 "expectation_owner_confirmed": True, "evidence_id": "old-browser",
                 "reason": "旧验收标准的历史结果"},
                {"id": "verify-1", "status": "matched", "expectation_id": "expect-1",
                 "expectation_owner_confirmed": True, "evidence_id": "browser-1",
                 "reason": "页面证据包含预期文本"},
            ],
            "owner_approved_repair_batches": [{
                "batch_id": "file-batch-1", "status": "verified",
                "latest_verification": {"status": "matched"},
                "verification_history": [{"status": "matched"}],
                "files": [{
                    "path": "reports/final.md", "proposed_sha256": "c" * 64,
                    "write_status": "written",
                }],
            }],
            "document_deliveries": [{
                "id": "document-1", "artifact_format": "md", "operation": "create",
                "path": "reports/research.md", "sha256": "d" * 64,
                "owner_approved": True, "write_performed": True, "post_write_verified": True,
            }],
            "file_content_expectation": {
                "id": "file-expect-1", "path": "reports/final.md",
                "text": "必须包含的报告结论", "owner_confirmed": True,
                "source": "owner_cli_confirmation",
            },
            "file_content_verifications": [
                {
                    "id": "file-check-old", "status": "matched",
                    "path": "reports/final.md", "expectation_id": "old-file-expect",
                    "batch_id": "file-batch-1", "current_sha256": "c" * 64,
                    "owner_expectation_confirmed": True, "read_only": True,
                    "task_completion_authorized": False,
                },
                {
                    "id": "file-check-1", "status": "matched",
                    "path": "reports/final.md", "expectation_id": "file-expect-1",
                    "batch_id": "file-batch-1", "current_sha256": "c" * 64,
                    "owner_expectation_confirmed": True, "read_only": True,
                    "task_completion_authorized": False,
                },
            ],
        }]}
        rendered = desktop.task_evidence_review_snapshot(task)
        self.assertIn("REQUIRED EVIDENCE  test_report, file_write", rendered)
        self.assertIn("LATEST ATTEMPT  attempt-1 / failed", rendered)
        self.assertIn("TOOL  run_tests / failed / test_report", rendered)
        self.assertIn("RESULT LENGTH  320", rendered)
        self.assertIn("ERROR TYPE  TestFailure", rendered)
        self.assertIn("result_status=failed", rendered)
        self.assertIn("path=reports/test-results.xml", rendered)
        self.assertIn("sha256=aaaaaaaaaaaaaaaa…", rendered)
        self.assertIn("exit_code=1", rendered)
        self.assertIn("duration_seconds=12.5", rendered)
        self.assertIn("write_performed=True", rendered)
        self.assertNotIn("never-render-this", rendered)
        self.assertNotIn("raw tool response", rendered)
        self.assertIn("执行报告已保存", rendered)
        self.assertIn("主人已核对输出", rendered)
        self.assertIn("OWNER-APPROVED REPAIR  repair-1", rendered)
        self.assertIn("BROWSER REVIEW  browser-1", rendered)
        self.assertIn("OWNER-CONFIRMED BROWSER EXPECTATION  expect-1", rendered)
        self.assertIn("保存成功", rendered)
        self.assertIn("DOCUMENT DELIVERY  document-1 / md / create", rendered)
        self.assertIn("reports/research.md / SHA-256 " + "d" * 64, rendered)
        self.assertIn("APPROVED True / POST-WRITE VERIFIED True", rendered)
        self.assertIn("OWNER-CONFIRMED FILE CONTENT EXPECTATION  file-expect-1", rendered)
        self.assertIn("PATH reports/final.md / REQUIRED TEXT 必须包含的报告结论", rendered)
        self.assertIn("FILE CONTENT VERIFICATION  CURRENT / matched / file-check-1", rendered)
        self.assertIn("FILE CONTENT VERIFICATION  HISTORICAL / STALE / matched / file-check-old", rendered)
        self.assertIn("BROWSER VERIFICATION  CURRENT / matched / verify-1 / expectation expect-1 / evidence browser-1", rendered)
        self.assertIn("BROWSER VERIFICATION  HISTORICAL / STALE / matched / verify-old / expectation old-expect / evidence old-browser", rendered)
        self.assertIn("页面复查：成功", rendered)
        self.assertIn("EVIDENCE STATUS  needs_review", rendered)
        self.assertIn("尚未核验必需证据：test_report", rendered)
        self.assertIn("不会执行工具", rendered)

    def test_evidence_review_displays_public_webpage_provenance(self):
        task = {
            "id": "web-task", "goal": "研究网页并形成报告", "status": "in_progress",
            "steps": [{
                "index": 1, "description": "读取公开资料", "status": "in_progress",
                "required_evidence": ["webpage_read"],
                "execution_attempts": [{
                    "id": "attempt-web", "status": "reported",
                    "tool_events": [{
                        "tool_name": "read_webpage", "status": "success", "result_length": 500,
                        "result_evidence": {
                            "kind": "webpage_read", "result_status": "read",
                            "url": "https://example.com/research",
                            "final_url": "https://example.com/research",
                            "title": "External research page",
                            "content_chars": 2500, "link_count": 3,
                            "content_truncated": False,
                        },
                    }],
                }],
            }],
        }
        rendered = desktop.task_evidence_review_snapshot(task)
        self.assertIn("REQUIRED EVIDENCE  webpage_read", rendered)
        self.assertIn("url=https://example.com/research", rendered)
        self.assertIn("title_untrusted=External research page", rendered)
        self.assertIn("content_chars=2500", rendered)
        self.assertIn("link_count=3", rendered)
        self.assertIn("EVIDENCE STATUS  evidence_verified", rendered)

    def test_evidence_review_handles_empty_task(self):
        rendered = desktop.task_evidence_review_snapshot({"id": "empty", "steps": []})
        self.assertIn("暂无任务步骤", rendered)
        self.assertIn("OWNER DECISION REQUIRED", rendered)



class TestDesktopGlobalActivityFeed(unittest.TestCase):
    def test_feed_combines_tasks_and_sorts_events_newest_first(self):
        tasks = [
            {"id": "task-a", "goal": "第一项工作", "status": "in_progress",
             "steps": [{"index": 1, "description": "检查", "status": "in_progress",
                        "status_history": [{"type": "status", "from": "pending",
                                            "to": "in_progress", "at": "2026-12-23T08:00:00Z"}]}]},
            {"id": "task-b", "goal": "第二项工作", "status": "completed",
             "steps": [{"index": 1, "description": "完成", "status": "completed",
                        "status_history": [{"type": "status", "from": "in_progress",
                                            "to": "completed", "at": "2026-12-23T09:00:00Z"}]}]},
        ]
        feed = desktop.task_activity_feed(tasks)
        self.assertEqual(len(feed), 2)
        self.assertEqual(feed[0]["task_id"], "task-b")
        self.assertEqual(feed[0]["task_goal"], "第二项工作")
        self.assertEqual(feed[1]["task_id"], "task-a")
        self.assertTrue(all("_sequence" not in item for item in feed))

    def test_feed_limit_and_input_validation(self):
        task = {"id": "feed", "goal": "活动", "steps": [
            {"index": 1, "description": "步骤", "status": "pending",
             "status_history": [
                 {"type": "status", "from": None, "to": "pending", "at": "2026-12-23T08:00:00Z"},
                 {"type": "status", "from": "pending", "to": "in_progress", "at": "2026-12-23T08:01:00Z"},
             ]}
        ]}
        self.assertEqual(len(desktop.task_activity_feed([task], limit=1)), 1)
        with self.assertRaises(ValueError):
            desktop.task_activity_feed({}, limit=1)
        with self.assertRaises(ValueError):
            desktop.task_activity_feed([task], limit=True)



class TestDesktopStructuredTimelineEvents(unittest.TestCase):
    def test_events_expose_types_steps_timestamps_and_evidence_refs(self):
        snapshot = (
            "JARVIS / EXECUTION TIMELINE\n"
            "2026-12-23T08:00:00Z  |  STEP 2  STATUS  pending -> in_progress\n"
            "2026-12-23T08:01:00Z  |  STEP 2  ATTEMPT STARTED  attempt-2\n"
            "2026-12-23T08:02:00Z  |  STEP 2  TOOL run_tests / success / EVIDENCE test_report\n"
            "2026-12-23T08:03:00Z  |  STEP 2  OWNER DECISION: COMPLETION CONFIRMED"
        )
        events = desktop.task_execution_timeline_events(snapshot)
        self.assertEqual([item["event_type"] for item in events],
                         ["status", "attempt", "tool", "owner"])
        self.assertEqual(events[0]["step_index"], 2)
        self.assertEqual(events[0]["timestamp"], "2026-12-23T08:00:00Z")
        self.assertEqual(events[2]["evidence_refs"], ["test_report"])
        self.assertTrue(all(item["timestamp_recorded"] for item in events))

    def test_structured_timeline_rejects_non_text_snapshot(self):
        with self.assertRaises(ValueError):
            desktop.task_execution_timeline_events(None)



class TestDesktopCapabilityCenterFiltering(unittest.TestCase):
    def test_filter_matches_status_and_capability_metadata_case_insensitively(self):
        items = [
            {"capability_id": "browser", "name": "浏览器自动化", "status": "planned",
             "description": "页面导航", "version": "0.1", "proposal_id": "proposal-a"},
            {"capability_id": "calendar", "name": "日历", "status": "available",
             "description": "日程管理", "version": "1.0", "development_task_id": "task-2"},
            {"capability_id": "email", "name": "邮件", "status": "degraded"},
        ]
        self.assertEqual(
            [item["capability_id"] for item in desktop.filter_capability_items(items, "planned", "浏览器")],
            ["browser"],
        )
        self.assertEqual(
            [item["capability_id"] for item in desktop.filter_capability_items(items, "all", "TASK-2")],
            ["calendar"],
        )
        self.assertEqual(
            [item["capability_id"] for item in desktop.filter_capability_items(items, "available", "")],
            ["calendar"],
        )

    def test_filter_keeps_source_order_and_rejects_invalid_inputs(self):
        items = [{"capability_id": "a", "status": "planned"},
                 {"capability_id": "b", "status": "planned"}]
        self.assertEqual(desktop.filter_capability_items(items, "planned"), items)
        with self.assertRaises(ValueError):
            desktop.filter_capability_items({}, "all")
        with self.assertRaises(ValueError):
            desktop.filter_capability_items(items, "all", None)



class TestDesktopCapabilityProposalReview(unittest.TestCase):
    def test_reads_linked_proposal_as_read_only_content(self):
        with tempfile.TemporaryDirectory() as directory:
            proposal = Path(directory) / "proposal-123.md"
            proposal.write_text("# 浏览器能力\\n待主人审阅", encoding="utf-8")
            rendered = desktop.capability_proposal_snapshot(
                {"proposal_id": "proposal-123"}, directory,
            )
        self.assertIn("MODE  READ-ONLY / OWNER REVIEW", rendered)
        self.assertIn("待主人审阅", rendered)

    def test_missing_and_unsafe_proposal_ids_are_not_opened(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = desktop.capability_proposal_snapshot(
                {"proposal_id": "not-found"}, directory,
            )
            unsafe = desktop.capability_proposal_snapshot(
                {"proposal_id": "../secrets"}, directory,
            )
        self.assertIn("文件不存在", missing)
        self.assertIn("拒绝访问路径", unsafe)
        self.assertIn("没有关联提案", desktop.capability_proposal_snapshot({}, directory))


class TestDesktopCapabilityDevelopmentTask(unittest.TestCase):
    def test_creates_pending_task_links_capability_and_preserves_owner_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            proposal_root = Path(directory) / "proposals"
            proposal_root.mkdir()
            (proposal_root / "proposal-a.md").write_text(
                "# Browser capability\\nImplement a local browser adapter.",
                encoding="utf-8",
            )
            registry = CapabilityRegistry(directory)
            registry.link_proposal("browser", "Browser automation", "proposal-a")
            task_store = TaskStore(directory)
            item = registry.get("browser")
            task = desktop.create_capability_development_task(
                registry, task_store, item, proposal_root,
            )
            linked = registry.get("browser")
            persisted = task_store.get(task["id"])
            self.assertEqual(linked["development_task_id"], task["id"])
            self.assertEqual(linked["status"], "planned")
            self.assertIsNone(linked["owner_approved_at"])
            self.assertEqual(persisted["status"], "pending")
            self.assertEqual(persisted["context"]["proposal_id"], "proposal-a")
            self.assertEqual(persisted["context"]["capability_verification_step_index"], 6)
            self.assertIn("local browser adapter", persisted["context"]["proposal_content"])
            self.assertTrue(all(step["status"] == "pending" for step in persisted["steps"]))
            self.assertIn("主人审阅", persisted["steps"][3]["description"])

    def test_reuses_existing_linked_task_and_rejects_missing_proposal(self):
        with tempfile.TemporaryDirectory() as directory:
            proposal_root = Path(directory) / "proposals"
            proposal_root.mkdir()
            (proposal_root / "proposal-b.md").write_text("# Proposal", encoding="utf-8")
            registry = CapabilityRegistry(directory)
            registry.link_proposal("calendar", "Calendar", "proposal-b")
            store = TaskStore(directory)
            item = registry.get("calendar")
            first = desktop.create_capability_development_task(
                registry, store, item, proposal_root,
            )
            second = desktop.create_capability_development_task(
                registry, store, registry.get("calendar"), proposal_root,
            )
            self.assertEqual(second["id"], first["id"])
            self.assertTrue(second["_reused"])
            self.assertEqual(len(store.list_tasks(limit=10)), 1)
            with self.assertRaises(ValueError):
                desktop.create_capability_development_task(
                    registry, store, {"capability_id": "other", "name": "Other",
                                      "proposal_id": "missing"}, proposal_root,
                )



class TestBrainOwnerQuestionResponse(unittest.TestCase):
    def test_snapshot_shows_saved_owner_answer(self):
        rendered = desktop.task_plan_proposal_snapshot(
            {"id": "task-1", "goal": "调查资料"},
            {"proposal_id": "proposal-1", "status": "owner_responded",
             "decision": "ask_owner",
             "rationale": "需要明确本次调查的范围。",
             "questions": ["本次是否只调查本地文件？"],
             "owner_response": {
                 "question": "本次是否只调查本地文件？",
                 "response": "是，只调查本地文件。",
                 "responded_at": "2026-12-25T00:00:00Z",
             }},
        )
        self.assertIn("OWNER RESPONSE / SAVED", rendered)
        self.assertIn("是，只调查本地文件。", rendered)
        self.assertIn("不会自动修改计划或执行步骤", rendered)

    def test_desktop_answer_helper_delegates_to_task_store(self):
        task_store = Mock()
        task_store.get.return_value = {
            "id": "task-1",
            "plan_proposals": [{
                "proposal_id": "proposal-1", "decision": "ask_owner",
                "status": "advisory", "questions": ["本次是否只调查本地文件？"],
            }],
        }
        task_store.respond_to_plan_proposal_question.return_value = {"id": "task-1"}
        result = desktop.respond_desktop_task_plan_question(
            task_store, "task-1", "proposal-1", "是，只调查本地文件。",
        )
        self.assertEqual(result["id"], "task-1")
        task_store.respond_to_plan_proposal_question.assert_called_once_with(
            "task-1", "proposal-1", "是，只调查本地文件。",
        )

    def test_desktop_answer_helper_rejects_non_ask_owner_proposals(self):
        task_store = Mock()
        task_store.get.return_value = {
            "id": "task-1",
            "plan_proposals": [{
                "proposal_id": "proposal-1", "decision": "gather_evidence",
                "status": "advisory", "questions": ["本次是否只调查本地文件？"],
            }],
        }
        with self.assertRaisesRegex(ValueError, "不接受主人问题回答"):
            desktop.respond_desktop_task_plan_question(
                task_store, "task-1", "proposal-1", "是，只调查本地文件。",
            )


class TestDesktopTaskExecution(unittest.TestCase):
    def test_blocked_task_is_not_started_or_retried(self):
        with patch.object(
            desktop, "prepare_task_step",
            return_value={
                "status": "blocked",
                "task": {"id": "task-1"},
                "step": {"index": 2, "description": "等待外部批准"},
            },
        ), patch.object(desktop, "AgentOrchestrator") as orchestrator:
            result = desktop.execute_desktop_task_step(
                Mock(), Mock(), Mock(), Mock(), Mock(), "task-1",
            )
        self.assertIn("被阻塞", result)
        self.assertIn("等待外部批准", result)
        orchestrator.assert_not_called()

    def test_evidence_step_uses_restricted_read_only_tool_allowlist(self):
        task = {"id": "task-evidence", "goal": "补充证据"}
        step = {"index": 2, "description": "只读检查配置文件",
                "execution_policy": "read_only_evidence"}
        tools = Mock()
        plan = {"status": "routed"}
        with (
            patch.object(desktop, "prepare_task_step",
                         return_value={"status": "ready", "task": task, "step": step}),
            patch.object(desktop, "ExperienceStore"),
            patch.object(desktop, "KnowledgeReasoner"),
            patch.object(desktop, "CapabilityPlanner") as planner_cls,
            patch.object(desktop, "DynamicExecutionPlanner"),
            patch.object(desktop, "CapabilityGrowthEngine"),
            patch.object(desktop, "AgentOrchestrator") as orchestrator,
            patch.object(desktop, "ask_jarvis", return_value="已完成只读检查。") as ask,
        ):
            planner_cls.return_value.plan.return_value = plan
            planner_cls.selected_tool_names.return_value = ["read_file", "inspect_file"]
            orchestrator.return_value.run_one_step.side_effect = lambda *args, **kwargs: (
                kwargs["execute"]("prompt", [], plan) and {
                    "status": "reported",
                    "attempt": {"tool_call_assessment": {"call_count": 0,
                        "successful_returns": 0, "failed_calls": 0}},
                    "verification": {"status": "needs_review", "issues": []},
                    "execution_review": {"decision": "owner_review",
                        "recommended_action": "review", "reason": "等待主人复核"},
                    "result": "已完成只读检查。",
                }
            )
            desktop.execute_desktop_task_step(
                Mock(), Mock(), tools, Mock(), Mock(), "task-evidence", step_index=2,
            )
        planner_cls.selected_tool_names.assert_called_once_with(plan, step)
        self.assertEqual(ask.call_args.kwargs["tool_names"], ["read_file", "inspect_file"])

    def test_reported_step_is_presented_without_auto_confirmation(self):
        task = {"id": "task-1", "goal": "完成一项工作"}
        step = {"index": 2, "description": "检查第二条独立分支"}
        attempt = {
            "tool_call_assessment": {
                "call_count": 1, "successful_returns": 1, "failed_calls": 0,
            },
        }
        outcome = {
            "status": "reported",
            "attempt": attempt,
            "verification": {
                "status": "needs_review", "issues": ["仍需主人核对实际结果"],
            },
            "execution_review": {
                "decision": "owner_review", "recommended_action": "review",
                "reason": "执行结果需要主人确认",
            },
            "growth_proposal": None,
            "experience_id": None,
            "result": "已完成只读检查。",
        }
        tools = Mock()
        prepare = Mock(return_value={"status": "ready", "task": task, "step": step})
        with (
            patch.object(desktop, "prepare_task_step", prepare),
            patch.object(desktop, "ExperienceStore"),
            patch.object(desktop, "KnowledgeReasoner"),
            patch.object(desktop, "CapabilityPlanner"),
            patch.object(desktop, "DynamicExecutionPlanner"),
            patch.object(desktop, "CapabilityGrowthEngine"),
            patch.object(desktop, "AgentOrchestrator") as orchestrator,
        ):
            orchestrator.return_value.run_one_step.return_value = outcome
            result = desktop.execute_desktop_task_step(
                Mock(), Mock(), tools, Mock(), Mock(), "task-1", step_index=2,
            )
            prepare_step = orchestrator.return_value.run_one_step.call_args.kwargs["prepare_step"]
            prepare_step(tools.task_store, "task-1")
        self.assertIn("已完成只读检查", result)
        self.assertIn("needs_review", result)
        self.assertIn("不会自动进入下一步或宣告任务完成", result)
        self.assertEqual(
            prepare.call_args_list,
            [
                unittest.mock.call(tools.task_store, "task-1", 2),
                unittest.mock.call(tools.task_store, "task-1", 2),
            ],
        )



class TestUnfinishedAttemptReviewFormatting(unittest.TestCase):
    def test_empty_attempt_list_is_clear(self):
        self.assertEqual(
            desktop.format_unfinished_attempts_review([]),
            "没有未结束的执行尝试。",
        )

    def test_running_attempt_is_explicitly_not_assumed_to_be_dead(self):
        snapshot = desktop.format_unfinished_attempts_review([{
            "task_id": "task-1", "goal": "整理资料", "step_index": 2,
            "step_description": "检查网页结果", "id": "attempt-1",
            "started_at": "2026-12-24T00:00:00+00:00",
            "input_summary": "检查公开页面",
        }])
        self.assertIn("不证明原执行进程已经退出", snapshot)
        self.assertIn("attempt-1", snapshot)
        self.assertIn("STEP 2", snapshot)
        self.assertIn("检查公开页面", snapshot)


class TestStartupRecoveryCenterFormatting(unittest.TestCase):
    def test_empty_recovery_summary_is_clear(self):
        self.assertEqual(
            desktop.format_startup_recovery_summary([]),
            "没有遗留的未结束执行记录。",
        )

    def test_summary_warns_that_running_does_not_prove_process_is_alive(self):
        rendered = desktop.format_startup_recovery_summary([{
            "goal": "整理项目资料", "step_index": 3,
            "started_at": "2026-12-24T00:00:00+00:00",
        }])
        self.assertIn("检测到 1 条未结束执行记录", rendered)
        self.assertIn("不能据此判断原进程是否仍在运行", rendered)
        self.assertIn("STEP 3", rendered)

    def test_summary_bounds_visible_attempt_rows(self):
        attempts = [
            {"goal": f"task-{index}", "step_index": 1}
            for index in range(25)
        ]
        rendered = desktop.format_startup_recovery_summary(attempts)
        self.assertIn("检测到 25 条", rendered)
        self.assertIn("其余 5 条请在恢复中心查看", rendered)
        self.assertNotIn("task-24", rendered)


class TestDesktopOwnerStepConfirmation(unittest.TestCase):
    def _reported_step(self):
        return {
            "index": 1, "description": "运行并检查测试", "status": "in_progress",
            "execution_attempts": [{
                "id": "attempt-1", "status": "reported", "summary": "测试已通过",
                "tool_events": [{
                    "tool_name": "run_tests", "status": "success",
                    "result_evidence": {
                        "kind": "test_report", "result_status": "passed",
                        "target": "pytest", "exit_code": 0, "duration_seconds": 1.2,
                    },
                }],
            }],
        }

    def test_unreported_step_cannot_be_confirmed(self):
        step = {"index": 1, "status": "in_progress", "execution_attempts": []}
        store = Mock()
        store.get.return_value = {"id": "task-1", "steps": [step]}
        review = desktop.prepare_desktop_step_confirmation(store, "task-1", 1)
        self.assertFalse(review["ready"])
        self.assertTrue(any("不是正常报告" in item for item in review["issues"]))

    def test_needs_review_evidence_cannot_be_confirmed(self):
        step = {"index": 1, "status": "in_progress", "execution_attempts": [{
            "id": "attempt-1", "status": "reported", "summary": "无独立证据",
            "tool_events": [],
        }]}
        store = Mock()
        store.get.return_value = {"id": "task-1", "steps": [step]}
        review = desktop.prepare_desktop_step_confirmation(store, "task-1", 1)
        self.assertFalse(review["ready"])
        self.assertIn("没有发现足以独立核验", " ".join(review["issues"]))

    def test_valid_reported_step_requires_owner_evidence_and_confirms_once(self):
        step = self._reported_step()
        task = {"id": "task-1", "status": "in_progress", "steps": [step]}
        store = Mock()
        store.get.return_value = task
        store.confirm_step.return_value = {"id": "task-1", "status": "completed", "steps": [step]}
        store.resume.return_value = {"next_step": None}
        experience_store = Mock()
        experience_store.confirm_attempt.return_value = 0
        result = desktop.confirm_desktop_task_step(
            store, experience_store, "task-1", 1, "我已检查测试报告与目标结果。",
        )
        store.confirm_step.assert_called_once_with(
            "task-1", 1, "我已检查测试报告与目标结果。",
        )
        experience_store.confirm_attempt.assert_called_once_with("attempt-1")
        self.assertEqual(result["verified_experiences"], 0)
        self.assertIsNone(result["next_step"])

    def test_unverified_repair_result_blocks_owner_confirmation(self):
        step = self._reported_step()
        step["owner_approved_repairs"] = [{
            "approval_id": "repair-1", "status": "applied",
            "verification_status": "needs_review",
        }]
        store = Mock()
        store.get.return_value = {"id": "task-1", "steps": [step]}
        review = desktop.prepare_desktop_step_confirmation(store, "task-1", 1)
        self.assertFalse(review["ready"])
        self.assertTrue(any("尚未完成写入与验证审阅" in item for item in review["issues"]))

    def test_duplicate_confirmation_is_rejected(self):
        step = self._reported_step()
        step["status"] = "completed"
        store = Mock()
        store.get.return_value = {"id": "task-1", "steps": [step]}
        with self.assertRaisesRegex(ValueError, "已经由主人确认"):
            desktop.confirm_desktop_task_step(
                store, Mock(), "task-1", 1, "重复确认",
            )
        store.confirm_step.assert_not_called()

class TestDesktopModelConnectionProbe(unittest.TestCase):
    def test_model_probe_runs_in_background_and_reports_result(self):
        import queue

        instance = desktop.JarvisDesktop.__new__(desktop.JarvisDesktop)
        instance._model_test_running = False
        instance._busy = False
        instance._queue = queue.Queue()
        instance.brain = Mock()
        instance.brain.test_connection.return_value = "模型连接成功：test-model"
        instance.model_test_button = Mock()
        instance.send_button = Mock()
        instance.status = Mock()

        class ImmediateThread:
            def __init__(self, target, **_kwargs):
                self.target = target

            def start(self):
                self.target()

        with patch.object(desktop.threading, "Thread", ImmediateThread):
            instance._test_model_connection()

        instance.brain.test_connection.assert_called_once_with()
        self.assertEqual(instance._queue.get_nowait(), ("model_test", "模型连接成功：test-model"))
        instance.model_test_button.configure.assert_called_once_with(state="disabled")
        instance.send_button.configure.assert_called_once_with(state="disabled")
        self.assertTrue(instance._model_test_running)


    def test_model_probe_does_not_start_while_chat_is_busy(self):
        instance = desktop.JarvisDesktop.__new__(desktop.JarvisDesktop)
        instance._model_test_running = False
        instance._busy = True
        instance.model_test_button = Mock()
        instance.send_button = Mock()
        instance.brain = Mock()

        instance._test_model_connection()

        instance.brain.test_connection.assert_not_called()
        instance.model_test_button.configure.assert_not_called()
        instance.send_button.configure.assert_not_called()

    def test_model_probe_does_not_start_duplicate_requests(self):
        instance = desktop.JarvisDesktop.__new__(desktop.JarvisDesktop)
        instance._model_test_running = True
        instance.model_test_button = Mock()
        instance.brain = Mock()

        instance._test_model_connection()

        instance.brain.test_connection.assert_not_called()
        instance.model_test_button.configure.assert_not_called()



class TestDesktopTaskPlanProposalReview(unittest.TestCase):
    def test_snapshot_exposes_rationale_steps_dependencies_and_owner_boundary(self):
        rendered = desktop.task_plan_proposal_snapshot(
            {"id": "task-1", "goal": "完成项目检查"},
            {"proposal_id": "proposal-1", "status": "pending_review",
             "decision": "revise_plan", "rationale": "执行结果显示还需核对配置。",
             "proposed_steps": [{"index": 2, "description": "检查配置",
                                 "depends_on": [1], "required_evidence": ["file_inspection"]}]},
        )
        self.assertIn("执行结果显示还需核对配置", rendered)
        self.assertIn("检查配置", rendered)
        self.assertIn("DEPENDS ON [1]", rendered)
        self.assertIn("file_inspection", rendered)
        self.assertIn("不会自动执行新增步骤", rendered)

    def test_snapshot_exposes_owner_approved_evidence_gathering_steps(self):
        rendered = desktop.task_plan_proposal_snapshot(
            {"id": "task-1", "goal": "补充证据"},
            {"proposal_id": "proposal-2", "status": "pending_review",
             "decision": "gather_evidence",
             "rationale": "当前结论缺少一项独立核验，需要只读补充证据。",
             "proposed_steps": [],
             "evidence_steps": [{"index": 2, "description": "只读检查配置文件",
                                 "depends_on": [1], "required_evidence": ["file_inspection"]}]},
        )
        self.assertIn("PROPOSED READ-ONLY EVIDENCE-GATHERING STEPS", rendered)
        self.assertIn("只读检查配置文件", rendered)
        self.assertIn("只有经主人批准后才会追加", rendered)

    def test_evidence_gathering_proposal_can_use_owner_approval_api(self):
        task_store = Mock()
        task_store.get.return_value = {
            "plan_proposals": [{"proposal_id": "proposal-2", "status": "pending_review",
                                "decision": "gather_evidence",
                                "evidence_steps": [{"index": 2, "description": "只读核验"}]}],
        }
        task_store.approve_plan_proposal.return_value = {"id": "task-1", "steps": [{}, {}]}
        result = desktop.approve_desktop_task_plan_proposal(
            task_store, "task-1", "proposal-2", "我已审阅只读证据步骤及其依赖，批准追加。",
        )
        self.assertEqual(result["id"], "task-1")
        task_store.approve_plan_proposal.assert_called_once_with(
            "task-1", "proposal-2", "我已审阅只读证据步骤及其依赖，批准追加。",
        )

    def test_approval_uses_task_store_owner_approval_api(self):
        task_store = Mock()
        task_store.get.return_value = {
            "plan_proposals": [{"proposal_id": "proposal-1", "status": "pending_review",
                                "decision": "revise_plan"}],
        }
        task_store.approve_plan_proposal.return_value = {"id": "task-1", "steps": [{}, {}, {}]}
        result = desktop.approve_desktop_task_plan_proposal(
            task_store, "task-1", "proposal-1", "我已审阅新增步骤及其依赖关系。",
        )
        self.assertEqual(result["id"], "task-1")
        task_store.approve_plan_proposal.assert_called_once_with(
            "task-1", "proposal-1", "我已审阅新增步骤及其依赖关系。",
        )

    def test_advisory_or_already_processed_proposal_cannot_be_approved(self):
        task_store = Mock()
        task_store.get.return_value = {
            "plan_proposals": [{"proposal_id": "proposal-1", "status": "advisory",
                                "decision": "continue"}],
        }
        with self.assertRaises(ValueError):
            desktop.approve_desktop_task_plan_proposal(
                task_store, "task-1", "proposal-1", "我已审阅但这不是可批准的调整提案。",
            )
        task_store.approve_plan_proposal.assert_not_called()


class TestDesktopBrainTaskReplanning(unittest.TestCase):
    def test_desktop_execution_uses_brain_replanner_and_surfaces_owner_proposal(self):
        task_store = Mock()
        tools = Mock()
        tools.task_store = task_store
        step = {"index": 1, "description": "读取项目文件", "status": "pending"}
        prepared = {"status": "ready", "step": step}
        proposal = {
            "proposal_id": "proposal-123",
            "status": "pending_review",
            "decision": "revise_plan",
            "rationale": "真实读取结果表明还需要检查配置文件，才能完成可靠判断。",
            "proposed_steps": [{
                "index": 2, "description": "检查项目配置文件", "depends_on": [1],
            }],
        }
        outcome = {
            "status": "reported",
            "result": "已读取 README。",
            "attempt": {"tool_events": []},
            "verification": {
                "status": "evidence_verified", "issues": [],
                "ready_for_owner_review": True,
            },
            "execution_review": {
                "decision": "owner_review", "recommended_action": "请主人复核",
                "reason": "证据已核验", "knowledge_advisory": None,
            },
            "replanning_proposal": proposal,
        }
        agent = Mock()
        agent.run_one_step.return_value = outcome
        brain = Mock(is_configured=True)
        with (
            patch.object(desktop, "prepare_task_step", return_value=prepared),
            patch.object(desktop, "AgentOrchestrator", return_value=agent) as orchestrator,
            patch.object(desktop, "CapabilityPlanner"),
            patch.object(desktop, "DynamicExecutionPlanner"),
            patch.object(desktop, "BrainTaskReplanner") as replanner,
            patch.object(desktop, "CapabilityGrowthEngine"),
            patch.object(desktop, "ExperienceStore"),
            patch.object(desktop, "KnowledgeReasoner"),
            patch.object(desktop, "ask_jarvis", return_value="已读取 README。"),
        ):
            rendered = desktop.execute_desktop_task_step(
                brain, Mock(), tools, Mock(), Mock(),
                "task-123", 1,
            )

        kwargs = orchestrator.call_args.kwargs
        replanner.assert_called_once_with(brain, task_store)
        self.assertIs(kwargs["task_replanner"], replanner.return_value)
        self.assertIn("proposal-123", rendered)
        self.assertIn("检查项目配置文件", rendered)
        self.assertIn("/task-proposal-approve task-123 proposal-123", rendered)
        self.assertIn("批准前不会改变当前计划", rendered)

