"""Focused offline tests for the model adapter."""
from __future__ import annotations

import io
import json
import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from jarvis_v2.brain import Brain


class BrainTests(unittest.TestCase):
    def make_brain(self, **env: str) -> Brain:
        values = {
            "JARVIS_MODEL_BASE_URL": "https://example.invalid/v1",
            "JARVIS_MODEL_NAME": "test-model",
            "JARVIS_MODEL_API_KEY": "test-secret",
            "JARVIS_MODEL_TIMEOUT": "7",
        }
        values.update(env)
        with patch.dict(os.environ, values, clear=True):
            return Brain()

    def test_local_mode_does_not_make_network_request(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            brain = Brain()
        with patch("urllib.request.urlopen") as urlopen:
            answer = brain.reply([{"role": "user", "content": "你好"}])
        self.assertIn("本地演示模式", answer)
        self.assertIn("你好", answer)
        urlopen.assert_not_called()

    def test_status_reports_config_without_network_request(self) -> None:
        brain = self.make_brain()
        self.assertIn("test-model", brain.status())
        self.assertIn("尚未验证连通性", brain.status())

    def test_chat_completion_request_uses_configured_model_and_key(self) -> None:
        brain = self.make_brain()
        body = json.dumps({
            "choices": [{"message": {"content": "你好，主人。"}}]
        }).encode()
        response = io.BytesIO(body)
        with patch.dict(os.environ, {"JARVIS_MODEL_API_KEY": "test-secret"}):
            with patch("urllib.request.urlopen", return_value=response) as urlopen:
                answer = brain.reply([{"role": "user", "content": "你好"}])
        request = urlopen.call_args.args[0]
        payload = json.loads(request.data.decode())
        self.assertEqual(answer, "你好，主人。")
        self.assertEqual(request.full_url, "https://example.invalid/v1/chat/completions")
        self.assertEqual(payload["model"], "test-model")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-secret")
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 7)

    def test_http_error_does_not_expose_request_credentials(self) -> None:
        brain = self.make_brain()
        error = HTTPError(
            "https://example.invalid/v1/chat/completions",
            401,
            "Unauthorized",
            {},
            io.BytesIO(b'{"error":{"message":"invalid key"}}'),
        )
        with patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaisesRegex(RuntimeError, "HTTP 401：invalid key") as caught:
                brain.reply([{"role": "user", "content": "hello"}])
        self.assertNotIn("test-secret", str(caught.exception))

    def test_invalid_timeout_is_rejected(self) -> None:
        with patch.dict(os.environ, {"JARVIS_MODEL_TIMEOUT": "999"}, clear=True):
            with self.assertRaises(ValueError):
                Brain()


if __name__ == "__main__":
    unittest.main()


class BrainConnectionProbeTests(unittest.TestCase):
    def test_connection_probe_uses_explicit_minimal_request(self) -> None:
        brain = BrainTests().make_brain()
        with patch.object(brain, "complete", return_value={"content": "OK"}) as complete:
            result = brain.test_connection()
        self.assertIn("模型连接成功", result)
        self.assertIn("test-model", result)
        complete.assert_called_once_with([
            {"role": "user", "content": "请只回复 OK，用于连接测试。"}
        ])

    def test_connection_probe_without_configuration_does_not_call_network(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            brain = Brain()
        with patch("urllib.request.urlopen") as urlopen:
            result = brain.test_connection()
        self.assertIn("没有发送网络请求", result)
        urlopen.assert_not_called()

    def test_connection_probe_rejects_empty_response(self) -> None:
        brain = BrainTests().make_brain()
        with patch.object(brain, "complete", return_value={"content": ""}):
            with self.assertRaisesRegex(RuntimeError, "没有可读文本"):
                brain.test_connection()
