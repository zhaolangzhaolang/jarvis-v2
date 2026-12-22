"""Conservative verification of persisted tool-result evidence."""
from __future__ import annotations

import math
import re


_HASH = re.compile(r"^[0-9a-f]{64}$")
_MAX_TEST_SECONDS = 300.0


def _duration_exceeds_limit(value: object) -> bool:
    try:
        return math.isfinite(value) and value > _MAX_TEST_SECONDS
    except (OverflowError, TypeError, ValueError):
        return True


def _valid_test_duration(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value) and 0 <= value <= _MAX_TEST_SECONDS
    except (OverflowError, TypeError, ValueError):
        return False


def verify_execution_evidence(step: dict) -> dict:
    """Verify evidence consistency; never infer that the task goal is complete.

    A file write is independently corroborated only when a later inspection of
    the same path reports the exact post-write SHA-256. A test report is accepted
    only when its status and exit code agree and its duration is within policy.
    """
    if not isinstance(step, dict):
        raise ValueError("步骤数据必须是对象")
    required = step.get("required_evidence", [])
    if (
        not isinstance(required, list)
        or any(
            not isinstance(item, str) or item not in {"test_report", "file_write"}
            for item in required
        )
        or len(set(required)) != len(required)
    ):
        raise ValueError("步骤证据要求包含无效或重复类型")
    attempts = step.get("execution_attempts", [])
    if not isinstance(attempts, list):
        raise ValueError("执行尝试必须是列表")
    if not attempts:
        issues = ["没有可核验的执行尝试记录。"]
        issues.extend(f"缺少必需证据：{kind}。" for kind in required)
        return {
            "status": "needs_review",
            "verified_checks": [],
            "issues": issues,
            "ready_for_owner_review": False,
            "goal_completed": False,
        }

    attempt = attempts[-1]
    if not isinstance(attempt, dict):
        raise ValueError("最近执行尝试必须是对象")
    if attempt.get("status") != "reported":
        issues = [f"最近执行尝试状态为 {attempt.get('status', 'unknown')}，不是正常报告。"]
        issues.extend(f"尚未核验必需证据：{kind}。" for kind in required)
        return {
            "status": "needs_review",
            "verified_checks": [],
            "issues": issues,
            "ready_for_owner_review": False,
            "goal_completed": False,
        }

    events = attempt.get("tool_events", [])
    if not isinstance(events, list):
        raise ValueError("工具事件必须是列表")
    checks = []
    issues = []
    writes = []
    inspections = []
    latest_test_issues = {}

    for index, event in enumerate(events):
        if not isinstance(event, dict) or event.get("status") != "success":
            continue
        evidence = event.get("result_evidence")
        if not isinstance(evidence, dict):
            continue
        kind = evidence.get("kind")

        tool_name = event.get("tool_name")
        if kind == "test_report" and tool_name == "run_tests":
            target_key = evidence.get("target")
            # A newer report for the same target supersedes an earlier pass.
            # Never let an old successful run hide a later failed/timeout run.
            report_key = target_key if isinstance(target_key, str) else f"<invalid-target-{index}>"
            if isinstance(target_key, str):
                checks = [
                    item for item in checks
                    if not (
                        item.get("type") == "test_report"
                        and item.get("target") == target_key[:120]
                    )
                ]
            status = evidence.get("result_status")
            exit_code = evidence.get("exit_code")
            target = evidence.get("target")
            duration = evidence.get("duration_seconds")
            valid_duration = _valid_test_duration(duration)
            if (
                status == "passed"
                and isinstance(target, str) and bool(target.strip())
                and isinstance(exit_code, int) and not isinstance(exit_code, bool)
                and exit_code == 0 and valid_duration
            ):
                checks.append({
                    "type": "test_report",
                    "target": target[:120],
                    "exit_code": 0,
                    "duration_seconds": float(duration),
                    "message": "测试报告状态为 passed，退出码为 0，耗时符合 5 分钟上限。",
                })
                latest_test_issues[report_key] = None
            elif status == "timeout" or (
                isinstance(duration, (int, float)) and not isinstance(duration, bool)
                and _duration_exceeds_limit(duration)
            ):
                latest_test_issues[report_key] = "测试运行超过 5 分钟或报告为 timeout，不能作为通过证据。"
            elif status == "failed" or (exit_code is not None and exit_code != 0):
                latest_test_issues[report_key] = "测试报告显示失败或退出码非 0。"
            else:
                latest_test_issues[report_key] = "测试报告缺少一致的 passed 状态、退出码 0 或有效耗时。"

        elif kind == "file_write" and tool_name == "write_file":
            path = evidence.get("path")
            before = evidence.get("before_sha256")
            after = evidence.get("after_sha256")
            if (
                isinstance(path, str) and path
                and isinstance(before, str) and _HASH.fullmatch(before)
                and isinstance(after, str) and _HASH.fullmatch(after)
                and before != after
            ):
                writes.append((index, path, after))
            else:
                issues.append("文件写入记录缺少有效路径、前后哈希，或哈希没有变化。")

        elif kind == "file_inspection" and tool_name == "inspect_file":
            path = evidence.get("path")
            digest = evidence.get("sha256")
            if not isinstance(path, str) or not isinstance(digest, str) or not _HASH.fullmatch(digest):
                issues.append("文件检查记录缺少有效路径或 SHA-256。")
                continue
            inspections.append((index, path, digest))

    # Only the latest write to each path is eligible. An inspection that
    # corroborated an earlier write must not mask a later, unverified rewrite.
    latest_writes = {}
    for write in writes:
        latest_writes[write[1]] = write
    for path, (write_index, _path, digest) in latest_writes.items():
        matching = any(
            inspection_index > write_index
            and inspected_path == path
            and inspected_digest == digest
            for inspection_index, inspected_path, inspected_digest in inspections
        )
        if matching:
            checks.append({
                "type": "file_write",
                "path": path[:240],
                "sha256": digest,
                "message": "最近一次写入后再次读取同一路径，当前哈希与写入结果一致。",
            })
        else:
            issues.append(f"文件 {path[:240]} 的最近一次写入尚未通过后续哈希检查。")

    issues.extend(message for message in latest_test_issues.values() if message)

    verified_types = {item.get("type") for item in checks}
    missing = [item for item in required if item not in verified_types]
    for item in missing:
        issues.append(
            "缺少必需证据：" + (
                "测试通过报告（test_report）。" if item == "test_report"
                else "文件写入后哈希复核（file_write）。"
            )
        )

    if not checks and not issues:
        issues.append("没有发现足以独立核验的测试通过报告或写入后文件哈希复核。")
    requirements_met = not missing

    return {
        "status": "evidence_verified" if checks and requirements_met else "needs_review",
        "verified_checks": checks,
        "issues": issues,
        "ready_for_owner_review": bool(checks) and requirements_met,
        "goal_completed": False,
    }
