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
        store.list_tasks.return_value = []
        store.create.return_value = {"id": "task-1"}
        result = create_task_plan(brain, store, "完成 Windows 任务规划")
        self.assertEqual(result["id"], "task-1")
        store.create.assert_called_once_with(
            "完成 Windows 任务规划", ["只读检查", "设计方案"],
            priority="high", step_dependencies={2: [1]},
        )
        self.assertIn("不得把计划步骤描述成已执行", brain.reply.call_args.args[0][1]["content"])
        prompt = brain.reply.call_args.args[0][1]["content"]
        self.assertIn("互不依赖的只读调查", prompt)
        self.assertIn("不要把所有步骤机械地串成一条链", prompt)
        self.assertIn("依赖只影响调度", prompt)

    def test_plan_can_require_owner_approved_document_delivery(self):
        brain = Mock(is_configured=True)
        brain.reply.return_value = (
            '{"steps":[{"description":"生成并交付报告","depends_on":[],'
            '"required_evidence":["document_delivery"]}]}'
        )
        store = Mock()
        store.list_tasks.return_value = []
        store.create.return_value = {"id": "task-document"}
        result = create_task_plan(brain, store, "生成研究报告")
        self.assertEqual(result["id"], "task-document")
        store.create.assert_called_once_with(
            "生成研究报告", ["生成并交付报告"],
            priority="normal", step_dependencies={},
            step_evidence_requirements={1: ["document_delivery"]},
        )
        self.assertIn("document_delivery", brain.reply.call_args.args[0][1]["content"])

    def test_plan_can_require_document_structure_evidence(self):
        brain = Mock(is_configured=True)
        brain.reply.return_value = (
            '{"steps":[{"description":"核验报告章节","depends_on":[],'
            '"required_evidence":["document_structure"]}]}'
        )
        store = Mock()
        store.list_tasks.return_value = []
        store.create.return_value = {"id": "task-document-structure"}
        result = create_task_plan(brain, store, "生成完整研究报告")
        self.assertEqual(result["id"], "task-document-structure")
        store.create.assert_called_once_with(
            "生成完整研究报告", ["核验报告章节"],
            priority="normal", step_dependencies={},
            step_evidence_requirements={1: ["document_structure"]},
        )

    def test_plan_rejects_unknown_required_evidence(self):
        brain = Mock(is_configured=True)
        brain.reply.return_value = (
            '{"steps":[{"description":"生成报告","required_evidence":["invented"]}]}'
        )
        store = Mock()
        store.list_tasks.return_value = []
        with self.assertRaisesRegex(ValueError, "必需证据格式无效"):
            create_task_plan(brain, store, "生成研究报告")
        store.create.assert_not_called()

    def test_reuses_existing_active_task_for_same_normalized_goal(self):
        brain = Mock(is_configured=True)
        store = Mock()
        store.list_tasks.return_value = [{"id": "existing-task", "goal": "完成 Windows 任务规划", "status": "in_progress", "steps": []}]
        result = create_task_plan(brain, store, "  完成   Windows 任务规划  ")
        self.assertEqual(result["id"], "existing-task")
        self.assertTrue(result["_reused"])
        brain.reply.assert_not_called()
        store.create.assert_not_called()

    def test_completed_task_does_not_block_a_new_plan(self):
        brain = Mock(is_configured=True)
        brain.reply.return_value = '{"steps":[{"description":"重新检查"}]}'
        store = Mock()
        store.list_tasks.return_value = []
        store.list_tasks.return_value = [{"id": "completed-task", "goal": "目标", "status": "completed"}]
        store.create.return_value = {"id": "new-task"}
        result = create_task_plan(brain, store, "目标")
        self.assertEqual(result["id"], "new-task")
        store.create.assert_called_once()
    def test_invalid_json_does_not_create_task(self):
        brain = Mock(is_configured=True)
        brain.reply.return_value = "这不是 JSON"
        store = Mock()
        store.list_tasks.return_value = []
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
        store.list_tasks.return_value = []
        store.create.side_effect = ValueError("步骤依赖不能形成循环")
        with self.assertRaisesRegex(ValueError, "循环"):
            create_task_plan(brain, store, "目标")
        store.create.assert_called_once()

    def test_unconfigured_model_does_not_create_task(self):
        brain = Mock(is_configured=False)
        store = Mock()
        store.list_tasks.return_value = []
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
                store.list_tasks.return_value = []
                with self.assertRaises(ValueError):
                    create_task_plan(brain, store, "目标")
                store.create.assert_not_called()


if __name__ == "__main__":
    unittest.main()
