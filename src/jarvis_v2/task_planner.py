"""Model-assisted task planning with validated, persistent, owner-directed output."""
from __future__ import annotations

import json
from typing import Any


def _extract_plan_object(response: str) -> dict:
    if not isinstance(response, str) or not response.strip():
        raise ValueError("模型没有返回任务计划")
    decoder = json.JSONDecoder()
    for index, character in enumerate(response):
        if character != "{":
            continue
        try:
            candidate, _end = decoder.raw_decode(response[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(candidate, dict) and "steps" in candidate:
            return candidate
    raise ValueError("模型任务计划不是有效 JSON；未创建任务")


def create_task_plan(brain: Any, task_store: Any, goal: str) -> dict:
    """Ask the configured model for a structured plan, validate it, then persist it."""
    if not isinstance(goal, str) or not goal.strip():
        raise ValueError("任务目标不能为空")
    if not getattr(brain, "is_configured", False):
        raise RuntimeError("自然语言任务规划需要先配置模型连接；当前未创建任务")
    normalized_goal = " ".join(goal.split()).casefold()
    for existing in task_store.list_tasks(limit=100):
        existing_goal = " ".join(str(existing.get("goal", "")).split()).casefold()
        if existing_goal == normalized_goal and existing.get("status") in {"pending", "in_progress", "blocked"}:
            reused = dict(existing)
            reused["_reused"] = True
            return reused
    prompt = (
        "请把主人的目标拆解为可执行、可验收的任务计划。只返回一个 JSON 对象，不要 Markdown。"
        "格式：{\"priority\":\"urgent|high|normal|low\",\"steps\":["
        "{\"description\":\"步骤说明\",\"depends_on\":[1],\"required_evidence\":[\"document_delivery\"]}]}。"
        "required_evidence 可选，只为确实需要验收的步骤声明 test_report、file_write、webpage_read、file_batch、file_content 或 document_delivery、document_structure；普通分析步骤省略或使用空数组。"
        "步骤编号从 1 开始，depends_on 使用步骤编号；无依赖使用空数组。"
        "依赖关系必须表达真实的数据或前置条件，而不是步骤显示顺序：可以将互不依赖的只读调查安排为并行就绪步骤；汇总、比较或综合步骤应依赖其需要的调查结果。"
        "只声明直接必要的前置步骤，不要把所有步骤机械地串成一条链，也不要遗漏真实依赖。依赖只影响调度，不代表步骤已经执行或验收。"
        "优先安排只读调查、再方案设计、再等待主人批准后实施、最后验证与汇报。"
        "不得把计划步骤描述成已执行，不得要求自动批准、部署或执行外部副作用。"
        "最多 30 步；步骤必须具体、可检查，依赖关系不得循环。"
        f"\n主人目标：{goal.strip()}"
    )
    response = brain.reply([
        {"role": "system", "content": "你是 JARVIS 的任务规划器。输出严格 JSON；不确定时采用 normal 优先级和保守依赖。"},
        {"role": "user", "content": prompt},
    ])
    plan = _extract_plan_object(response)
    priority = plan.get("priority", "normal")
    if priority not in {"urgent", "high", "normal", "low"}:
        raise ValueError("模型返回了无效任务优先级；未创建任务")
    raw_steps = plan.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps or len(raw_steps) > 30:
        raise ValueError("任务计划必须包含 1 到 30 个步骤；未创建任务")
    descriptions = []
    dependencies: dict[int, list[int]] = {}
    evidence_requirements: dict[int, list[str]] = {}
    allowed_evidence = {"test_report", "file_write", "webpage_read", "file_batch", "file_content", "document_delivery", "document_structure"}
    for index, item in enumerate(raw_steps, 1):
        if not isinstance(item, dict):
            raise ValueError(f"第 {index} 步格式无效；未创建任务")
        description = item.get("description")
        if not isinstance(description, str) or not description.strip():
            raise ValueError(f"第 {index} 步缺少有效说明；未创建任务")
        descriptions.append(description.strip())
        required = item.get("depends_on", [])
        if not isinstance(required, list) or any(
            isinstance(value, bool) or not isinstance(value, int) for value in required
        ):
            raise ValueError(f"第 {index} 步依赖格式无效；未创建任务")
        if required:
            dependencies[index] = required
        step_evidence = item.get("required_evidence", [])
        if (
            not isinstance(step_evidence, list)
            or any(not isinstance(value, str) or value not in allowed_evidence for value in step_evidence)
            or len(set(step_evidence)) != len(step_evidence)
        ):
            raise ValueError(f"第 {index} 步必需证据格式无效；未创建任务")
        if step_evidence:
            evidence_requirements[index] = step_evidence
    kwargs = {"priority": priority, "step_dependencies": dependencies}
    if evidence_requirements:
        kwargs["step_evidence_requirements"] = evidence_requirements
    return task_store.create(goal.strip(), descriptions, **kwargs)
