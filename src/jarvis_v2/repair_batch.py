"""Owner-approved multi-file repair proposals and execution."""
from __future__ import annotations

import hashlib
import json
import secrets
from typing import Any

from .repair_execution import _validate_test_target
from .repair_log import record_repair_batch_event, record_repair_execution, record_repair_tool_event
from .test_runner import run_workspace_tests
from .workspace import (
    create_workspace_file,
    preview_workspace_file_change,
    preview_workspace_file_creation,
    write_workspace_file,
)

_PENDING_BATCHES: dict[str, dict[str, Any]] = {}
_MAX_BATCHES = 10
_MAX_FILES = 20
_MAX_BATCH_BYTES = 1_000_000


def _preview(change: dict[str, str]) -> dict[str, Any]:
    if change["expected_sha256"] == "NEW_FILE":
        preview = json.loads(preview_workspace_file_creation(change["path"], change["content"]))
    else:
        preview = json.loads(preview_workspace_file_change(
            change["path"], change["content"], change["expected_sha256"]
        ))
        preview["operation"] = "replace"
    return preview


def prepare_repair_batch(changes: list[dict[str, str]], test_target: str = "all") -> str:
    """Stage a bounded multi-file proposal; no file is written before owner approval."""
    if not isinstance(changes, list) or not changes or len(changes) > _MAX_FILES:
        raise ValueError(f"changes 必须是 1 到 {_MAX_FILES} 个文件提案")
    if not isinstance(test_target, str) or not test_target.strip():
        raise ValueError("test_target 必须是有效的测试目标")
    test_target = test_target.strip()
    _validate_test_target(test_target)

    normalized: list[dict[str, str]] = []
    seen: set[str] = set()
    previews: list[dict[str, Any]] = []
    total_bytes = 0
    # Validate the complete request shape and duplicate paths before touching the workspace.
    for item in changes:
        if not isinstance(item, dict) or set(item) != {"path", "content", "expected_sha256"}:
            raise ValueError("每个文件提案必须且只能包含 path、content、expected_sha256")
        path, content, digest = item["path"], item["content"], item["expected_sha256"]
        if not isinstance(path, str) or not path or not isinstance(content, str) or not isinstance(digest, str):
            raise ValueError("每个文件提案的 path、content、expected_sha256 必须是文本")
        if path in seen:
            raise ValueError(f"批次中存在重复路径：{path}")
        seen.add(path)
        total_bytes += len(content.encode("utf-8"))
        if total_bytes > _MAX_BATCH_BYTES:
            raise ValueError(f"批次文件内容总量超过 {_MAX_BATCH_BYTES} 字节上限")
        normalized.append({"path": path, "content": content, "expected_sha256": digest})

    # Only after structural validation, generate read-only previews for every target.
    canonical_paths: set[str] = set()
    for change in normalized:
        preview = _preview(change)
        canonical_path = preview.get("path")
        if not isinstance(canonical_path, str) or not canonical_path:
            raise ValueError("文件预览没有返回规范路径")
        if canonical_path in canonical_paths:
            raise ValueError(f"批次中存在重复规范路径：{canonical_path}")
        canonical_paths.add(canonical_path)
        if not preview.get("changed"):
            raise ValueError(f"文件没有实际变化，不能加入批次：{canonical_path}")
        previews.append(preview)

    approval_id = secrets.token_urlsafe(18)
    _PENDING_BATCHES[approval_id] = {
        "changes": normalized,
        "previews": [
            {
                "proposed_sha256": item["proposed_sha256"],
                "diff_sha256": hashlib.sha256(item["diff"].encode("utf-8")).hexdigest(),
                "operation": item["operation"],
            }
            for item in previews
        ],
        "test_target": test_target,
    }
    while len(_PENDING_BATCHES) > _MAX_BATCHES:
        _PENDING_BATCHES.pop(next(iter(_PENDING_BATCHES)))

    return json.dumps({
        "status": "awaiting_owner_approval",
        "approval_id": approval_id,
        "operation": "batch",
        "file_count": len(previews),
        "files": [
            {
                "path": preview["path"],
                "operation": preview["operation"],
                "current_sha256": preview["current_sha256"],
                "proposed_sha256": preview["proposed_sha256"],
                "diff": preview["diff"],
            }
            for preview in previews
        ],
        "test_target": test_target,
        "write_performed": False,
        "approval_instruction": (
            f"审阅全部 {len(previews)} 个文件的 diff 和测试目标后，"
            f"在本地终端输入 /approve-repair-batch {approval_id} 才会执行；否则不写入。"
        ),
    }, ensure_ascii=False, indent=2)


def attach_repair_batch_task_context(approval_id: str, task_id: str, step_index: int) -> None:
    """Attach originating task metadata to a pending batch approval."""
    pending = _PENDING_BATCHES.get(approval_id)
    if pending is None:
        raise ValueError("待审批批次不存在，无法关联任务")
    if not isinstance(task_id, str) or not task_id.strip():
        raise ValueError("任务 ID 无效")
    if isinstance(step_index, bool) or not isinstance(step_index, int) or step_index < 1:
        raise ValueError("步骤编号无效")
    pending["task_context"] = {"task_id": task_id.strip(), "step_index": step_index}


