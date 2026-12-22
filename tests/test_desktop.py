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


if __name__ == "__main__":
    unittest.main()
