"""Store the optional local Ollama preset in the JARVIS data directory."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from .local_launcher import DEFAULT_MODEL, DEFAULT_PORT


def config_path() -> Path:
    configured_home = os.environ.get("JARVIS_HOME")
    root = Path(configured_home).expanduser() if configured_home else Path.home() / ".jarvis-v2"
    return root / "local-model.json"


def validate_preset(model: str, port: int) -> tuple[str, int]:
    model = model.strip()
    if not model or any(char.isspace() for char in model):
        raise ValueError("请输入有效的 Ollama 模型名称。")
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("端口必须在 1 到 65535 之间。")
    return model, port


def load_preset(path: Path | None = None) -> tuple[str, int] | None:
    if path is None:
        try:
            path = config_path()
        except RuntimeError:
            return None  # No home directory is available in this process.
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("model"), str):
        raise ValueError("本地模型配置格式无效。")
    return validate_preset(data["model"], data.get("port"))


def default_preset() -> tuple[str, int]:
    return DEFAULT_MODEL, DEFAULT_PORT


def save_preset(model: str, port: int, path: Path | None = None) -> None:
    model, port = validate_preset(model, port)
    path = path or config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix="local-model-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump({"model": model, "port": port}, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
