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

            # A separate task must retrieve the owner-confirmed experience
            # through the real orchestrator, not by directly calling the store.
            second_task = task_store.create(
                "读取文件 README 并总结本地项目说明",
                ["再次检查 README，并根据当前文件内容总结"],
            )
            captured_prompt = {}

            def build_second_prompt(current_task, current_step):
                captured_prompt["experience_context"] = current_step.get(
                    "experience_context", ""
                )
                return current_task["goal"] + "\\n" + current_step["description"]

            second_outcome = agent.run_one_step(
                second_task["id"],
                prepare_step=app.prepare_task_step,
                build_prompt=build_second_prompt,
                execute=lambda prompt, events, plan: "第二次任务已独立执行。",
                verify_evidence=lambda step: {
                    "status": "needs_review",
                    "verified_checks": [],
                    "issues": ["本测试不将模型自述视为文件检查证据。"],
                    "ready_for_owner_review": False,
                    "goal_completed": False,
                },
            )
            self.assertEqual(second_outcome["status"], "reported")
            self.assertIn(outcome["experience_id"], second_outcome["related_experience_ids"])
            self.assertIn("[verified]", captured_prompt["experience_context"])
            self.assertIn("工具证据类型=file_inspection", captured_prompt["experience_context"])


    def test_failed_tool_experience_guides_next_task_to_real_alternative_tool(self):
        class ScriptedBrain:
            def __init__(self, tool_name):
                self.tool_name = tool_name
                self.calls = []

            def complete(self, messages, tool_specs):
                self.calls.append({
                    "messages": [dict(item) for item in messages],
                    "tool_names": [item["function"]["name"] for item in tool_specs],
                })
                if len(self.calls) == 1:
                    return {
                        "tool_calls": [{
                            "id": "recovery-call",
                            "type": "function",
                            "function": {
                                "name": self.tool_name,
                                "arguments": json.dumps({"path": "README.md"}),
                            },
                        }],
                    }
                return {"content": "本轮工具调用已完成。"}

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace = root / "workspace"
            workspace.mkdir()
            readme = workspace / "README.md"
            readme.write_text("# Recovery fixture\\nRECOVERY_E2E_MARKER\\n", encoding="utf-8")
            task_store = TaskStore(home=root / "jarvis-home")
            memory = Memory(str(root / "memory.sqlite3"))
            registry = ToolRegistry(memory=memory, task_store=task_store)
            experiences = ExperienceStore(str(root / "experiences.jsonl"))
            planner = CapabilityPlanner(registry)

            def fail_inspection(path):
                raise OSError("simulated inspection backend unavailable")

            first_task = task_store.create(
                "读取文件 README 并总结本地项目说明",
                ["读取 README 文件并总结"],
            )
            first_brain = ScriptedBrain("inspect_file")
            with patch.dict("os.environ", {"JARVIS_WORKSPACE": str(workspace)}):
                with patch.dict(registry._tools, {"inspect_file": fail_inspection}):
                    first = AgentOrchestrator(
                        task_store, planner=planner, experience_store=experiences,
                    ).run_one_step(
                        first_task["id"],
                        prepare_step=app.prepare_task_step,
                        build_prompt=lambda task, step: task["goal"] + "\\n" + step["description"],
                        execute=lambda prompt, events, plan: app.ask_jarvis(
                            first_brain, memory, registry, prompt,
                            tool_events=events,
                            tool_names=CapabilityPlanner.selected_tool_names(plan),
                        ),
                        verify_evidence=verify_execution_evidence,
                    )

            self.assertEqual(first["status"], "reported")
            self.assertEqual(first["attempt"]["tool_events"][0]["tool_name"], "inspect_file")
            self.assertEqual(first["attempt"]["tool_events"][0]["status"], "failed")
            self.assertEqual(first["attempt"]["tool_events"][0]["error_type"], "OSError")
            first_experience = experiences.search("README", limit=5)[0]
            self.assertIn("inspect_file", experiences.prompt_context("README"))
            self.assertIn("OSError", experiences.prompt_context("README"))

            second_task = task_store.create(
                "读取文件 README 并总结本地项目说明",
                ["读取 README 文件并总结"],
            )
            second_brain = ScriptedBrain("read_file")
            captured = {}
            with patch.dict("os.environ", {"JARVIS_WORKSPACE": str(workspace)}):
                second = AgentOrchestrator(
                    task_store, planner=planner, experience_store=experiences,
                ).run_one_step(
                    second_task["id"],
                    prepare_step=app.prepare_task_step,
                    build_prompt=lambda task, step: (
                        captured.setdefault("experience_context", step.get("experience_context", ""))
                        or task["goal"] + "\\n" + step["description"]
                    ),
                    execute=lambda prompt, events, plan: app.ask_jarvis(
                        second_brain, memory, registry, prompt,
                        tool_events=events,
                        tool_names=CapabilityPlanner.selected_tool_names(plan),
                    ),
                    verify_evidence=verify_execution_evidence,
                )

            self.assertIn(first_experience["experience_id"], second["related_experience_ids"])
            self.assertIn("inspect_file(OSError)", captured["experience_context"])
            self.assertIn("优先考虑替代方案", captured["experience_context"])
            self.assertEqual(second["attempt"]["tool_events"][0]["tool_name"], "read_file")
            self.assertEqual(second["attempt"]["tool_events"][0]["status"], "success")
            self.assertIn("RECOVERY_E2E_MARKER", second_brain.calls[1]["messages"][-1]["content"])
            self.assertEqual(second["status"], "reported")



if __name__ == "__main__":
    unittest.main()
