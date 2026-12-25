"""Launch JARVIS with a local Ollama model on Windows or other platforms."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path


DEFAULT_MODEL = "qwen3.5:4b"
DEFAULT_PORT = 11434


def check_model(model: str, port: int) -> tuple[bool, str]:
    """Check the local Ollama model list without generating a response."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/tags", timeout=5) as response:
            data = json.load(response)
        models = data.get("models", [])
        names = {entry.get("name") for entry in models if isinstance(entry, dict)}
    except (OSError, ValueError, AttributeError, TypeError, urllib.error.URLError):
        return False, f"无法读取本地 Ollama 模型列表，请先启动 Ollama（端口 {port}）。"
    expected = model if ":" in model else f"{model}:latest"
    if expected not in names:
        return False, f"未找到模型 {expected}，请先运行 ollama pull {expected}。"
    return True, f"本地模型 {expected} 已就绪。"


def launch_environment(model: str, port: int, data_dir: str | None) -> dict[str, str]:
    """Build a child-only configuration; leave the parent environment unchanged."""
    env = os.environ.copy()
    env["JARVIS_MODEL_BASE_URL"] = f"http://127.0.0.1:{port}/v1"
    env["JARVIS_MODEL_NAME"] = model
    env.pop("JARVIS_MODEL_API_KEY", None)
    env.setdefault("JARVIS_MODEL_TIMEOUT", "120")
    if data_dir:
        env["JARVIS_HOME"] = str(Path(data_dir).expanduser().resolve())
    return env


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="使用本地 Ollama 模型启动 JARVIS")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Ollama 模型名称")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="本地 Ollama 端口")
    parser.add_argument("--data-dir", help="指定已有或新的 JARVIS 数据目录")
    parser.add_argument("--cli", action="store_true", help="启动命令行版")
    parser.add_argument("--check", action="store_true", help="只检查模型是否就绪")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("端口必须在 1 到 65535 之间")
    if not args.model.strip():
        parser.error("模型名称不能为空")
    model = args.model.strip()
    ready, message = check_model(model, args.port)
    print(message)
    if not ready:
        return 1
    if args.check:
        return 0
    module = "jarvis_v2" if args.cli else "jarvis_v2.desktop"
    return subprocess.run(
        [sys.executable, "-m", module],
        env=launch_environment(model, args.port, args.data_dir),
        check=False,
    ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
