"""Exercise the real HTTP Brain adapter through the real tool loop, offline."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from jarvis_v2.app import ask_jarvis
from jarvis_v2.brain import Brain
from jarvis_v2.tools import ToolRegistry


class LocalModelHandler(BaseHTTPRequestHandler):
    responses = []
    requests = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        type(self).requests.append(payload)
        response = type(self).responses.pop(0)
        body = json.dumps({
            "choices": [{"index": 0, "message": response, "finish_reason":
                         "tool_calls" if response.get("tool_calls") else "stop"}]
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


class RealBrainToolLoopTests(unittest.TestCase):
    def test_http_brain_observes_failure_uses_fallback_and_answers_from_file(self):
        marker = "JARVIS_LOCAL_HTTP_TOOL_LOOP_MARKER"
        with tempfile.TemporaryDirectory() as workspace:
            Path(workspace, "notes.txt").write_text(
                f"Recovered local note: {marker}\n", encoding="utf-8"
            )

            LocalModelHandler.requests = []
            LocalModelHandler.responses = [
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "inspect-1",
                        "type": "function",
                        "function": {
                            "name": "inspect_file",
                            "arguments": '{"path":"notes.txt"}',
                        },
                    }],
                },
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "read-1",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": '{"path":"notes.txt"}',
                        },
                    }],
                },
                {
                    "role": "assistant",
                    "content": "已读取本地文件，内容标记为 " + marker,
                },
            ]
            server = ThreadingHTTPServer(("127.0.0.1", 0), LocalModelHandler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ, {
                    "JARVIS_MODEL_BASE_URL": f"http://127.0.0.1:{server.server_port}/v1",
                    "JARVIS_MODEL_NAME": "offline-test-model",
                    "JARVIS_MODEL_TIMEOUT": "5",
                    "JARVIS_WORKSPACE": workspace,
                }, clear=False):
                    brain = Brain()
                    memory = Mock()
                    memory.recent_context.return_value = []
                    tools = ToolRegistry(task_store=Mock())

                    def fail_inspection(path):
                        raise OSError("simulated local inspection failure")

                    events = []
                    with patch.dict(tools._tools, {"inspect_file": fail_inspection}):
                        answer = ask_jarvis(
                            brain, memory, tools,
                            "读取 notes.txt 并总结内容",
                            raise_model_errors=True,
                            tool_events=events,
                            tool_names=["inspect_file", "read_file"],
                        )
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)

        self.assertIn(marker, answer)
        self.assertEqual(len(LocalModelHandler.requests), 3)
        self.assertTrue(all(item.get("tools") for item in LocalModelHandler.requests))
        self.assertTrue(all(item.get("tool_choice") == "auto"
                            for item in LocalModelHandler.requests))
        self.assertIn("工具执行失败", LocalModelHandler.requests[1]["messages"][-1]["content"])
        self.assertIn("simulated local inspection failure",
                      LocalModelHandler.requests[1]["messages"][-1]["content"])
        self.assertIn(marker, LocalModelHandler.requests[2]["messages"][-1]["content"])
        self.assertEqual([item["tool_name"] for item in events],
                         ["inspect_file", "read_file"])
        self.assertEqual([item["status"] for item in events], ["failed", "success"])
        self.assertEqual(events[0]["error_type"], "OSError")


if __name__ == "__main__":
    unittest.main()
