"""Bounded unittest runner for the active JARVIS workspace."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

TEST_TIMEOUT_SECONDS = 5 * 60
MAX_OUTPUT_CHARS = 20_000
_TARGET_RE = re.compile(r"test_[A-Za-z0-9_]+\\.py\\Z")


def run_workspace_tests(target: str = "all") -> str:
    """Run all tests or one direct test_*.py file; never accept shell commands."""
    from .workspace import workspace_root

    if not isinstance(target, str):
        raise ValueError("测试目标必须是文本")
    target = target.strip() or "all"
    root = workspace_root()
    tests_dir = root / "tests"
    if not tests_dir.is_dir():
        raise ValueError("工作区中不存在 tests 目录")
    if target == "all":
        pattern = "test*.py"
    else:
        if not _TARGET_RE.fullmatch(target):
            raise ValueError("目标仅允许 all 或 tests 目录下的单个 test_*.py 文件名")
        candidate = tests_dir / target
        if candidate.is_symlink() or not candidate.is_file():
            raise ValueError(f"测试文件不存在或不是普通文件：{target}")
        pattern = target

    command = [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", pattern, "-v"]
    started = time.monotonic()
    try:
        completed = subprocess.run(
            command,
            cwd=root,
            shell=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=TEST_TIMEOUT_SECONDS,
            check=False,
        )
        elapsed = time.monotonic() - started
        status = "passed" if completed.returncode == 0 else "failed"
        output = (completed.stdout or "") + (completed.stderr or "")
        exit_code = completed.returncode
    except subprocess.TimeoutExpired as exc:
        elapsed = time.monotonic() - started
        status = "timeout"
        exit_code = None
        stdout = exc.stdout or ""
        stderr = exc.stderr or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode("utf-8", errors="replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        output = str(stdout) + str(stderr)

    output = output[-MAX_OUTPUT_CHARS:] if output else "（测试进程没有输出）"
    exit_text = "无（超时终止）" if exit_code is None else str(exit_code)
    return (
        f"测试状态：{status}\n"
        f"目标：{target}\n"
        f"耗时：{elapsed:.2f} 秒\n"
        f"超时阈值：{TEST_TIMEOUT_SECONDS} 秒（5 分钟）\n"
        f"退出码：{exit_text}\n"
        f"输出（最多保留末尾 {MAX_OUTPUT_CHARS} 字符）：\n{output}"
    )
