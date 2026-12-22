"""Bounded unittest runner with failure-location hints."""
from __future__ import annotations

import re
import subprocess
import sys
import time
from pathlib import Path


TEST_TIMEOUT_SECONDS = 5 * 60
MAX_OUTPUT_CHARS = 20_000
MAX_SOURCE_CONTEXT_CHARS = 8_000
_TARGET_RE = re.compile(r"test_[A-Za-z0-9_]+\.py\Z")
_FAILURE_RE = re.compile(r"^(?:FAIL|ERROR): (.+)$", re.MULTILINE)
_FRAME_RE = re.compile(r'^  File "([^"]+)", line (\d+), in ([^\n]+)', re.MULTILINE)
_PROGRESS_RE = re.compile(r"^(test_[A-Za-z0-9_]+(?: \([^\n]+\))? \.\.\.)$", re.MULTILINE)


def _source_context(root: Path, frames: list[tuple[str, str, str]]) -> str:
    """Read small, bounded excerpts only from traceback files inside the workspace."""
    excerpts: list[str] = []
    total = 0
    seen: set[Path] = set()
    for raw_path, raw_line, function in reversed(frames):
        if len(excerpts) >= 5 or total >= MAX_SOURCE_CONTEXT_CHARS:
            break
        candidate = Path(raw_path)
        if not candidate.is_absolute():
            candidate = root / candidate
        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(root.resolve())
            if resolved in seen or not resolved.is_file() or resolved.stat().st_size > 256_000:
                continue
            line_number = int(raw_line)
            if line_number < 1:
                continue
            lines = resolved.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError, ValueError):
            continue
        seen.add(resolved)
        start = max(1, line_number - 4)
        end = min(len(lines), line_number + 4)
        excerpt = "\n".join(
            f"{index}: {lines[index - 1]}"
            for index in range(start, end + 1)
        )
        block = f"{resolved.relative_to(root.resolve()).as_posix()}:{line_number} ({function})\n{excerpt}"
        remaining = MAX_SOURCE_CONTEXT_CHARS - total
        block = block[:remaining]
        if block:
            excerpts.append(block)
            total += len(block)
    return "\n\n".join(excerpts)


def diagnose_test_output(output: str, status: str, root: Path | None = None) -> str:
    """Extract failing tests, workspace traceback frames, and bounded source excerpts."""
    failures = list(dict.fromkeys(_FAILURE_RE.findall(output)))
    frames = list(dict.fromkeys(_FRAME_RE.findall(output)))
    workspace_frames: list[tuple[str, str, str]] = []
    if root is not None:
        base = root.resolve()
        for path, line, function in frames:
            candidate = Path(path)
            if not candidate.is_absolute():
                candidate = base / candidate
            try:
                candidate.resolve(strict=True).relative_to(base)
            except (OSError, ValueError):
                continue
            workspace_frames.append((path, line, function))

    hints = []
    if failures:
        hints.append("失败测试：" + "；".join(failures[:10]))
    if workspace_frames:
        hints.append("工作区异常位置：" + "；".join(
            f"{path}:{line} ({function})" for path, line, function in workspace_frames[-8:]
        ))
        if root is not None:
            excerpts = _source_context(root, workspace_frames)
            if excerpts:
                hints.append("相关源码片段（只读，行号为实际文件行号）：\n" + excerpts)
    if status == "timeout":
        progress = _PROGRESS_RE.findall(output)
        if progress:
            hints.append("超时前最后可见测试进度：" + progress[-1])
        else:
            hints.append("输出中未捕获到具体测试名；请检查最后输出并复现该测试")
    if status == "failed" and not failures and not frames:
        hints.append("未识别到标准 unittest 失败堆栈；请检查原始输出中的导入错误或启动错误")
    if status == "passed":
        hints.append("全部目标测试以退出码 0 结束")
    return "\n".join(hints) if hints else "没有额外诊断线索"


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
    diagnosis = diagnose_test_output(output, status, root)
    return (
        f"测试状态：{status}\n"
        f"目标：{target}\n"
        f"耗时：{elapsed:.2f} 秒\n"
        f"超时阈值：{TEST_TIMEOUT_SECONDS} 秒（5 分钟）\n"
        f"退出码：{exit_text}\n"
        f"诊断线索：\n{diagnosis}\n"
        f"输出（最多保留末尾 {MAX_OUTPUT_CHARS} 字符）：\n{output}"
    )
