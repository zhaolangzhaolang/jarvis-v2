"""Tests for model-facing tool registry argument routing."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_v2.tools import ToolRegistry
from jarvis_v2.capability_planner import CapabilityPlanner
from jarvis_v2.browser_controller import compute_control_snapshot_id
from jarvis_v2.memory import Memory
from jarvis_v2.tasks import TaskStore


class ToolRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tools = ToolRegistry()

    def test_create_task_exposes_explicit_dependency_graph(self):
        import json

        result = json.loads(self.tools.call_from_model(
            "create_task",
            {
                "goal": "Collect information then prepare a report",
                "steps": ["Read source material", "Inspect local notes", "Prepare report"],
                "step_dependencies": {"3": [1, 2]},
            },
        ))
        self.assertEqual(result["steps"][2]["depends_on"], [1, 2])
        self.assertEqual(result["steps"][0]["depends_on"], [])
        spec = next(
            item["function"] for item in self.tools.model_tool_specs()
            if item["function"]["name"] == "create_task"
        )
        self.assertIn("step_dependencies", spec["parameters"]["properties"])
        self.assertFalse(spec["parameters"]["additionalProperties"])

    def test_create_task_accepts_step_evidence_requirements(self):
        import json

        result = json.loads(self.tools.call_from_model(
            "create_task",
            {
                "goal": "研究公开资料并生成结论",
                "steps": ["读取网页来源", "交付文件", "检查内容", "整理结论"],
                "step_evidence_requirements": {
                    "1": ["webpage_read"], "2": ["file_batch"], "3": ["file_content"],
                },
            },
        ))
        self.assertEqual(result["steps"][0]["required_evidence"], ["webpage_read"])
        self.assertEqual(result["steps"][1]["required_evidence"], ["file_batch"])
        self.assertEqual(result["steps"][2]["required_evidence"], ["file_content"])
        self.assertNotIn("required_evidence", result["steps"][3])
        spec = next(
            item["function"] for item in self.tools.model_tool_specs()
            if item["function"]["name"] == "create_task"
        )
        self.assertIn("step_evidence_requirements", spec["parameters"]["properties"])
        self.assertIn(
            "file_batch",
            spec["parameters"]["properties"]["step_evidence_requirements"]["additionalProperties"]["items"]["enum"],
        )
        self.assertIn(
            "file_content",
            spec["parameters"]["properties"]["step_evidence_requirements"]["additionalProperties"]["items"]["enum"],
        )

    def test_owner_confirmed_file_content_check_is_read_only_and_batch_bound(self):
        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            task = store.create("核验交付报告", ["检查报告"])
            expectation = store.set_file_content_expectation(
                task["id"], 1, "reports/final.md", "关键结论已核实",
            )
            content = "# 报告\n\n关键结论已核实。\n"
            digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
            data = store._read()
            data[0]["steps"][0]["owner_approved_repair_batches"] = [{
                "batch_id": "batch-1",
                "status": "verified",
                "files": [{
                    "path": "reports/final.md", "proposed_sha256": digest,
                    "write_status": "written",
                }],
                "latest_verification": {
                    "status": "matched",
                    "files": [{
                        "path": "reports/final.md", "status": "matched",
                        "current_sha256": digest,
                    }],
                },
            }]
            store._write(data)
            tools = ToolRegistry(task_store=store)
            with patch.object(
                tools, "inspect_file",
                return_value=f"文件：reports/final.md\nSHA-256：{digest}\n--- 文件内容开始 ---\n{content}\n--- 文件内容结束 ---",
            ):
                result = json.loads(tools.call_from_model(
                    "verify_file_content_expectation",
                    {"task_id": task["id"], "step_index": 1},
                ))
                direct_result = json.loads(tools.call(
                    "verify_file_content_expectation",
                    {"task_id": task["id"], "step_index": 1},
                ))
            self.assertEqual(result["status"], "matched")
            self.assertEqual(direct_result["status"], "matched")
            self.assertEqual(direct_result["expectation_id"], expectation["id"])
            self.assertEqual(result["expectation_id"], expectation["id"])
            self.assertEqual(result["batch_id"], "batch-1")
            self.assertTrue(result["read_only"])
            self.assertFalse(result["task_completion_authorized"])
            self.assertNotIn(content, json.dumps(result))
            self.assertEqual(store.get(task["id"])["steps"][0]["status"], "pending")
            spec = next(
                item["function"] for item in tools.model_tool_specs()
                if item["function"]["name"] == "verify_file_content_expectation"
            )
            self.assertEqual(spec["parameters"]["required"], ["task_id", "step_index"])
            self.assertFalse(spec["parameters"]["additionalProperties"])

    def test_owner_confirmed_file_content_check_rejects_changed_file_hash(self):
        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            task = store.create("核验交付报告", ["检查报告"])
            store.set_file_content_expectation(task["id"], 1, "report.md", "必须出现")
            digest = "a" * 64
            data = store._read()
            data[0]["steps"][0]["owner_approved_repair_batches"] = [{
                "batch_id": "batch-1", "status": "verified",
                "files": [{
                    "path": "report.md", "proposed_sha256": digest,
                    "write_status": "written",
                }],
                "latest_verification": {
                    "status": "matched",
                    "files": [{
                        "path": "report.md", "status": "matched",
                        "current_sha256": digest,
                    }],
                },
            }]
            store._write(data)
            tools = ToolRegistry(task_store=store)
            with patch.object(tools, "inspect_file", return_value=f"SHA-256：{'b' * 64}"):
                result = json.loads(tools.verify_file_content_expectation(task["id"], 1))
            self.assertEqual(result["status"], "inconclusive")
            self.assertIn("哈希", result["reason"])
            self.assertEqual(store.get(task["id"])["steps"][0]["status"], "pending")

    def test_create_task_rejects_invalid_dependency_graph(self):
        with self.assertRaisesRegex(ValueError, "不能形成循环"):
            self.tools.call_from_model(
                "create_task",
                {
                    "goal": "Invalid plan",
                    "steps": ["A", "B"],
                    "step_dependencies": {"1": [2], "2": [1]},
                },
            )

    def test_browser_control_inspection_is_registered_and_read_only(self):
        self.assertIn("browser_inspect_controls", self.tools.names())
        with patch.object(
            self.tools.browser, "inspect_controls",
            return_value='{"status":"controls_inspected","controls":[]}',
        ) as inspect:
            result = self.tools.call_from_model("browser_inspect_controls", {})
        self.assertIn("controls_inspected", result)
        inspect.assert_called_once_with()
        spec = next(
            item["function"] for item in self.tools.model_tool_specs()
            if item["function"]["name"] == "browser_inspect_controls"
        )
        self.assertFalse(spec["parameters"]["additionalProperties"])
        self.assertEqual(spec["parameters"]["properties"], {})

    def test_browser_action_plan_is_queued_for_owner_review_one_step_at_a_time(self):
        import json
        controls = [{
            "index": 1, "tag": "input", "id": "email", "type": "email",
            "label": "Email", "name": "email", "placeholder": "",
            "disabled": False, "required": False, "role": "",
        }]
        snapshot = json.dumps({
            "status": "controls_inspected",
            "url": "https://example.com",
            "controls": controls,
            "controls_truncated": False,
            "snapshot_id": compute_control_snapshot_id("https://example.com", controls),
        })
        with patch.object(self.tools.browser, "inspect_controls", return_value=snapshot):
            plan = json.loads(self.tools.call_from_model(
                "prepare_browser_action_plan",
                {"actions": [{"action": "fill_text", "control_index": 1, "value": "owner@example.com"}]},
            ))
            self.assertEqual(plan["status"], "plan_prepared")
            queued = json.loads(self.tools.take_pending_browser_action_plan())
            self.assertEqual(queued["plan_id"], plan["plan_id"])
            self.assertEqual(
                json.loads(self.tools.take_pending_browser_action_plan())["status"],
                "no_plan",
            )
            with self.assertRaisesRegex(ValueError, "一次只接受一个"):
                self.tools.prepare_browser_action_plan([
                    {"action": "fill_text", "control_index": 1, "value": "a"},
                    {"action": "fill_text", "control_index": 2, "value": "b"},
                ])

        self.assertNotIn("browser_fill_text_approved", self.tools.names())
        specs = {item["function"]["name"]: item["function"]
                 for item in self.tools.model_tool_specs()}
        self.assertEqual(
            specs["prepare_browser_action_plan"]["parameters"]["properties"]["actions"]["maxItems"],
            1,
        )

    def test_model_can_search_persistent_conversation_memory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            memory.add("user", "Jarvis project milestone Alpha")
            tools = ToolRegistry(memory=memory)

            result = tools.call_from_model("search_memory", {"query": "milestone Alpha"})

        self.assertIn("Jarvis project milestone Alpha", result)
        self.assertIn("search_memory", tools.names())
        specs = {item["function"]["name"] for item in tools.model_tool_specs()}
        self.assertIn("search_memory", specs)

    def test_model_can_request_a_bounded_memory_search_limit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            for index in range(8):
                memory.add("user", f"JARVIS milestone {index}")
            tools = ToolRegistry(memory=memory)

            result = tools.call_from_model(
                "search_memory", {"query": "JARVIS milestone", "limit": 3}
            )

        import json
        self.assertEqual(len(json.loads(result)), 3)
        spec = next(item["function"] for item in tools.model_tool_specs()
                    if item["function"]["name"] == "search_memory")
        self.assertEqual(spec["parameters"]["properties"]["limit"]["maximum"], 20)

    def test_model_memory_tool_creates_proposal_but_does_not_write_fact(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            tools = ToolRegistry(memory=memory)
            proposal_text = tools.call_from_model(
                "remember_fact",
                {"key": "jarvis_platform", "content": "Windows is the primary development platform"},
            )
            found = tools.call_from_model(
                "search_facts", {"query": "primary development"}
            )

            self.assertIn("长期记忆新增提案（尚未写入）", proposal_text)
            self.assertIn("/fact-approve ", proposal_text)
            self.assertEqual(found, "[]")
            self.assertIsNone(memory.get_fact("jarvis_platform"))
            approval_id = proposal_text.split("/fact-approve ", 1)[1].split()[0]
            approved = memory.approve_fact_update(approval_id)
            found_after_approval = tools.call_from_model(
                "search_facts", {"query": "primary development"}
            )

        self.assertEqual(approved["status"], "created")
        self.assertIn("Windows is the primary development platform", found_after_approval)
        specs = {item["function"]["name"] for item in tools.model_tool_specs()}
        self.assertIn("remember_fact", specs)
        self.assertIn("search_facts", specs)

    def test_model_fact_tools_validate_argument_types(self) -> None:
        tools = ToolRegistry()
        with self.assertRaisesRegex(ValueError, "必须是文本"):
            tools.call_from_model("remember_fact", {"key": 1, "content": "value"})
        with self.assertRaisesRegex(ValueError, "必须是文本"):
            tools.call_from_model("search_facts", {"query": 123})

    def test_memory_search_tool_rejects_non_text_query(self) -> None:
        tools = ToolRegistry()
        with self.assertRaisesRegex(ValueError, "必须是文本"):
            tools.call_from_model("search_memory", {"query": 123})

    def test_memory_tools_fail_explicitly_when_memory_is_unavailable(self) -> None:
        tools = ToolRegistry()
        calls = [
            ("search_memory", {"query": "project goal"}),
            ("remember_fact", {"key": "project_goal", "content": "Build JARVIS"}),
            ("search_facts", {"query": "project goal"}),
            ("related_facts", {"key": "project_goal"}),
        ]

        for name, arguments in calls:
            with self.subTest(tool=name):
                with self.assertRaisesRegex(RuntimeError, "持久化记忆当前不可用"):
                    tools.call_from_model(name, arguments)

    def test_inspect_file_call_records_digest_metadata(self) -> None:
        result = f"文件：src/sample.py\nSHA-256：{'e' * 64}\n--- 文件内容开始 ---\nsource"
        with patch("jarvis_v2.tools.inspect_workspace_file", return_value=result):
            with patch("jarvis_v2.tools.record_repair_tool_event") as record:
                self.assertEqual(self.tools.call("inspect_file", "src/sample.py"), result)
        record.assert_called_once_with("inspect_file", {"path": "src/sample.py"}, result)

    def test_preview_file_change_is_registered_and_routed(self) -> None:
        self.assertIn("preview_file_change", self.tools.names())
        with patch("jarvis_v2.tools.preview_workspace_file_change", return_value='{"write_performed": false}') as preview:
            result = self.tools.call_from_model(
                "preview_file_change",
                {"path": "src/sample.py", "content": "new", "expected_sha256": "a" * 64},
            )
        self.assertIn("write_performed", result)
        preview.assert_called_once_with("src/sample.py", "new", "a" * 64)

    def test_write_file_registry_call_routes_all_required_arguments(self) -> None:
        arguments = {
            "path": "src/sample.py",
            "content": "updated = True\n",
            "expected_sha256": "a" * 64,
        }
        with patch("jarvis_v2.tools.write_workspace_file", return_value="written") as write:
            result = self.tools.call("write_file", arguments)
        self.assertEqual(result, "written")
        write.assert_called_once_with(
            "src/sample.py", "updated = True\n", "a" * 64
        )

    def test_write_file_rejects_legacy_string_argument(self) -> None:
        with self.assertRaisesRegex(ValueError, "参数对象"):
            self.tools.call("write_file", "src/sample.py")

    def test_write_file_requires_hash_in_registry_call(self) -> None:
        with self.assertRaisesRegex(ValueError, "expected_sha256"):
            self.tools.call(
                "write_file",
                {"path": "src/sample.py", "content": "updated"},
            )

    def test_model_schema_does_not_expose_direct_file_writes(self) -> None:
        names = {item["function"]["name"] for item in self.tools.model_tool_specs()}
        self.assertNotIn("write_file", names)
        self.assertIn("prepare_repair_change", names)
        spec = next(item["function"] for item in self.tools.model_tool_specs()
                    if item["function"]["name"] == "prepare_repair_change")
        self.assertIn("test_target", spec["parameters"]["required"])
        self.assertFalse(spec["parameters"]["additionalProperties"])

    def test_model_can_only_stage_a_repair_for_owner_approval(self) -> None:
        with patch("jarvis_v2.tools.prepare_repair_change", return_value='{"status":"awaiting_owner_approval"}') as prepare:
            result = self.tools.call_from_model(
                "prepare_repair_change",
                {"path": "src/sample.py", "content": "new", "expected_sha256": "a" * 64, "test_target": "test_sample.py::Sample::test_value"},
            )
        self.assertIn("awaiting_owner_approval", result)
        prepare.assert_called_once_with("src/sample.py", "new", "a" * 64, "test_sample.py::Sample::test_value")

    def test_model_can_stage_new_file_creation_with_explicit_sentinel(self) -> None:
        with patch("jarvis_v2.tools.prepare_repair_change", return_value='{"status":"awaiting_owner_approval"}') as prepare:
            result = self.tools.call_from_model(
                "prepare_repair_change",
                {"path": "src/new_module.py", "content": "VALUE = 1\n", "expected_sha256": "NEW_FILE", "test_target": "all"},
            )
        self.assertIn("awaiting_owner_approval", result)
        prepare.assert_called_once_with("src/new_module.py", "VALUE = 1\n", "NEW_FILE", "all")
        spec = next(item["function"] for item in self.tools.model_tool_specs() if item["function"]["name"] == "prepare_repair_change")
        self.assertIn("NEW_FILE", spec["description"])

    def test_model_can_stage_a_multi_file_repair_batch(self) -> None:
        changes = [
            {"path": "src/a.py", "content": "A = 1\\n", "expected_sha256": "a" * 64},
            {"path": "src/b.py", "content": "B = 2\\n", "expected_sha256": "NEW_FILE"},
        ]
        with patch("jarvis_v2.tools.prepare_repair_batch", return_value='{"status":"awaiting_owner_approval"}') as prepare:
            result = self.tools.call_from_model(
                "prepare_repair_batch", {"changes": changes, "test_target": "all"}
            )
        self.assertIn("awaiting_owner_approval", result)
        prepare.assert_called_once_with(changes, "all")
        spec = next(item["function"] for item in self.tools.model_tool_specs()
                    if item["function"]["name"] == "prepare_repair_batch")
        self.assertEqual(spec["parameters"]["properties"]["changes"]["maxItems"], 20)
        self.assertIn("/approve-repair-batch", spec["description"])

    def test_model_direct_write_call_is_rejected(self) -> None:
        with self.assertRaisesRegex(KeyError, "未授权"):
            self.tools.call_from_model(
                "write_file",
                {"path": "src/sample.py", "content": "new", "expected_sha256": "a" * 64},
            )

    def test_repair_pattern_search_is_registered_for_model_calls(self) -> None:
        self.assertIn("find_repair_patterns", self.tools.names())
        with patch("jarvis_v2.tools.find_repair_patterns", return_value="[]") as search:
            self.assertEqual(
                self.tools.call_from_model("find_repair_patterns", {"query": "AssertionError"}),
                "[]",
            )
        search.assert_called_once_with("AssertionError")

    def test_repair_plan_tool_is_registered_and_routed(self) -> None:
        self.assertIn("create_repair_plan", self.tools.names())
        report = '{"status":"failed","target":"test_x.py"}'
        with patch("jarvis_v2.tools.build_repair_plan", return_value='{"plan_status":"investigation_required"}') as build:
            result = self.tools.call_from_model(
                "create_repair_plan",
                {"failure_report": report, "historical_knowledge": "[]"},
            )
        self.assertIn("investigation_required", result)
        build.assert_called_once_with(report, "[]")

    def test_repair_plan_requires_structured_report_text(self) -> None:
        with self.assertRaisesRegex(ValueError, "failure_report"):
            self.tools.call_from_model("create_repair_plan", {"failure_report": 42})

    def test_experience_search_is_registered_for_model_calls(self) -> None:
        self.assertIn("find_repair_experience", self.tools.names())
        with patch("jarvis_v2.tools.find_repair_experience", return_value="[]") as search:
            self.assertEqual(
                self.tools.call_from_model("find_repair_experience", {"query": "AssertionError"}),
                "[]",
            )
        search.assert_called_once_with("AssertionError")


    def test_model_can_save_and_search_facts_by_category(self):
        with tempfile.TemporaryDirectory() as directory:
            memory = Memory(str(Path(directory) / "memory.sqlite3"))
            tools = ToolRegistry(memory=memory)
            goal_proposal = tools.call_from_model(
                "remember_fact",
                {"key": "goal", "content": "Finish Windows brain", "category": "goal"},
            )
            preference_proposal = tools.call_from_model(
                "remember_fact",
                {"key": "preference", "content": "Prefer simple Windows setup", "category": "preference"},
            )
            for proposal_text in (goal_proposal, preference_proposal):
                approval_id = proposal_text.split("/fact-approve ", 1)[1].split()[0]
                self.assertEqual(memory.approve_fact_update(approval_id)["status"], "created")
            result = tools.call_from_model(
                "search_facts", {"query": "Windows", "category": "goal"}
            )

        self.assertIn('"category": "goal"', result)
        self.assertNotIn('"category": "preference"', result)
        specs = {item["function"]["name"]: item["function"] for item in tools.model_tool_specs()}
        self.assertIn("goal", specs["remember_fact"]["parameters"]["properties"]["category"]["enum"])
        self.assertIn("category", specs["search_facts"]["parameters"]["properties"])



    def test_windows_application_tools_are_registered_and_routed(self) -> None:
        self.assertIn("list_applications", self.tools.names())
        self.assertIn("open_application", self.tools.names())
        with patch("jarvis_v2.tools.list_windows_applications", return_value={
            "platform": "windows", "supported_on_current_platform": True, "applications": [],
        }) as listing:
            result = self.tools.call_from_model("list_applications", {})
        self.assertIn("supported_on_current_platform", result)
        listing.assert_called_once_with()
        with patch("jarvis_v2.tools.launch_application", return_value="已提交启动请求") as launch:
            result = self.tools.call_from_model("open_application", {"app_id": "notepad"})
        self.assertEqual(result, "已提交启动请求")
        launch.assert_called_once_with("notepad")

    def test_windows_application_tools_support_direct_registry_calls(self) -> None:
        with patch("jarvis_v2.tools.list_windows_applications", return_value={"applications": []}) as listing:
            self.assertIn("applications", self.tools.call("list_applications"))
        listing.assert_called_once_with()
        with patch("jarvis_v2.tools.launch_application", return_value="launched") as launch:
            self.assertEqual(
                self.tools.call("open_application", {"app_id": "calculator"}),
                "launched",
            )
        launch.assert_called_once_with("calculator")

    def test_windows_application_tool_rejects_non_text_app_id(self) -> None:
        with self.assertRaisesRegex(ValueError, "app_id 必须是文本"):
            self.tools.call_from_model("open_application", {"app_id": ["notepad"]})

    def test_windows_application_schema_is_allowlisted(self) -> None:
        specs = {item["function"]["name"]: item["function"]
                 for item in self.tools.model_tool_specs()}
        allowed = specs["open_application"]["parameters"]["properties"]["app_id"]["enum"]
        self.assertEqual(
            allowed,
            ["notepad", "calculator", "file_explorer", "paint", "task_manager", "terminal"],
        )
        self.assertFalse(specs["open_application"]["parameters"]["additionalProperties"])


    def test_open_url_tool_is_registered_and_routes_model_request(self) -> None:
        self.assertIn("open_url", self.tools.names())
        with patch("jarvis_v2.tools.launch_browser_url", return_value="browser requested") as launch:
            result = self.tools.call_from_model(
                "open_url", {"url": "https://example.com"},
            )
        self.assertEqual(result, "browser requested")
        launch.assert_called_once_with("https://example.com")

    def test_open_url_direct_registry_call_requires_url_object(self) -> None:
        with patch("jarvis_v2.tools.launch_browser_url", return_value="opened") as launch:
            self.assertEqual(
                self.tools.call("open_url", {"url": "https://example.com"}),
                "opened",
            )
        launch.assert_called_once_with("https://example.com")
        with self.assertRaisesRegex(ValueError, "参数对象"):
            self.tools.call("open_url", "https://example.com")

    def test_open_url_model_schema_is_restricted_to_one_url_field(self) -> None:
        spec = next(
            item["function"] for item in self.tools.model_tool_specs()
            if item["function"]["name"] == "open_url"
        )
        self.assertEqual(spec["parameters"]["required"], ["url"])
        self.assertFalse(spec["parameters"]["additionalProperties"])


    def test_read_webpage_tool_is_registered_and_routes_model_request(self) -> None:
        self.assertIn("read_webpage", self.tools.names())
        with patch("jarvis_v2.tools.fetch_public_webpage", return_value='{"status":"read"}') as fetch:
            result = self.tools.call_from_model(
                "read_webpage", {"url": "https://example.com/article"},
            )
        self.assertIn('"status":"read"', result)
        fetch.assert_called_once_with("https://example.com/article")

    def test_read_webpage_direct_registry_call_requires_url_object(self) -> None:
        with patch("jarvis_v2.tools.fetch_public_webpage", return_value="read") as fetch:
            self.assertEqual(
                self.tools.call("read_webpage", {"url": "https://example.com"}),
                "read",
            )
        fetch.assert_called_once_with("https://example.com")
        with self.assertRaisesRegex(ValueError, "参数对象"):
            self.tools.call("read_webpage", "https://example.com")

    def test_read_webpage_model_schema_explains_untrusted_page_content(self) -> None:
        spec = next(
            item["function"] for item in self.tools.model_tool_specs()
            if item["function"]["name"] == "read_webpage"
        )
        self.assertEqual(spec["parameters"]["required"], ["url"])
        self.assertFalse(spec["parameters"]["additionalProperties"])
        self.assertIn("不可信数据", spec["description"])
        self.assertIn("不登录", spec["description"])

    def test_read_webpage_rejects_non_text_model_url(self) -> None:
        with self.assertRaisesRegex(ValueError, "必须是文本"):
            self.tools.call_from_model("read_webpage", {"url": ["https://example.com"]})


    def test_copy_to_clipboard_tool_is_registered_and_routes_model_request(self) -> None:
        self.assertIn("copy_to_clipboard", self.tools.names())
        with patch("jarvis_v2.tools.copy_local_clipboard", return_value="已复制 12 个字符") as copy:
            result = self.tools.call_from_model(
                "copy_to_clipboard", {"text": "hello, JARVIS"},
            )
        self.assertEqual(result, "已复制 12 个字符")
        copy.assert_called_once_with("hello, JARVIS")

    def test_copy_to_clipboard_direct_call_requires_text_object(self) -> None:
        with patch("jarvis_v2.tools.copy_local_clipboard", return_value="copied") as copy:
            self.assertEqual(
                self.tools.call("copy_to_clipboard", {"text": "hello"}),
                "copied",
            )
        copy.assert_called_once_with("hello")
        with self.assertRaisesRegex(ValueError, "参数对象"):
            self.tools.call("copy_to_clipboard", "hello")

    def test_copy_to_clipboard_model_schema_requires_explicit_text(self) -> None:
        spec = next(
            item["function"] for item in self.tools.model_tool_specs()
            if item["function"]["name"] == "copy_to_clipboard"
        )
        self.assertEqual(spec["parameters"]["required"], ["text"])
        self.assertEqual(spec["parameters"]["properties"]["text"]["maxLength"], 100000)
        self.assertIn("明确要求", spec["description"])
        self.assertIn("不会读取剪贴板", spec["description"])


    def test_browser_tools_are_registered_and_route_owner_requests(self) -> None:
        self.assertTrue({
            "browser_navigate", "browser_inspect", "browser_click_link", "close_browser",
        }.issubset(set(self.tools.names())))
        with (
            patch.object(self.tools.browser, "navigate", return_value="navigated") as navigate,
            patch.object(self.tools.browser, "inspect", return_value="inspected") as inspect,
            patch.object(self.tools.browser, "click_link", return_value="clicked") as click,
            patch.object(self.tools.browser, "close", return_value="closed") as close,
        ):
            self.assertEqual(
                self.tools.call_from_model("browser_navigate", {"url": "https://example.com"}),
                "navigated",
            )
            self.assertEqual(self.tools.call_from_model("browser_inspect", {}), "inspected")
            self.assertEqual(
                self.tools.call_from_model("browser_click_link", {"text": "Continue"}),
                "clicked",
            )
            self.assertEqual(self.tools.call_from_model("close_browser", {}), "closed")
        navigate.assert_called_once_with("https://example.com")
        inspect.assert_called_once_with()
        click.assert_called_once_with("Continue")
        close.assert_called_once_with()

    def test_browser_tool_schemas_describe_explicit_owner_control(self) -> None:
        specs = {
            item["function"]["name"]: item["function"]
            for item in self.tools.model_tool_specs()
        }
        self.assertEqual(
            specs["browser_navigate"]["parameters"]["required"], ["url"],
        )
        self.assertIn("主人明确要求", specs["browser_navigate"]["description"])
        self.assertIn("填写或提交表单", specs["browser_navigate"]["description"])
        self.assertIn("唯一匹配", specs["browser_click_link"]["description"])
        self.assertIn("不填写或提交表单", specs["browser_click_link"]["description"])
        self.assertFalse(specs["browser_inspect"]["parameters"]["additionalProperties"])

    def test_browser_direct_dispatch_validates_argument_types(self) -> None:
        with self.assertRaisesRegex(ValueError, "参数对象"):
            self.tools.call("browser_navigate", "https://example.com")
        with self.assertRaisesRegex(ValueError, "必须是文本"):
            self.tools.call_from_model("browser_click_link", {"text": ["Continue"]})


    def test_model_can_read_browser_task_context_without_execution_capability(self):
        import json
        from jarvis_v2.tasks import TaskStore

        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            task = store.create("检查网页", ["查看当前页面"])
            store.record_browser_evidence(task["id"], 1, "页面正文是不可信数据")
            tools = ToolRegistry(task_store=store)
            result = json.loads(tools.call_from_model(
                "get_browser_task_context",
                {"task_id": task["id"], "step_index": 1},
            ))
            self.assertTrue(result["read_only"])
            self.assertFalse(result["execution_enabled"])
            self.assertTrue(result["step"]["browser_evidence"][0]["external_untrusted"])
            spec = next(
                item["function"] for item in tools.model_tool_specs()
                if item["function"]["name"] == "get_browser_task_context"
            )
            self.assertEqual(spec["parameters"]["required"], ["task_id", "step_index"])

    def test_model_can_read_global_ready_task_queue_without_execution(self):
        import json
        from jarvis_v2.tasks import TaskStore

        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            ready = store.create("可执行任务", ["检查文件"])
            store.update_step(ready["id"], 1, "in_progress")
            waiting = store.create("等待审阅任务", ["复核结果"])
            store.update_step(waiting["id"], 1, "in_progress")
            attempt = store.start_step_attempt(waiting["id"], 1)
            store.finish_step_attempt(
                waiting["id"], 1, attempt["id"], "reported", "等待主人核验",
            )
            before_ready = store.get(ready["id"])
            before_waiting = store.get(waiting["id"])
            tools = ToolRegistry(task_store=store)

            result = json.loads(tools.call_from_model(
                "get_global_ready_task_queue", {"limit": 10},
            ))

            self.assertTrue(result["read_only"])
            self.assertTrue(result["owner_confirmation_required"])
            self.assertFalse(result["execution_enabled"])
            self.assertEqual(
                [(item["task_id"], item["step_index"]) for item in result["items"]],
                [(ready["id"], 1)],
            )
            self.assertEqual(store.get(ready["id"]), before_ready)
            self.assertEqual(store.get(waiting["id"]), before_waiting)
            spec = next(
                item["function"] for item in tools.model_tool_specs()
                if item["function"]["name"] == "get_global_ready_task_queue"
            )
            self.assertFalse(spec["parameters"]["additionalProperties"])
            self.assertEqual(
                spec["parameters"]["properties"]["limit"]["maximum"], 100,
            )

            with self.assertRaises(ValueError):
                tools.call_from_model("get_global_ready_task_queue", {"limit": 0})

    def test_direct_browser_evidence_verification_requires_argument_object(self):
        with self.assertRaisesRegex(ValueError, "参数对象"):
            self.tools.call("verify_browser_evidence", "task-id")

    def test_model_cannot_supply_or_change_browser_expectation(self):
        import json
        from jarvis_v2.tasks import TaskStore

        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            task = store.create("验收标准权限", ["检查页面"])
            store.record_browser_evidence(task["id"], 1, "页面显示：模型指定")
            tools = ToolRegistry(task_store=store)
            result = json.loads(tools.call_from_model("verify_browser_evidence", {
                "task_id": task["id"], "step_index": 1,
            }))
            self.assertEqual(result["status"], "inconclusive")
            self.assertFalse(result["expectation_owner_confirmed"])
            with self.assertRaises((KeyError, ValueError)):
                tools.call_from_model("set_browser_expectation", {
                    "task_id": task["id"], "step_index": 1, "expected_text": "模型指定",
                })
            self.assertIsNone(store.get(task["id"])["steps"][0].get("browser_expectation"))

    def test_model_can_verify_approved_file_deliverables_without_completing_task(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "workspace"
            workspace.mkdir()
            report = workspace / "report.md"
            report.write_text("# Approved report\\n", encoding="utf-8")
            digest = hashlib.sha256(report.read_bytes()).hexdigest()
            store = TaskStore(Path(temp) / "home")
            task = store.create("核验报告交付", ["生成并核验报告"], step_evidence_requirements={1: ["file_batch"]})
            store.update_step(task["id"], 1, "in_progress")
            store.record_approved_repair_batch_result(task["id"], 1, {
                "approval_id": "approval-verify-1", "batch_id": "batch-verify-1",
                "status": "verified", "verification_target": "all",
                "verification_status": "passed",
                "files": [{
                    "path": "report.md", "operation": "create",
                    "proposed_sha256": digest, "write_status": "written",
                }],
            })
            tools = ToolRegistry(task_store=store)
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(workspace)}):
                result = json.loads(tools.call_from_model(
                    "verify_file_deliverables",
                    {"task_id": task["id"], "step_index": 1},
                ))
                self.assertEqual(result["status"], "matched")
                self.assertTrue(result["read_only"])
                self.assertFalse(result["task_completion_authorized"])
                from jarvis_v2.execution_verifier import verify_execution_evidence
                verified_step = store.get(task["id"])["steps"][0]
                verified_step["execution_attempts"] = [{"status": "reported", "tool_events": []}]
                evidence = verify_execution_evidence(verified_step)
                self.assertEqual(evidence["status"], "evidence_verified")
                self.assertTrue(any(item["type"] == "file_batch" for item in evidence["verified_checks"]))
                report.write_text("# Changed report\\n", encoding="utf-8")
                changed = json.loads(tools.call_from_model(
                    "verify_file_deliverables",
                    {"task_id": task["id"], "step_index": 1},
                ))
                self.assertEqual(changed["status"], "mismatch")
            self.assertEqual(changed["files"][0]["status"], "changed")
            changed_step = store.get(task["id"])["steps"][0]
            self.assertEqual(changed_step["status"], "in_progress")
            changed_step["execution_attempts"] = [{"status": "reported", "tool_events": []}]
            changed_evidence = verify_execution_evidence(changed_step)
            self.assertEqual(changed_evidence["status"], "needs_review")
            self.assertTrue(any("file_batch" in item for item in changed_evidence["issues"]))
            spec = next(
                item["function"] for item in tools.model_tool_specs()
                if item["function"]["name"] == "verify_file_deliverables"
            )
            self.assertEqual(
                spec["parameters"]["required"], ["task_id", "step_index"],
            )
            self.assertIn("不改变步骤状态", spec["description"])

    def test_file_deliverable_verification_does_not_hide_partial_batch_or_failed_tests(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "workspace"
            workspace.mkdir()
            report = workspace / "report.md"
            report.write_text("report", encoding="utf-8")
            digest = hashlib.sha256(report.read_bytes()).hexdigest()
            store = TaskStore(Path(temp) / "home")
            task = store.create("核验不完整批次", ["生成报告"])
            store.record_approved_repair_batch_result(task["id"], 1, {
                "approval_id": "approval-partial", "batch_id": "batch-partial",
                "status": "partial_write_failure", "verification_target": "all",
                "verification_status": "not_run", "failed_path": "other.md",
                "files": [{
                    "path": "report.md", "operation": "create",
                    "proposed_sha256": digest, "write_status": "written",
                }],
            })
            tools = ToolRegistry(task_store=store)
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(workspace)}):
                result = json.loads(tools.call_from_model(
                    "verify_file_deliverables", {"task_id": task["id"], "step_index": 1},
                ))
                self.assertEqual(result["status"], "incomplete_batch")
                store.record_approved_repair_batch_result(task["id"], 1, {
                    "approval_id": "approval-tests-failed", "batch_id": "batch-tests-failed",
                    "status": "verification_failed", "verification_target": "test_sample.py",
                    "verification_status": "failed",
                    "files": [{
                        "path": "report.md", "operation": "create",
                        "proposed_sha256": digest, "write_status": "written",
                    }],
                })
                failed_tests = json.loads(tools.call_from_model(
                    "verify_file_deliverables", {"task_id": task["id"], "step_index": 1},
                ))
                self.assertEqual(failed_tests["status"], "tests_not_passed")
    def test_model_can_verify_browser_evidence_without_changing_task_status(self):
        import json
        from jarvis_v2.tasks import TaskStore

        with tempfile.TemporaryDirectory() as home:
            store = TaskStore(home)
            task = store.create("检查网页", ["确认成功提示"])
            store.set_browser_expectation(task["id"], 1, "saved successfully")
            store.record_browser_evidence(task["id"], 1, "页面显示：Saved successfully")
            tools = ToolRegistry(task_store=store)
            result = json.loads(tools.call_from_model("verify_browser_evidence", {
                "task_id": task["id"], "step_index": 1,
            }))
            self.assertEqual(result["status"], "matched")
            self.assertFalse(result["task_step_status_changed"])
            self.assertFalse(result["browser_actions_performed"])
            self.assertTrue(result["owner_confirmation_required"])
            self.assertEqual(store.get(task["id"])["steps"][0]["status"], "pending")
            spec = next(item["function"] for item in tools.model_tool_specs()
                        if item["function"]["name"] == "verify_browser_evidence")
            self.assertEqual(spec["parameters"]["required"], ["task_id", "step_index"])
            self.assertNotIn("expected_text", spec["parameters"]["properties"])
            self.assertFalse(spec["parameters"]["additionalProperties"])

    def test_model_can_prepare_document_delivery_without_direct_write(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            tools = ToolRegistry()
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(workspace)}):
                result = json.loads(tools.call_from_model("prepare_document_delivery", {
                    "path": "research.md",
                    "content": "# Research\n\n## Findings\nA sourced summary.\n",
                }))
                self.assertEqual(result["status"], "awaiting_owner_approval")
                self.assertFalse(result["write_performed"])
                self.assertFalse(result["tests_scheduled"])
                self.assertFalse((workspace / "research.md").exists())
            spec = next(
                item["function"] for item in tools.model_tool_specs()
                if item["function"]["name"] == "prepare_document_delivery"
            )
            self.assertEqual(spec["parameters"]["required"], ["path", "content"])
            self.assertIn("task_id", spec["parameters"]["properties"])
            self.assertIn("step_index", spec["parameters"]["properties"])
            self.assertFalse(spec["parameters"]["additionalProperties"])
            self.assertNotIn("write_file", spec["parameters"]["properties"])

    def test_document_delivery_model_tool_rejects_unknown_arguments(self):
        with self.assertRaises(ValueError):
            self.tools.call_from_model("prepare_document_delivery", {
                "path": "report.md", "content": "# Report", "execute_now": True,
            })


    def test_document_delivery_can_bind_to_the_active_task_attempt(self):
        from jarvis_v2.document_delivery import execute_approved_document_delivery

        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "workspace"
            home = Path(temp) / "home"
            workspace.mkdir()
            home.mkdir()
            store = TaskStore(home)
            task = store.create("任务中的文档交付", ["生成研究报告"])
            store.update_step(task["id"], 1, "in_progress")
            attempt = store.start_step_attempt(task["id"], 1)
            tools = ToolRegistry(task_store=store)
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(workspace)}):
                proposal = json.loads(tools.call_from_model("prepare_document_delivery", {
                    "path": "research.md",
                    "content": "# Research\n\n## Findings\nVerified.\n",
                    "task_id": task["id"],
                    "step_index": 1,
                }))
                store.finish_step_attempt(
                    task["id"], 1, attempt["id"], "reported", "文档提案等待主人批准",
                    tool_events=[{
                        "tool_name": "prepare_document_delivery", "status": "success", "result_length": 80,
                    }],
                )
                result = json.loads(execute_approved_document_delivery(proposal["approval_id"]))
                self.assertEqual(result["status"], "delivered")
                self.assertEqual(result["task_context"], {
                    "task_id": task["id"], "step_index": 1, "attempt_id": attempt["id"],
                })
                store.record_document_delivery_result(
                    task["id"], 1, attempt["id"], result,
                )
                self.assertEqual(
                    store.get(task["id"])["steps"][0]["document_deliveries"][-1]["sha256"],
                    result["verified_sha256"],
                )

    def test_document_delivery_task_binding_requires_a_running_attempt(self):
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "workspace"
            home = Path(temp) / "home"
            workspace.mkdir()
            home.mkdir()
            store = TaskStore(home)
            task = store.create("无活动尝试", ["生成报告"])
            store.update_step(task["id"], 1, "in_progress")
            tools = ToolRegistry(task_store=store)
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(workspace)}):
                with self.assertRaisesRegex(ValueError, "执行尝试中"):
                    tools.call_from_model("prepare_document_delivery", {
                        "path": "report.md", "content": "# Report",
                        "task_id": task["id"], "step_index": 1,
                    })
                with self.assertRaisesRegex(ValueError, "同时提供"):
                    tools.call_from_model("prepare_document_delivery", {
                        "path": "report.md", "content": "# Report",
                        "task_id": task["id"],
                    })


    def test_workspace_evidence_capability_loads_after_owner_approval_and_runs_end_to_end(self):
        from jarvis_v2.capability_registry import CapabilityRegistry

        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "workspace"
            capabilities = workspace / "capabilities"
            source_dir = workspace / "src"
            capabilities.mkdir(parents=True)
            source_dir.mkdir()
            (source_dir / "example.py").write_text(
                "class NeedleToken:\\n    pass\\n",
                encoding="utf-8",
            )
            module_source = (
                Path(__file__).resolve().parents[1]
                / "capabilities"
                / "workspace_evidence_brief.py"
            )
            module_target = capabilities / "workspace_evidence_brief.py"
            module_target.write_text(module_source.read_text(encoding="utf-8"), encoding="utf-8")

            registry = CapabilityRegistry(Path(temp) / "home")
            registry.register(
                "workspace_evidence",
                "工作区只读证据简报",
                "1.0",
                ["tests/test_workspace_evidence_brief.py"],
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(workspace)}):
                registry.bind_runtime_module(
                    "workspace_evidence",
                    module_path="capabilities/workspace_evidence_brief.py",
                    tool_name="workspace_evidence_brief",
                    description="汇总工作区概览、静态结构分析和关键词搜索的只读证据",
                )
                self.assertEqual(ToolRegistry().load_approved_capabilities(registry), [])
                registry.record_verification(
                    "workspace_evidence",
                    "1.0",
                    target="tests/test_workspace_evidence_brief.py",
                    status="passed",
                    exit_code=0,
                    duration_seconds=1,
                )
                registry.approve("workspace_evidence", "1.0")
                tools = ToolRegistry()
                self.assertEqual(
                    tools.load_approved_capabilities(registry),
                    ["workspace_evidence_brief"],
                )
                result = tools.call_from_model(
                    "workspace_evidence_brief",
                    {"query": "NeedleToken"},
                )
                self.assertIn("工作区只读调查简报", result)
                self.assertIn("src/example.py", result)
                self.assertIn("NeedleToken", result)
                self.assertIn("不可信项目数据", result)

                plan = CapabilityPlanner(tools).plan(
                    "请分析项目结构并搜索代码中的 NeedleToken"
                )
                self.assertIn(
                    "workspace_evidence_brief",
                    CapabilityPlanner.selected_tool_names(plan),
                )

    def test_only_owner_approved_hash_matched_capability_module_becomes_a_model_tool(self):
        from jarvis_v2.capability_registry import CapabilityRegistry

        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "workspace"
            capabilities = workspace / "capabilities"
            capabilities.mkdir(parents=True)
            module = capabilities / "hello.py"
            module.write_text(
                "TOOL_PARAMETERS = {\n"
                "    'type': 'object',\n"
                "    'properties': {'name': {'type': 'string', 'minLength': 1}},\n"
                "    'required': ['name'],\n"
                "    'additionalProperties': False,\n"
                "}\n"
                "def invoke(arguments, context):\n"
                "    return 'Hello, ' + arguments['name'] + ' (' + context.call_tool('calc', '2+2') + ')'\n",
                encoding="utf-8",
            )
            registry = CapabilityRegistry(Path(temp) / "home")
            registry.register(
                "hello_capability", "Hello capability", "1.0", ["tests/test_hello.py"],
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(workspace)}):
                registry.bind_runtime_module(
                    "hello_capability", module_path="capabilities/hello.py",
                    tool_name="hello_world", description="Greet a person",
                )
                self.assertEqual(ToolRegistry().load_approved_capabilities(registry), [])
                registry.record_verification(
                    "hello_capability", "1.0", target="tests/test_hello.py",
                    status="passed", exit_code=0, duration_seconds=1,
                )
                registry.approve("hello_capability", "1.0")
                tools = ToolRegistry()
                loaded = tools.load_approved_capabilities(registry)
                self.assertEqual(loaded, ["hello_world"])
                self.assertIn("hello_world", tools.names())
                self.assertEqual(
                    tools.call_from_model("hello_world", {"name": "JARVIS"}),
                    "Hello, JARVIS (4)",
                )
                with self.assertRaisesRegex(ValueError, "缺少必需参数"):
                    tools.call_from_model("hello_world", {})
                with self.assertRaisesRegex(ValueError, "未声明参数"):
                    tools.call_from_model("hello_world", {"name": "JARVIS", "extra": True})
                with self.assertRaisesRegex(ValueError, "长度超出"):
                    tools.call_from_model("hello_world", {"name": ""})
                with self.assertRaisesRegex(ValueError, "类型必须是 string"):
                    tools.call_from_model("hello_world", {"name": 123})
                registry.record_verification(
                    "hello_capability", "1.0", target="tests/test_hello.py",
                    status="failed", exit_code=1, duration_seconds=1,
                )
                with self.assertRaisesRegex(PermissionError, "未获主人批准"):
                    tools.call_from_model("hello_world", {"name": "JARVIS"})
                spec = next(
                    item["function"] for item in tools.model_tool_specs()
                    if item["function"]["name"] == "hello_world"
                )
                self.assertEqual(spec["description"], "Greet a person")
                self.assertFalse(spec["parameters"]["additionalProperties"])
                self.assertEqual(spec["parameters"]["required"], ["name"])
                self.assertEqual(spec["parameters"]["properties"]["name"]["type"], "string")
                from jarvis_v2.tools import CapabilityContext
                context = CapabilityContext(tools)
                self.assertIn("calc", context.available_tools())
                with self.assertRaisesRegex(PermissionError, "只允许调用本地只读工具"):
                    context.call_tool("write_file", "anything")

    def test_capability_module_hash_mismatch_is_not_loaded(self):
        from jarvis_v2.capability_registry import CapabilityRegistry

        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp) / "workspace"
            capabilities = workspace / "capabilities"
            capabilities.mkdir(parents=True)
            module = capabilities / "hello.py"
            module.write_text(
                "TOOL_PARAMETERS = {'type': 'object', 'properties': {}, 'required': [], 'additionalProperties': False}\n"
                "def invoke(arguments, context):\n    return 'original'\n",
                encoding="utf-8",
            )
            registry = CapabilityRegistry(Path(temp) / "home")
            registry.register(
                "hello_capability", "Hello capability", "1.0", ["tests/test_hello.py"],
            )
            with patch.dict(os.environ, {"JARVIS_WORKSPACE": str(workspace)}):
                registry.bind_runtime_module(
                    "hello_capability", module_path="capabilities/hello.py",
                    tool_name="hello_world", description="Greet a person",
                )
                registry.record_verification(
                    "hello_capability", "1.0", target="tests/test_hello.py",
                    status="passed", exit_code=0, duration_seconds=1,
                )
                registry.approve("hello_capability", "1.0")
                module.write_text(
                    "TOOL_PARAMETERS = {'type': 'object', 'properties': {}, 'required': [], 'additionalProperties': False}\n"
                    "def invoke(arguments, context):\n    return 'tampered'\n",
                    encoding="utf-8",
                )
                tools = ToolRegistry()
                self.assertEqual(tools.load_approved_capabilities(registry), [])
            self.assertNotIn("hello_world", tools.names())



if __name__ == "__main__":
    unittest.main()