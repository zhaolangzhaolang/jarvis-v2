"""Evidence-led repair planning; this module never edits files or runs commands."""
from __future__ import annotations

import json
import math
from pathlib import PurePosixPath
from typing import Any


def _workspace_path(value: Any) -> str | None:
    if not isinstance(value, str) or not value or "\\" in value:
        return None
    # Validate the raw spelling before pathlib normalizes "." and repeated "/".
    raw_parts = value.split("/")
    if any(part in {"", ".", ".."} for part in raw_parts):
        return None
    # Keep paths portable to Windows as well as POSIX workspaces. Reject drive
    # and alternate-stream syntax, control characters, and reserved device names.
    reserved = {"CON", "PRN", "AUX", "NUL"}
    for index in range(1, 10):
        reserved.update({f"COM{index}", f"LPT{index}"})
    for part in raw_parts:
        device_stem = part.split(".", 1)[0].upper()
        if (
            ":" in part
            or part.endswith((".", " "))
            or any(ord(char) < 32 for char in part)
            or device_stem in reserved
        ):
            return None
    path = PurePosixPath(value)
    if path.is_absolute():
        return None
    return path.as_posix()


def _test_file_path(value: Any) -> str | None:
    """Accept only canonical workspace-relative test modules under tests/."""
    path = _workspace_path(value)
    if path is None:
        return None
    parsed = PurePosixPath(path)
    if (
        len(parsed.parts) < 2
        or parsed.parts[0] != "tests"
        or not parsed.name.startswith("test_")
        or parsed.suffix != ".py"
    ):
        return None
    return path


def _finite_nonnegative_number(value: Any) -> int | float | None:
    """Accept finite non-negative numeric metadata, excluding booleans."""
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:
        return None


def _safe_evidence_value(value: Any, depth: int = 0) -> Any:
    """Keep bounded JSON structure intact while excluding arbitrary objects."""
    if isinstance(value, str):
        return value[:500]
    if value is None or isinstance(value, (int, float, bool)):
        return value
    if depth >= 4:
        return str(value)[:300]
    if isinstance(value, list):
        return [_safe_evidence_value(item, depth + 1) for item in value[:20]]
    if isinstance(value, dict):
        return {
            str(key)[:80]: _safe_evidence_value(item, depth + 1)
            for key, item in list(value.items())[:12]
        }
    return str(value)[:300]


