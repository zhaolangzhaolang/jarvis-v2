"""Compact, evidence-based repair history and reusable experiences."""
from __future__ import annotations

import hashlib
from collections import deque
import json
import os
import re
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from functools import wraps

from .storage_lock import InterProcessFileLock


def _repair_lock() -> InterProcessFileLock:
    return InterProcessFileLock(_home() / "repair-records.jsonl.lock")


def _serialized_repair_mutation(method):
    @wraps(method)
    def wrapped(*args, **kwargs):
        with _repair_lock().acquire():
            return method(*args, **kwargs)
    return wrapped

_LOG_NAME = "repair-records.jsonl"
_ACTIVE_NAME = "active-repair.json"
_MAX_EVENT_BYTES = 16_000


def _home() -> Path:
    return Path(os.getenv("JARVIS_HOME", Path.home() / ".jarvis-v2")).expanduser()


def _bounded(value: Any, limit: int = 500) -> str:
    return str(value)[:limit]


def _write_json_atomic(path: Path, value: dict[str, Any]) -> None:
    """Replace a small state file atomically so crashes cannot leave partial JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            handle.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        try:
            temporary_path.unlink()
        except FileNotFoundError:
            pass
        raise


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError(f"修复活动状态文件无法读取：{path}") from exc
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"修复活动状态文件 JSON 损坏：{path}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"修复活动状态文件不是 JSON 对象：{path}")
    return value


def _append(event: dict[str, Any]) -> Path:
    event["timestamp"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    encoded = (json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    if len(encoded) > _MAX_EVENT_BYTES:
        raise ValueError("修复记录超过大小限制")
    root = _home()
    root.mkdir(parents=True, exist_ok=True)
    path = root / _LOG_NAME
    with _repair_lock().acquire():
        with path.open("ab") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
    return path


def _extract_test_report(result: str) -> dict[str, Any] | None:
    start = result.find("{")
    if start < 0:
        return None
    try:
        report = json.loads(result[start:])
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(report, dict) or report.get("status") not in {"passed", "failed", "timeout"}:
        return None
    return {
        "status": report.get("status"),
        "target": _bounded(report.get("target", "")),
        "duration_seconds": report.get("duration_seconds"),
        "timeout_seconds": report.get("timeout_seconds"),
        "exit_code": report.get("exit_code"),
        "failed_test_ids": [_bounded(x, 300) for x in (report.get("failed_test_ids") or [])[:20] if isinstance(x, str)],
        "error_summary": _bounded(report.get("error_summary", "")),
    }


def build_repair_event(name: str, arguments: dict[str, Any], result: str) -> dict[str, Any] | None:
    """Extract metadata only; never persist inspected source or full test output."""
    if name == "inspect_file":
        path = arguments.get("path")
        digest = re.search(r"^SHA-256：([0-9a-f]{64})$", result, re.MULTILINE)
        if isinstance(path, str) and digest:
            return {"event": "file_inspected", "path": _bounded(path), "sha256": digest.group(1)}
    elif name == "write_file":
        path, old_digest = arguments.get("path"), arguments.get("expected_sha256")
        new_digest = re.search(r"新文件 SHA-256：([0-9a-f]{64})", result)
        backup = re.search(r"备份：(.+)", result)
        if isinstance(path, str) and isinstance(old_digest, str) and new_digest:
            creating = old_digest == "NEW_FILE"
            return {"event": "file_written", "path": _bounded(path),
                    "operation": "create" if creating else "replace",
                    "previous_sha256": None if creating else _bounded(old_digest, 64),
                    "new_sha256": new_digest.group(1), "backup": None if creating else (_bounded(backup.group(1)) if backup else None)}
    elif name == "run_tests":
        report = _extract_test_report(result)
        if report is not None:
            return {"event": "tests_executed", **report}
    return None



def record_repair_approval_decision(
    approval_id: str, path: str, test_target: str, decision: str,
    task_context: dict[str, Any] | None = None,
) -> Path:
    """Persist a bounded owner decision for a staged repair preview."""
    if decision not in {"approved_for_execution", "rejected"}:
        raise ValueError("未知修复审批决定")
    if not all(isinstance(value, str) and value.strip() for value in (approval_id, path, test_target)):
        raise ValueError("修复审批记录缺少必要字段")
    context = None
    if isinstance(task_context, dict):
        task_id = task_context.get("task_id")
        step_index = task_context.get("step_index")
        if isinstance(task_id, str) and task_id.strip() and isinstance(step_index, int) and not isinstance(step_index, bool) and step_index > 0:
            context = {"task_id": _bounded(task_id, 100), "step_index": step_index}
    return _append({
        "event": "owner_repair_approval_decision",
        "approval_id": _bounded(approval_id, 80),
        "path": _bounded(path, 300),
        "test_target": _bounded(test_target, 300),
        "decision": decision,
        "task_context": context,
    })


@_serialized_repair_mutation
def record_repair_execution(
    path: str,
    previous_sha256: str,
    write_result: str,
    test_target: str,
    verification: dict[str, Any],
    execution_status: str,
    verification_scope: str = "targeted",
) -> Path:
    """Persist one linked, privacy-bounded summary for an approved repair attempt."""
    new_digest = re.search(r"新文件 SHA-256：([0-9a-f]{64})", write_result)
    backup = re.search(r"备份：([^\n]+)", write_result)
    if not new_digest:
        raise ValueError("写入结果缺少新文件 SHA-256，不能生成完整修复摘要")
    if execution_status not in {
        "verified", "verification_failed", "verification_timeout", "verification_error"
    }:
        raise ValueError("未知修复执行状态")
    if verification_scope not in {"targeted", "full_suite"}:
        raise ValueError("未知验证范围")
    event = {
        "event": "repair_execution_completed",
        "repair_id": uuid.uuid4().hex,
        "path": _bounded(path),
        "operation": "create" if previous_sha256 == "NEW_FILE" else "replace",
        "previous_sha256": None if previous_sha256 == "NEW_FILE" else _bounded(previous_sha256, 64),
        "new_sha256": new_digest.group(1),
        "backup": None if previous_sha256 == "NEW_FILE" else (_bounded(backup.group(1)) if backup else None),
        "test_target": _bounded(test_target),
        "verification_scope": verification_scope,
        "full_suite_verified": verification_scope == "full_suite" and execution_status == "verified",
        "baseline_status": "not_run",
        "regression_assessment": "not_assessed",
        "status": execution_status,
        "test_status": _bounded(verification.get("status", "unknown"), 40),
        "test_exit_code": verification.get("exit_code"),
        "duration_seconds": verification.get("duration_seconds"),
        "timeout_seconds": verification.get("timeout_seconds"),
        "failed_test_ids": [
            _bounded(item, 300)
            for item in (verification.get("failed_test_ids") or [])[:20]
            if isinstance(item, str)
        ],
        "error_summary": _bounded(verification.get("error_summary", "")),
        "source_locations": [
            {
                "path": _bounded(item.get("path", ""), 300),
                "line": item.get("line"),
                "function": _bounded(item.get("function", ""), 120),
            }
            for item in (verification.get("source_locations") or [])[:10]
            if isinstance(item, dict)
        ],
    }
    prior_issue = None
    for prior in _iter_events():
        if prior.get("event") in {"issue_observed", "issue_resolved"} and prior.get("target") == test_target:
            prior_issue = prior
    if prior_issue is not None:
        event["repair_session_id"] = prior_issue.get("repair_session_id")
        event["issue_fingerprint"] = prior_issue.get("issue_fingerprint")
    return _append(event)


@_serialized_repair_mutation
def record_repair_tool_event(name: str, arguments: dict[str, Any], result: str) -> Path | None:
    """Persist a tool event and maintain one restart-safe active repair context."""
    event = build_repair_event(name, arguments, result)
    if event is None:
        return None
    root = _home()
    root.mkdir(parents=True, exist_ok=True)
    active_path = root / _ACTIVE_NAME
    active = _read_json(active_path) or None
    clear_active_after_append = False

    if event["event"] == "tests_executed":
        if event["status"] in {"failed", "timeout"}:
            identity = json.dumps([event["target"], sorted(event["failed_test_ids"]), event["error_summary"]],
                                  ensure_ascii=False, separators=(",", ":"))
            fingerprint = hashlib.sha256(identity.encode("utf-8")).hexdigest()
            session_id = fingerprint[:20]
            event.update({"repair_session_id": session_id, "issue_fingerprint": fingerprint})
            event["event"] = "issue_observed"
            event["occurrence"] = _count_fingerprint(root / _LOG_NAME, fingerprint) + 1
            active = {"repair_session_id": session_id, "issue_fingerprint": fingerprint,
                      "target": event["target"], "failed_test_ids": event["failed_test_ids"]}
            _write_json_atomic(active_path, active)
        elif active and (event["target"] == active.get("target") or
                         bool(set(event["failed_test_ids"]) & set(active.get("failed_test_ids", [])))):
            event.update({"repair_session_id": active["repair_session_id"],
                          "issue_fingerprint": active["issue_fingerprint"]})
            if event["status"] == "passed" and event.get("exit_code") == 0 and not event["failed_test_ids"]:
                event["event"] = "issue_resolved"
                event["verification_scope"] = "full_suite" if event["target"] == "all" else "targeted"
                event["full_suite_verified"] = event["verification_scope"] == "full_suite"
                event["baseline_status"] = "not_run"
                event["regression_assessment"] = "not_assessed"
                # The append-only journal is authoritative. Record resolution
                # before clearing the cache so a crash cannot erase the only
                # durable evidence that the issue was resolved.
                clear_active_after_append = True
    elif active:
        event["repair_session_id"] = active.get("repair_session_id")
        event["issue_fingerprint"] = active.get("issue_fingerprint")

    result_path = _append(event)
    if clear_active_after_append:
        try:
            active_path.unlink()
        except FileNotFoundError:
            pass
    return result_path



def record_repair_batch_event(batch_id: str, event: str, **fields: Any) -> Path:
    """Persist one privacy-bounded repair-batch lifecycle event."""
    allowed = {
        "batch_started", "file_planned", "file_write_started", "file_write_completed",
        "file_write_failed", "verification_started", "verification_completed",
        "batch_completed", "batch_owner_reviewed", "file_owner_reviewed",
    }
    if not isinstance(batch_id, str) or not batch_id.strip() or len(batch_id) > 80:
        raise ValueError("批次恢复 ID 无效")
    if event not in allowed:
        raise ValueError("未知批次生命周期事件")
    task_context = fields.pop("task_context", None)
    context = None
    if task_context is not None:
        if not isinstance(task_context, dict):
            raise ValueError("批次任务上下文无效")
        task_id, step_index = task_context.get("task_id"), task_context.get("step_index")
        if (not isinstance(task_id, str) or not task_id.strip()
                or isinstance(step_index, bool) or not isinstance(step_index, int) or step_index < 1):
            raise ValueError("批次任务上下文无效")
        context = {"task_id": _bounded(task_id, 100), "step_index": step_index}
    limits = {
        "path": 300, "operation": 20, "expected_sha256": 64,
        "proposed_sha256": 64, "result_sha256": 64, "test_target": 300,
        "status": 40, "error": 500, "decision": 32, "evidence": 500,
        "snapshot_sha256": 64, "error_summary": 500,
    }
    numeric_fields = {"exit_code", "duration_seconds", "timeout_seconds"}
    list_fields = {"failed_test_ids"}
    event_data = {
        "event": "repair_batch_lifecycle", "batch_id": batch_id,
        "batch_event": event, "task_context": context,
    }
    for key, value in fields.items():
        if key not in limits and key not in numeric_fields and key not in list_fields:
            raise ValueError("未知批次审计字段")
        if value is None:
            continue
        if key in numeric_fields:
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or (key == "exit_code" and not isinstance(value, int))):
                raise ValueError("批次验证数值字段无效")
            event_data[key] = value
        elif key in list_fields:
            if (not isinstance(value, list) or len(value) > 20
                    or any(not isinstance(item, str) for item in value)):
                raise ValueError("批次失败测试列表无效")
            event_data[key] = [_bounded(item, 300) for item in value]
        else:
            if not isinstance(value, str):
                raise ValueError("批次审计文本字段无效")
            event_data[key] = _bounded(value, limits[key])
    return _append(event_data)


@_serialized_repair_mutation
def read_repair_batch_recovery(limit: int = 20, workspace: str | Path | None = None) -> list[dict[str, Any]]:
    """Reconstruct incomplete batch writes from the complete append-only journal."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("批次恢复条数必须在 1 到 100 之间")
    root = Path(workspace if workspace is not None else os.getenv('JARVIS_WORKSPACE', Path.cwd())).expanduser().resolve()
    grouped: dict[str, dict[str, Any]] = {}
    state_names = {
        "file_planned": "planned_not_started",
        "file_write_started": "write_started_unconfirmed",
        "file_write_completed": "written",
        "file_write_failed": "write_failed",
    }
    for event in _iter_events():
        if event.get("event") != "repair_batch_lifecycle":
            continue
        batch_id = event.get("batch_id")
        if not isinstance(batch_id, str) or not batch_id:
            continue
        batch = grouped.setdefault(batch_id, {
            "started": False, "completed": False, "files": {}, "timeline": [], "verification": None,
            "last_event": None, "last_event_at": None,
            "task_context": None, "test_target": None, "owner_review": None,
        })
        name = event.get("batch_event")
        batch["last_event"] = name
        batch["last_event_at"] = event.get("timestamp")
        timeline_item = {
            key: event.get(key) for key in (
                "batch_event", "timestamp", "path", "operation", "status",
                "test_target", "expected_sha256", "proposed_sha256",
                "result_sha256", "error", "exit_code", "duration_seconds",
                "timeout_seconds", "failed_test_ids", "error_summary",
            ) if event.get(key) is not None
        }
        batch["timeline"].append(timeline_item)
        if len(batch["timeline"]) > 100:
            del batch["timeline"][:-100]
        # Any later write attempt invalidates prior test evidence. A new
        # verification_started also clears the previous result until completion.
        if name in {"file_write_started", "file_write_completed", "file_write_failed", "verification_started"}:
            batch["verification"] = None
        if name == "verification_completed":
            batch["verification"] = {
                key: event.get(key) for key in (
                    "status", "test_target", "timestamp", "exit_code",
                    "duration_seconds", "timeout_seconds", "failed_test_ids",
                    "error_summary",
                ) if event.get(key) is not None
            }
        if name == "batch_started":
            batch["started"] = True
        # Completion is valid only when it is the latest event for this batch.
        # A later lifecycle event reopens the record for conservative review.
        batch["completed"] = name == "batch_completed"
        if event.get("task_context"):
            batch["task_context"] = event["task_context"]
        if event.get("test_target"):
            batch["test_target"] = event["test_target"]
        if name == "batch_owner_reviewed":
            batch["owner_review"] = {
                "decision": event.get("decision"),
                "evidence": event.get("evidence"),
                "snapshot_sha256": event.get("snapshot_sha256"),
                "reviewed_at": event.get("timestamp"),
            }
        path = event.get("path")
        if name == "file_owner_reviewed" and isinstance(path, str):
            state = batch["files"].setdefault(path, {"path": path})
            state["owner_review"] = {
                "decision": event.get("decision"),
                "evidence": event.get("evidence"),
                "snapshot_sha256": event.get("snapshot_sha256"),
                "reviewed_at": event.get("timestamp"),
            }
        if name in state_names and isinstance(path, str):
            state = batch["files"].setdefault(path, {"path": path})
            state.update({
                "state": state_names[name], "operation": event.get("operation"),
                "expected_sha256": event.get("expected_sha256"),
                "proposed_sha256": event.get("proposed_sha256"),
                "result_sha256": event.get("result_sha256"),
                "error": event.get("error"), "timestamp": event.get("timestamp"),
            })

    unfinished = []
    for batch_id, batch in grouped.items():
        file_states = list(batch["files"].values())
        if batch["completed"] and (
            not batch["verification"]
            or not file_states
            or any(item.get("state") != "written" for item in file_states)
        ):
            batch["completed"] = False
        if not batch["started"] or batch["completed"]:
            continue
        for state in file_states:
            relative = Path(state["path"])
            try:
                if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
                    raise ValueError("invalid relative path")
                candidate = root
                for part in relative.parts:
                    candidate = candidate / part
                    if candidate.is_symlink():
                        raise ValueError("symlink path")
                resolved = candidate.resolve(strict=False)
                resolved.relative_to(root)
                if resolved.is_file():
                    digest = hashlib.sha256()
                    with resolved.open("rb") as stream:
                        for chunk in iter(lambda: stream.read(64 * 1024), b""):
                            digest.update(chunk)
                    current_digest = digest.hexdigest()
                    state["current_sha256"] = current_digest
                    if current_digest == state.get("proposed_sha256"):
                        state["reconciliation"] = "matches_proposed"
                    elif state.get("expected_sha256") != "NEW_FILE" and current_digest == state.get("expected_sha256"):
                        state["reconciliation"] = "matches_expected"
                    else:
                        state["reconciliation"] = "conflict"
                elif state.get("expected_sha256") == "NEW_FILE":
                    state["current_sha256"] = None
                    state["reconciliation"] = "matches_expected_absent"
                else:
                    state["current_sha256"] = None
                    state["reconciliation"] = "missing"
            except (OSError, ValueError):
                state["current_sha256"] = None
                state["reconciliation"] = "unreadable_or_unsafe_path"
            review = state.get("owner_review")
            if isinstance(review, dict):
                snapshot_fields = {
                    key: state.get(key) for key in (
                        "path", "operation", "state", "reconciliation",
                        "current_sha256", "expected_sha256", "proposed_sha256",
                    )
                }
                snapshot_text = json.dumps(
                    snapshot_fields, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                )
                review["snapshot_current"] = (
                    hashlib.sha256(snapshot_text.encode("utf-8")).hexdigest()
                    == review.get("snapshot_sha256")
                )
        safe_reconciliations = {"matches_proposed", "matches_expected", "matches_expected_absent"}
        accepted = [
            isinstance(item.get("owner_review"), dict)
            and item["owner_review"].get("decision") == "accept_current"
            and item["owner_review"].get("snapshot_current") is True
            and item.get("reconciliation") in safe_reconciliations
            for item in file_states
        ]
        review_summary = {
            "file_count": len(file_states),
            "accepted_current_count": sum(accepted),
            "unreviewed_or_stale_count": len(file_states) - sum(accepted),
            "status": "all_files_accepted_current" if file_states and all(accepted) else "review_required",
        }
        unfinished.append({
            "batch_id": batch_id, "task_context": batch["task_context"],
            "test_target": batch["test_target"], "owner_review": batch["owner_review"],
            "last_event": batch["last_event"], "last_event_at": batch["last_event_at"],
            "files": file_states, "timeline": batch["timeline"],
            "verification": batch["verification"],
            "status": "interrupted_or_incomplete",
            "review_summary": review_summary,
            "automatic_retry": False,
            "recommended_action": (
                "核对 current_sha256 与 expected_sha256/proposed_sha256：matches_proposed 表示提案内容已在工作区；matches_expected 表示仍为原内容；conflict、missing 或 unreadable_or_unsafe_path 需人工调查。此核对只读；"
                "write_started_unconfirmed 表示写入结果不确定。不得自动重试、回滚或标记任务完成。"
            ),
        })
    return unfinished[-limit:][::-1]


