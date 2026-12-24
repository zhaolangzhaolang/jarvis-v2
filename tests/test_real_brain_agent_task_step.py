"""Exercise a complete saved task step through the real HTTP Brain, offline."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from jarvis_v2 import app
from jarvis_v2.agent import AgentOrchestrator
from jarvis_v2.brain import Brain
from jarvis_v2.capability_planner import CapabilityPlanner
from jarvis_v2.execution_verifier import verify_execution_evidence
from jarvis_v2.experience_store import ExperienceStore
from jarvis_v2.memory import Memory
from jarvis_v2.tasks import TaskStore
from jarvis_v2.tools import ToolRegistry


class LocalTaskModelHandler(BaseHTTPRequestHandler):
    responses = []
    requests = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        type(self).requests.append(payload)
        response = type(self).responses.pop(0)
        body = json.dumps({
            "choices": [{
                "index": 0,
                "message": response,
                "finish_reason": "tool_calls" if response.get("tool_calls") else "stop",
            }]
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


class RealBrainAgentTaskStepTests(unittest.TestCase):
    def test_http_brain_executes_and_verifies_a_persisted_task_step(self):
        marker = "JARVIS_REAL_BRAIN_AGENT_TASK_MARKER"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace = root / "workspace"
            workspace.mkdir()
            (workspace / "README.md").write_text(
                f"# Local task fixture\n{marker}\n", encoding="utf-8"
            )

            LocalTaskModelHandler.requests = []
            LocalTaskModelHandler.responses = [
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "inspect-readme",
                        "type": "function",
                        "function": {
                            "name": "inspect_file",
                            "arguments": '{"path":"README.md"}',
                        },
                    }],
                },
                {
                    "role": "assistant",
                    "content": f"README 已检查，内容包含 {marker}。",
                },
            ]
            server = ThreadingHTTPServer(
                ("127.0.0.1", 0), LocalTaskModelHandler
            )
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ, {
                    "JARVIS_MODEL_BASE_URL": (
                        f"http://127.0.0.1:{server.server_port}/v1"
                    ),
                    "JARVIS_MODEL_NAME": "offline-task-model",
                    "JARVIS_MODEL_TIMEOUT": "5",
                    "JARVIS_WORKSPACE": str(workspace),
                }, clear=False):
                    brain = Brain()
                    memory = Memory(str(root / "memory.sqlite3"))
                    task_store = TaskStore(home=root / "jarvis-home")
                    tools = ToolRegistry(memory=memory, task_store=task_store)
                    experiences = ExperienceStore(str(root / "experiences.jsonl"))
                    planner = CapabilityPlanner(tools)
                    agent = AgentOrchestrator(
                        task_store,
                        planner=planner,
                        experience_store=experiences,
                    )
                    task = task_store.create(
                        "检查 README 并总结本地项目说明",
                        ["使用只读文件检查读取 README 并总结其内容"],
                        step_evidence_requirements={1: ["file_inspection"]},
                    )

                    outcome = agent.run_one_step(
                        task["id"],
                        prepare_step=app.prepare_task_step,
                        build_prompt=lambda current_task, step: (
                            current_task["goal"] + "\n" + step["description"]
                        ),
                        execute=lambda prompt, events, plan: app.ask_jarvis(
                            brain,
                            memory,
                            tools,
                            prompt,
                            raise_model_errors=True,
                            tool_events=events,
                            tool_names=CapabilityPlanner.selected_tool_names(plan),
                        ),
                        verify_evidence=verify_execution_evidence,
                    )
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)

            persisted = task_store.get(task["id"])
            attempt = persisted["steps"][0]["execution_attempts"][-1]

        self.assertEqual(outcome["status"], "reported")
        self.assertIn(marker, outcome["result"])
        self.assertEqual(outcome["verification"]["status"], "evidence_verified")
        self.assertEqual(
            outcome["verification"]["verified_checks"][0]["type"],
            "file_inspection",
        )
        self.assertEqual(attempt["status"], "reported")
        self.assertEqual(attempt["tool_events"][0]["tool_name"], "inspect_file")
        self.assertEqual(attempt["tool_events"][0]["status"], "success")
        self.assertEqual(len(LocalTaskModelHandler.requests), 2)
        self.assertTrue(all(
            request.get("tool_choice") == "auto"
            for request in LocalTaskModelHandler.requests
        ))
        self.assertIn(marker, LocalTaskModelHandler.requests[1]["messages"][-1]["content"])
        self.assertIsNotNone(outcome["experience_id"])


if __name__ == "__main__":
    unittest.main()
