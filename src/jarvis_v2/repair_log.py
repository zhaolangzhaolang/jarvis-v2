"""Compact, evidence-based repair history and reusable experiences."""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_LOG_NAME = "repair-records.jsonl"
_ACTIVE_NAME = "active-repair.json"
_MAX_EVENT_BYTES = 16_000


def _home() -> Path:
    return Path(os.getenv("JARVIS_HOME", Path.home() / ".jarvis-v2")).expanduser()


def _bounded(value: Any, limit: int = 500) -> str:
    return str(value)[:limit]


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _append(event: dict[str, Any]) -> Path:
    event["timestamp"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    encoded = (json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    if len(encoded) > _MAX_EVENT_BYTES:
        raise ValueError("修复记录超过大小限制")
    root = _home()
    root.mkdir(parents=True, exist_ok=True)
    path = root / _LOG_NAME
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
    for prior in reversed(_events()):
        if prior.get("event") in {"issue_observed", "issue_resolved"} and prior.get("target") == test_target:
            event["repair_session_id"] = prior.get("repair_session_id")
            event["issue_fingerprint"] = prior.get("issue_fingerprint")
            break
    return _append(event)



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


def record_repair_tool_event(name: str, arguments: dict[str, Any], result: str) -> Path | None:
    """Persist a tool event and maintain one restart-safe active repair context."""
    event = build_repair_event(name, arguments, result)
    if event is None:
        return None
    root = _home()
    root.mkdir(parents=True, exist_ok=True)
    active_path = root / _ACTIVE_NAME
    active = _read_json(active_path) or None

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
            active_path.write_text(json.dumps(active, ensure_ascii=False), encoding="utf-8")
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
                try:
                    active_path.unlink()
                except FileNotFoundError:
                    pass
    elif active:
        event["repair_session_id"] = active.get("repair_session_id")
        event["issue_fingerprint"] = active.get("issue_fingerprint")

    return _append(event)


def _count_fingerprint(path: Path, fingerprint: str) -> int:
    if not path.is_file():
        return 0
    count = 0
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if item.get("issue_fingerprint") == fingerprint and item.get("event") == "issue_observed":
                count += 1
    return count


def _events(limit: int = 2000) -> list[dict[str, Any]]:
    path = _home() / _LOG_NAME
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        lines = handle.readlines()[-limit:]
    result = []
    for line in lines:
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            result.append(item)
    return result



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
    for event in _events(10000):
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
                elif not resolved.exists() and state.get("expected_sha256") == "NEW_FILE":
                    state["current_sha256"] = None
                    state["reconciliation"] = "matches_expected_absent"
                elif not resolved.exists():
                    state["current_sha256"] = None
                    state["reconciliation"] = "missing"
                else:
                    state["current_sha256"] = None
                    state["reconciliation"] = "conflict"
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


def read_repair_history(limit: int = 20) -> str:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("记录条数必须在 1 到 100 之间")
    events = _events(limit)
    return "\n".join(json.dumps(item, ensure_ascii=False) for item in events) if events else "暂无修复记录。"


def read_repair_recovery(limit: int = 10) -> str:
    """Rebuild open repair sessions and recent repair outcomes from the durable journal."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        raise ValueError("恢复记录条数必须在 1 到 50 之间")
    events = _events()
    grouped: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for index, event in enumerate(events):
        fingerprint = event.get("issue_fingerprint")
        if isinstance(fingerprint, str) and fingerprint:
            grouped.setdefault(fingerprint, []).append((index, event))

    open_issues = []
    for fingerprint, indexed in grouped.items():
        observations = [(i, e) for i, e in indexed if e.get("event") == "issue_observed"]
        if not observations:
            continue
        latest_index, latest = observations[-1]
        resolved = any(
            i > latest_index and event.get("event") == "issue_resolved"
            for i, event in indexed
        )
        if resolved:
            continue
        steps = [
            {
                "event": event.get("event"),
                "timestamp": event.get("timestamp"),
                "path": event.get("path"),
                "status": event.get("status"),
                "test_target": event.get("test_target") or event.get("target"),
                "backup": event.get("backup"),
            }
            for i, event in indexed
            if i > latest_index and event.get("event") in {
                "file_inspected", "file_written", "tests_executed",
                "issue_resolved", "repair_execution_completed",
            }
        ]
        open_issues.append({
            "repair_session_id": latest.get("repair_session_id"),
            "issue_fingerprint": fingerprint,
            "target": latest.get("target"),
            "error_summary": latest.get("error_summary"),
            "failed_test_ids": latest.get("failed_test_ids", []),
            "occurrences": len(observations),
            "observed_at": latest.get("timestamp"),
            "steps_since_latest_observation": steps,
            "status": "unresolved",
            "recommended_action": "恢复调查：先检查当前源码和最近修复记录，再决定是否生成新的主人审批方案。",
        })
    open_issues.sort(key=lambda item: item.get("observed_at") or "", reverse=True)

    recent_repairs = [
        {
            key: event.get(key)
            for key in (
                "repair_id", "repair_session_id", "path", "previous_sha256",
                "new_sha256", "backup", "test_target", "status",
                "test_status", "test_exit_code", "verification_scope",
                "full_suite_verified", "baseline_status", "regression_assessment", "timestamp",
            )
            if key in event
        }
        for event in reversed(events)
        if event.get("event") == "repair_execution_completed"
    ][:limit]
    active = _read_json(_home() / _ACTIVE_NAME)
    active_matches_open = bool(
        active and any(
            item.get("repair_session_id") == active.get("repair_session_id")
            for item in open_issues
        )
    )
    result = {
        "recovery_status": "open_work_found" if open_issues else "no_open_repair",
        "open_issue_count": len(open_issues),
        "open_issues": open_issues[:limit],
        "active_session_file_consistent": active_matches_open if active else not open_issues,
        "recent_repair_executions": recent_repairs,
        "source": "repair-records.jsonl plus active-repair.json; reconstructed on demand after process restart",
        "write_authorized": False,
        "execution_performed": False,
    }
    return json.dumps(result, ensure_ascii=False, indent=2)


def find_repair_experience(query: str, limit: int = 10) -> str:
    """Search prior issue fingerprints, outcomes, and associated repair steps."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("经验检索关键词不能为空")
    terms = [term.casefold() for term in re.findall(r"[\w.-]+", query) if term]
    events = _events()
    grouped: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        fingerprint = event.get("issue_fingerprint")
        if fingerprint:
            grouped.setdefault(fingerprint, []).append(event)
    matches = []
    for fingerprint, items in grouped.items():
        observed = next((x for x in reversed(items) if x.get("event") == "issue_observed"), {})
        haystack = " ".join([observed.get("target", ""), observed.get("error_summary", ""),
                             *observed.get("failed_test_ids", [])]).casefold()
        if not terms or any(term in haystack for term in terms):
            issue_indexes = [i for i, x in enumerate(items) if x.get("event") == "issue_observed"]
            latest_issue_index = issue_indexes[-1] if issue_indexes else 0
            latest_issue = items[latest_issue_index] if items else observed
            latest_lifecycle = [
                x for x in items[latest_issue_index:]
                if x.get("event") in {"issue_observed", "issue_resolved", "repair_execution_completed"}
            ]
            terminal_event = latest_lifecycle[-1] if latest_lifecycle else latest_issue
            execution_verified = (
                terminal_event.get("event") == "repair_execution_completed"
                and terminal_event.get("status") == "verified"
                and terminal_event.get("test_status") == "passed"
                and terminal_event.get("test_exit_code") == 0
            )
            resolved = terminal_event.get("event") == "issue_resolved" or execution_verified
            resolved_event = terminal_event if resolved else None
            repair_steps = [
                {"event": "file_written" if x.get("event") == "repair_execution_completed" else x.get("event"),
                 "path": x.get("path"), "previous_sha256": x.get("previous_sha256"),
                 "new_sha256": x.get("new_sha256")}
                for x in items[latest_issue_index:]
                if x.get("event") in {"file_inspected", "file_written", "repair_execution_completed"}
            ]
            resolved_target = (
                resolved_event.get("test_target") if execution_verified
                else resolved_event.get("target") if resolved_event else None
            )
            resolved_exit_code = (
                resolved_event.get("test_exit_code") if execution_verified
                else resolved_event.get("exit_code") if resolved_event else None
            )
            match = {"fingerprint": fingerprint[:12], "occurrences": len(issue_indexes),
                     "status": "resolved" if resolved else "unverified/open",
                     "target": latest_issue.get("target"), "error_summary": latest_issue.get("error_summary"),
                     "failed_test_ids": latest_issue.get("failed_test_ids", []), "observed_at": latest_issue.get("timestamp"),
                     "resolved_at": resolved_event.get("timestamp") if resolved else None, "steps": repair_steps}
            if resolved and any(step["event"] == "file_written" for step in repair_steps):
                match["verified_solution"] = {
                    "steps": repair_steps,
                    "verification": {"status": "verified" if execution_verified else resolved_event.get("status"),
                                     "target": resolved_target,
                                     "exit_code": resolved_exit_code,
                                     "verification_scope": resolved_event.get("verification_scope", "targeted"),
                                     "full_suite_verified": bool(resolved_event.get("full_suite_verified", False)),
                                     "baseline_status": resolved_event.get("baseline_status", "not_run"),
                                     "regression_assessment": resolved_event.get("regression_assessment", "not_assessed")},
                    "note": "仅代表该历史目标在当时的复测通过；应用到当前问题前必须重新检查代码并运行当前测试。"
                }
            matches.append(match)
    matches.sort(key=lambda x: x["occurrences"], reverse=True)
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
    """Summarize recorded feedback without treating usage as proof of success."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("经验统计条数必须在 1 到 100 之间")
    feedback = [
        event for event in _events()
        if event.get("event") == "repair_experience_feedback"
        and isinstance(event.get("historical_experience_fingerprint"), str)
    ]
    grouped: dict[str, dict[str, Any]] = {}
    totals = {
        "feedback_records": len(feedback),
        "applied": 0,
        "ignored": 0,
        "applied_verified": 0,
        "applied_unverified": 0,
    }
    for event in feedback:
        decision = event.get("decision")
        verified = event.get("current_application_verified") is True
        if decision == "applied":
            totals["applied"] += 1
            totals["applied_verified" if verified else "applied_unverified"] += 1
        elif decision == "ignored":
            totals["ignored"] += 1
        fingerprint = event["historical_experience_fingerprint"]
        item = grouped.setdefault(fingerprint, {
            "fingerprint": fingerprint[:12],
            "feedback_records": 0,
            "applied": 0,
            "ignored": 0,
            "applied_verified": 0,
            "applied_unverified": 0,
            "latest_feedback_at": None,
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
        "summary": totals,
        "experiences": ordered[:limit],
        "interpretation": "applied 仅表示曾采用；只有 current_application_verified=true 才表示对应记录的当前测试通过。未验证记录不计为成功。",
        "source": "repair_experience_feedback events only",
    }, ensure_ascii=False, indent=2)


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

    events = _events()
    matching = [
        event for event in events
        if isinstance(event.get("issue_fingerprint"), str)
        and event["issue_fingerprint"].startswith(fingerprint_prefix.strip())
        and event.get("event") in {"issue_observed", "issue_resolved", "repair_execution_completed"}
    ]
    fingerprints = {event["issue_fingerprint"] for event in matching}
    if len(fingerprints) != 1:
        raise ValueError("历史经验指纹不存在或不唯一；请先用 /experience 查询完整指纹前缀")
    fingerprint = next(iter(fingerprints))

    test_events = [
        event for event in events
        if event.get("target") == current_test_target.strip()
        and event.get("event") in {"tests_executed", "issue_observed", "issue_resolved"}
    ]
    if not test_events:
        raise ValueError("当前测试目标没有已记录的测试结果；先运行对应测试，再记录经验反馈")
    latest_test = test_events[-1]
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
