import unittest
from unittest.mock import Mock, patch

from jarvis_v2 import desktop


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
        self.assertIn("LONG-TERM FACTS  12", rendered["memory"])
        tasks.list_tasks.assert_called_once_with(limit=5)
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


if __name__ == "__main__":
    unittest.main()
