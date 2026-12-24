"""Owner-approved document delivery without coupling document writes to code tests."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
from typing import Any

from .workspace import (
    create_workspace_file,
    inspect_workspace_file,
    preview_workspace_file_change,
    preview_workspace_file_creation,
    write_workspace_file,
)

_PENDING_DOCUMENTS: dict[str, dict[str, Any]] = {}
_PENDING_LOCK = threading.RLock()
_MAX_PENDING = 10
_MAX_DOCUMENT_BYTES = 256_000
_ALLOWED_SUFFIXES = {".md", ".markdown", ".txt", ".csv", ".json"}


def _validate_document(path: str, content: str) -> None:
    if not isinstance(path, str) or not path.strip():
        raise ValueError("文档路径必须是非空文本")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("文档内容不能为空")
    if len(content.encode("utf-8")) > _MAX_DOCUMENT_BYTES:
        raise ValueError(f"文档内容超过 {_MAX_DOCUMENT_BYTES} 字节上限")
    from pathlib import Path

    suffix = Path(path).suffix.lower()
    if suffix not in _ALLOWED_SUFFIXES:
        raise ValueError("文档格式仅支持 .md、.markdown、.txt、.csv、.json")
    if suffix == ".json":
        try:
            json.loads(content)
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON 文档格式无效：{exc.msg}") from None
    elif suffix == ".csv":
        import csv
        import io

        try:
            rows = list(csv.reader(io.StringIO(content, newline=""), strict=True))
        except csv.Error as exc:
            raise ValueError(f"CSV 文档格式无效：{exc}") from None
        if not rows or not any(cell.strip() for row in rows for cell in row):
            raise ValueError("CSV 文档至少需要一行非空内容")


def _preview(path: str, content: str, expected_sha256: str) -> dict[str, Any]:
    if expected_sha256 == "NEW_FILE":
        return json.loads(preview_workspace_file_creation(path, content))
    result = json.loads(preview_workspace_file_change(path, content, expected_sha256))
    result["operation"] = "replace"
    return result


def prepare_document_delivery(path: str, content: str, expected_sha256: str = "NEW_FILE") -> str:
    """Stage a document proposal. It never writes until owner approval."""
    _validate_document(path, content)
    if not isinstance(expected_sha256, str):
        raise ValueError("expected_sha256 必须是文本")
    preview = _preview(path, content, expected_sha256)
    if not preview.get("changed"):
        raise ValueError("文档内容没有变化，不能创建交付提案")
    approval_id = secrets.token_urlsafe(18)
    with _PENDING_LOCK:
        _PENDING_DOCUMENTS[approval_id] = {
            "path": path,
            "content": content,
            "expected_sha256": expected_sha256,
            "proposed_sha256": preview["proposed_sha256"],
            "diff_sha256": hashlib.sha256(preview["diff"].encode("utf-8")).hexdigest(),
            "diff": preview["diff"],
            "current_sha256": preview.get("current_sha256"),
            "operation": preview.get("operation", "create"),
        }
        while len(_PENDING_DOCUMENTS) > _MAX_PENDING:
            _PENDING_DOCUMENTS.pop(next(iter(_PENDING_DOCUMENTS)))
    return json.dumps({
        "status": "awaiting_owner_approval",
        "approval_id": approval_id,
        "artifact_type": "document",
        "path": preview["path"],
        "operation": preview.get("operation", "create"),
        "current_sha256": preview.get("current_sha256"),
        "proposed_sha256": preview["proposed_sha256"],
        "diff": preview["diff"],
        "approval_required": True,
        "write_performed": False,
        "tests_scheduled": False,
        "approval_instruction": (
            f"审阅完整文档差异后，在本地 JARVIS 终端输入 /approve-document {approval_id} 才会写入；"
            "该文档交付流程不会自动运行代码测试。"
        ),
    }, ensure_ascii=False, indent=2)


def list_pending_document_deliveries() -> list[dict[str, Any]]:
    """Return owner-review metadata and full diffs for pending local document proposals."""
    with _PENDING_LOCK:
        return [
            {
                "approval_id": approval_id,
                "path": pending["path"],
                "operation": pending["operation"],
                "current_sha256": pending.get("current_sha256"),
                "proposed_sha256": pending["proposed_sha256"],
                "diff": pending["diff"],
                "task_context": pending.get("task_context"),
            }
            for approval_id, pending in list(_PENDING_DOCUMENTS.items())[-_MAX_PENDING:]
        ]


def pending_document_delivery_task_context(approval_id: str) -> dict | None:
    """Read the originating task binding without exposing the staged document content."""
    with _PENDING_LOCK:
        pending = _PENDING_DOCUMENTS.get(approval_id)
        context = pending.get("task_context") if isinstance(pending, dict) else None
        return dict(context) if isinstance(context, dict) else None


def reject_pending_document_delivery(approval_id: str) -> bool:
    """Discard a pending document proposal without writing anything."""
    if not isinstance(approval_id, str) or not approval_id.strip():
        return False
    with _PENDING_LOCK:
        return _PENDING_DOCUMENTS.pop(approval_id.strip(), None) is not None


def attach_document_delivery_task_context(
    approval_id: str, task_id: str, step_index: int, attempt_id: str,
) -> None:
    """Bind a pending document approval to the exact active task execution attempt."""
    if not isinstance(task_id, str) or not task_id.strip():
        raise ValueError("任务 ID 无效")
    if isinstance(step_index, bool) or not isinstance(step_index, int) or step_index < 1:
        raise ValueError("步骤编号无效")
    if not isinstance(attempt_id, str) or not attempt_id.strip():
        raise ValueError("执行尝试 ID 无效")
    with _PENDING_LOCK:
        pending = _PENDING_DOCUMENTS.get(approval_id)
        if pending is None:
            raise ValueError("待审批文档不存在，无法关联任务")
        pending["task_context"] = {
            "task_id": task_id.strip(),
            "step_index": step_index,
            "attempt_id": attempt_id.strip(),
        }


def execute_approved_document_delivery(approval_id: str) -> str:
    """Consume one owner approval, revalidate the exact proposal, then write one document."""
    if not isinstance(approval_id, str) or not approval_id.strip():
        raise ValueError("必须提供有效的文档授权码")
    with _PENDING_LOCK:
        pending = _PENDING_DOCUMENTS.pop(approval_id.strip(), None)
    if pending is None:
        raise ValueError("文档授权不存在、已使用或已过期；请重新生成提案")
    try:
        fresh = _preview(
            pending["path"], pending["content"], pending["expected_sha256"],
        )
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        return json.dumps({
            "status": "preflight_failed",
            "approval_consumed": True,
            "write_performed": False,
            "approval_id": approval_id.strip(),
            "path": pending["path"],
            "task_context": pending.get("task_context"),
            "error": f"{type(exc).__name__}: {exc}",
            "next_step": "文件状态已变化或提案失效；没有写入文件，请重新检查并生成提案。",
        }, ensure_ascii=False, indent=2)
    digest = hashlib.sha256(fresh["diff"].encode("utf-8")).hexdigest()
    if (
        not fresh.get("changed")
        or fresh.get("proposed_sha256") != pending["proposed_sha256"]
        or digest != pending["diff_sha256"]
        or fresh.get("operation", "create") != pending["operation"]
    ):
        return json.dumps({
            "status": "preflight_failed",
            "approval_consumed": True,
            "write_performed": False,
            "approval_id": approval_id.strip(),
            "path": pending["path"],
            "task_context": pending.get("task_context"),
            "error": "文档授权失效：文件状态、内容或差异已变化",
            "next_step": "没有写入文件；请重新检查文件并生成新的文档提案。",
        }, ensure_ascii=False, indent=2)
    try:
        if pending["operation"] == "create":
            write_result = create_workspace_file(pending["path"], pending["content"])
        else:
            write_result = write_workspace_file(
                pending["path"], pending["content"], pending["expected_sha256"],
            )
    except Exception as exc:
        return json.dumps({
            "status": "write_failed",
            "approval_consumed": True,
            "write_performed": False,
            "approval_id": approval_id.strip(),
            "path": pending["path"],
            "task_context": pending.get("task_context"),
            "error": f"{type(exc).__name__}: {exc}",
            "next_step": "没有确认文档交付成功；检查文件现场后再决定是否重新提案。",
        }, ensure_ascii=False, indent=2)
    try:
        inspected = inspect_workspace_file(pending["path"])
        match = re.search(r"^SHA-256：([0-9a-f]{64})$", inspected, re.MULTILINE)
        verified_sha256 = match.group(1) if match else None
    except (OSError, ValueError, UnicodeError) as exc:
        verified_sha256 = None
        inspection_error = f"{type(exc).__name__}: {exc}"
    else:
        inspection_error = ""
    if verified_sha256 != pending["proposed_sha256"]:
        return json.dumps({
            "status": "delivery_unverified",
            "approval_id": approval_id.strip(),
            "task_context": pending.get("task_context"),
            "artifact_type": "document",
            "path": pending["path"],
            "operation": pending["operation"],
            "proposed_sha256": pending["proposed_sha256"],
            "verified_sha256": verified_sha256,
            "verification_status": "inconclusive",
            "write_performed": True,
            "approval_consumed": True,
            "tests_scheduled": False,
            "write_result": write_result,
            "inspection_error": inspection_error,
            "next_step": "文件写入操作已返回，但写入后检查未能确认 SHA-256；保留现场并由主人检查，不自动重试。",
        }, ensure_ascii=False, indent=2)
    return json.dumps({
        "status": "delivered",
        "approval_id": approval_id.strip(),
        "task_context": pending.get("task_context"),
        "artifact_type": "document",
        "path": pending["path"],
        "operation": pending["operation"],
        "proposed_sha256": pending["proposed_sha256"],
        "verified_sha256": verified_sha256,
        "verification_status": "matched",
        "write_performed": True,
        "approval_consumed": True,
        "tests_scheduled": False,
        "write_result": write_result,
        "next_step": "文档已写入工作区。可使用 inspect_file 复查内容和 SHA-256；此流程不运行代码测试，也不代表语义或事实验收。",
    }, ensure_ascii=False, indent=2)
