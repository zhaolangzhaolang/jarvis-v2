"""Compact, evidence-based audit records for repair-related tool calls."""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_LOG_NAME = "repair-records.jsonl"
_MAX_EVENT_BYTES = 16_000


def _home() -> Path:
    return Path(os.getenv("JARVIS_HOME", Path.home() / ".jarvis-v2")).expanduser()


def _bounded(value: Any, limit: int = 500) -> str:
    return str(value)[:limit]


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
        "failed_test_ids": [
            _bounded(item, 300) for item in (report.get("failed_test_ids") or [])[:20]
            if isinstance(item, str)
        ],
        "error_summary": _bounded(report.get("error_summary", "")),
    }


def build_repair_event(name: str, arguments: dict[str, Any], result: str) -> dict[str, Any] | None:
    """Extract metadata only; never persist inspected source or full test output."""
    if name == "inspect_file":
        path = arguments.get("path")
        digest = re.search(r"^SHA-256：([0-9a-f]{64})$", result, re.MULTILINE)
        if not isinstance(path, str) or not digest:
            return None
        return {"event": "file_inspected", "path": _bounded(path), "sha256": digest.group(1)}
    if name == "write_file":
        path = arguments.get("path")
        old_digest = arguments.get("expected_sha256")
        new_digest = re.search(r"新文件 SHA-256：([0-9a-f]{64})", result)
        backup = re.search(r"备份：(.+)", result)
        if not isinstance(path, str) or not isinstance(old_digest, str) or not new_digest:
            return None
        return {
            "event": "file_written", "path": _bounded(path),
            "previous_sha256": _bounded(old_digest, 64),
            "new_sha256": new_digest.group(1),
            "backup": _bounded(backup.group(1)) if backup else None,
        }
    if name == "run_tests":
        report = _extract_test_report(result)
        if report is not None:
            return {"event": "tests_executed", **report}
    return None


def record_repair_tool_event(name: str, arguments: dict[str, Any], result: str) -> Path | None:
    """Append a compact event after a successful tool result; return the log path."""
    event = build_repair_event(name, arguments, result)
    if event is None:
        return None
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


def read_repair_history(limit: int = 20) -> str:
    """Return the newest compact repair events without exposing source contents."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("记录条数必须在 1 到 100 之间")
    path = _home() / _LOG_NAME
    if not path.is_file():
        return "暂无修复记录。"
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        handle.seek(max(0, size - 256_000), os.SEEK_SET)
        raw = handle.read().decode("utf-8", errors="replace")
    lines = [line for line in raw.splitlines() if line.strip()]
    if len(lines) > limit:
        lines = lines[-limit:]
    return "\\n".join(lines) if lines else "暂无修复记录。"
