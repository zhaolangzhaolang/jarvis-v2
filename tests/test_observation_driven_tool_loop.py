"""End-to-end proof that model decisions consume real local tool observations."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from jarvis_v2.app import ask_jarvis
from jarvis_v2.tools import ToolRegistry


class ObservationDrivenToolLoopTests(unittest.TestCase):
    def test_second_tool_call_uses_first_real_tool_observation(self):
        marker = "JARVIS_MULTI_TOOL_OBSERVATION_MARKER"
        with tempfile.TemporaryDirectory() as workspace:
            Path(workspace, "notes.txt").write_text(
                f"Project note: {marker}\n", encoding="utf-8"
            )

            class ScriptedBrain:
                def __init__(self):
                    self.rounds = 0
                    self.offered_names = []

                def complete(self, messages, tool_specs):
                    self.rounds += 1
                    self.offered_names.append({
                        item["function"]["name"] for item in tool_specs
                    })
                    if self.rounds == 1:
                        return {"tool_calls": [{
                            "id": "workspace-call",
                            "function": {"name": "workspace", "arguments": "{}"},
                        }]}
                    if self.rounds == 2:
                        observation = messages[-1]["content"]
                        self_outer.assertIn("notes.txt", observation)
                        return {"tool_calls": [{
                            "id": "read-call",
                            "function": {
                                "name": "read_file",
                                "arguments": '{"path":"notes.txt"}',
                            },
                        }]}
                    self_outer.assertIn(marker, messages[-1]["content"])
                    return {"content": "已根据工作区清单读取 notes.txt，并获得目标标记。"}

            self_outer = self
            brain = ScriptedBrain()
            memory = Mock()
            memory.recent_context.return_value = []
            tools = ToolRegistry(task_store=Mock())
            events = []

            with patch.dict(os.environ, {"JARVIS_WORKSPACE": workspace}):
                answer = ask_jarvis(
                    brain, memory, tools, "查看工作区并读取 notes.txt",
                    raise_model_errors=True,
                    tool_events=events,
                    tool_names=["workspace", "read_file"],
                )

            self.assertIn("目标标记", answer)
            self.assertEqual(brain.rounds, 3)
            self.assertEqual(
                brain.offered_names,
                [{"workspace", "read_file"}] * 3,
            )
            self.assertEqual(
                [event["tool_name"] for event in events],
                ["workspace", "read_file"],
            )
            self.assertEqual(
                [event["status"] for event in events],
                ["success", "success"],
            )
            self.assertTrue(all(event["result_length"] > 0 for event in events))


if __name__ == "__main__":
    unittest.main()