def build_repair_plan(failure_report: str, historical_knowledge: str = "", historical_feedback: str = "") -> str:
    """Build a reviewable investigation plan from a structured test report."""
    if not isinstance(failure_report, str) or not failure_report.strip():
        raise ValueError("failure_report 不能为空，必须提供 run_tests 返回的结构化 JSON 报告")
    try:
        report = json.loads(failure_report)
    except json.JSONDecodeError as exc:
        raise ValueError("failure_report 必须是有效 JSON") from exc
    if not isinstance(report, dict) or report.get("status") not in {"failed", "timeout"}:
        raise ValueError("只接受 failed 或 timeout 测试报告；passed 报告不需要故障修复计划")

    status = report["status"]
    target = report.get("target") if isinstance(report.get("target"), str) else ""
    test_file = _test_file_path(report.get("test_file"))
    source_locations = []
    raw_source_locations = report.get("source_locations", [])
    if not isinstance(raw_source_locations, list):
        raw_source_locations = []
    for item in raw_source_locations[:10]:
        if not isinstance(item, dict):
            continue
        path = _workspace_path(item.get("path"))
        line = item.get("line")
        if path and isinstance(line, int) and not isinstance(line, bool) and line > 0:
            source_locations.append({"path": path, "line": line, "function": str(item.get("function", ""))[:120]})
    primary = report.get("primary_source_location")
    if isinstance(primary, dict):
        path = _workspace_path(primary.get("path"))
        line = primary.get("line")
        if path and isinstance(line, int) and not isinstance(line, bool) and line > 0:
            if not any(x["path"] == path and x["line"] == line for x in source_locations):
                source_locations.insert(0, {"path": path, "line": line, "function": str(primary.get("function", ""))[:120]})

    raw_failed_ids = report.get("failed_test_ids", [])
    if not isinstance(raw_failed_ids, list):
        raw_failed_ids = []
    raw_failed_tests = report.get("failed_tests", [])
    if not isinstance(raw_failed_tests, list):
        raw_failed_tests = []
    failed_ids = [x[:300] for x in raw_failed_ids[:20] if isinstance(x, str)]
    failed_tests = [x[:500] for x in raw_failed_tests[:10] if isinstance(x, str)]
    source_context = report.get("source_context", "")
    if not isinstance(source_context, str):
        source_context = ""
    source_context = source_context[:8000]
    test_identity = {
        "file": test_file,
        "class": str(report.get("test_class", ""))[:120],
        "method": str(report.get("test_method", ""))[:120],
    }
    summary = str(report.get("error_summary", ""))[:500]
    timeout = report.get("timeout_seconds")
    last_progress = report.get("last_progress")
    last_visible_test = report.get("last_visible_test")
    last_visible_test_state = report.get("last_visible_test_state")
    duration_seconds = report.get("duration_seconds")
    exit_code = report.get("exit_code")
    raw_next_steps = report.get("next_steps", [])
    next_steps = [item[:500] for item in raw_next_steps[:10] if isinstance(item, str)] if isinstance(raw_next_steps, list) else []
    evidence = []
    raw_evidence = report.get("evidence", [])
    if isinstance(raw_evidence, list):
        for item in raw_evidence[:10]:
            if isinstance(item, str):
                evidence.append(item[:500])
            elif isinstance(item, dict):
                # The test runner emits typed evidence objects; preserve their fields.
                evidence.append(_safe_evidence_value(item))
    raw_hypotheses = report.get("possible_causes", [])
    hypotheses = [str(x)[:300] for x in raw_hypotheses[:5] if isinstance(x, str)] if isinstance(raw_hypotheses, list) else []

    history: list[dict[str, Any]] = []
    if historical_knowledge.strip():
        try:
            parsed = json.loads(historical_knowledge)
        except json.JSONDecodeError:
            parsed = []
        if isinstance(parsed, list):
            for item in parsed[:10]:
                if not isinstance(item, dict):
                    continue
                solutions = item.get("verified_solutions")
                if isinstance(solutions, list):
                    history.append({
                        "pattern": str(item.get("pattern", ""))[:300],
                        "latest_status": str(item.get("latest_status", "unknown")),
                        "verified_solutions": solutions[:5],
                        "lesson": str(item.get("lesson", ""))[:500],
                    })

    feedback_summary: dict[str, Any] = {}
    feedback_by_fingerprint: dict[str, dict[str, Any]] = {}
    if historical_feedback.strip():
        try:
            parsed_feedback = json.loads(historical_feedback)
        except json.JSONDecodeError:
            parsed_feedback = {}
        if isinstance(parsed_feedback, dict):
            feedback_summary_data = parsed_feedback.get("summary")
            if isinstance(feedback_summary_data, dict):
                feedback_summary = feedback_summary_data
            feedback_items = parsed_feedback.get("experiences")
            if isinstance(feedback_items, list):
                for item in feedback_items[:100]:
                    if isinstance(item, dict) and isinstance(item.get("fingerprint"), str):
                        feedback_by_fingerprint[item["fingerprint"]] = {
                            key: item.get(key) for key in (
                                "feedback_records", "applied", "ignored",
                                "applied_verified", "applied_unverified",
                                "latest_test_status", "latest_feedback_at",
                            )
                        }

    current_paths = {item["path"] for item in source_locations}
    if test_file:
        current_paths.add(test_file)
    historical_guidance: list[dict[str, Any]] = []
    for item in history:
        solutions = item.get("verified_solutions", [])
        if item.get("latest_status") != "resolved" or not isinstance(solutions, list):
            continue
        for solution in solutions[:5]:
            if not isinstance(solution, dict):
                continue
            verification = solution.get("verification")
            if not isinstance(verification, dict) or verification.get("status") not in {"verified", "passed"}:
                continue
            old_steps = solution.get("steps", [])
            old_paths = sorted({
                path for step in old_steps if isinstance(step, dict)
                for path in [_workspace_path(step.get("path"))] if path
            }) if isinstance(old_steps, list) else []
            old_target = verification.get("target")
            target_match = isinstance(old_target, str) and bool(target) and old_target == target
            path_overlap = sorted(current_paths.intersection(old_paths))
            if target_match:
                relevance = "same_test_target"
            elif path_overlap:
                relevance = "shared_file_path"
            else:
                relevance = "weak_similarity_only"
            guidance_fingerprint = str(solution.get("fingerprint", ""))[:12]
            historical_guidance.append({
                "fingerprint": str(solution.get("fingerprint", ""))[:40],
                "feedback_observations": feedback_by_fingerprint.get(guidance_fingerprint, {}),
                "pattern": str(item.get("pattern", ""))[:300],
                "relevance": relevance,
                "matched_paths": path_overlap,
                "historical_target": old_target,
                "historical_changed_paths": old_paths[:10],
                "verification": {
                    "verification_scope": verification.get("verification_scope", "unknown"),
                    "full_suite_verified": bool(verification.get("full_suite_verified", False)),
                    "baseline_status": verification.get("baseline_status", "unknown"),
                    "regression_assessment": verification.get("regression_assessment", "unknown"),
                },
                "candidate_steps": old_steps[:5] if isinstance(old_steps, list) else [],
                "required_recheck": "仅作候选调查线索；重新检查当前文件内容与 SHA-256，确认代码路径和根因一致后再考虑。历史测试结果不代表当前版本通过。",
            })

    steps = []
    if test_file:
        steps.append({"action": "inspect", "path": test_file, "reason": "先读取失败测试及其断言，确认测试实际要求。"})
    for location in source_locations[:5]:
        steps.append({"action": "inspect", "path": location["path"], "line": location["line"],
                      "reason": "核对失败报告指向的工作区源码位置；报告位置是线索，不等于已证实根因。"})
    if not test_file and not source_locations:
        steps.append({"action": "locate", "reason": "报告没有可信的工作区文件位置；先用 search_files/read_file 定位相关实现。"})
    steps.append({"action": "compare_evidence", "reason": "将实际源码、测试断言、错误摘要和历史经验逐项对照；possible_causes 仅作为待验证假设。"})
    steps.append({"action": "confirm_root_cause", "reason": "通过代码路径或精确复现确认根因；证据不足时不得提出确定性修复。"})
    steps.append({"action": "propose_minimal_change", "reason": "仅针对已证实根因提出最小改动；先 inspect_file 获取当前内容和 SHA-256。"})
    steps.append({"action": "verify", "target": target or (test_file or "all"),
                  "reason": "修改须经主人明确授权；写入后先运行精确测试，单次最多 300 秒，timeout 不算通过。"})

    plan = {
        "plan_status": "investigation_required",
        "test_status": status,
        "target": target,
        "error_summary": summary,
        "failed_test_ids": failed_ids,
        "failed_tests": failed_tests,
        "test_identity": test_identity,
        "source_locations": source_locations,
        "source_context": source_context,
        "source_context_note": "只读源码摘录，仅用于定位和核对；不能单独证明根因。",
        "evidence": evidence,
        "possible_causes_are_hypotheses": hypotheses,
        "timeout_seconds": timeout if status == "timeout" else None,
        "last_progress": last_progress[:500] if isinstance(last_progress, str) else None,
        "last_visible_test": last_visible_test[:500] if isinstance(last_visible_test, str) else None,
        "last_visible_test_state": last_visible_test_state[:80] if isinstance(last_visible_test_state, str) else None,
        "duration_seconds": _finite_nonnegative_number(duration_seconds),
        "exit_code": exit_code if isinstance(exit_code, int) and not isinstance(exit_code, bool) else None,
        "runner_next_steps": next_steps,
        "historical_knowledge": history,
        "historical_feedback_summary": feedback_summary,
        "historical_guidance": historical_guidance,
        "steps": steps,
        "write_authorized": False,
        "execution_performed": False,
        "guardrails": [
            "本计划只做诊断和规划，不修改文件、不执行任意命令。",
            "历史修复方案仅是参考；当前源码和当前测试证据优先。",
            "只有主人明确要求修改后，才可 inspect_file、按 SHA-256 写入并备份。",
            "任何单次测试超过 300 秒均标记 timeout，绝不算通过。",
        ],
    }
    return json.dumps(plan, ensure_ascii=False, indent=2)
