"""One-time, owner-confirmed repair execution with bounded verification."""
from __future__ import annotations

import hashlib
import json
import re
import secrets

from .repair_log import record_repair_tool_event, record_repair_execution, find_repair_patterns, record_repair_approval_decision
from .repair_planner import build_repair_plan
from .test_runner import run_workspace_tests
from .workspace import (
    preview_workspace_file_change,
    preview_workspace_file_creation,
    write_workspace_file,
    create_workspace_file,
    workspace_root,
)

_PENDING: dict[str, dict[str, object]] = {}
_MAX_PENDING = 20
_TEST_FILE_RE = re.compile(r"test_[A-Za-z0-9_]+[.]py$")
_TEST_METHOD_RE = re.compile(r"(test_[A-Za-z0-9_]+[.]py)::([A-Za-z_][A-Za-z0-9_]*)::(test_[A-Za-z0-9_]*)$")


def _validate_test_target(target: str) -> None:
    if target == "all":
        if not (workspace_root() / "tests").is_dir():
            raise ValueError("工作区中不存在 tests 目录，无法验证修复")
        return
    match = _TEST_METHOD_RE.fullmatch(target)
    file_name = match.group(1) if match else target
    if not _TEST_FILE_RE.fullmatch(file_name):
        raise ValueError("test_target 仅允许 all、单个 test_*.py 或 test_file.py::TestClass::test_method")
    candidate = workspace_root() / "tests" / file_name
    if candidate.is_symlink() or not candidate.is_file():
        raise ValueError(f"测试文件不存在或不是普通文件：{file_name}")


