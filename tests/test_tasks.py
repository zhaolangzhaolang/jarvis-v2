import tempfile
import unittest
from pathlib import Path

from jarvis_v2.tasks import TaskStore
from jarvis_v2.tools import ToolRegistry


class TaskStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = TaskStore(Path(self.temp.name))

    def tearDown(self):
        self.temp.cleanup()

    def test_task_persists_and_resumes_after_reopening(self):
        task = self.store.create("完成Windows版大脑", ["整理任务", "实现状态保存"])
        self.store.update_step(task["id"], 1, "completed")
        reopened = TaskStore(Path(self.temp.name))
        resumed = reopened.resume(task["id"])
        self.assertEqual(resumed["status"], "in_progress")
        self.assertEqual(resumed["next_step"]["index"], 2)
        self.assertEqual(resumed["steps"][0]["status"], "completed")

    def test_task_becomes_completed_only_when_all_steps_complete(self):
        task = self.store.create("交付功能", ["实现", "验证"])
        self.store.update_step(task["id"], 1, "completed")
        self.assertEqual(self.store.get(task["id"])["status"], "in_progress")
        result = self.store.update_step(task["id"], 2, "completed")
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

    def test_empty_goal_and_steps_are_rejected(self):
        with self.assertRaises(ValueError):
            self.store.create(" ", ["步骤"])
        with self.assertRaises(ValueError):
            self.store.create("目标", [])


if __name__ == "__main__":
    unittest.main()
