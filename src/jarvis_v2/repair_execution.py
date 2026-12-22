"""One-time, owner-confirmed repair execution with bounded verification."""
from __future__ import annotations

import hashlib
import json
import secrets

from .repair_log import record_repair_tool_event
from .test_runner import run_workspace_tests
from .workspace import preview_workspace_file_change, write_workspace_file

_PENDING: dict[str, dict[str, str]] = {}
_MAX_PENDING = 20


def prepare_repair_change(
    path: str, content: str, expected_sha256: str, test_target: str = "all"
) -> str:
    """Create a read-only preview bound to the exact change and verification target."""
    if not isinstance(test_target, str) or not test_target.strip():
        raise ValueError("test_target 必须是有效的测试目标")
    preview = json.loads(preview_workspace_file_change(path, content, expected_sha256))
    if not preview.get("changed"):
        raise ValueError("拟议内容与当前文件完全相同，无需执行")
    approval_id = secrets.token_urlsafe(18)
    diff = preview["diff"]
    _PENDING[approval_id] = {
        "path": path,
        "content": content,
        "expected_sha256": expected_sha256,
        "proposed_sha256": preview["proposed_sha256"],
        "diff_sha256": hashlib.sha256(diff.encode("utf-8")).hexdigest(),
        "test_target": test_target.strip(),
    }
    while len(_PENDING) > _MAX_PENDING:
        _PENDING.pop(next(iter(_PENDING)))
    return json.dumps({
        "status": "awaiting_owner_approval",
        "approval_id": approval_id,
        "path": preview["path"],
        "current_sha256": preview["current_sha256"],
        "proposed_sha256": preview["proposed_sha256"],
        "test_target": test_target.strip(),
        "diff": diff,
        "write_performed": False,
        "approval_instruction": (
            f"主人审阅完整 diff 和测试目标后，在本地终端输入 "
            f"/approve-repair {approval_id} 才会执行；否则不写入。"
        ),
    }, ensure_ascii=False, indent=2)


def execute_approved_repair(approval_id: str) -> str:
    """Consume approval, revalidate, write with backup, then run one bounded test target."""
    if not isinstance(approval_id, str) or not approval_id.strip():
        raise ValueError("必须提供有效 approval_id")
    pending = _PENDING.pop(approval_id, None)
    if pending is None:
        raise ValueError("授权不存在、已使用或已过期；请重新检查并生成预览")

    preview = json.loads(preview_workspace_file_change(
        pending["path"], pending["content"], pending["expected_sha256"]
    ))
    diff_hash = hashlib.sha256(preview["diff"].encode("utf-8")).hexdigest()
    if (preview.get("proposed_sha256") != pending["proposed_sha256"]
            or diff_hash != pending["diff_sha256"] or not preview.get("changed")):
        raise ValueError("当前文件或差异已变化，授权失效；请重新检查并审阅")

    write_result = write_workspace_file(
        pending["path"], pending["content"], pending["expected_sha256"]
    )
    try:
        record_repair_tool_event(
            "write_file",
            {"path": pending["path"], "expected_sha256": pending["expected_sha256"]},
            write_result,
        )
    except (OSError, ValueError):
        pass

    verification_raw = run_workspace_tests(pending["test_target"])
    try:
        report_start = verification_raw.find("{")
        if report_start < 0:
            raise json.JSONDecodeError("missing JSON object", verification_raw, 0)
        verification = json.loads(verification_raw[report_start:])
        if not isinstance(verification, dict):
            raise ValueError("测试报告不是 JSON 对象")
    except (json.JSONDecodeError, TypeError, ValueError):
        verification = {"status": "invalid_report", "raw_report": str(verification_raw)[:2000]}
    try:
        record_repair_tool_event(
            "run_tests", {"target": pending["test_target"]}, str(verification_raw)
        )
    except (OSError, ValueError):
        pass

    test_status = verification.get("status")
    if test_status == "passed" and verification.get("exit_code") == 0:
        status = "verified"
    elif test_status == "timeout":
        status = "verification_timeout"
    elif test_status == "failed":
        status = "verification_failed"
    else:
        status = "verification_error"

    return json.dumps({
        "status": status,
        "path": pending["path"],
        "proposed_sha256": pending["proposed_sha256"],
        "write_performed": True,
        "write_result": write_result,
        "approval_consumed": True,
        "verification_target": pending["test_target"],
        "verification": verification,
        "next_step": (
            "修改和指定测试均已通过。"
            if status == "verified"
            else "文件已修改并备份，但验证未通过或结果异常；保留现场，检查报告后再决定下一步，不要自动重试。"
        ),
    }, ensure_ascii=False, indent=2)
