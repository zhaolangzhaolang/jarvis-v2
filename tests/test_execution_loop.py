import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jarvis_v2 import app
from jarvis_v2.agent import AgentOrchestrator
from jarvis_v2.capability_planner import CapabilityPlanner
from jarvis_v2.experience_store import ExperienceStore
from jarvis_v2.execution_verifier import verify_execution_evidence
from jarvis_v2.memory import Memory
from jarvis_v2.tasks import TaskStore
from jarvis_v2.tools import ToolRegistry


class FakeBrain:
    def __init__(self):
        self.calls = []

    def complete(self, messages, tool_specs):
        self.calls.append({
            "messages": [dict(item) for item in messages],
            "tool_names": [item["function"]["name"] for item in tool_specs],
        })
        if len(self.calls) == 1:
            return {
                "tool_calls": [{
                    "id": "read-readme",
                    "type": "function",
                    "function": {
                        "name": "inspect_file",
                        "arguments": json.dumps({"path": "README.md"}),
                    },
                }],
            }
        return {
            "content": "已读取 README，发现标记 JARVIS_LOCAL_E2E_MARKER。",
        }


class TestRealToolExecutionLoop(unittest.TestCase):
    def test_task_routes_executes_verifies_and_reuses_read_only_file_evidence(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace = root / "workspace"
            workspace.mkdir()
            (workspace / "README.md").write_text(
                "# Local fixture\nJARVIS_LOCAL_E2E_MARKER\n",
                encoding="utf-8",
            )
            task_store = TaskStore(home=root / "jarvis-home")
            memory = Memory(str(root / "memory.sqlite3"))
            registry = ToolRegistry(memory=memory, task_store=task_store)
            experiences = ExperienceStore(str(root / "experiences.jsonl"))
            brain = FakeBrain()
            planner = CapabilityPlanner(registry)
            agent = AgentOrchestrator(
                task_store, planner=planner, experience_store=experiences,
            )
            task = task_store.create(
                "读取文件 README 并总结本地项目说明",
                ["使用只读文件检查读取 README 并总结其内容"],
                step_evidence_requirements={1: ["file_inspection"]},
            )

            with patch.dict("os.environ", {"JARVIS_WORKSPACE": str(workspace)}):
                outcome = agent.run_one_step(
                    task["id"],
                    prepare_step=app.prepare_task_step,
                    build_prompt=lambda current_task, step: (
                        current_task["goal"] + "\n" + step["description"]
                    ),
                    execute=lambda prompt, events, plan: app.ask_jarvis(
                        brain,
                        memory,
                        registry,
                        prompt,
                        tool_events=events,
                        tool_names=CapabilityPlanner.selected_tool_names(plan),
                    ),
                    verify_evidence=verify_execution_evidence,
                )

            self.assertEqual(outcome["status"], "reported")
            self.assertIn("JARVIS_LOCAL_E2E_MARKER", outcome["result"])
            self.assertEqual(set(brain.calls[0]["tool_names"]), {"inspect_file", "read_file"})
            tool_messages = [
                item for item in brain.calls[1]["messages"]
                if item.get("role") == "tool"
            ]
            self.assertEqual(len(tool_messages), 1)
            self.assertIn("JARVIS_LOCAL_E2E_MARKER", tool_messages[0]["content"])

            self.assertEqual(outcome["verification"]["status"], "evidence_verified")
            check = outcome["verification"]["verified_checks"][0]
            self.assertEqual(check["type"], "file_inspection")
            self.assertEqual(check["path"], "README.md")
            self.assertEqual(len(check["sha256"]), 64)

            persisted = task_store.get(task["id"])
            attempt = persisted["steps"][0]["execution_attempts"][-1]
            self.assertEqual(attempt["tool_events"][0]["tool_name"], "inspect_file")
            self.assertEqual(
                attempt["tool_events"][0]["result_evidence"]["kind"],
                "file_inspection",
            )

            matches = experiences.search("README", limit=5)
            self.assertEqual(len(matches), 1)
            self.assertEqual(matches[0]["status"], "unverified")
            self.assertEqual(matches[0]["verification_status"], "evidence_verified")
            self.assertEqual(experiences.confirm_attempt(attempt["id"]), 1)
            verified = experiences.search("README", limit=5)
            self.assertEqual(verified[0]["status"], "verified")
            self.assertIn("[verified]", experiences.prompt_context("README"))


if __name__ == "__main__":
    unittest.main()