def prepare_repair_change(
    path: str, content: str, expected_sha256: str, test_target: str = "all"
) -> str:
    """Create a read-only preview bound to the exact change and verification target."""
    if not isinstance(test_target, str) or not test_target.strip():
        raise ValueError("test_target 必须是有效的测试目标")
    test_target = test_target.strip()
    _validate_test_target(test_target)
    if expected_sha256 == "NEW_FILE":
        preview = json.loads(preview_workspace_file_creation(path, content))
        operation = "create"
    else:
        preview = json.loads(preview_workspace_file_change(path, content, expected_sha256))
        operation = "replace"
    if not preview.get("changed"):
        raise ValueError("拟议内容与当前文件完全相同，无需执行")
    approval_id = secrets.token_urlsafe(18)
    diff = preview["diff"]
    _PENDING[approval_id] = {
        "path": path,
        "content": content,
        "expected_sha256": expected_sha256,
        "operation": operation,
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
        "operation": operation,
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



def list_pending_repair_approvals() -> list[dict[str, object]]:
    """Return read-only previews for the owner center; never authorizes a write."""
    results: list[dict[str, object]] = []
    for approval_id, pending in list(_PENDING.items())[-_MAX_PENDING:]:
        item: dict[str, object] = {
            "approval_id": approval_id,
            "path": pending["path"],
            "test_target": pending["test_target"],
            "task_context": pending.get("task_context"),
            "approval_command": f"/approve-repair {approval_id}",
        }
        try:
            if pending.get("operation") == "create":
                preview = json.loads(preview_workspace_file_creation(
                    str(pending["path"]), str(pending["content"])
                ))
            else:
                preview = json.loads(preview_workspace_file_change(
                    str(pending["path"]), str(pending["content"]), str(pending["expected_sha256"])
                ))
            item.update({
                "operation": pending.get("operation", "replace"),
                "status": "awaiting_owner_approval" if preview.get("changed") else "no_change",
                "current_sha256": preview.get("current_sha256"),
                "proposed_sha256": preview.get("proposed_sha256"),
                "diff": str(preview.get("diff", ""))[:12000],
            })
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            item.update({"status": "stale_or_unavailable", "diff": "当前文件已变化或预览不可用；请重新检查后再生成预览。"})
        results.append(item)
    return results


def reject_pending_repair_approval(approval_id: str) -> dict[str, object]:
    """Discard one staged repair after explicit owner rejection; no file is written."""
    if not isinstance(approval_id, str) or not approval_id.strip():
        raise ValueError("必须提供有效 approval_id")
    normalized = approval_id.strip()
    pending = _PENDING.pop(normalized, None)
    if pending is None:
        return {"status": "invalid_or_used"}
    record_repair_approval_decision(
        normalized, str(pending["path"]), str(pending["test_target"]),
        "rejected", pending.get("task_context") if isinstance(pending.get("task_context"), dict) else None,
    )
    return {"status": "rejected", "path": str(pending["path"]), "test_target": str(pending["test_target"])}


def attach_repair_task_context(approval_id: str, task_id: str, step_index: int) -> None:
    """Attach origin metadata to a pending approval without exposing it to the model."""
    pending = _PENDING.get(approval_id)
    if pending is None:
        raise ValueError("待审批修复不存在，无法关联任务")
    if not isinstance(task_id, str) or not task_id.strip():
        raise ValueError("任务 ID 无效")
    if isinstance(step_index, bool) or not isinstance(step_index, int) or step_index < 1:
        raise ValueError("步骤编号无效")
    pending["task_context"] = {"task_id": task_id.strip(), "step_index": step_index}


def execute_approved_repair(approval_id: str) -> str:
    """Consume approval, revalidate, write with backup, then run one bounded test target."""
    if not isinstance(approval_id, str) or not approval_id.strip():
        raise ValueError("必须提供有效 approval_id")
    pending = _PENDING.pop(approval_id, None)
    if pending is None:
        raise ValueError("授权不存在、已使用或已过期；请重新检查并生成预览")

    # Approval persistence is a prerequisite for every workspace write.
    # The one-time token has already been consumed, so a failed audit write
    # cannot be retried with the same approval or proceed without durable evidence.
    record_repair_approval_decision(
        approval_id, str(pending["path"]), str(pending["test_target"]),
        "approved_for_execution",
        pending.get("task_context") if isinstance(pending.get("task_context"), dict) else None,
    )

    if pending.get("operation") == "create":
        preview = json.loads(preview_workspace_file_creation(
            str(pending["path"]), str(pending["content"])
        ))
    else:
        preview = json.loads(preview_workspace_file_change(
            str(pending["path"]), str(pending["content"]), str(pending["expected_sha256"])
        ))
    diff_hash = hashlib.sha256(preview["diff"].encode("utf-8")).hexdigest()
    if (preview.get("proposed_sha256") != pending["proposed_sha256"]
            or diff_hash != pending["diff_sha256"] or not preview.get("changed")):
        raise ValueError("当前文件或差异已变化，授权失效；请重新检查并审阅")

    if pending.get("operation") == "create":
        write_result = create_workspace_file(str(pending["path"]), str(pending["content"]))
    else:
        write_result = write_workspace_file(
            str(pending["path"]), str(pending["content"]), str(pending["expected_sha256"])
        )
    try:
        record_repair_tool_event(
            "write_file",
            {"path": pending["path"], "expected_sha256": pending["expected_sha256"]},
            write_result,
        )
    except (OSError, ValueError):
        pass

    try:
        verification_raw = run_workspace_tests(pending["test_target"])
    except Exception as exc:
        verification_raw = json.dumps({
            "status": "verification_error",
            "target": pending["test_target"],
            "error": f"{type(exc).__name__}: {exc}",
        }, ensure_ascii=False)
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

    try:
        verification_scope = "full_suite" if pending["test_target"] == "all" else "targeted"
        repair_record = record_repair_execution(
            pending["path"],
            pending["expected_sha256"],
            write_result,
            pending["test_target"],
            verification,
            status,
            verification_scope,
        )
        repair_record_result = {"status": "saved", "path": str(repair_record)}
    except (OSError, ValueError) as exc:
        repair_record_result = {"status": "save_failed", "error": f"{type(exc).__name__}: {exc}"}

    follow_up_plan = None
    if status in {"verification_failed", "verification_timeout"}:
        query = str(
            verification.get("error_summary")
            or verification.get("last_visible_test")
            or pending["test_target"]
        )
        try:
            history = find_repair_patterns(query)
            follow_up_plan = json.loads(build_repair_plan(
                json.dumps(verification, ensure_ascii=False), history
            ))
        except (ValueError, OSError, TypeError, json.JSONDecodeError) as exc:
            follow_up_plan = {
                "plan_status": "investigation_required",
                "plan_error": f"{type(exc).__name__}: {exc}",
                "write_authorized": False,
                "execution_performed": False,
                "message": "验证失败；自动调查计划生成异常，需要人工检查原始验证报告。",
            }

    return json.dumps({
        "status": status,
        "task_context": pending.get("task_context"),
        "path": pending["path"],
        "operation": pending.get("operation", "replace"),
        "proposed_sha256": pending["proposed_sha256"],
        "write_performed": True,
        "write_result": write_result,
        "approval_consumed": True,
        "verification_target": pending["test_target"],
        "verification_scope": "full_suite" if pending["test_target"] == "all" else "targeted",
        "full_suite_verified": pending["test_target"] == "all" and status == "verified",
        "baseline_status": "not_run",
        "regression_assessment": "not_assessed",
        "verification": verification,
        "repair_record": repair_record_result,
        "follow_up_plan": follow_up_plan,
        "next_step": (
            ("完整测试套件通过。" if pending["test_target"] == "all" else "指定测试通过；这不代表完整回归测试通过。")
            if status == "verified"
            else ("新文件已创建（无原文件可备份），但验证未通过或结果异常；保留现场，检查报告后再决定下一步，不要自动重试。"
                  if pending.get("operation") == "create"
                  else "文件已修改并备份，但验证未通过或结果异常；保留现场，检查报告后再决定下一步，不要自动重试。")
        ),
    }, ensure_ascii=False, indent=2)
