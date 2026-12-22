"""One-time, owner-confirmed repair execution bound to an exact preview."""
from __future__ import annotations

import hashlib
import json
import secrets
from .workspace import preview_workspace_file_change, write_workspace_file

_PENDING: dict[str, dict[str, str]] = {}
_MAX_PENDING = 20


def prepare_repair_change(path: str, content: str, expected_sha256: str) -> str:
    """Create a read-only preview and retain its exact content for owner approval."""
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
    }
    while len(_PENDING) > _MAX_PENDING:
        _PENDING.pop(next(iter(_PENDING)))
    return json.dumps({
        "status": "awaiting_owner_approval",
        "approval_id": approval_id,
        "path": preview["path"],
        "current_sha256": preview["current_sha256"],
        "proposed_sha256": preview["proposed_sha256"],
        "diff": diff,
        "write_performed": False,
        "approval_instruction": f"主人审阅完整 diff 后，在本地终端输入 /approve-repair {approval_id} 才会执行；否则不写入。",
    }, ensure_ascii=False, indent=2)


def execute_approved_repair(approval_id: str) -> str:
    """Consume one approval, revalidate the exact preview, then perform backed-up write."""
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
    result = write_workspace_file(
        pending["path"], pending["content"], pending["expected_sha256"]
    )
    return json.dumps({
        "status": "executed",
        "path": pending["path"],
        "proposed_sha256": pending["proposed_sha256"],
        "write_performed": True,
        "result": result,
        "approval_consumed": True,
    }, ensure_ascii=False, indent=2)
