import unittest
from unittest.mock import Mock

from jarvis_v2.capability_planner import CapabilityPlanner


class CapabilityPlannerTests(unittest.TestCase):
    def setUp(self):
        self.registry = Mock()
        self.registry.model_tool_specs.return_value = [
            {"type": "function", "function": {"name": "read_file", "description": "读取文件"}},
            {"type": "function", "function": {"name": "run_tests", "description": "运行测试"}},
            {"type": "function", "function": {"name": "inspect_file", "description": "检查文件"}},
            {"type": "function", "function": {"name": "prepare_repair_change", "description": "准备待审批的代码变更预览"}},
            {"type": "function", "function": {"name": "prepare_repair_batch", "description": "准备待审批的多文件代码变更批次"}},
        ]
        self.planner = CapabilityPlanner(self.registry)

    def test_routes_only_tools_that_are_registered(self):
        result = self.planner.plan("请检查文件并运行测试")
        names = {tool["name"] for route in result["routes"] for tool in route["tools"]}
        self.assertEqual(result["status"], "routed")
        self.assertIn("run_tests", names)
        self.assertIn("inspect_file", names)
        self.assertNotIn("write_file", names)
        self.assertEqual(set(CapabilityPlanner.selected_tool_names(result)), {"inspect_file", "read_file", "run_tests"})

    def test_capability_development_routes_to_approval_based_repair_tools(self):
        result = self.planner.plan(
            "开发能力：本地浏览器读取；在主人批准具体代码变更后实现能力，并补充针对性测试"
        )
        names = set(CapabilityPlanner.selected_tool_names(result))
        self.assertIn("repair", result["matched_categories"])
        self.assertIn("prepare_repair_change", names)
        self.assertIn("prepare_repair_batch", names)
        self.assertIn("inspect_file", names)
        self.assertIn("run_tests", names)
        self.assertNotIn("write_file", names)

    def test_multi_file_implementation_step_routes_to_batch_approval(self):
        result = self.planner.plan("分析当前项目并制定多文件代码开发方案，识别涉及模块并实现新功能")
        names = set(CapabilityPlanner.selected_tool_names(result))
        self.assertIn("repair", result["matched_categories"])
        self.assertIn("prepare_repair_batch", names)
        self.assertIn("inspect_file", names)
        self.assertIn("run_tests", names)
        self.assertNotIn("write_file", names)

    def test_reports_known_capability_gap_without_inventing_tool(self):
        result = self.planner.plan("请帮我发一封邮件并查看日历会议")
        self.assertEqual(result["status"], "no_match")
        self.assertEqual(set(result["capability_gaps"]), {"email", "calendar"})
        self.assertEqual(result["routes"], [])
        self.assertIsNone(CapabilityPlanner.selected_tool_names(result))

    def test_unknown_goal_returns_no_match_and_prompt_explains_gap(self):
        result = self.planner.plan("帮我设计一个全新的实体机器人动作")
        self.assertEqual(result["status"], "no_match")
        self.assertIn("未识别到明确的本地工具路线", self.planner.prompt_context(result))

    def test_empty_goal_is_rejected(self):
        with self.assertRaises(ValueError):
            self.planner.plan("  ")


if __name__ == "__main__":
    unittest.main()
