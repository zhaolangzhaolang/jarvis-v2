"""One-command test-to-repair-plan workflow; never performs writes."""
from __future__ import annotations

import json

from .repair_planner import build_repair_plan
from .repair_log import read_experience_feedback_stats


def create_repair_plan_from_test_run(tools, target: str = "all") -> str:
    """Run a bounded test target and produce a read-only plan only on failure."""
    raw_report = tools.call("run_tests", target)
    start = raw_report.find("{")
    if start < 0:
        raise ValueError("run_tests 未返回可解析的结构化 JSON 报告")
    try:
        report = json.loads(raw_report[start:])
    except json.JSONDecodeError as exc:
        raise ValueError("run_tests 返回的 JSON 报告无法解析") from exc
    if not isinstance(report, dict):
        raise ValueError("run_tests 报告格式无效")
    if report.get("status") == "passed":
        return json.dumps({
            "workflow_status": "tests_passed",
            "target": target,
            "repair_plan_created": False,
            "message": "目标测试已通过；没有故障需要生成修复计划。",
        }, ensure_ascii=False, indent=2)
    if report.get("status") not in {"failed", "timeout"}:
        raise ValueError("run_tests 报告状态不是 passed、failed 或 timeout")
    query = str(report.get("error_summary") or report.get("last_visible_test") or target)
    history = tools.call("find_repair_patterns", query)
    feedback = read_experience_feedback_stats(100)
    return build_repair_plan(
        json.dumps(report, ensure_ascii=False),
        history if isinstance(history, str) else json.dumps(history, ensure_ascii=False),
        feedback,
    )
