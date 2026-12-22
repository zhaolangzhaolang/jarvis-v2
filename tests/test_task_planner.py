"""Tests for model-assisted task planning."""
import unittest
from unittest.mock import Mock

from jarvis_v2.task_planner import create_task_plan


class TaskPlannerTests(unittest.TestCase):
    def test_valid_plan_is_persisted_with_priority_and_dependencies(self):
        brain = Mock(is_configured=True)
        brain.reply.return_value = (
            '{"priority":"high","steps":['
            '{"description":"只读检查","depends_on":[]},'
            '{"description":"设计方案","depends_on":[1]}]}'
        )
        store = Mock()
        store.create.return_value = {"id": "task-1"}
        result = create_task_plan(brain, store, "完成 Windows 任务规划")
        self.assertEqual(result["id"], "task-1")
        store.create.assert_called_once_with(
            "完成 Windows 任务规划", ["只读检查", "设计方案"],
            priority="high", step_dependencies={2: [1]},
        )
        self.assertIn("不得把计划步骤描述成已执行", brain.reply.call_args.args[0][1]["content"])

    def test_invalid_json_does_not_create_task(self):
        brain = Mock(is_configured=True)
        brain.reply.return_value = "这不是 JSON"
        store = Mock()
        with self.assertRaisesRegex(ValueError, "有效 JSON"):
            create_task_plan(brain, store, "目标")
        store.create.assert_not_called()

    def test_invalid_dependency_is_rejected_by_task_store(self):
        brain = Mock(is_configured=True)
        brain.reply.return_value = (
            '{"steps":['
            '{"description":"步骤一","depends_on":[2]},'
            '{"description":"步骤二","depends_on":[1]}]}'
        )
        store = Mock()
        store.create.side_effect = ValueError("步骤依赖不能形成循环")
        with self.assertRaisesRegex(ValueError, "循环"):
            create_task_plan(brain, store, "目标")
        store.create.assert_called_once()

    def test_unconfigured_model_does_not_create_task(self):
        brain = Mock(is_configured=False)
        store = Mock()
        with self.assertRaisesRegex(RuntimeError, "配置模型"):
            create_task_plan(brain, store, "目标")
        brain.reply.assert_not_called()
        store.create.assert_not_called()

    def test_rejects_empty_steps_and_invalid_priority(self):
        for response in ('{"steps":[]}', '{"priority":"critical","steps":[{"description":"做事"}]}'):
            with self.subTest(response=response):
                brain = Mock(is_configured=True)
                brain.reply.return_value = response
                store = Mock()
                with self.assertRaises(ValueError):
                    create_task_plan(brain, store, "目标")
                store.create.assert_not_called()


if __name__ == "__main__":
    unittest.main()
