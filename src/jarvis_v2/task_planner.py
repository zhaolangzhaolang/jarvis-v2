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


def create_task_plan(
    brain: Any, task_store: Any, goal: str, project_context: str = ""
) -> dict:
    """Plan against optional live project evidence, validate, then persist."""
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
        "{\"description\":\"步骤说明\",\"depends_on\":[1]}]}。"
        "步骤编号从 1 开始，depends_on 使用步骤编号；无依赖使用空数组。"
        "优先安排只读调查、再方案设计、再等待主人批准后实施、最后验证与汇报。"
        "不得把计划步骤描述成已执行，不得要求自动批准、部署或执行外部副作用。"
        "最多 30 步；步骤必须具体、可检查，依赖关系不得循环。"
        "若提供项目分析，必须据此引用真实模块/测试路径；不得臆造文件、类或工具。"
        "涉及代码开发时，步骤应覆盖只读检查、明确多文件变更方案、主人审批、精确测试与结果复核。"
        f"\n主人目标：{goal.strip()}"
        + (f"\n\n当前项目静态分析（只读结构证据，不代表测试已通过）：\n{project_context[:12000]}" if isinstance(project_context, str) and project_context.strip() else "")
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
    return task_store.create(
        goal.strip(), descriptions, priority=priority,
        step_dependencies=dependencies,
    )
