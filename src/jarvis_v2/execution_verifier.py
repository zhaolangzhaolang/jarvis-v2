"""Conservative verification of persisted tool-result evidence."""
from __future__ import annotations

import ipaddress
import math
import re
from urllib.parse import urlsplit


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


def _valid_public_webpage_url(value: object) -> bool:
    if not isinstance(value, str) or not value or len(value) > 2048:
        return False
    try:
        parsed = urlsplit(value)
        hostname = (parsed.hostname or "").rstrip(".").lower()
        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.netloc or not hostname
            or parsed.username is not None or parsed.password is not None
            or not hostname or hostname == "localhost"
            or hostname.endswith((".localhost", ".local"))
            or parsed.query or parsed.fragment
            or parsed.port is not None and not 1 <= parsed.port <= 65535
        ):
            return False
        try:
            address = ipaddress.ip_address(hostname)
        except ValueError:
            return True
        return address.is_global
    except ValueError:
        return False


def _verified_file_batch_check(step: dict) -> dict | None:
    """Accept only a complete, latest, read-only hash match for an approved batch."""
    batches = step.get("owner_approved_repair_batches", [])
    if not isinstance(batches, list) or not batches:
        return None
    batch = batches[-1]
    if not isinstance(batch, dict) or batch.get("status") != "verified":
        return None
    approval_id = batch.get("approval_id")
    batch_id = batch.get("batch_id")
    planned_files = batch.get("files")
    verification = batch.get("latest_verification")
    if (
        not isinstance(approval_id, str) or not approval_id
        or not isinstance(batch_id, str) or not batch_id
        or not isinstance(planned_files, list) or not planned_files or len(planned_files) > 20
        or not isinstance(verification, dict)
        or verification.get("status") != "matched"
        or verification.get("batch_status") != "verified"
        or verification.get("read_only") is not True
        or verification.get("task_completion_authorized") is not False
        or not isinstance(verification.get("verified_at"), str)
        or not verification.get("verified_at")
    ):
        return None
    verification_history = batch.get("verification_history")
    if (
        not isinstance(verification_history, list)
        or not verification_history
        or verification_history[-1] != verification
    ):
        return None
    verified_files = verification.get("files")
    file_count = verification.get("file_count")
    if (
        not isinstance(verified_files, list)
        or len(verified_files) != len(planned_files)
        or isinstance(file_count, bool)
        or not isinstance(file_count, int)
        or file_count != len(planned_files)
    ):
        return None
    planned_by_path = {}
    for item in planned_files:
        if not isinstance(item, dict):
            return None
        path = item.get("path")
        digest = item.get("proposed_sha256")
        if (
            not isinstance(path, str) or not path
            or path in planned_by_path
            or item.get("write_status") != "written"
            or not isinstance(digest, str) or not _HASH.fullmatch(digest.lower())
        ):
            return None
        planned_by_path[path] = digest.lower()
    verified_by_path = {}
    for item in verified_files:
        if not isinstance(item, dict):
            return None
        path = item.get("path")
        expected = item.get("expected_sha256")
        current = item.get("current_sha256")
        if (
            not isinstance(path, str) or path not in planned_by_path
            or path in verified_by_path
            or item.get("status") != "matched"
            or not isinstance(expected, str) or not _HASH.fullmatch(expected.lower())
            or not isinstance(current, str) or not _HASH.fullmatch(current.lower())
            or expected.lower() != planned_by_path[path]
            or current.lower() != expected.lower()
        ):
            return None
        verified_by_path[path] = current.lower()
    if set(verified_by_path) != set(planned_by_path):
        return None
    return {
        "type": "file_batch",
        "batch_id": batch_id[:80],
        "file_count": len(planned_by_path),
        "verified_at": verification["verified_at"][:40],
        "message": (
            "最近一次主人批准批次的全部文件曾通过只读 SHA-256 匹配核验；"
            "这是带时间戳的历史证据，主人确认前仍需检查当前文件。"
        ),
    }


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
            not isinstance(item, str) or item not in {"test_report", "file_write", "webpage_read", "file_batch"}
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
    webpage_reads = []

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

        elif kind == "webpage_read" and tool_name == "read_webpage":
            source_url = evidence.get("url")
            title = evidence.get("title", "")
            content_chars = evidence.get("content_chars")
            truncated = evidence.get("content_truncated")
            if (
                evidence.get("result_status") == "read"
                and _valid_public_webpage_url(source_url)
                and isinstance(content_chars, int) and not isinstance(content_chars, bool)
                and content_chars > 0
                and isinstance(truncated, bool)
                and (isinstance(title, str) or title is None)
            ):
                webpage_reads.append({
                    "type": "webpage_read",
                    "url": source_url[:2048],
                    "title": (title or "")[:300],
                    "content_chars": content_chars,
                    "content_truncated": truncated,
                    "message": "已记录一次成功的公开网页读取及其来源地址；网页内容仍属于外部不可信资料。",
                })
                if truncated:
                    issues.append(f"网页来源 {source_url[:180]} 的正文被截断，主人复核时需检查资料完整性。")
            else:
                issues.append("公开网页读取记录缺少成功状态、有效来源 URL 或完整的读取元数据。")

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

    checks.extend(webpage_reads)
    file_batch_check = _verified_file_batch_check(step)
    if file_batch_check is not None:
        checks.append(file_batch_check)
    elif "file_batch" in required and step.get("owner_approved_repair_batches"):
        issues.append("最近的主人审批文件批次没有完整、匹配且成功的只读哈希核验。")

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
                else "文件写入后哈希复核（file_write）。" if item == "file_write"
                else "成功的公开网页来源读取（webpage_read）。" if item == "webpage_read"
                else "主人批准的完整文件批次哈希核验（file_batch）。"
            )
        )

    if not checks and not issues:
        issues.append("没有发现足以独立核验的测试通过报告、写入后文件哈希复核、公开网页来源读取或主人批准文件批次核验。")
    requirements_met = not missing

    return {
        "status": "evidence_verified" if checks and requirements_met else "needs_review",
        "verified_checks": checks,
        "issues": issues,
        "ready_for_owner_review": bool(checks) and requirements_met,
        "goal_completed": False,
    }
