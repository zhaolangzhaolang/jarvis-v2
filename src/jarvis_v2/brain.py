"""Pluggable OpenAI-compatible chat brain using only the standard library."""
from __future__ import annotations
import json, os, urllib.error, urllib.request
from urllib.parse import urlsplit
from .local_model_config import load_preset

class Brain:
    """Talk to a configured Chat Completions endpoint, or run locally without one."""
    def __init__(self) -> None:
        self.base_url = os.getenv("JARVIS_MODEL_BASE_URL", "").strip().rstrip("/")
        self.model = os.getenv("JARVIS_MODEL_NAME", "").strip()
        self.local_config_error = None
        if not self.base_url and not self.model:
            try:
                preset = load_preset()
                if preset:
                    self.model, port = preset
                    self.base_url = f"http://127.0.0.1:{port}/v1"
            except (OSError, ValueError) as exc:
                self.local_config_error = str(exc)
        self.timeout = self._timeout_from_env()

    @staticmethod
    def _timeout_from_env() -> float:
        raw = os.getenv("JARVIS_MODEL_TIMEOUT", "60").strip()
        try:
            value = float(raw)
        except ValueError as exc:
            raise ValueError("JARVIS_MODEL_TIMEOUT 必须是数字") from exc
        if not 1 <= value <= 300:
            raise ValueError("JARVIS_MODEL_TIMEOUT 必须在 1 到 300 秒之间")
        return value

    @property
    def is_configured(self) -> bool:
        return bool(self.base_url and self.model)

    def status(self) -> str:
        if self.local_config_error:
            return f"本地模型配置读取失败：{self.local_config_error}"
        if not self.base_url and not self.model:
            return "本地演示模式（尚未配置模型）"
        if not self.base_url or not self.model:
            missing = "JARVIS_MODEL_BASE_URL" if not self.base_url else "JARVIS_MODEL_NAME"
            return f"模型配置不完整：缺少 {missing}"
        try:
            parsed = urlsplit(self.base_url)
        except ValueError:
            return "模型地址无效"
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return "模型地址无效：仅支持 http/https URL"
        return f"已配置兼容模型：{self.model}（尚未验证连通性）"

    def test_connection(self) -> str:
        """Send a minimal explicit connectivity probe; never run during startup."""
        if not self.is_configured:
            return "尚未配置模型；没有发送网络请求。"
        message = self.complete([
            {"role": "user", "content": "请只回复 OK，用于连接测试。"}
        ])
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError("模型连接已建立，但响应没有可读文本；请检查模型兼容性。")
        return f"模型连接成功：{self.model}；已收到有效响应。"

    def reply(self, messages: list[dict]) -> str:
        message = self.complete(messages)
        content = message.get("content")
        return content.strip() if isinstance(content, str) else ""

    def complete(self, messages: list[dict], tools: list[dict] | None = None) -> dict:
        """Return the assistant message, including optional function tool_calls."""
        if not messages:
            raise ValueError("消息列表不能为空")
        if not self.is_configured:
            return {"role": "assistant", "content": self._local_reply(messages[-1].get("content", ""))}
        parsed = urlsplit(self.base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise RuntimeError("大脑连接失败：JARVIS_MODEL_BASE_URL 必须是有效的 http/https URL")
        payload = {"model": self.model, "messages": messages, "temperature": 0.7}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        request_data = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        api_key = os.getenv("JARVIS_MODEL_API_KEY", "").strip()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions", data=request_data,
            headers=headers, method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                data = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"模型服务返回 HTTP {exc.code}：{self._http_error_detail(exc)}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", None)
            detail = f"请求超时（{self.timeout:g} 秒）" if isinstance(reason, TimeoutError) or isinstance(exc, TimeoutError) else "网络连接失败，请检查地址和网络"
            raise RuntimeError(f"大脑连接失败：{detail}") from None
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise RuntimeError("大脑连接失败：模型服务返回的不是有效 JSON") from None
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            raise RuntimeError("大脑连接失败：响应缺少 choices[0].message") from None
        if not isinstance(message, dict):
            raise RuntimeError("大脑连接失败：模型响应格式无效")
        return message

    @staticmethod
    def _http_error_detail(exc: urllib.error.HTTPError) -> str:
        try:
            body = exc.read(4096).decode("utf-8", errors="replace")
            parsed = json.loads(body)
            message = parsed.get("error", {}).get("message")
            if isinstance(message, str) and message.strip():
                return message.strip()[:500]
        except (OSError, json.JSONDecodeError, AttributeError, TypeError):
            pass
        return "请检查模型地址、模型名称、API Key 和服务额度"

    @staticmethod
    def _local_reply(text: str) -> str:
        return ("我现在运行在本地演示模式，还没有连接语言模型。"
                "我已经可以保存对话、调用基础工具并生成升级提案。\n"
                f"你刚才说的是：{text}\n"
                "配置 JARVIS_MODEL_BASE_URL 和 JARVIS_MODEL_NAME 后，就可以接入真实模型。")