def execute_approved_repair_batch(approval_id: str) -> str:
    """Revalidate every file before writing; preserve and report any partial write."""
    if not isinstance(approval_id, str) or not approval_id.strip():
        raise ValueError("必须提供有效 approval_id")
    pending = _PENDING_BATCHES.pop(approval_id.strip(), None)
    if pending is None:
        raise ValueError("批次授权不存在、已使用或已过期；请重新生成提案")
    batch_id = secrets.token_urlsafe(18)

    changes = pending["changes"]
    expected = pending["previews"]
    fresh: list[dict[str, Any]] = []
    for change, original in zip(changes, expected):
        try:
            preview = _preview(change)
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            return json.dumps({
                "status": "preflight_failed",
                "batch_id": batch_id,
                "operation": "batch",
                "approval_consumed": True,
                "written_files": [],
                "file_count": 0,
                "failed_path": change["path"],
                "error": f"{type(exc).__name__}: {exc}",
                "verification_target": pending["test_target"],
                "verification": {"status": "not_run"},
                "task_context": pending.get("task_context"),
                "next_step": "批次预检未通过，任何文件均未写入；本次授权已消费。检查文件状态后重新生成并审阅提案。",
            }, ensure_ascii=False, indent=2)
        digest = hashlib.sha256(preview["diff"].encode("utf-8")).hexdigest()
        if (not preview.get("changed")
                or preview.get("proposed_sha256") != original["proposed_sha256"]
                or digest != original["diff_sha256"]
                or preview.get("operation") != original["operation"]):
            return json.dumps({
                "status": "preflight_failed",
                "operation": "batch",
                "approval_consumed": True,
                "written_files": [],
                "file_count": 0,
                "failed_path": change["path"],
                "error": "批次授权失效：文件状态或 diff 已变化",
                "verification_target": pending["test_target"],
                "verification": {"status": "not_run"},
                "task_context": pending.get("task_context"),
                "next_step": "批次预检未通过，任何文件均未写入；本次授权已消费。检查文件状态后重新生成并审阅提案。",
            }, ensure_ascii=False, indent=2)
        fresh.append(preview)

    task_context = pending.get("task_context")
    try:
        record_repair_batch_event(
            batch_id, "batch_started", task_context=task_context,
            test_target=pending["test_target"], status="approved",
        )
    except (OSError, ValueError) as exc:
        return json.dumps({
            "status": "audit_log_failed", "operation": "batch",
            "approval_consumed": True, "written_files": [], "file_count": 0,
            "error": f"{type(exc).__name__}: {exc}",
            "verification": {"status": "not_run"}, "task_context": task_context,
            "next_step": "批次执行日志未能持久化，未写入任何文件；授权已消费，请检查日志存储后重新生成提案。",
        }, ensure_ascii=False, indent=2)

    # Persist the complete approved file plan before the first write.
    try:
        for change, preview in zip(changes, fresh):
            record_repair_batch_event(
                batch_id, "file_planned", task_context=task_context,
                path=change["path"], operation=preview["operation"],
                expected_sha256=change["expected_sha256"],
                proposed_sha256=preview["proposed_sha256"],
            )
    except (OSError, ValueError) as exc:
        return json.dumps({
            "status": "audit_log_failed", "operation": "batch",
            "approval_consumed": True, "written_files": [], "file_count": 0,
            "error": f"{type(exc).__name__}: {exc}",
            "verification": {"status": "not_run"}, "task_context": task_context,
            "next_step": "完整文件计划未能持久化，尚未写入任何文件；授权已消费。检查审计日志后重新生成提案。",
        }, ensure_ascii=False, indent=2)

    written: list[dict[str, Any]] = []
    for change, preview in zip(changes, fresh):
        try:
            record_repair_batch_event(
                batch_id, "file_write_started", task_context=task_context,
                path=change["path"], operation=preview["operation"],
                expected_sha256=change["expected_sha256"],
                proposed_sha256=preview["proposed_sha256"],
            )
        except (OSError, ValueError) as exc:
            return json.dumps({
                "status": "partial_write_failure" if written else "write_failed",
                "approval_consumed": True, "written_files": written,
                "failed_path": change["path"],
                "error": f"写入前无法持久化审计事件：{type(exc).__name__}: {exc}",
                "verification": "not_run", "task_context": task_context,
                "next_step": "当前文件尚未开始写入；保留现场，先检查已有文件和审计日志，不自动重试。",
            }, ensure_ascii=False, indent=2)
        try:
            if preview["operation"] == "create":
                result = create_workspace_file(change["path"], change["content"])
            else:
                result = write_workspace_file(
                    change["path"], change["content"], change["expected_sha256"]
                )
            item = {
                "path": change["path"], "operation": preview["operation"],
                "previous_sha256": change["expected_sha256"],
                "proposed_sha256": preview["proposed_sha256"], "write_result": result,
            }
            written.append(item)
            import re
            match = re.search(r"新文件 SHA-256：([0-9a-f]{64})", result)
            try:
                record_repair_batch_event(
                    batch_id, "file_write_completed", task_context=task_context,
                    path=change["path"], operation=preview["operation"],
                    expected_sha256=change["expected_sha256"],
                    proposed_sha256=preview["proposed_sha256"],
                    result_sha256=match.group(1) if match else None,
                )
            except (OSError, ValueError) as audit_exc:
                return json.dumps({
                    "status": "partial_write_failure", "approval_consumed": True,
                    "written_files": written, "failed_path": change["path"],
                    "error": f"文件已写入但完成日志保存失败：{type(audit_exc).__name__}: {audit_exc}",
                    "verification": "not_run", "task_context": task_context,
                    "next_step": "文件可能已写入但审计记录不完整；按批次日志核对哈希，不自动重试或回滚。",
                }, ensure_ascii=False, indent=2)
            try:
                record_repair_tool_event("write_file", {
                    "path": change["path"], "expected_sha256": change["expected_sha256"]
                }, result)
            except (OSError, ValueError):
                pass
        except Exception as exc:
            try:
                record_repair_batch_event(
                    batch_id, "file_write_failed", task_context=task_context,
                    path=change["path"], operation=preview["operation"],
                    expected_sha256=change["expected_sha256"],
                    proposed_sha256=preview["proposed_sha256"],
                    error=f"{type(exc).__name__}: {exc}",
                )
            except (OSError, ValueError):
                pass
            return json.dumps({
                "status": "partial_write_failure" if written else "write_failed",
                "approval_consumed": True, "written_files": written,
                "failed_path": change["path"], "error": f"{type(exc).__name__}: {exc}",
                "verification": "not_run", "task_context": task_context,
                "next_step": "保留当前现场；批次未自动回滚或重试。先检查已写入文件和失败原因，再决定后续操作。",
            }, ensure_ascii=False, indent=2)

    try:
        record_repair_batch_event(
            batch_id, "verification_started", task_context=task_context,
            test_target=pending["test_target"], status="running",
        )
    except (OSError, ValueError) as exc:
        return json.dumps({
            "status": "verification_error", "approval_consumed": True,
            "written_files": written, "file_count": len(written),
            "verification": {"status": "not_run", "error": f"验证开始日志保存失败：{exc}"},
            "task_context": task_context,
            "next_step": "所有文件已写入，但验证未启动；检查审计日志后再决定下一步，不自动重试。",
        }, ensure_ascii=False, indent=2)

    try:
        raw = run_workspace_tests(pending["test_target"])
        start = raw.find("{")
        if start < 0:
            raise ValueError("测试报告缺少 JSON 对象")
        verification = json.loads(raw[start:])
        if not isinstance(verification, dict):
            raise ValueError("测试报告不是 JSON 对象")
    except Exception as exc:
        verification = {
            "status": "verification_error",
            "target": pending["test_target"],
            "error_summary": f"{type(exc).__name__}: {exc}",
        }
    try:
        record_repair_batch_event(
            batch_id, "verification_completed", task_context=task_context,
            test_target=pending["test_target"], status=verification.get("status", "unknown"),
            error=verification.get("error_summary", ""),
        )
    except (OSError, ValueError):
        pass
    try:
        record_repair_tool_event("run_tests", {"target": pending["test_target"]}, json.dumps(verification, ensure_ascii=False))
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

    records = []
    for item in written:
        try:
            record = record_repair_execution(
                item["path"], item["previous_sha256"], item["write_result"],
                pending["test_target"], verification, status,
                "full_suite" if pending["test_target"] == "all" else "targeted",
            )
            records.append({"path": item["path"], "status": "saved", "record": str(record)})
        except (OSError, ValueError) as exc:
            records.append({"path": item["path"], "status": "save_failed", "error": str(exc)})

    try:
        record_repair_batch_event(
            batch_id, "batch_completed", task_context=task_context,
            test_target=pending["test_target"], status=status,
        )
    except (OSError, ValueError):
        status = "verification_error"
        records.append({"path": "<batch>", "status": "save_failed", "error": "批次完成事件未能持久化"})

    return json.dumps({
        "status": status,
        "batch_id": batch_id,
        "operation": "batch",
        "approval_consumed": True,
        "written_files": written,
        "file_count": len(written),
        "verification_target": pending["test_target"],
        "verification_scope": "full_suite" if pending["test_target"] == "all" else "targeted",
        "full_suite_verified": pending["test_target"] == "all" and status == "verified",
        "verification": verification,
        "repair_records": records,
        "task_context": pending.get("task_context"),
        "next_step": (
            "批次文件全部写入，测试通过。" if status == "verified"
            else "批次文件已全部写入，但验证未通过或结果异常；保留现场，检查报告后再决定下一步，不自动回滚或重试。"
        ),
    }, ensure_ascii=False, indent=2)
