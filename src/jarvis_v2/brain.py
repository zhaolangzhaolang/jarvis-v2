"""Pluggable model brain. Uses only the Python standard library."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request


class Brain:
    def reply(self, messages: list[dict[str, str]]) -> str:
        base_url = os.getenv("JARVIS_MODEL_BASE_URL", "").strip().rstrip("/")
        model = os.getenv("JARVIS_MODEL_NAME", "").strip()
        if not base_url or not model:
            return self._local_reply(messages[-1]["content"])

        payload = json.dumps({"model": model, "messages": messages, "temperature": 0.7}).encode()
        headers = {"Content-Type": "application/json"}
        api_key = os.getenv("JARVIS_MODEL_API_KEY", "").strip()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        request = urllib.request.Request(
            f"{base_url}/chat/completions", data=payload, headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                data = json.loads(response.read().decode("utf-8"))
            return data["choices"][0]["message"]["content"] or ""
        except (urllib.error.URLError, TimeoutError, KeyError, IndexError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"大脑连接失败：{exc}") from exc

    @staticmethod
    def _local_reply(text: str) -> str:
        return (
            "我现在运行在本地演示模式，还没有连接语言模型。"
            "我已经可以保存对话、调用基础工具并生成升级提案。\n"
            f"你刚才说的是：{text}\n"
            "配置 JARVIS_MODEL_BASE_URL 和 JARVIS_MODEL_NAME 后，就可以接入真实模型。"
        )
