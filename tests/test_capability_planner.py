import unittest
from unittest.mock import Mock

from jarvis_v2.capability_planner import CapabilityPlanner


class CapabilityPlannerTests(unittest.TestCase):
    def setUp(self):
        self.registry = Mock()
        self.registry.model_tool_specs.return_value = [
            {"type": "function", "function": {"name": "read_file", "description": "读取文件"}},
            {"type": "function", "function": {"name": "search_files", "description": "搜索工作区文件"}},
            {"type": "function", "function": {"name": "analyze_project", "description": "分析项目结构"}},
            {"type": "function", "function": {"name": "workspace_evidence_brief", "description": "构建工作区结构和关键词搜索证据简报"}},
            {"type": "function", "function": {"name": "workspace", "description": "查看工作区目录"}},
            {"type": "function", "function": {"name": "run_tests", "description": "运行测试"}},
            {"type": "function", "function": {"name": "calc", "description": "计算数学表达式"}},
            {"type": "function", "function": {"name": "inspect_file", "description": "检查文件"}},
            {"type": "function", "function": {"name": "prepare_repair_change", "description": "准备待审批的代码变更预览"}},
            {"type": "function", "function": {"name": "prepare_repair_batch", "description": "准备待审批的多文件变更批次"}},
            {"type": "function", "function": {"name": "prepare_document_delivery", "description": "准备待审批的独立文档交付"}},
            {"type": "function", "function": {"name": "verify_file_deliverables", "description": "只读核验已批准的文件交付哈希"}},
            {"type": "function", "function": {"name": "preview_file_change", "description": "预览文件变更"}},
            {"type": "function", "function": {"name": "browser_navigate", "description": "打开浏览器网页"}},
            {"type": "function", "function": {"name": "browser_inspect", "description": "检查当前网页"}},
            {"type": "function", "function": {"name": "browser_inspect_controls", "description": "检查网页可见控件"}},
            {"type": "function", "function": {"name": "browser_click_link", "description": "点击指定链接"}},
            {"type": "function", "function": {"name": "read_webpage", "description": "读取公开网页"}},
            {"type": "function", "function": {"name": "open_url", "description": "打开网页"}},
            {"type": "function", "function": {"name": "close_browser", "description": "关闭浏览器"}},
            {"type": "function", "function": {"name": "list_applications", "description": "列出允许启动的 Windows 应用"}},
            {"type": "function", "function": {"name": "open_application", "description": "启动允许的 Windows 应用"}},
            {"type": "function", "function": {"name": "copy_to_clipboard", "description": "按主人明确指令复制内容到本机剪贴板"}},
        ]
        self.planner = CapabilityPlanner(self.registry)

    def test_routes_project_reconnaissance_to_loaded_workspace_evidence_capability(self):
        self.registry.model_tool_specs.return_value.append({
            "type": "function",
            "function": {
                "name": "workspace_evidence_brief",
                "description": "构建工作区结构和关键词搜索证据简报",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
            },
        })
        self.registry._dynamic_tool_names = {"workspace_evidence_brief"}
        self.registry._dynamic_capability_ids = {"workspace_evidence_brief": "workspace_evidence"}
        result = self.planner.plan("请分析项目结构并搜索代码中的 CapabilityPlanner")
        names = set(CapabilityPlanner.selected_tool_names(result))
        self.assertIn("project_analysis", result["matched_categories"])
        self.assertIn("file_search", result["matched_categories"])
        self.assertIn("workspace_evidence_brief", names)

    def test_routes_only_tools_that_are_registered(self):
        result = self.planner.plan("请检查文件并运行测试")
        names = {tool["name"] for route in result["routes"] for tool in route["tools"]}
        self.assertEqual(result["status"], "routed")
        self.assertIn("run_tests", names)
        self.assertIn("inspect_file", names)
        self.assertNotIn("write_file", names)
        self.assertEqual(set(CapabilityPlanner.selected_tool_names(result)), {"inspect_file", "read_file", "run_tests"})

    def test_owner_approved_evidence_steps_cannot_route_to_mutating_tools(self):
        result = self.planner.plan("修复代码并读取文件，运行测试，打开应用")
        names = set(CapabilityPlanner.selected_tool_names(
            result, {"execution_policy": "read_only_evidence"},
        ))
        self.assertTrue(names)
        self.assertTrue(names.issubset({
            "workspace", "read_file", "search_files", "inspect_file",
            "analyze_project", "browser_inspect", "browser_inspect_controls",
            "get_browser_task_context", "verify_browser_evidence",
            "verify_file_deliverables", "verify_file_content_expectation",
            "search_memory", "search_facts", "related_facts", "time", "calc",
        }))
        self.assertNotIn("run_tests", names)
        self.assertNotIn("prepare_repair_change", names)
        self.assertNotIn("open_application", names)
        self.assertNotIn("browser_click_link", names)

    def test_read_only_evidence_policy_uses_only_registered_inspection_tools_without_keyword_route(self):
        result = self.planner.plan("请执行一项没有明确路由的只读调查")
        names = set(CapabilityPlanner.selected_tool_names(
            result, {"execution_policy": "read_only_evidence"},
        ))
        self.assertTrue(names)
        self.assertTrue(names.issubset({
            "workspace", "read_file", "search_files", "inspect_file",
            "analyze_project", "browser_inspect", "browser_inspect_controls",
            "get_browser_task_context", "verify_browser_evidence",
            "verify_file_deliverables", "verify_file_content_expectation",
            "search_memory", "search_facts", "related_facts", "time", "calc",
        }))
        self.assertNotIn("write_file", names)
        self.assertNotIn("run_tests", names)
        self.assertNotIn("open_application", names)

    def test_owner_approved_repair_proposal_policy_only_allows_batch_preparation_and_inspection(self):
        result = self.planner.plan("请修改多个代码文件并补充测试")
        names = set(CapabilityPlanner.selected_tool_names(
            result, {"execution_policy": "owner_approved_repair_proposal"},
        ))
        self.assertIn("inspect_file", names)
        self.assertIn("prepare_repair_batch", names)
        self.assertNotIn("write_file", names)
        self.assertNotIn("prepare_repair_change", names)
        self.assertNotIn("run_tests", names)
        self.assertNotIn("open_application", names)

    def test_capability_development_routes_to_approval_based_repair_tools(self):
        result = self.planner.plan(
            "开发能力：本地浏览器读取；在主人批准具体代码变更后实现能力，并补充针对性测试"
        )
        names = set(CapabilityPlanner.selected_tool_names(result))
        self.assertIn("repair", result["matched_categories"])
        self.assertIn("prepare_repair_change", names)
        self.assertIn("inspect_file", names)
        self.assertIn("run_tests", names)
        self.assertNotIn("write_file", names)

    def test_code_repair_route_includes_multi_file_batch_tool(self):
        result = self.planner.plan("修复这个功能，可能需要同时修改多个代码文件")
        names = set(CapabilityPlanner.selected_tool_names(result))
        self.assertIn("repair", result["matched_categories"])
        self.assertIn("prepare_repair_batch", names)

    def test_routes_file_deliverable_verification_to_read_only_tool(self):
        result = self.planner.plan("核验文件哈希是否仍与批准版本一致")
        names = set(CapabilityPlanner.selected_tool_names(result))
        self.assertIn("file_change", result["matched_categories"])
        self.assertIn("verify_file_deliverables", names)

    def test_routes_multi_file_development_to_batch_approval_tool(self):
        result = self.planner.plan("请同时修改多个文件并创建文件")
        names = set(CapabilityPlanner.selected_tool_names(result))
        self.assertIn("file_change", result["matched_categories"])
        self.assertIn("prepare_repair_batch", names)

    def test_routes_file_output_to_owner_reviewed_change_tools(self):
        result = self.planner.plan("请将研究结果保存到文件并生成报告")
        names = set(CapabilityPlanner.selected_tool_names(result))
        self.assertIn("file_change", result["matched_categories"])
        self.assertTrue({
            "inspect_file", "read_file", "preview_file_change", "prepare_repair_change",
        }.issubset(names))
        self.assertNotIn("write_file", names)

    def test_routes_web_research_and_file_output_as_a_multi_tool_workflow(self):
        result = self.planner.plan("读取网页资料并把研究结果保存到文件")
        names = set(CapabilityPlanner.selected_tool_names(result))
        self.assertIn("browser", result["matched_categories"])
        self.assertIn("file_change", result["matched_categories"])
        self.assertIn("browser_navigate", names)
        self.assertIn("read_webpage", names)
        self.assertIn("prepare_repair_change", names)
        self.assertNotIn("write_file", names)


    def test_routes_markdown_and_csv_document_delivery_language(self):
        for goal in (
            "把调研结果整理成 Markdown 文档",
            "将资料汇总并导出为 CSV",
            "生成 JSON 格式的研究报告",
        ):
            with self.subTest(goal=goal):
                result = self.planner.plan(goal)
                names = set(CapabilityPlanner.selected_tool_names(result))
                self.assertIn("file_change", result["matched_categories"])
                self.assertTrue({
                    "inspect_file", "preview_file_change", "prepare_repair_change",
                    "prepare_document_delivery",
                }.issubset(names))
                self.assertNotIn("write_file", names)

    def test_routes_web_research_synonyms_with_document_output(self):
        result = self.planner.plan("调研公开网页资料，并整理成 Markdown 文档")
        names = set(CapabilityPlanner.selected_tool_names(result))
        self.assertIn("browser", result["matched_categories"])
        self.assertIn("file_change", result["matched_categories"])
        self.assertIn("browser_navigate", names)
        self.assertIn("read_webpage", names)
        self.assertIn("prepare_repair_change", names)
        self.assertIn("prepare_document_delivery", names)

    def test_routes_browser_goals_to_real_browser_tools(self):
        result = self.planner.plan("请打开浏览器网页并检查当前页面，再点击继续链接")
        names = set(CapabilityPlanner.selected_tool_names(result))
        self.assertIn("browser", result["matched_categories"])
        self.assertTrue({
            "browser_navigate", "browser_inspect", "browser_inspect_controls", "browser_click_link",
        }.issubset(names))
        self.assertNotIn("browser", result["capability_gaps"])

    def test_reports_known_capability_gap_without_inventing_tool(self):
        result = self.planner.plan("请帮我发一封邮件并查看日历会议")
        self.assertEqual(result["status"], "no_match")
        self.assertEqual(set(result["capability_gaps"]), {"email", "calendar"})
        self.assertEqual(result["routes"], [])
        self.assertEqual(CapabilityPlanner.selected_tool_names(result), [])

    def test_mixed_supported_and_unsupported_goal_keeps_only_supported_route(self):
        result = self.planner.plan("请帮我发一封邮件，再计算 2+2")
        selected = CapabilityPlanner.selected_tool_names(result)
        self.assertIn("email", result["capability_gaps"])
        self.assertEqual(selected, ["calc"])

    def test_routes_common_readme_phrasings_to_file_tools(self):
        for goal in ("帮我读一下 README", "打开 README 看看", "阅读 README 文件"):
            with self.subTest(goal=goal):
                result = self.planner.plan(goal)
                names = set(CapabilityPlanner.selected_tool_names(result))
                self.assertIn("file_read", result["matched_categories"])
                self.assertTrue({"read_file", "inspect_file"}.issubset(names))

    def test_routes_project_directory_phrasings_to_project_tools(self):
        for goal in ("查看项目目录有哪些文件", "列出项目文件", "看看仓库结构"):
            with self.subTest(goal=goal):
                result = self.planner.plan(goal)
                names = set(CapabilityPlanner.selected_tool_names(result))
                self.assertIn("project_analysis", result["matched_categories"])
                self.assertTrue({"analyze_project", "workspace"}.issubset(names))

    def test_routes_code_search_phrasings_to_search_tool(self):
        for goal in ("搜索代码里有没有调用入口", "查找函数定义", "搜一下代码"):
            with self.subTest(goal=goal):
                result = self.planner.plan(goal)
                names = set(CapabilityPlanner.selected_tool_names(result))
                self.assertIn("file_search", result["matched_categories"])
                self.assertIn("search_files", names)

    def test_routes_web_research_phrasings_to_browser_tools(self):
        for goal in ("帮我网上查一下这个问题", "搜索互联网相关资料", "查资料并做个调研"):
            with self.subTest(goal=goal):
                result = self.planner.plan(goal)
                names = set(CapabilityPlanner.selected_tool_names(result))
                self.assertIn("browser", result["matched_categories"])
                self.assertIn("read_webpage", names)

    def test_unknown_goal_returns_no_match_and_prompt_explains_gap(self):
        result = self.planner.plan("帮我设计一个全新的实体机器人动作")
        self.assertEqual(result["status"], "no_match")
        self.assertIn("未识别到明确的本地工具路线", self.planner.prompt_context(result))

    def test_empty_goal_is_rejected(self):
        with self.assertRaises(ValueError):
            self.planner.plan("  ")


    def test_routes_windows_application_launch_requests_to_allowlisted_tools(self):
        for goal in (
            "请打开计算器",
            "启动 Windows 记事本",
            "帮我打开应用程序",
            "launch app",
        ):
            with self.subTest(goal=goal):
                result = self.planner.plan(goal)
                names = set(CapabilityPlanner.selected_tool_names(result))
                self.assertIn("application_control", result["matched_categories"])
                self.assertTrue({"list_applications", "open_application"}.issubset(names))

    def test_application_route_exposes_only_registered_application_tools(self):
        self.registry.model_tool_specs.return_value = [
            {"type": "function", "function": {"name": "open_application", "description": "启动允许的 Windows 应用"}},
        ]
        result = self.planner.plan("请打开计算器")
        self.assertEqual(CapabilityPlanner.selected_tool_names(result), ["open_application"])


    def test_routes_only_explicit_clipboard_requests_to_clipboard_tool(self):
        for goal in (
            "请把这段内容复制到剪贴板",
            "将结果放到剪贴板",
            "copy this to clipboard",
        ):
            with self.subTest(goal=goal):
                result = self.planner.plan(goal)
                self.assertIn("clipboard", result["matched_categories"])
                self.assertEqual(
                    CapabilityPlanner.selected_tool_names(result),
                    ["copy_to_clipboard"],
                )

    def test_generic_copy_request_does_not_route_to_clipboard(self):
        result = self.planner.plan("请复制这段文字")
        self.assertNotIn("clipboard", result["matched_categories"])
        self.assertNotIn("copy_to_clipboard", CapabilityPlanner.selected_tool_names(result) or [])

    def test_clipboard_route_does_not_expose_unregistered_tool(self):
        self.registry.model_tool_specs.return_value = []
        result = self.planner.plan("请把这段内容复制到剪贴板")
        self.assertEqual(result["status"], "no_match")
        self.assertEqual(CapabilityPlanner.selected_tool_names(result), None)


    def test_routes_natural_word_order_for_allowlisted_windows_app_launches(self):
        for goal in (
            "帮我把计算器打开",
            "请把记事本启动一下",
            "运行任务管理器",
            "调出文件资源管理器",
            "Please launch Windows Terminal",
            "open Paint",
        ):
            with self.subTest(goal=goal):
                result = self.planner.plan(goal)
                names = set(CapabilityPlanner.selected_tool_names(result))
                self.assertIn("application_control", result["matched_categories"])
                self.assertTrue({"list_applications", "open_application"}.issubset(names))
                self.assertNotIn("calc", names)

    def test_app_name_without_launch_intent_does_not_trigger_application_tools(self):
        result = self.planner.plan("我平时经常使用计算器")
        self.assertNotIn("application_control", result["matched_categories"])
        self.assertNotIn("open_application", CapabilityPlanner.selected_tool_names(result) or [])



    def test_loaded_capability_tools_are_visible_to_planning_and_prompt_context(self):
        self.registry.model_tool_specs.return_value.append({
            "type": "function",
            "function": {
                "name": "hello_world",
                "description": "向指定对象问好",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": True},
            },
        })
        self.registry._dynamic_tool_names = {"hello_world"}
        self.registry._dynamic_capability_ids = {"hello_world": "email"}
        result = self.planner.plan("请帮我发一封邮件并计算 2+2")
        self.assertEqual(result["capability_gaps"], [])
        self.assertIn("calc", CapabilityPlanner.selected_tool_names(result))
        self.assertIn("hello_world", CapabilityPlanner.selected_tool_names(result))
        self.assertEqual(
            result["registered_capability_tools"],
            [{"name": "hello_world", "capability_id": "email", "description": "向指定对象问好"}],
        )
        context = self.planner.prompt_context(result)
        self.assertIn("已加载的主人批准扩展能力", context)
        self.assertIn("hello_world", context)



if __name__ == "__main__":
    unittest.main()