@_serialized_repair_mutation
def record_repair_batch_review(
    batch_id: str, decision: str, evidence: str, workspace: str | Path | None = None,
) -> dict[str, Any]:
    """Append the owner's review of the current recovery snapshot; never changes files or tasks."""
    decisions = {"hold", "accept_snapshot", "reproposal_required"}
    if decision not in decisions:
        raise ValueError("处置决定仅允许 hold、accept_snapshot、reproposal_required")
    if not isinstance(evidence, str) or not evidence.strip() or len(evidence) > 500:
        raise ValueError("主人核对说明必须为 1 到 500 个字符")
    batches = read_repair_batch_recovery(100, workspace=workspace)
    batch = next((item for item in batches if item.get("batch_id") == batch_id), None)
    if batch is None:
        raise ValueError("未找到该未完成批次；请先运行 /recovery 刷新状态")
    snapshot = json.dumps(batch, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    snapshot_sha256 = hashlib.sha256(snapshot.encode("utf-8")).hexdigest()
    record_repair_batch_event(
        batch_id, "batch_owner_reviewed", decision=decision,
        evidence=evidence.strip(), snapshot_sha256=snapshot_sha256,
    )
    latest_events = _events(limit=1)
    reviewed_at = latest_events[-1].get("timestamp") if latest_events else None
    return {
        "batch_id": batch_id, "decision": decision,
        "snapshot_sha256": snapshot_sha256,
        "file_count": len(batch.get("files", [])),
        "reviewed_at": reviewed_at,
        "task_context": batch.get("task_context"),
    }



@_serialized_repair_mutation
def record_repair_batch_file_review(
    batch_id: str, path: str, decision: str, evidence: str,
    workspace: str | Path | None = None,
) -> dict[str, Any]:
    """Append an owner's per-file adjudication bound to its current read-only hash snapshot."""
    decisions = {"accept_current", "investigate", "reproposal_required"}
    if decision not in decisions:
        raise ValueError("文件处置决定仅允许 accept_current、investigate、reproposal_required")
    if not isinstance(path, str) or not path.strip() or len(path) > 300:
        raise ValueError("文件路径无效")
    if not isinstance(evidence, str) or not evidence.strip() or len(evidence) > 500:
        raise ValueError("主人核对说明必须为 1 到 500 个字符")
    batch = next(
        (item for item in read_repair_batch_recovery(100, workspace=workspace)
         if item.get("batch_id") == batch_id),
        None,
    )
    if batch is None:
        raise ValueError("未找到该未完成批次；请先运行 /recovery 刷新状态")
    file_state = next((item for item in batch.get("files", []) if item.get("path") == path), None)
    if file_state is None:
        raise ValueError("该文件不属于指定的未完成批次")
    reconciliation = file_state.get("reconciliation")
    safe_states = {"matches_proposed", "matches_expected", "matches_expected_absent"}
    if decision == "accept_current" and file_state.get("state") == "write_started_unconfirmed":
        raise ValueError("该文件写入已开始但尚无完成事件；必须先核对写入结果，不能接受当前快照")
    if decision == "accept_current" and reconciliation not in safe_states:
        raise ValueError("当前文件状态存在冲突、缺失或不可安全读取；不能接受，请选择 investigate 或 reproposal_required")
    snapshot_fields = {
        key: file_state.get(key) for key in (
            "path", "operation", "state", "reconciliation",
            "current_sha256", "expected_sha256", "proposed_sha256",
        )
    }
    snapshot_text = json.dumps(
        snapshot_fields, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    snapshot_sha256 = hashlib.sha256(snapshot_text.encode("utf-8")).hexdigest()
    record_repair_batch_event(
        batch_id, "file_owner_reviewed", path=path, decision=decision,
        evidence=evidence.strip(), snapshot_sha256=snapshot_sha256,
    )
    latest_events = _events(limit=1)
    return {
        "batch_id": batch_id, "path": path, "decision": decision,
        "snapshot_sha256": snapshot_sha256,
        "reviewed_at": latest_events[-1].get("timestamp") if latest_events else None,
        "reconciliation": reconciliation,
        "task_context": batch.get("task_context"),
    }


def _count_fingerprint(path: Path, fingerprint: str) -> int:
    # Reuse the strict journal reader: occurrence counts must never be based
    # on a silently truncated or partially corrupted history.
    if not path.is_file():
        return 0
    return sum(
        1 for item in _iter_events()
        if item.get("issue_fingerprint") == fingerprint and item.get("event") == "issue_observed"
    )


def _iter_events():
    """Stream a consistent journal snapshot with bounded per-record memory."""
    with _repair_lock().acquire():
        path = _home() / _LOG_NAME
        if not path.is_file():
            return
        with path.open("rb") as handle:
            line_number = 0
            while True:
                raw_line = handle.readline(_MAX_EVENT_BYTES + 1)
                if not raw_line:
                    break
                line_number += 1
                if len(raw_line) > _MAX_EVENT_BYTES:
                    raise ValueError(f"修复日志第 {line_number} 行超过大小限制；已停止读取。")
                has_newline = raw_line.endswith(bytes([10]))
                try:
                    decoded = raw_line.decode("utf-8")
                except UnicodeDecodeError as exc:
                    if not has_newline and exc.reason == "unexpected end of data" and exc.end == len(raw_line):
                        break
                    raise ValueError(f"修复日志第 {line_number} 行损坏；为避免丢失恢复证据，已停止读取。") from exc
                try:
                    item = json.loads(decoded)
                except json.JSONDecodeError as exc:
                    if not has_newline and exc.pos == len(decoded):
                        break
                    raise ValueError(f"修复日志第 {line_number} 行损坏；为避免丢失恢复证据，已停止读取。") from exc
                if not isinstance(item, dict):
                    raise ValueError(f"修复日志第 {line_number} 行不是 JSON 对象；已停止读取。")
                yield item


def _events(limit: int = 2000) -> list[dict[str, Any]]:
    """Return a bounded tail while validating every complete journal record."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("修复日志读取条数必须为正整数")
    return list(deque(_iter_events(), maxlen=limit))

def read_repair_history(limit: int = 20) -> str:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("记录条数必须在 1 到 100 之间")
    events = _events(limit)
    return "\n".join(json.dumps(item, ensure_ascii=False) for item in events) if events else "暂无修复记录。"


def read_repair_recovery(limit: int = 10) -> str:
    """Read journal and active-session state under one consistent repair lock."""
    with _repair_lock().acquire():
        return _read_repair_recovery_snapshot(limit)


def _read_repair_recovery_snapshot(limit: int = 10) -> str:
    """Rebuild repair sessions from the complete journal using bounded event memory."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        raise ValueError("恢复记录条数必须在 1 到 50 之间")

    # Keep only the latest state per fingerprint, never the raw journal history.
    issue_states: dict[str, dict[str, Any]] = {}
    recent_repairs: deque[dict[str, Any]] = deque(maxlen=limit)
    repair_fields = (
        "repair_id", "repair_session_id", "path", "previous_sha256",
        "new_sha256", "backup", "test_target", "status",
        "test_status", "test_exit_code", "verification_scope",
        "full_suite_verified", "baseline_status", "regression_assessment", "timestamp",
    )
    step_events = {
        "file_inspected", "file_written", "tests_executed",
        "issue_resolved", "repair_execution_completed",
    }

    for event in _iter_events():
        if event.get("event") == "repair_execution_completed":
            recent_repairs.append({
                key: event.get(key) for key in repair_fields if key in event
            })

        fingerprint = event.get("issue_fingerprint")
        if not isinstance(fingerprint, str) or not fingerprint:
            continue
        name = event.get("event")
        if name == "issue_observed":
            state = issue_states.setdefault(fingerprint, {
                "occurrences": 0, "resolved": False, "steps": deque(maxlen=100),
                "steps_truncated": False,
            })
            state["occurrences"] += 1
            state["latest"] = event
            state["resolved"] = False
            state["steps"].clear()
            state["steps_truncated"] = False
        elif fingerprint in issue_states:
            state = issue_states[fingerprint]
            if name in step_events and "latest" in state and not state["resolved"]:
                step = {
                    "event": name,
                    "timestamp": event.get("timestamp"),
                    "path": event.get("path"),
                    "status": event.get("status"),
                    "test_target": event.get("test_target") or event.get("target"),
                    "backup": event.get("backup"),
                }
                if len(state["steps"]) == state["steps"].maxlen:
                    state["steps_truncated"] = True
                state["steps"].append(step)
            if name == "issue_resolved":
                state["resolved"] = True

    open_issues = []
    for fingerprint, state in issue_states.items():
        latest = state.get("latest")
        if latest is None or state["resolved"]:
            continue
        open_issues.append({
            "repair_session_id": latest.get("repair_session_id"),
            "issue_fingerprint": fingerprint,
            "target": latest.get("target"),
            "error_summary": latest.get("error_summary"),
            "failed_test_ids": latest.get("failed_test_ids", []),
            "occurrences": state["occurrences"],
            "observed_at": latest.get("timestamp"),
            "steps_since_latest_observation": list(state["steps"]),
            "steps_truncated": state["steps_truncated"],
            "status": "unresolved",
            "recommended_action": "恢复调查：先检查当前源码和最近修复记录，再决定是否生成新的主人审批方案。",
        })
    open_issues.sort(key=lambda item: item.get("observed_at") or "", reverse=True)

    interrupted_batches = read_repair_batch_recovery(limit)
    active = _read_json(_home() / _ACTIVE_NAME)
    active_matches_open = bool(
        active and any(
            item.get("repair_session_id") == active.get("repair_session_id")
            and item.get("issue_fingerprint") == active.get("issue_fingerprint")
            and item.get("target") == active.get("target")
            for item in open_issues
        )
    )
    result = {
        "recovery_status": "open_work_found" if open_issues or interrupted_batches else "no_open_repair",
        "open_issue_count": len(open_issues),
        "open_issues": open_issues[:limit],
        "interrupted_batch_count": len(interrupted_batches),
        "interrupted_batches": interrupted_batches,
        "active_session_file_consistent": active_matches_open if active else not open_issues,
        "recent_repair_executions": list(reversed(recent_repairs)),
        "source": "complete repair-records.jsonl plus active-repair.json; repair batches reconstructed from the append-only journal after restart",
        "write_authorized": False,
        "execution_performed": False,
    }
    return json.dumps(result, ensure_ascii=False, indent=2)


def analyze_repair_recovery_changes(batch: dict[str, Any]) -> dict[str, Any]:
    """Explain current file reconciliation evidence without changing files or review state."""
    if not isinstance(batch, dict):
        raise ValueError("恢复批次必须是对象")
    findings = []
    counts: dict[str, int] = {}
    for item in batch.get("files", []):
        if not isinstance(item, dict):
            continue
        status = item.get("reconciliation", "not_checked")
        counts[status] = counts.get(status, 0) + 1
        if status == "matches_proposed":
            finding = "当前文件哈希与提案一致；只能说明该文件内容已匹配提案，不能证明整个批次成功。"
            action = "只读检查该文件内容与相邻变更；等待所有文件核对及选定测试证据。"
            severity = "info"
        elif status in {"matches_expected", "matches_expected_absent"}:
            finding = "当前文件仍匹配原始状态（或新文件仍不存在）；可能尚未写入，也可能已恢复原状。"
            action = "核对写入阶段日志和备份记录；不要据此自动重试。"
            severity = "info"
        elif status == "conflict":
            finding = "当前哈希既不匹配原始状态，也不匹配提案；存在未解释的外部变化。"
            action = "优先由主人检查当前文件和相关版本控制差异，确定变化来源。"
            severity = "high"
        elif status == "missing":
            finding = "原本应存在的文件当前缺失。"
            action = "优先检查文件移动、删除记录和备份；确认前不要重建或覆盖。"
            severity = "medium"
        elif status == "unreadable_or_unsafe_path":
            finding = "无法安全读取该路径，当前状态不能建立可信结论。"
            action = "先检查路径组成、符号链接、权限和工作区边界，不要尝试写入。"
            severity = "high"
        else:
            finding = "没有可识别的哈希核对结果。"
            action = "重新运行只读恢复检查并确认日志中存在完整文件计划。"
            severity = "medium"
        findings.append({
            "path": item.get("path", "unknown"),
            "reconciliation": status,
            "finding": finding,
            "evidence": {
                "current_sha256": item.get("current_sha256"),
                "expected_sha256": item.get("expected_sha256"),
                "proposed_sha256": item.get("proposed_sha256"),
                "write_state": item.get("state"),
            },
            "suggested_action": action,
            "priority": severity,
        })
    statuses = set(counts)
    if not findings:
        priority = "unknown"
        summary = "没有文件级证据，无法判断批次写入进度。"
        next_action = "先检查追加日志是否包含 file_planned 和 batch_started 事件。"
    elif statuses & {"conflict", "unreadable_or_unsafe_path"}:
        priority = "high"
        summary = "存在冲突或不可安全读取的文件，必须先调查这些文件。"
        next_action = "先处理高优先级文件；在原因明确前暂停后续写入。"
    elif "missing" in statuses:
        priority = "medium"
        summary = "存在缺失文件，需要核对删除/移动及备份证据。"
        next_action = "先核对缺失路径和备份，不自动创建文件。"
    elif "matches_proposed" in statuses and statuses & {"matches_expected", "matches_expected_absent"}:
        priority = "medium"
        summary = "部分文件匹配提案、部分仍处于原始状态，符合批次中断或部分写入的迹象。"
        next_action = "逐文件核对写入事件和备份；禁止自动重试或回滚。"
    elif statuses == {"matches_proposed"}:
        priority = "medium"
        summary = "所有可见文件均匹配提案，但这不是批次成功或测试通过的证明。"
        next_action = "检查 verification_started/completed 事件和测试结果；缺少有效测试证据时仍须验证。"
    elif statuses <= {"matches_expected", "matches_expected_absent"}:
        priority = "low"
        summary = "所有文件均匹配原始状态，当前证据显示没有提案内容留在这些路径。"
        next_action = "核对写入阶段日志及备份后，再由主人决定是否重新提案。"
    else:
        priority = "medium"
        summary = "文件状态组合需要逐项核对，不能据此推断批次完成。"
        next_action = "按文件查看日志和哈希证据，再决定后续操作。"
    return {
        "priority": priority, "summary": summary, "next_action": next_action,
        "counts": counts, "files": findings, "read_only": True,
        "write_authorized": False, "automatic_retry": False,
    }


def format_repair_recovery(recovery: str | dict[str, Any]) -> str:
    """Render the machine-readable recovery snapshot as a human-readable, read-only report."""
    data = json.loads(recovery) if isinstance(recovery, str) else recovery
    if not isinstance(data, dict):
        raise ValueError("恢复记录必须是 JSON 对象")
    lines = [
        "恢复检查（只读；未执行写入、重试、回滚或任务完成确认）",
        f"状态：{data.get('recovery_status', 'unknown')}",
        f"未完成问题：{data.get('open_issue_count', 0)}；未完成批次：{data.get('interrupted_batch_count', 0)}",
    ]
    batches = data.get("interrupted_batches", [])
    if not batches:
        lines.append("没有发现未完成的文件修复批次。")
    for index, batch in enumerate(batches, 1):
        context = batch.get("task_context") or {}
        task_id = context.get("task_id") if isinstance(context, dict) else None
        step_index = context.get("step_index") if isinstance(context, dict) else None
        task_label = f"{task_id} / 步骤 {step_index}" if task_id is not None else "无关联任务"
        lines.extend([
            "",
            f"批次 {index}：{batch.get('batch_id', 'unknown')}",
            f"  最近事件：{batch.get('last_event') or 'unknown'}（{batch.get('last_event_at') or '时间未知'}）",
            f"  测试目标：{batch.get('test_target') or '未记录'}",
            f"  关联任务：{task_label}",
            f"  自动重试：{'允许' if batch.get('automatic_retry') else '禁止'}",
        ])
        owner_review = batch.get("owner_review")
        if isinstance(owner_review, dict):
            lines.extend([
                f"  主人最近核对：{owner_review.get('decision') or 'unknown'}（{owner_review.get('reviewed_at') or '时间未知'}）",
                f"  核对快照 SHA256：{owner_review.get('snapshot_sha256') or '未记录'}",
                f"  核对说明：{owner_review.get('evidence') or '未提供'}",
                "  注意：核对记录不会关闭批次，也不会确认关联任务；文件状态可能已变化，请重新核对当前哈希。",
            ])
        else:
            lines.append("  主人核对：尚未记录")
        review_summary = batch.get("review_summary") or {}
        lines.append(
            f"  逐文件核对汇总：{review_summary.get('accepted_current_count', 0)}/"
            f"{review_summary.get('file_count', 0)} 已接受且快照仍有效；状态："
            f"{review_summary.get('status', 'review_required')}"
        )
        if review_summary.get("status") != "all_files_accepted_current":
            lines.append("  门禁：仍有文件未核对、处置不接受或快照已过期；不得视为批次核对完成。")
        else:
            lines.append("  门禁：所有文件均有当前有效的 accept_current；这不代表写入成功或任务完成。")
        analysis = analyze_repair_recovery_changes(batch)
        lines.extend([
            f"  恢复分析优先级：{analysis['priority']}",
            f"  恢复分析：{analysis['summary']}",
            f"  调查建议：{analysis['next_action']}",
            "  以下建议仅基于当前哈希和日志状态，不会修改文件或记录主人审批。",
        ])
        for finding in analysis["files"]:
            lines.extend([
                f"  调查项：{finding['path']} [{finding['priority']}]",
                f"    判断：{finding['finding']}",
                f"    建议：{finding['suggested_action']}",
            ])
        verification = batch.get("verification")
        if isinstance(verification, dict):
            lines.append(
                f"  最近验证：{verification.get('status', 'unknown')}；"
                f"目标：{verification.get('test_target') or batch.get('test_target') or '未记录'}；"
                f"退出码：{verification.get('exit_code', '未记录')}"
            )
            if verification.get("failed_test_ids"):
                lines.append("  失败测试：" + ", ".join(verification["failed_test_ids"][:20]))
            if verification.get("error_summary"):
                lines.append(f"  验证摘要：{verification['error_summary']}")
        else:
            lines.append("  验证证据：没有找到 verification_completed 事件；不能视为测试通过。")
        timeline = batch.get("timeline", [])
        lines.append(f"  生命周期时间线（最近 {len(timeline)} 条，最多保留 100 条）：")
        if not timeline:
            lines.append("    没有生命周期事件。")
        for event in timeline:
            parts = [event.get("timestamp") or "时间未知", event.get("batch_event") or "unknown"]
            if event.get("path"):
                parts.append(event["path"])
            if event.get("status"):
                parts.append(f"status={event['status']}")
            if event.get("test_target"):
                parts.append(f"target={event['test_target']}")
            if event.get("exit_code") is not None:
                parts.append(f"exit={event['exit_code']}")
            lines.append("    " + " | ".join(parts))
        files = batch.get("files", [])
        if not files:
            lines.append("  文件：没有文件级日志")
        for item in files:
            lines.extend([
                f"  文件：{item.get('path', 'unknown')} [{item.get('operation') or 'operation unknown'}]",
                f"    写入阶段：{item.get('state') or 'unknown'}",
                f"    哈希核对：{item.get('reconciliation') or 'not_checked'}",
                f"    当前 SHA256：{item.get('current_sha256') or '不存在/不可读取'}",
                f"    原始 SHA256：{item.get('expected_sha256') or '未记录'}",
                f"    提案 SHA256：{item.get('proposed_sha256') or '未记录'}",
            ])
            file_review = item.get("owner_review")
            if isinstance(file_review, dict):
                lines.extend([
                    f"    主人文件处置：{file_review.get('decision') or 'unknown'}（{file_review.get('reviewed_at') or '时间未知'}）",
                    f"    核对快照仍匹配：{'是' if file_review.get('snapshot_current') else '否；文件状态已变化或无法验证，请重新核对'}",
                    f"    核对说明：{file_review.get('evidence') or '未提供'}",
                ])
            if item.get("error"):
                lines.append(f"    错误：{item['error']}")
        lines.append(f"  建议：{batch.get('recommended_action') or '人工核对日志和工作区后再决定下一步。'}")
    lines.extend([
        "",
        "安全边界：本报告只展示持久化记录和当前文件哈希；不会自动重试、回滚、改写文件或确认任务完成。",
        "若需继续，请主人先核对每个文件的当前内容与哈希，再明确决定后续操作。",
    ])
    return "\n".join(lines)

def find_repair_experience(query: str, limit: int = 10) -> str:
    """Search complete repair history with bounded per-fingerprint aggregation."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("经验检索关键词不能为空")
    terms = [term.casefold() for term in re.findall(r"[\w.-]+", query) if term]
    states: dict[str, dict[str, Any]] = {}
    step_events = {"file_inspected", "file_written", "repair_execution_completed"}
    for event in _iter_events():
        fingerprint = event.get("issue_fingerprint")
        if not isinstance(fingerprint, str) or not fingerprint:
            continue
        name = event.get("event")
        state = states.setdefault(fingerprint, {
            "occurrences": 0, "steps": deque(maxlen=100),
            "steps_truncated": False, "terminal": None,
        })
        if name == "issue_observed":
            state["occurrences"] += 1
            state["latest_issue"] = event
            state["steps"].clear()
            state["steps_truncated"] = False
            state["terminal"] = event
        elif "latest_issue" in state:
            if name in step_events:
                step = {
                    "event": "file_written" if name == "repair_execution_completed" else name,
                    "path": event.get("path"),
                    "previous_sha256": event.get("previous_sha256"),
                    "new_sha256": event.get("new_sha256"),
                }
                if len(state["steps"]) == state["steps"].maxlen:
                    state["steps_truncated"] = True
                state["steps"].append(step)
            if name in {"issue_resolved", "repair_execution_completed"}:
                state["terminal"] = event

    matches = []
    for fingerprint, state in states.items():
        observed = state.get("latest_issue", {})
        haystack = " ".join([
            observed.get("target", ""), observed.get("error_summary", ""),
            *observed.get("failed_test_ids", []),
        ]).casefold()
        if terms and not any(term in haystack for term in terms):
            continue
        terminal = state.get("terminal") or observed
        execution_verified = (
            terminal.get("event") == "repair_execution_completed"
            and terminal.get("status") == "verified"
            and terminal.get("test_status") == "passed"
            and terminal.get("test_exit_code") == 0
        )
        resolved = terminal.get("event") == "issue_resolved" or execution_verified
        resolved_event = terminal if resolved else None
        steps = list(state["steps"])
        resolved_target = (
            resolved_event.get("test_target") if execution_verified
            else resolved_event.get("target") if resolved_event else None
        )
        resolved_exit_code = (
            resolved_event.get("test_exit_code") if execution_verified
            else resolved_event.get("exit_code") if resolved_event else None
        )
        match = {
            "fingerprint": fingerprint[:12],
            "occurrences": state["occurrences"],
            "status": "resolved" if resolved else "unverified/open",
            "target": observed.get("target"),
            "error_summary": observed.get("error_summary"),
            "failed_test_ids": observed.get("failed_test_ids", []),
            "observed_at": observed.get("timestamp"),
            "resolved_at": resolved_event.get("timestamp") if resolved else None,
            "steps": steps,
            "steps_truncated": state["steps_truncated"],
        }
        if resolved and any(step["event"] == "file_written" for step in steps):
            match["verified_solution"] = {
                "steps": steps,
                "verification": {
                    "status": "verified" if execution_verified else resolved_event.get("status"),
                    "target": resolved_target,
                    "exit_code": resolved_exit_code,
                    "verification_scope": resolved_event.get("verification_scope", "targeted"),
                    "full_suite_verified": bool(resolved_event.get("full_suite_verified", False)),
                    "baseline_status": resolved_event.get("baseline_status", "not_run"),
                    "regression_assessment": resolved_event.get("regression_assessment", "not_assessed"),
                },
                "note": "仅代表该历史目标在当时的复测通过；应用到当前问题前必须重新检查代码并运行当前测试。",
            }
        matches.append(match)
    matches.sort(key=lambda item: (item["occurrences"], item.get("observed_at") or ""), reverse=True)
    return json.dumps(matches[:max(1, min(limit, 50))], ensure_ascii=False, indent=2) if matches else "没有找到匹配的历史修复经验。"


def find_repair_patterns(query: str, limit: int = 10) -> str:
    """Aggregate matching repair experiences without promoting unverified fixes."""
    raw = find_repair_experience(query, limit=50)
    if raw == "没有找到匹配的历史修复经验。":
        return raw
    experiences = json.loads(raw)
    patterns: dict[str, dict[str, Any]] = {}
    for item in experiences:
        error = (item.get("error_summary") or "").strip()
        target = (item.get("target") or "").strip()
        key = error.casefold() or target.casefold() or item["fingerprint"]
        pattern = patterns.setdefault(key, {
            "pattern": error or "相似测试目标故障",
            "occurrences": 0,
            "resolved_occurrences": 0,
            "open_occurrences": 0,
            "latest_status": item.get("status", "unverified/open"),
            "latest_observed_at": item.get("observed_at"),
            "latest_resolved_at": item.get("resolved_at"),
            "affected_targets": [],
            "verified_solutions": [],
            "lesson": "",
        })
        count = int(item.get("occurrences", 0))
        pattern["occurrences"] += count
        if item.get("status") == "resolved":
            pattern["resolved_occurrences"] += count
        else:
            pattern["open_occurrences"] += count
        observed_at = item.get("observed_at") or ""
        if observed_at >= (pattern.get("latest_observed_at") or ""):
            pattern["latest_status"] = item.get("status", "unverified/open")
            pattern["latest_observed_at"] = item.get("observed_at")
        if item.get("resolved_at") and item["resolved_at"] >= (pattern.get("latest_resolved_at") or ""):
            pattern["latest_resolved_at"] = item["resolved_at"]
        if target and target not in pattern["affected_targets"]:
            pattern["affected_targets"].append(target)
        if item.get("verified_solution"):
            pattern["verified_solutions"].append({
                "fingerprint": item.get("fingerprint"),
                **item["verified_solution"],
            })
    for pattern in patterns.values():
        if pattern["open_occurrences"]:
            pattern["lesson"] = "匹配历史中仍有未验证或未解决的故障记录；不得猜测或套用未经验证的步骤，已验证方案只适用于各自原目标，必须检查当前源码并重新测试。"
        elif pattern["verified_solutions"]:
            pattern["lesson"] = "匹配到的历史故障均有验证记录；历史方案仍只对原目标有效，应用前必须检查当前源码并重新测试。"
        else:
            pattern["lesson"] = "没有可复用的已验证修复方案；先检查源码并复现，不得猜测或套用修复步骤。"
    result = sorted(patterns.values(), key=lambda x: x["occurrences"], reverse=True)
    return json.dumps(result[:max(1, min(limit, 50))], ensure_ascii=False, indent=2)



def read_experience_feedback_stats(limit: int = 20) -> str:
    """Aggregate feedback in one pass without retaining raw journal events."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("经验统计条数必须在 1 到 100 之间")
    grouped: dict[str, dict[str, Any]] = {}
    totals = {
        "feedback_records": 0, "applied": 0, "ignored": 0,
        "applied_verified": 0, "applied_unverified": 0,
    }
    for event in _iter_events():
        if (event.get("event") != "repair_experience_feedback"
                or not isinstance(event.get("historical_experience_fingerprint"), str)):
            continue
        totals["feedback_records"] += 1
        decision = event.get("decision")
        verified = event.get("current_application_verified") is True
        if decision == "applied":
            totals["applied"] += 1
            totals["applied_verified" if verified else "applied_unverified"] += 1
        elif decision == "ignored":
            totals["ignored"] += 1
        fingerprint = event["historical_experience_fingerprint"]
        item = grouped.setdefault(fingerprint, {
            "fingerprint": fingerprint[:12], "feedback_records": 0,
            "applied": 0, "ignored": 0, "applied_verified": 0,
            "applied_unverified": 0, "latest_feedback_at": None,
            "latest_test_status": None,
        })
        item["feedback_records"] += 1
        if decision == "applied":
            item["applied"] += 1
            item["applied_verified" if verified else "applied_unverified"] += 1
        elif decision == "ignored":
            item["ignored"] += 1
        item["latest_feedback_at"] = event.get("timestamp")
        item["latest_test_status"] = event.get("current_test_status", "unknown")
    ordered = sorted(grouped.values(), key=lambda item: item.get("latest_feedback_at") or "", reverse=True)
    return json.dumps({
        "summary": totals, "experiences": ordered[:limit],
        "interpretation": "applied 仅表示曾采用；只有 current_application_verified=true 才表示对应记录的当前测试通过。未验证记录不计为成功。",
        "source": "complete repair_experience_feedback journal",
    }, ensure_ascii=False, indent=2)


@_serialized_repair_mutation
def record_experience_feedback(
    fingerprint_prefix: str,
    current_test_target: str,
    decision: str,
    reason: str = "",
) -> Path:
    """Record whether a historical experience was used, grounded in a prior test event."""
    if not isinstance(fingerprint_prefix, str) or len(fingerprint_prefix.strip()) < 8:
        raise ValueError("历史经验指纹至少需要 8 个字符")
    if not isinstance(current_test_target, str) or not current_test_target.strip():
        raise ValueError("当前测试目标不能为空")
    if decision not in {"applied", "ignored"}:
        raise ValueError("决策必须是 applied 或 ignored")

    fingerprints: set[str] = set()
    latest_test = None
    for event in _iter_events():
        event_name = event.get("event")
        fingerprint = event.get("issue_fingerprint")
        if (isinstance(fingerprint, str)
                and fingerprint.startswith(fingerprint_prefix.strip())
                and event_name in {"issue_observed", "issue_resolved", "repair_execution_completed"}):
            fingerprints.add(fingerprint)
        if (event.get("target") == current_test_target.strip()
                and event_name in {"tests_executed", "issue_observed", "issue_resolved"}):
            latest_test = event
    if len(fingerprints) != 1:
        raise ValueError("历史经验指纹不存在或不唯一；请先用 /experience 查询完整指纹前缀")
    fingerprint = next(iter(fingerprints))
    if latest_test is None:
        raise ValueError("当前测试目标没有已记录的测试结果；先运行对应测试，再记录经验反馈")
    test_status = latest_test.get("status", "unknown")
    exit_code = latest_test.get("exit_code")
    verified = test_status == "passed" and exit_code == 0
    return _append({
        "event": "repair_experience_feedback",
        "historical_experience_fingerprint": fingerprint,
        "current_test_target": _bounded(current_test_target.strip()),
        "decision": decision,
        "reason": _bounded(reason, 500),
        "current_test_status": test_status,
        "current_test_exit_code": exit_code,
        "current_application_verified": verified,
        "note": "历史经验曾验证成功不代表本次应用成功；本次状态仅依据已记录的当前测试结果。",
    })
