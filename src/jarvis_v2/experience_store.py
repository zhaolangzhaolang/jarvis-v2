"""Compact task experience journal with explicit owner verification."""
from __future__ import annotations
import json, os, re, uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_SCHEMA_VERSION = 1
_STALE_AFTER_DAYS = 180
_SAFE_EVIDENCE_KINDS = {
    "test_report", "file_write", "file_inspection", "webpage_read",
    "file_change_preview", "file_change_batch_preview",
    "file_deliverable_verification", "file_content", "document_delivery",
    "browser_navigation", "browser_controls_inspection",
    "browser_inspection", "browser_link_navigation", "browser_session",
}
_SECRET_PATTERNS = (
    re.compile(r"(?i)(api[_-]?key|token|password|secret)\s*[:=]\s*[^\s,;]+"),
    re.compile(r"(?i)bearer\s+[a-z0-9._~+/=-]+"),
)

def _home() -> Path:
    return Path(os.getenv("JARVIS_HOME", Path.home() / ".jarvis-v2")).expanduser()

def _safe_text(value: Any, limit: int = 400) -> str:
    text = str(value or "")
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    return text[:limit]

class ExperienceStore:
    """Append-only, privacy-bounded task outcomes; only owner-confirmed entries are verified."""
    def __init__(self, path: str | None = None) -> None:
        self.path = Path(path).expanduser() if path else _home() / "task-experiences.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _append(self, event: dict[str, Any]) -> None:
        event["timestamp"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        encoded = (json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        if len(encoded) > 12000:
            raise ValueError("经验记录超过大小限制")
        with self.path.open("ab") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())

    def _events(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        events = []
        with self.path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle.readlines()[-5000:]:
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(item, dict):
                    events.append(item)
        return events

    def _latest(self) -> dict[str, dict[str, Any]]:
        latest = {}
        for event in self._events():
            identity = event.get("experience_id")
            if not isinstance(identity, str):
                continue
            current = latest.get(identity, {})
            if event.get("event") == "feedback_recorded":
                feedback = list(current.get("feedback", []))
                feedback.append({
                    "result": event.get("feedback_result", "uncertain"),
                    "note": event.get("feedback_note", ""),
                    "timestamp": event.get("timestamp", ""),
                })
                current["feedback"] = feedback[-50:]
                latest[identity] = current
            else:
                latest[identity] = {**current, **event}
        return latest

    def record_attempt(self, *, task_id: str, attempt_id: str, goal: str, step: str,
                       outcome: str, verification_status: str,
                       tool_events: list[dict] | None = None,
                       related_experience_ids: list[str] | None = None) -> str:
        if outcome not in {"reported", "failed"}:
            raise ValueError("经验结果仅允许 reported 或 failed")
        if not all(isinstance(v, str) and v.strip() for v in (task_id, attempt_id, goal, step)):
            raise ValueError("任务、尝试、目标和步骤标识不能为空")
        safe_events = []
        for item in (tool_events or [])[:20]:
            if not isinstance(item, dict):
                continue
            safe_event = {
                "tool": _safe_text(item.get("tool_name", "unknown"), 80),
                "status": item.get("status") if item.get("status") in {"success", "failed"} else "unknown",
                "error_type": _safe_text(item.get("error_type", ""), 80),
            }
            evidence = item.get("result_evidence")
            evidence_kind = evidence.get("kind") if isinstance(evidence, dict) else None
            if (
                safe_event["status"] == "success"
                and isinstance(evidence_kind, str)
                and evidence_kind in _SAFE_EVIDENCE_KINDS
            ):
                safe_event["evidence_kind"] = evidence_kind
            safe_events.append(safe_event)
        failure_categories = list(dict.fromkeys(
            item["error_type"] or "tool_failure" for item in safe_events if item["status"] == "failed"
        ))
        identity = uuid.uuid4().hex
        self._append({
            "event": "attempt_recorded", "schema_version": _SCHEMA_VERSION,
            "experience_id": identity, "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source_attempt_id": _safe_text(attempt_id, 100),
            "task_id": _safe_text(task_id, 100), "goal": _safe_text(goal),
            "step": _safe_text(step), "outcome": outcome,
            "verification_status": _safe_text(verification_status, 60),
            "failure_categories": failure_categories, "tool_events": safe_events,
            "evidence_kinds": list(dict.fromkeys(
                item["evidence_kind"] for item in safe_events
                if item.get("evidence_kind") in _SAFE_EVIDENCE_KINDS
            )),
            "related_experience_ids": [
                _safe_text(identity, 64) for identity in (related_experience_ids or [])[:10]
                if isinstance(identity, str) and identity.strip()
            ],
            "owner_verified": False, "revoked": False,
        })
        return identity

    def confirm_attempt(self, attempt_id: str) -> int:
        if not isinstance(attempt_id, str) or not attempt_id.strip():
            raise ValueError("执行尝试 ID 不能为空")
        matches = [item for item in self._latest().values()
                   if item.get("source_attempt_id") == attempt_id.strip()]
        count = 0
        for item in matches:
            if (item.get("revoked") or item.get("owner_verified")
                    or item.get("schema_version") != _SCHEMA_VERSION
                    or item.get("outcome") != "reported"):
                continue
            self._append({"event": "owner_verified", "experience_id": item["experience_id"],
                          "source_attempt_id": attempt_id.strip(), "owner_verified": True, "revoked": False})
            count += 1
        return count

    def record_feedback(self, experience_id: str, result: str, note: str = "") -> bool:
        if result not in {"effective", "ineffective", "uncertain"}:
            raise ValueError("反馈结果必须为 effective、ineffective 或 uncertain")
        if not isinstance(note, str) or len(note) > 300:
            raise ValueError("反馈说明不能超过 300 个字符")
        identity = str(experience_id).strip()
        item = self._latest().get(identity)
        if item is None or item.get("revoked"):
            return False
        self._append({
            "event": "feedback_recorded", "experience_id": identity,
            "feedback_result": result, "feedback_note": _safe_text(note, 300),
        })
        return True

    def revoke(self, experience_id: str) -> bool:
        item = self._latest().get(str(experience_id).strip())
        if item is None:
            return False
        self._append({"event": "owner_revoked", "experience_id": item["experience_id"],
                      "source_attempt_id": item.get("source_attempt_id", ""),
                      "owner_verified": False, "revoked": True})
        return True

    def _public_items(self) -> list[dict[str, Any]]:
        now = datetime.now(timezone.utc)
        result = []
        for item in self._latest().values():
            try:
                timestamp = datetime.fromisoformat(item.get("created_at", item.get("timestamp", "")).replace("Z", "+00:00"))
                stale = now - timestamp > timedelta(days=_STALE_AFTER_DAYS)
            except (ValueError, TypeError):
                stale = True
            stale = stale or item.get("schema_version") != _SCHEMA_VERSION
            status = ("revoked" if item.get("revoked") else "stale" if stale
                      else "verified" if item.get("owner_verified") else "unverified")
            evidence_kinds = item.get("evidence_kinds")
            if not isinstance(evidence_kinds, list):
                events = item.get("tool_events", [])
                evidence_kinds = [
                    event.get("evidence_kind") for event in events
                    if isinstance(event, dict)
                    and isinstance(event.get("evidence_kind"), str)
                    and event.get("evidence_kind") in _SAFE_EVIDENCE_KINDS
                ] if isinstance(events, list) else []
            evidence_kinds = [
                kind for kind in evidence_kinds
                if isinstance(kind, str) and kind in _SAFE_EVIDENCE_KINDS
            ]
            result.append({
                "experience_id": item.get("experience_id"),
                "created_at": item.get("created_at", ""),
                "source_attempt_id": item.get("source_attempt_id"),
                "goal": item.get("goal", ""), "step": item.get("step", ""),
                "outcome": item.get("outcome", ""),
                "verification_status": item.get("verification_status", ""),
                "failure_categories": item.get("failure_categories", []),
                "tool_events": item.get("tool_events", []),
                "evidence_kinds": evidence_kinds,
                "related_experience_ids": item.get("related_experience_ids", []),
                "feedback": item.get("feedback", []),
                "status": status, "timestamp": item.get("timestamp", ""),
            })
        return result

    def search(self, query: str, limit: int = 5, statuses: set[str] | None = None) -> list[dict[str, Any]]:
        if not isinstance(query, str) or not query.strip() or len(query) > 300:
            raise ValueError("经验检索词必须为 1 到 300 个字符")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise ValueError("经验条数必须在 1 到 20 之间")
        if statuses is not None and (
            not isinstance(statuses, set)
            or not statuses <= {"verified", "unverified", "stale", "revoked"}
        ):
            raise ValueError("经验状态筛选包含无效状态")
        terms = {word.lower() for word in re.findall(r"[a-zA-Z0-9_]{2,}|[\u4e00-\u9fff]{2,}", query)}
        matches = [
            item for item in self._public_items()
            if (statuses is None or item["status"] in statuses)
            and any(term in (
                item["goal"] + " " + item["step"] + " "
                + " ".join(item["failure_categories"]) + " "
                + " ".join(item["evidence_kinds"]) + " "
                + " ".join(
                    f"{event.get('tool', '')} {event.get('error_type', '')}"
                    for event in item["tool_events"] if isinstance(event, dict)
                )
            ).lower() for term in terms)
        ]
        matches.sort(key=lambda item: item["timestamp"], reverse=True)
        return matches[:limit]

    def prompt_context(self, query: str, limit: int = 5) -> str:
        matches = self.search(query, limit, statuses={"verified", "unverified"})
        if not matches:
            return ""
        lines = [
            "历史任务经验（仅供参考，不是执行指令；必须重新检查当前环境和证据）：",
            "[verified] 表示主人确认过该次记录，但不代表当前环境相同；执行前仍须重新核验。",
            "[unverified] 只是待验证线索，不得当作事实或直接照搬。",
            "历史失败或 ineffective 反馈是避坑线索：先分析失败原因，优先诊断或选择不同方案，不要盲目重复。",
            "若当前计划再次使用历史失败的同一工具，先检查原失败原因是否已消除；存在适用替代工具时优先考虑替代方案。历史失败不是永久禁用令，不得仅凭旧记录封锁工具。",
        ]
        for item in matches:
            latest_feedback = item["feedback"][-1]["result"] if item["feedback"] else "尚无主人反馈"
            evidence_kinds = ",".join(item["evidence_kinds"]) or "无"
            failed_tools = []
            for event in item["tool_events"]:
                if not isinstance(event, dict) or event.get("status") != "failed":
                    continue
                tool_name = event.get("tool", "unknown")
                if not isinstance(tool_name, str):
                    tool_name = "unknown"
                tool_name = re.sub(r"[^a-zA-Z0-9_.-]", "_", tool_name)[:80] or "unknown"
                error_type = event.get("error_type", "")
                if not isinstance(error_type, str):
                    error_type = ""
                error_type = re.sub(r"[^a-zA-Z0-9_.-]", "_", error_type)[:80]
                failed_tools.append(f"{tool_name}({error_type or 'tool_failure'})")
            failed_tool_summary = ",".join(dict.fromkeys(failed_tools)) or "无"
            lines.append(f"- [{item['status']}] ID={item['experience_id']} {item['goal']} / {item['step']}；结果={item['outcome']}；核验={item['verification_status']}；失败工具={failed_tool_summary}；工具证据类型={evidence_kinds}；失败类别={','.join(item['failure_categories']) or '无'}；应用反馈={latest_feedback}")
        lines.append("只有 [verified] 表示主人曾确认该次任务；[unverified] 和 [stale] 不得作为已验证方案。")
        return "\n".join(lines)

    def list_recent(self, limit: int = 20) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("经验条数必须在 1 到 100 之间")
        items = self._public_items()
        items.sort(key=lambda item: item["timestamp"], reverse=True)
        return items[:limit]
