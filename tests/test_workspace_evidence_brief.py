import unittest

from capabilities.workspace_evidence_brief import invoke


class FakeContext:
    def __init__(self):
        self.calls = []

    def call_tool(self, name, argument=""):
        self.calls.append((name, argument))
        return {
            "workspace": "项目目录概览",
            "analyze_project": "静态结构分析",
            "search_files": "src/example.py:12: matched text",
        }[name]


class WorkspaceEvidenceBriefTests(unittest.TestCase):
    def test_collects_read_only_project_evidence_in_order(self):
        context = FakeContext()
        result = invoke({"query": "CapabilityPlanner"}, context)
        self.assertEqual(
            context.calls,
            [
                ("workspace", ""),
                ("analyze_project", ""),
                ("search_files", "CapabilityPlanner"),
            ],
        )
        self.assertIn("项目目录概览", result)
        self.assertIn("静态结构分析", result)
        self.assertIn("src/example.py:12", result)
        self.assertIn("不可信项目数据", result)
        self.assertIn("inspect_file", result)

    def test_rejects_blank_query_without_inspecting_workspace(self):
        context = FakeContext()
        with self.assertRaisesRegex(ValueError, "不能为空"):
            invoke({"query": "   "}, context)
        self.assertEqual(context.calls, [])

    def test_bounds_large_tool_outputs(self):
        class LargeContext(FakeContext):
            def call_tool(self, name, argument=""):
                self.calls.append((name, argument))
                return "x" * 30000

        result = invoke({"query": "large"}, LargeContext())
        self.assertLess(len(result), 17000)
        self.assertIn("后续内容已截断", result)


if __name__ == "__main__":
    unittest.main()
