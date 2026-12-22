"""Bounded unittest runner with failure-location hints."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path


TEST_TIMEOUT_SECONDS = 5 * 60
MAX_OUTPUT_CHARS = 20_000
MAX_SOURCE_CONTEXT_CHARS = 8_000
_TARGET_RE = re.compile(r"test_[A-Za-z0-9_]+\.py\Z")
_METHOD_TARGET_RE = re.compile(r"(test_[A-Za-z0-9_]+\.py)::([A-Za-z_][A-Za-z0-9_]*)::(test_[A-Za-z0-9_]*)\Z")
_FAILURE_RE = re.compile(r"^(?:FAIL|ERROR): (.+)$", re.MULTILINE)
_FRAME_RE = re.compile(r'^  File "([^"]+)", line (\d+), in ([^\n]+)', re.MULTILINE)
_TEST_MARKER_RE = re.compile(r"^(test_[A-Za-z0-9_]+(?: \([^\n]+\))? \.\.\.)(?:\s+(ok|FAIL|ERROR|skipped(?: \([^\n]*\))?))?\s*$", re.MULTILINE)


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
    markers = _TEST_MARKER_RE.findall(output)
    progress = [marker for marker, _result in markers]
    if status == "timeout":
        if progress:
            hints.append("超时前最后可见测试标记（不代表已完成）：" + progress[-1])
        else:
            hints.append("输出中未捕获到具体测试名；请检查最后输出并复现该测试")
    if status == "failed" and not failures and not frames:
        hints.append("未识别到标准 unittest 失败堆栈；请检查原始输出中的导入错误或启动错误")
    if status == "passed":
        hints.append("全部目标测试以退出码 0 结束")
    return "\n".join(hints) if hints else "没有额外诊断线索"



def _parse_unittest_test_id(test_id: str) -> dict[str, str] | None:
    """Map a unittest ID to its test file, class, and method.

    unittest IDs may include package components (for example,
    package.tests.test_sample.Sample.test_case). The final two components
    identify the TestCase class and method; all preceding components form
    the importable module path.
    """
    if not isinstance(test_id, str):
        return None
    parts = test_id.split(".")
    if len(parts) < 3:
        return None
    module_parts, test_class, test_method = parts[:-2], parts[-2], parts[-1]
    identifier = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
    if not all(identifier.fullmatch(part) for part in parts):
        return None
    if not test_method.startswith("test_"):
        return None
    # unittest discover -s tests imports test modules without the
    # "tests." prefix, but report paths must remain workspace-relative.
    # Normalize both forms to the real on-disk path under the tests directory.
    if module_parts and module_parts[0] == "tests":
        module_parts = module_parts[1:]
    if not module_parts or not module_parts[-1].startswith("test_"):
        return None
    return {
        "test_file": "tests/" + "/".join(module_parts) + ".py",
        "test_class": test_class,
        "test_method": test_method,
    }


def build_test_failure_report(output: str, status: str, target: str,
                              duration_seconds: float, exit_code: int | None,
                              root: Path | None = None) -> dict:
    """Build an evidence-led JSON report; possible causes are explicitly hypotheses."""
    failures = list(dict.fromkeys(_FAILURE_RE.findall(output)))[:10]
    frames = list(dict.fromkeys(_FRAME_RE.findall(output)))
    source_locations: list[dict[str, str | int]] = []
    base = root.resolve() if root is not None else None
    for raw_path, raw_line, function in frames:
        candidate = Path(raw_path)
        if not candidate.is_absolute() and base is not None:
            candidate = base / candidate
        try:
            resolved = candidate.resolve(strict=True)
            if base is None or not resolved.is_file():
                continue
            relative = resolved.relative_to(base).as_posix()
            line_number = int(raw_line)
        except (OSError, ValueError):
            continue
        source_locations.append({"path": relative, "line": line_number, "function": function})

    markers = _TEST_MARKER_RE.findall(output)
    progress = [marker for marker, _result in markers]
    exception_lines = re.findall(
        r"^(?:[A-Za-z_][\w.]*?(?:Error|Exception)|AssertionError)(?::.*)?$",
        output, re.MULTILINE,
    )
    error_summary = exception_lines[-1] if exception_lines else (
        failures[0] if failures else ("测试进程超过硬超时" if status == "timeout" else "")
    )
    possible_causes: list[str] = []
    if re.search(r"ModuleNotFoundError|ImportError", output):
        possible_causes.append("导入或依赖缺失（候选原因，需核对环境与导入路径）")
    if re.search(r"AssertionError|FAIL:", output):
        possible_causes.append("断言结果与预期不一致（候选原因，需检查断言和实际值）")
    if re.search(r"SyntaxError|IndentationError", output):
        possible_causes.append("Python 语法或缩进错误（候选原因，需核对报告位置）")
    if status == "timeout":
        possible_causes.append("测试执行超过 300 秒；可能存在慢测试、阻塞或循环（尚未证实具体根因）")
    if status == "failed" and not possible_causes:
        possible_causes.append("现有输出不足以分类根因，需检查原始错误与复现结果")

    evidence = []
    if failures:
        evidence.append({"type": "failed_tests", "items": failures})
    if source_locations:
        evidence.append({"type": "traceback_locations", "items": source_locations})
    if error_summary:
        evidence.append({"type": "error_summary", "value": error_summary})
    if progress:
        evidence.append({"type": "last_visible_progress", "value": progress[-1]})
    if status == "timeout":
        evidence.append({"type": "timeout_threshold_seconds", "value": TEST_TIMEOUT_SECONDS})

    failed_test_ids = []
    for failure in failures:
        match = re.search(r"\(([^()]+)\)$", failure)
        if match:
            failed_test_ids.append(match.group(1))
    parsed_test = failed_test_ids[0] if failed_test_ids else None
    parsed_identity = _parse_unittest_test_id(parsed_test) if parsed_test else None
    primary_location = next(
        (location for location in reversed(source_locations) if not location["path"].startswith("tests/")),
        source_locations[-1] if source_locations else None,
    )

    last_marker = markers[-1] if markers else None
    last_visible_test = last_marker[0] if last_marker else None
    last_visible_test_state = (
        "completed" if last_marker and last_marker[1] else
        ("running_or_output_truncated" if last_marker else None)
    )
    if status == "timeout":
        next_steps = ["将最后可见测试标记视为疑似位置而非已完成结果", "单独运行该测试文件或进一步缩小到该测试方法", "检查该测试的等待、循环和外部资源依赖"]
    elif status == "failed":
        next_steps = ["检查失败测试和工作区源码位置", "读取相关源码与测试断言以验证候选原因", "修复后重跑对应单个测试，再运行全部测试"]
    elif status == "passed":
        next_steps = ["本次目标测试已以退出码 0 结束"]
    else:
        next_steps = ["检查测试输出并确认执行状态"]

    return {
        "status": status, "target": target,
        "duration_seconds": round(duration_seconds, 2),
        "timeout_seconds": TEST_TIMEOUT_SECONDS, "exit_code": exit_code,
        "failed_tests": failures, "source_locations": source_locations,
        "failed_test_ids": failed_test_ids,
        "test_file": parsed_identity["test_file"] if parsed_identity else None,
        "test_class": parsed_identity["test_class"] if parsed_identity else None,
        "test_method": parsed_identity["test_method"] if parsed_identity else None,
        "primary_source_location": primary_location,
        "last_progress": progress[-1] if progress else None,
        "last_visible_test": last_visible_test,
        "last_visible_test_state": last_visible_test_state,
        "error_summary": error_summary or None,
        "possible_causes": possible_causes, "evidence": evidence,
        "source_context": _source_context(root, frames) if root is not None else "",
        "next_steps": next_steps,
    }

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
    method_match = _METHOD_TARGET_RE.fullmatch(target) if target != "all" else None
    file_name = method_match.group(1) if method_match else target
    if target == "all":
        pattern = "test*.py"
    else:
        if not _TARGET_RE.fullmatch(file_name):
            raise ValueError(
                "目标仅允许 all、单个 test_*.py 文件，或 "
                "test_file.py::TestClass::test_method"
            )
        candidate = tests_dir / file_name
        if candidate.is_symlink() or not candidate.is_file():
            raise ValueError(f"测试文件不存在或不是普通文件：{file_name}")
        pattern = file_name

    method_pattern = None
    if method_match:
        method_pattern = ".".join((
            Path(file_name).stem, method_match.group(2), method_match.group(3)
        ))
    command = [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", pattern]
    if method_pattern:
        command.extend(["-k", method_pattern])
    command.append("-v")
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

    if method_pattern and re.search(r"Ran 0 tests?", output):
        status = "failed"
        output += " 精确测试目标未匹配到任何测试方法；请核对文件、类名和方法名。"
    output = output[-MAX_OUTPUT_CHARS:] if output else "（测试进程没有输出）"
    exit_text = "无（超时终止）" if exit_code is None else str(exit_code)
    report = build_test_failure_report(output, status, target, elapsed, exit_code, root)
    report["output_tail"] = output
    return "结构化测试故障报告（JSON；possible_causes 均为待验证假设）：\\n" + json.dumps(
        report, ensure_ascii=False, indent=2
    )
