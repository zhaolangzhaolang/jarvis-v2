import json
import tempfile
import unittest
from jarvis_v2.tasks import TaskStore
from jarvis_v2.tools import ToolRegistry
from jarvis_v2.browser_task_plan import build_browser_action_plan
from jarvis_v2.browser_controller import compute_control_snapshot_id


def snapshot(controls, url="https://example.com", truncated=False):
    return json.dumps({"status":"controls_inspected","url":url,"controls":controls,
                       "controls_truncated":truncated,
                       "snapshot_id":compute_control_snapshot_id(url, controls, truncated)})


class BrowserActionPlanTests(unittest.TestCase):
    def setUp(self):
        self.controls = [
            {"index":1,"tag":"input","type":"email","label":"Email","name":"email",
             "placeholder":"name@example.com","disabled":False},
            {"index":2,"tag":"textarea","type":"textarea","label":"Message","disabled":False},
        ]

    def plan(self, actions, raw=None, url="https://example.com"):
        return json.loads(build_browser_action_plan(
            url, raw or snapshot(self.controls), actions))

    def test_prepares_review_only_plan(self):
        result = self.plan([{"action":"fill_text","control_index":1,"value":"owner@example.com"}])
        self.assertEqual(result["status"], "plan_prepared")
        self.assertEqual(result["steps"][0]["control"]["label"], "Email")
        self.assertEqual(result["steps"][0]["proposed_value"], "owner@example.com")
        self.assertTrue(result["owner_approval_required"])
        self.assertFalse(result["execution_enabled"])

    def test_rejects_snapshot_url_mismatch(self):
        with self.assertRaisesRegex(ValueError, "地址不一致"):
            self.plan([{"action":"fill_text","control_index":1,"value":"x"}],
                      url="https://other.example")

    def test_rejects_sensitive_or_non_text_controls(self):
        for control in ({"index":1,"tag":"input","type":"password"},
                        {"index":1,"tag":"input","type":"file"},
                        {"index":1,"tag":"button","type":"submit"},
                        {"index":1,"tag":"input","type":"text","disabled":True}):
            with self.subTest(control=control), self.assertRaises(ValueError):
                self.plan([{"action":"fill_text","control_index":1,"value":"x"}],
                          raw=snapshot([control]))

    def test_rejects_truncated_snapshot(self):
        with self.assertRaisesRegex(ValueError, "截断"):
            self.plan([{"action":"fill_text","control_index":1,"value":"x"}],
                      raw=snapshot(self.controls, truncated=True))

    def test_rejects_unsupported_actions_and_duplicate_targets(self):
        with self.assertRaisesRegex(ValueError, "尚未开放"):
            self.plan([{"action":"click_button","control_index":1,"value":"go"}])
        with self.assertRaisesRegex(ValueError, "重复"):
            self.plan([{"action":"fill_text","control_index":1,"value":"a"},
                       {"action":"fill_text","control_index":1,"value":"b"}])

    def test_rejects_non_public_url(self):
        with self.assertRaises(ValueError):
            self.plan([{"action":"fill_text","control_index":1,"value":"x"}],
                      raw=snapshot(self.controls, url="http://127.0.0.1"),
                      url="http://127.0.0.1")

    def test_plan_carries_explicit_task_step_binding(self):
        result = json.loads(build_browser_action_plan(
            "https://example.com", snapshot(self.controls),
            [{"action": "fill_text", "control_index": 1, "value": "owner@example.com"}],
            task_id="task-123", step_index=2,
        ))
        self.assertEqual(result["task_binding"], {"task_id": "task-123", "step_index": 2})

    def test_rejects_partial_or_invalid_task_binding(self):
        action = [{"action": "fill_text", "control_index": 1, "value": "x"}]
        with self.assertRaisesRegex(ValueError, "必须同时提供"):
            build_browser_action_plan("https://example.com", snapshot(self.controls), action,
                                      task_id="task-123")
        with self.assertRaisesRegex(ValueError, "任务关联信息无效"):
            build_browser_action_plan("https://example.com", snapshot(self.controls), action,
                                      task_id="task-123", step_index=True)

    def test_tool_registry_binds_plan_only_to_existing_open_task_step(self):
        with tempfile.TemporaryDirectory() as directory:
            store = TaskStore(directory)
            task = store.create("Complete a web workflow", ["Enter contact details"])
            registry = ToolRegistry(task_store=store)

            class FakeBrowser:
                def __init__(self, controls):
                    self.controls = controls

                def inspect_controls(self):
                    return snapshot(self.controls)

            registry.browser = FakeBrowser(self.controls)
            result = json.loads(registry.call_from_model("prepare_browser_action_plan", {
                "actions": [{"action": "fill_text", "control_index": 1, "value": "owner@example.com"}],
                "task_id": task["id"], "step_index": 1,
            }))
            self.assertEqual(result["task_binding"], {
                "task_id": task["id"], "step_index": 1,
            })
            self.assertFalse(result["execution_enabled"])

            store.confirm_step(task["id"], 1, "Owner confirmed this step")
            with self.assertRaisesRegex(ValueError, "只能为待处理或进行中的任务步骤"):
                registry.prepare_browser_action_plan(
                    [{"action": "fill_text", "control_index": 1, "value": "x"}],
                    task["id"], 1,
                )


if __name__ == "__main__":
    unittest.main()
