"""Windows-friendly desktop chat shell for JARVIS V2.

Tkinter is imported only when the desktop application is launched so the
core package remains usable on headless systems.
"""
from __future__ import annotations

import queue
import threading
from pathlib import Path
from typing import Any

from . import __version__
from .app import (
    ask_jarvis, build_task_step_prompt, format_knowledge_advisory,
    format_tool_call_assessment, prepare_task_step,
)
from .agent import AgentOrchestrator
from .brain import Brain
from .capability_planner import CapabilityPlanner
from .capability_growth import CapabilityGrowthEngine
from .capability_registry import CapabilityRegistry
from .dynamic_planner import DynamicExecutionPlanner
from .task_replanner import BrainTaskReplanner
from .evolution import Evolution
from .experience_store import ExperienceStore
from .knowledge_reasoner import KnowledgeReasoner
from .memory import Memory
from .tasks import TaskStore
from .task_planner import create_task_plan
from .tools import ToolRegistry
from .browser_panel import BrowserPanel
from .document_delivery_panel import DocumentDeliveryPanel
from .local_model_panel import open_local_model_panel
from .execution_verifier import verify_execution_evidence
from .repair_execution import (
    list_pending_repair_approvals, reject_pending_repair_approval,
)
from .repair_log import find_repair_patterns, read_repair_history
import json



def format_unfinished_attempts_review(attempts: list[dict]) -> str:
    """Format persisted running attempts for explicit owner review."""
    if not attempts:
        return "没有未结束的执行尝试。"
    lines = [
        "UNFINISHED EXECUTION ATTEMPTS / OWNER REVIEW",
        "这些记录只表示持久化状态仍为 running，不证明原执行进程已经退出。",
        "必须先确认原执行进程已停止，才能将记录标记为 interrupted。",
        "",
    ]
    for item in attempts[:50]:
        lines.extend([
            f"TASK {item.get('task_id', 'unknown')} / STEP {item.get('step_index', '?')}",
            f"GOAL {str(item.get('goal', ''))[:180]}",
            f"STEP {str(item.get('step_description', ''))[:180]}",
            f"ATTEMPT {item.get('id', 'unknown')} / STARTED {item.get('started_at', 'unknown')}",
            f"INPUT {str(item.get('input_summary', ''))[:300]}",
            "",
        ])
    return "\n".join(lines)[:12000]



def format_startup_recovery_summary(attempts: list[dict]) -> str:
    """Summarize persisted running attempts without implying their processes are alive."""
    if not attempts:
        return "没有遗留的未结束执行记录。"
    lines = [
        f"检测到 {len(attempts)} 条未结束执行记录。",
        "这些记录仅表示持久化状态仍为 running；不能据此判断原进程是否仍在运行。",
        "请先核实原执行进程和外部副作用，再决定是否标记 interrupted。",
        "",
    ]
    for item in attempts[:20]:
        lines.append(
            f"• {str(item.get('goal', '未命名任务'))[:100]} "
            f"/ STEP {item.get('step_index', '?')} "
            f"/ {str(item.get('started_at', 'unknown'))[:32]}"
        )
    if len(attempts) > 20:
        lines.append(f"其余 {len(attempts) - 20} 条请在恢复中心查看。")
    return "\n".join(lines)

def execute_desktop_task_step(
    brain: Any, memory: Any, tools: Any, capabilities: Any,
    evolution: Any, task_id: str, step_index: int | None = None,
) -> str:
    """Execute at most one owner-selected task step using the CLI agent path."""
    prepared = prepare_task_step(tools.task_store, task_id, step_index)
    status = prepared.get("status")
    step = prepared.get("step")
    if status == "completed":
        return f"任务 {task_id} 已全部完成。"
    if status == "step_completed":
        return f"所选任务步骤 {step.get('index')} 已完成，无需重复执行。"
    if status == "blocked":
        return (
            f"任务当前被阻塞，不能越过第 {step.get('index')} 步："
            f"{step.get('description', '')}"
        )
    if status == "needs_review":
        attempts = step.get("execution_attempts", []) if isinstance(step, dict) else []
        latest = attempts[-1] if attempts else {}
        if latest.get("status") == "interrupted" and not isinstance(latest.get("retry_authorization"), dict):
            return (
                "检测到上次执行异常中断。请先核对文件、网页、网络请求等外部状态，"
                "再由主人通过任务中心的“审阅并授权重试”记录核对结论。当前不会自动重试。"
            )
        return (
            "上次执行尚未得到主人核验，已停止自动重试，避免重复产生副作用。"
            "请先检查任务详情和外部状态；确认允许重试后再显式处理。"
        )
    if status != "ready" or not isinstance(step, dict):
        return f"任务当前不能执行：{status or 'unknown'}。"

    experience_store = ExperienceStore()
    knowledge_reasoner = KnowledgeReasoner(
        memory, experience_store, pattern_search=find_repair_patterns,
    )
    agent = AgentOrchestrator(
        tools.task_store,
        planner=CapabilityPlanner(tools),
        dynamic_planner=DynamicExecutionPlanner(),
        task_replanner=BrainTaskReplanner(brain, tools.task_store),
        growth_engine=CapabilityGrowthEngine(
            evolution, capability_registry=capabilities,
        ),
        experience_store=experience_store,
        knowledge_reasoner=knowledge_reasoner,
    )
    owner_review_artifacts: list[dict] = []
    outcome = agent.run_one_step(
        task_id,
        prepare_step=lambda store, current_task_id: prepare_task_step(
            store, current_task_id, step["index"],
        ),
        build_prompt=lambda current_task, current_step: build_task_step_prompt(
            current_task, current_step, memory,
        ),
        execute=lambda prompt, events, plan: ask_jarvis(
            brain, memory, tools, prompt, raise_model_errors=True,
            tool_events=events,
            tool_names=CapabilityPlanner.selected_tool_names(plan, step) if plan else None,
            owner_review_artifacts=owner_review_artifacts,
            repair_task_context={"task_id": task_id, "step_index": step["index"]},
        ),
        verify_evidence=verify_execution_evidence,
    )
    if outcome.get("status") != "reported":
        return f"本步骤未启动：{outcome.get('status', 'unknown')}。请先检查任务状态。"

    attempt = outcome["attempt"]
    verification = outcome["verification"]
    review = outcome["execution_review"]
    lines = [
        str(outcome.get("result") or "JARVIS 未返回文本结果。"),
        format_tool_call_assessment(attempt),
        f"执行证据核验：{verification.get('status', 'unknown')}。",
    ]
    lines.extend(f"核验提示：{issue}" for issue in verification.get("issues", []))
    lines.extend([
        f"动态决策：{review.get('decision', 'unknown')}。",
        f"建议下一动作：{review.get('recommended_action', 'unknown')}。",
        f"判断依据：{review.get('reason', '')}",
    ])
    lines.extend(format_knowledge_advisory(review.get("knowledge_advisory")))
    replan = outcome.get("replanning_proposal")
    if replan:
        lines.append(
            f"大脑已生成动态计划提案 {replan.get('proposal_id', 'unknown')} "
            f"[{replan.get('status', 'unknown')}]，决策：{replan.get('decision', 'unknown')}。"
        )
        lines.append(f"调整理由：{replan.get('rationale', '')}")
        for proposed_step in replan.get("proposed_steps", []):
            lines.append(
                f"建议追加第 {proposed_step.get('index', '?')} 步："
                f"{proposed_step.get('description', '')} "
                f"（依赖：{proposed_step.get('depends_on', [])}）"
            )
        lines.append(
            f"该提案已持久化；批准前不会改变当前计划。"
            f"CLI 可使用 /task-proposals {task_id} 查看，"
            f"并通过 /task-proposal-approve {task_id} "
            f"{replan.get('proposal_id', '提案ID')} | <审阅说明> 批准追加。"
        )
    elif outcome.get("replanning_error"):
        lines.append(
            f"动态重规划暂不可用，本次执行结果已保留：{outcome['replanning_error']}"
        )
    if outcome.get("growth_proposal"):
        proposal = outcome["growth_proposal"]
        lines.append(
            f"已生成能力成长提案：{proposal.get('path', 'unknown')}；"
            "提案仅供主人审阅，不会自动安装能力或连接外部服务。"
        )
    development_task = outcome.get("growth_development_task")
    if isinstance(development_task, dict):
        if development_task.get("status") == "task_created":
            lines.append(
                f"已自动形成能力开发任务 {development_task.get('task_id')} "
                f"（{development_task.get('step_count', 0)} 步，等待主人审批；尚未执行）。"
            )
        elif development_task.get("status") == "task_reused":
            lines.append(
                f"已复用现有能力开发任务 {development_task.get('task_id')}；不会重复创建。"
            )
    if outcome.get("growth_development_task_error"):
        lines.append(
            "能力开发任务自动形成失败；成长提案仍已保留："
            + str(outcome["growth_development_task_error"])[:240]
        )
    if outcome.get("experience_id"):
        lines.append(
            f"已保存执行经验 {outcome['experience_id']}（unverified，"
            "需主人确认任务步骤后才可升级）。"
        )
    for artifact in owner_review_artifacts:
        lines.extend([
            "待主人审阅的代码变更预览（尚未写入）：",
            json.dumps(artifact, ensure_ascii=False, indent=2)[:16000],
        ])
    lines.append(
        "本次仅执行一个步骤；步骤仍需主人检查真实结果并明确确认，"
        "不会自动进入下一步或宣告任务完成。"
    )
    return "\n\n".join(lines)[:30000]


def task_plan_proposal_snapshot(task: dict, proposal: dict) -> str:
    """Render a persisted plan proposal for owner review without implying approval."""
    lines = [
        "BRAIN PLAN PROPOSAL / OWNER REVIEW",
        f"TASK  {task.get('goal', '未命名任务')}",
        f"TASK ID  {task.get('id', 'unknown')}",
        f"PROPOSAL  {proposal.get('proposal_id', 'unknown')} / {proposal.get('status', 'unknown')}",
        f"DECISION  {proposal.get('decision', 'unknown')}",
        f"CREATED  {proposal.get('created_at', '时间未记录')}",
        "",
        "RATIONALE",
        str(proposal.get("rationale", ""))[:2000],
        "",
        "PROPOSED APPEND-ONLY STEPS",
    ]
    steps = proposal.get("proposed_steps", [])
    evidence_steps = proposal.get("evidence_steps", [])
    if not isinstance(steps, list) or not steps:
        lines.append("没有计划调整步骤。")
    for step in steps[:10]:
        if not isinstance(step, dict):
            continue
        lines.append(
            f"[{step.get('index', '?')}] {str(step.get('description', ''))[:500]} "
            f"/ DEPENDS ON {step.get('depends_on', [])} "
            f"/ EVIDENCE {step.get('required_evidence', [])}"
        )
    if isinstance(evidence_steps, list) and evidence_steps:
        lines.extend(["", "PROPOSED READ-ONLY EVIDENCE-GATHERING STEPS"])
        for step in evidence_steps[:10]:
            if not isinstance(step, dict):
                continue
            lines.append(
                f"[{step.get('index', '?')}] {str(step.get('description', ''))[:500]} "
                f"/ DEPENDS ON {step.get('depends_on', [])} "
                f"/ EVIDENCE {step.get('required_evidence', [])}"
            )
        lines.append("这些步骤只有经主人批准后才会追加；批准不会启动执行。")
    questions = proposal.get("questions", [])
    if isinstance(questions, list) and questions:
        lines.extend(["", "OPEN QUESTIONS"])
        lines.extend(f"- {str(question)[:300]}" for question in questions[:5])
    owner_response = proposal.get("owner_response")
    if isinstance(owner_response, dict):
        lines.extend([
            "", "OWNER RESPONSE / SAVED",
            f"Q: {str(owner_response.get('question', ''))[:300]}",
            f"A: {str(owner_response.get('response', ''))[:1000]}",
            "该回答已保存，将提供给 Brain 后续动态判断；不会自动修改计划或执行步骤。",
        ])
    if proposal.get("status") == "advisory":
        lines.extend([
            "",
            "BRAIN ADVISORY / INFORMATION ONLY",
            "该判断是 Brain 根据本次执行结果给出的建议，不是主人批准、任务完成证明或执行授权。",
            "如 decision 为 complete，仍须检查任务证据并由主人确认；如为 ask_owner，请查看开放问题。",
        ])
    lines.extend([
        "",
        "BOUNDARY",
        "批准只会追加步骤，不会改写既有步骤，也不会自动执行新增步骤。",
        "不批准或关闭窗口不会改变当前任务计划。",
    ])
    return "\n".join(lines)


def brain_plan_proposal_owner_items(tasks: list[dict]) -> list[dict]:
    """Collect actionable Brain revisions and non-actionable Brain advice for owner visibility."""
    items = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        for proposal in task.get("plan_proposals", []):
            if not isinstance(proposal, dict):
                continue
            decision = proposal.get("decision")
            status = proposal.get("status")
            if (status == "pending_review" and decision in {"revise_plan", "gather_evidence"}) or (
                status == "advisory" and decision in {"continue", "gather_evidence", "ask_owner", "complete"}
            ) or (status == "owner_responded" and decision == "ask_owner"):
                items.append({"task": task, "proposal": proposal})
    return items


def respond_desktop_task_plan_question(
    task_store: Any, task_id: str, proposal_id: str, response: str,
) -> dict:
    """Save an explicit owner answer to a Brain ask_owner proposal."""
    task = task_store.get(task_id)
    proposal = next(
        (item for item in task.get("plan_proposals", [])
         if item.get("proposal_id") == proposal_id),
        None,
    )
    if proposal is None:
        raise ValueError("没有找到该计划提案")
    if isinstance(proposal.get("owner_response"), dict):
        raise ValueError("该问题已经回答；请等待 Brain 根据答案重新判断")
    if proposal.get("decision") != "ask_owner" or proposal.get("status") != "advisory":
        raise ValueError("该提案当前不接受主人问题回答")
    if not isinstance(proposal.get("questions"), list) or len(proposal["questions"]) != 1:
        raise ValueError("该提案没有一个可回答的明确问题")
    return task_store.respond_to_plan_proposal_question(task_id, proposal_id, response)


def approve_desktop_task_plan_proposal(
    task_store: Any, task_id: str, proposal_id: str, review_note: str,
) -> dict:
    """Apply a selected pending proposal only through TaskStore's owner approval API."""
    task = task_store.get(task_id)
    proposal = next(
        (item for item in task.get("plan_proposals", [])
         if item.get("proposal_id") == proposal_id),
        None,
    )
    if proposal is None:
        raise ValueError("没有找到该计划调整提案")
    if proposal.get("status") != "pending_review" or proposal.get("decision") not in {"revise_plan", "gather_evidence"}:
        raise ValueError("该提案不是可批准的待审阅计划或证据收集步骤")
    return task_store.approve_plan_proposal(task_id, proposal_id, review_note)


def prepare_desktop_step_confirmation(
    task_store: Any, task_id: str, step_index: int,
) -> dict:
    """Return persisted evidence and whether explicit owner confirmation is allowed."""
    task = task_store.get(task_id)
    step = next(
        (item for item in task.get("steps", []) if item.get("index") == step_index),
        None,
    )
    if step is None:
        raise ValueError("任务中不存在所选步骤")
    issues = []
    if step.get("status") == "completed":
        issues.append("该步骤已经由主人确认完成，不能重复确认。")
    attempts = step.get("execution_attempts", [])
    latest = attempts[-1] if attempts else None
    if not isinstance(latest, dict) or latest.get("status") != "reported":
        issues.append("最近一次执行尝试不是正常报告；必须先完成执行并检查结果。")
    try:
        verification = verify_execution_evidence(step)
    except (TypeError, ValueError) as exc:
        verification = {
            "status": "needs_review", "ready_for_owner_review": False,
            "issues": [f"执行证据无法核验：{exc}"], "verified_checks": [],
        }
    if not verification.get("ready_for_owner_review"):
        issues.extend(verification.get("issues", []) or ["执行证据尚未达到主人确认门槛。"])
    repairs = step.get("owner_approved_repairs", [])
    for repair in repairs if isinstance(repairs, list) else []:
        if not isinstance(repair, dict):
            issues.append("存在无法识别的修复结果记录，不能确认步骤。")
        elif repair.get("status") != "applied" or repair.get("verification_status") != "verified":
            issues.append(
                f"修复 {repair.get('approval_id', 'unknown')} 尚未完成写入与验证审阅。"
            )
    return {
        "task": task, "step": step, "latest_attempt": latest,
        "verification": verification, "ready": not issues,
        "issues": list(dict.fromkeys(issues)),
    }


def confirm_desktop_task_step(
    task_store: Any, experience_store: Any, task_id: str,
    step_index: int, evidence: str,
) -> dict:
    """Persist owner confirmation only after independent evidence review."""
    if not isinstance(evidence, str) or not evidence.strip():
        raise ValueError("完成确认必须提供非空的主人核验证据")
    review = prepare_desktop_step_confirmation(task_store, task_id, step_index)
    if not review["ready"]:
        raise ValueError("当前步骤不能确认完成：" + "；".join(review["issues"][:8]))
    task = task_store.confirm_step(task_id, step_index, evidence.strip())
    verified_count = 0
    experience_warning = None
    latest = review.get("latest_attempt")
    if latest and latest.get("id"):
        try:
            verified_count = experience_store.confirm_attempt(latest["id"])
        except (OSError, ValueError) as exc:
            experience_warning = f"步骤确认已保存，但经验升级失败：{exc}"
    return {
        "task": task, "verified_experiences": verified_count,
        "experience_warning": experience_warning,
        "next_step": task_store.resume(task_id).get("next_step"),
    }


def startup_message(brain: Any, memory: Any) -> str:
    """Return concise, actionable runtime information for the desktop header."""
    lines = [
        f"JARVIS V2 v{__version__}",
        f"运行模式：{brain.status()}",
        f"长期记忆：{memory.path}",
    ]
    if not brain.is_configured:
        lines.extend([
            "",
            "当前处于本地演示模式。配置兼容 Chat Completions 服务后即可启用真实对话。",
            "PowerShell 示例：",
            '$env:JARVIS_MODEL_BASE_URL="https://your-provider.example/v1"',
            '$env:JARVIS_MODEL_NAME="your-model"',
            '$env:JARVIS_MODEL_API_KEY="your-key"',
            "配置只从环境变量读取；JARVIS 不会自动选择供应商或发起模型请求。",
        ])
    return "\n".join(lines)


def create_runtime():
    """Create the same persistent brain, memory and local tool registry as CLI."""
    brain = Brain()
    memory = Memory()
    task_store = TaskStore()
    tools = ToolRegistry(memory=memory, task_store=task_store)
    return brain, memory, tools


def dashboard_snapshot(
    task_store: Any, capabilities: Any, memory: Any, brain: Any | None = None
) -> dict[str, str]:
    """Build a read-only operational dashboard from persistent local stores."""
    try:
        all_tasks = task_store.list_tasks(limit=100)
        if all_tasks:
            task_lines = []
            for task in all_tasks[:5]:
                steps = task.get("steps", [])
                completed = sum(step.get("status") == "completed" for step in steps)
                task_lines.append(
                    f"{task.get('status', 'unknown').upper()}  {task.get('goal', '未命名任务')[:54]}\n"
                    f"      STEPS {completed}/{len(steps)}"
                )
                next_step = next((step for step in steps if step.get("status") != "completed"), None)
                if next_step:
                    task_lines.append(f"      NEXT: {str(next_step.get('description', '待确定'))[:64]}")
                    latest_result = next_step.get("last_result")
                    if latest_result:
                        task_lines.append(f"      REPORT: {str(latest_result).splitlines()[0][:64]}")
                blocked = next((step for step in steps if step.get("status") == "blocked"), None)
                if blocked:
                    task_lines.append(f"      BLOCKED: {str(blocked.get('block_reason') or '等待处理')[:64]}")
            task_text = "\n".join(task_lines)
        else:
            task_text = "暂无持久化任务"

        task_counts = {
            status: sum(task.get("status") == status for task in all_tasks)
            for status in ("pending", "in_progress", "blocked", "completed")
        }
        step_count = sum(len(task.get("steps", [])) for task in all_tasks)
        running_attempts = sum(
            attempt.get("status") == "running"
            for task in all_tasks for step in task.get("steps", [])
            for attempt in step.get("execution_attempts", [])[-20:]
        )
        owner_review_steps = sum(
            bool(step.get("execution_attempts"))
            and step.get("execution_attempts", [])[-1].get("status") == "reported"
            and step.get("status") != "completed"
            for task in all_tasks for step in task.get("steps", [])
        )
        operations_text = (
            f"TASKS {len(all_tasks)}  /  STEPS {step_count}\n"
            f"PENDING {task_counts['pending']}  ACTIVE {task_counts['in_progress']}  "
            f"BLOCKED {task_counts['blocked']}  DONE {task_counts['completed']}\n"
            f"RUNNING ATTEMPTS {running_attempts}  /  OWNER REVIEW {owner_review_steps}"
        )
        try:
            latest_events = task_activity_feed(all_tasks, limit=1)
            if latest_events:
                latest = latest_events[0]
                activity_text = (
                    f"RECENT ACTIVITY  {latest.get('event_type', 'event').upper()}\n"
                    f"{str(latest.get('task_goal', '未命名任务'))[:58]}\n"
                    f"{str(latest.get('timestamp', '时间未记录'))}"
                )
            else:
                activity_text = "RECENT ACTIVITY  暂无持久化事件"
        except Exception as exc:
            activity_text = f"活动数据暂不可读：{type(exc).__name__}"
    except Exception as exc:
        task_text = f"任务数据暂不可读：{type(exc).__name__}"
        operations_text = "OPERATIONAL COUNTS  UNAVAILABLE"
        activity_text = "RECENT ACTIVITY  UNAVAILABLE"

    try:
        items = capabilities.list_capabilities(limit=5)
        all_items = capabilities.list_capabilities(limit=200)
        counts = {
            status: sum(item.get("status") == status for item in all_items)
            for status in ("available", "planned", "degraded", "retired")
        }
        cap_lines = [
            f"REGISTERED {len(all_items)}   AVAILABLE {counts['available']}",
            f"PLANNED {counts['planned']}   DEGRADED {counts['degraded']}",
        ]
        for item in items:
            cap_lines.append(
                f"{item.get('status', 'unknown').upper()}  "
                f"{item.get('name') or item.get('capability_id', '未命名能力')} "
                f"[{item.get('verification_status', 'not_verified')}]"
            )
            verification = item.get("verification")
            if isinstance(verification, dict):
                target = str(verification.get("target") or "验收目标未记录")[:72]
                status = str(verification.get("status") or "unknown")[:24]
                cap_lines.append(f"      LAST CHECK: {status} / {target}")
                follow_up = verification.get("follow_up")
                if isinstance(follow_up, dict):
                    action = str(follow_up.get("next_action") or "")[:100]
                    investigation_id = follow_up.get("investigation_task_id")
                    if investigation_id:
                        cap_lines.append(f"      INVESTIGATION TASK: {str(investigation_id)[:80]}")
                    if action:
                        cap_lines.append(f"      NEXT ACTION: {action}")
            elif item.get("status") == "available" and item.get("verification_status") != "passed":
                cap_lines.append("      WARNING: 当前能力没有通过的版本验收记录")
        capability_text = "\n".join(cap_lines)
    except Exception as exc:
        capability_text = f"能力数据暂不可读：{type(exc).__name__}"

    try:
        stats = memory.fact_stats()
        memory_text = (
            f"LONG-TERM FACTS  {stats.get('total', 0)}\n"
            f"HISTORY VERSIONS  {stats.get('history_total', 0)}"
        )
    except Exception as exc:
        memory_text = f"记忆统计暂不可读：{type(exc).__name__}"

    try:
        memory_pending = len(memory.pending_fact_approvals())
    except Exception:
        memory_pending = 0
    try:
        repair_pending = len(list_pending_repair_approvals())
    except Exception:
        repair_pending = 0
    brain_items = brain_plan_proposal_owner_items(all_tasks)
    brain_plan_pending = sum(
        1 for item in brain_items
        if item["proposal"].get("status") == "pending_review"
    )
    brain_advisories = sum(
        1 for item in brain_items
        if item["proposal"].get("status") == "advisory"
    )
    owner_queue_text = (
        f"OWNER REVIEW QUEUE  {memory_pending + repair_pending + brain_plan_pending}\n"
        f"MEMORY {memory_pending}   REPAIR {repair_pending}   "
        f"BRAIN PLAN {brain_plan_pending}   BRAIN ADVISORY {brain_advisories}"
    )
    if brain is None:
        model_text = "MODEL  STATUS NOT PROVIDED"
    else:
        try:
            model_text = (
                f"MODEL  {'CONFIGURED' if brain.is_configured else 'NOT CONFIGURED'}\n"
                f"MODE  {brain.status()}  /  CONFIGURATION ONLY"
            )
        except Exception as exc:
            model_text = f"MODEL STATUS UNAVAILABLE  {type(exc).__name__}"
    return {
        "tasks": task_text, "capabilities": capability_text,
        "memory": memory_text, "owner_queue": owner_queue_text,
        "operations": operations_text, "activity": activity_text,
        "model": model_text,
        "tool_activity": dashboard_tool_activity_snapshot(all_tasks if "all_tasks" in locals() else []),
        "growth": capability_growth_snapshot(
            all_items if "all_items" in locals() else [],
            all_tasks if "all_tasks" in locals() else [],
        ),
    }



def dashboard_tool_activity_snapshot(tasks: list[dict]) -> str:
    """Summarize persisted tool calls; their time is anchored to the parent attempt."""
    events = []
    for task in tasks:
        for step in task.get("steps", []):
            for attempt in step.get("execution_attempts", [])[-20:]:
                tool_events = attempt.get("tool_events", [])
                ended_at = attempt.get("ended_at") or "时间未记录"
                for event in tool_events if isinstance(tool_events, list) else []:
                    if isinstance(event, dict):
                        events.append({
                            "tool": str(event.get("tool_name") or "unknown"),
                            "status": str(event.get("status") or "unknown"),
                            "at": ended_at,
                            "task": str(task.get("goal") or "未命名任务"),
                        })
    if not events:
        return "TOOL ACTIVITY  暂无持久化工具调用"
    counts = {}
    for event in events:
        key = (event["tool"], event["status"])
        counts[key] = counts.get(key, 0) + 1
    summary = "  ".join(
        f"{name} {status.upper()} x{count}"
        for (name, status), count in sorted(counts.items())
    )
    # Attempt end times are the only persisted time anchor for tool events.
    # Sort newest first so task-list traversal order cannot mislabel old calls as recent.
    events.sort(key=lambda event: (bool(event["at"] and event["at"] != "时间未记录"), event["at"]), reverse=True)
    latest = events[:3]
    lines = [f"TOOL CALLS  {len(events)}  /  {summary[:180]}"]
    for event in latest:
        lines.append(
            f"{event['tool']} / {event['status']}  ·  {event['at']}  ·  {event['task'][:36]}"
        )
    lines.append("工具时间锚定所属执行尝试结束时间；未记录独立调用时间。")
    return "\n".join(lines)


def capability_growth_snapshot(items: list[dict], tasks: list[dict] | None = None) -> str:
    """Show persisted proposals, development tasks, verification and owner activation."""
    if not items:
        return "CAPABILITY GROWTH  暂无能力成长记录"
    tasks = tasks if isinstance(tasks, list) else []
    task_by_id = {
        task.get("id"): task for task in tasks
        if isinstance(task, dict) and isinstance(task.get("id"), str)
    }
    reports = []
    for item in items:
        history = item.get("verification_history", [])
        for report in history[-20:] if isinstance(history, list) else []:
            if isinstance(report, dict):
                reports.append((
                    str(report.get("verified_at") or ""),
                    str(item.get("name") or item.get("capability_id") or "unknown"),
                    str(report.get("status") or "unknown"),
                    str(report.get("version") or "unknown"),
                    str(report.get("task_id") or ""),
                    report.get("step_index"),
                ))
    reports.sort(key=lambda entry: entry[0])
    lines = [
        f"CAPABILITY LIFECYCLE  {len(items)} REGISTERED",
        f"OWNER-ACTIVATED  {sum(item.get('status') == 'available' and bool(item.get('owner_approved_at')) for item in items)}",
        f"VERIFICATION RECORDS  {len(reports)}",
    ]
    for item in items[:5]:
        name = str(item.get("name") or item.get("capability_id") or "unknown")
        proposal_id = item.get("proposal_id")
        if isinstance(proposal_id, str) and proposal_id:
            lines.append(f"PROPOSAL  {name}  /  {proposal_id}")
        proposal_history = item.get("proposal_history", [])
        if isinstance(proposal_history, list) and len(proposal_history) > 1:
            lines.append(f"PROPOSAL HISTORY  {name}  /  {' -> '.join(str(value) for value in proposal_history[-5:])}")
        task_ids = []
        current_task = item.get("development_task_id")
        if isinstance(current_task, str) and current_task:
            task_ids.append(current_task)
        task_history = item.get("development_task_history", [])
        if isinstance(task_history, list):
            task_ids.extend(value for value in task_history if isinstance(value, str) and value)
        for task_id in list(dict.fromkeys(task_ids))[-5:]:
            task = task_by_id.get(task_id)
            if task is None:
                lines.append(f"DEVELOPMENT TASK  {name}  /  {task_id}  /  not in recent task window")
                continue
            steps = task.get("steps", [])
            completed = sum(isinstance(step, dict) and step.get("status") == "completed" for step in steps)
            lines.append(
                f"DEVELOPMENT TASK  {name}  /  {task_id}  /  "
                f"{task.get('status', 'unknown')}  /  STEPS {completed}/{len(steps)}"
            )
        if item.get("owner_approved_at"):
            lines.append(f"OWNER APPROVED  {name}  ·  {item['owner_approved_at']}")
    for at, name, status, version, task_id, step_index in reports[-5:][::-1]:
        link = f"  /  TASK {task_id} STEP {step_index}" if task_id and step_index is not None else ""
        lines.append(f"VERIFY {status.upper()}  {name} v{version}{link}  ·  {at or '时间未记录'}")
    if not reports and not any(item.get("owner_approved_at") for item in items):
        if not any(item.get("proposal_id") or item.get("development_task_id") for item in items):
            lines.append("尚无已记录的验收或主人激活事件；也暂无提案或开发任务。")
    return "\n".join(lines)


def load_capability_proposal(item: dict, proposal_root: str | Path) -> tuple[str, str]:
    """Load a linked proposal only from the configured proposal directory."""
    proposal_id = item.get("proposal_id")
    if not isinstance(proposal_id, str) or not proposal_id.strip():
        raise ValueError("当前能力没有关联提案")
    proposal_id = proposal_id.strip()
    if (len(proposal_id) > 240 or proposal_id in {".", ".."}
            or "/" in proposal_id or "\\" in proposal_id):
        raise ValueError("提案标识无效；拒绝访问路径")
    root = Path(proposal_root).expanduser()
    path = root / f"{proposal_id}.md"
    try:
        if path.resolve().parent != root.resolve() or not path.is_file():
            raise ValueError(f"关联提案文件不存在：{proposal_id}")
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError, RuntimeError) as exc:
        raise ValueError(f"关联提案暂不可读：{proposal_id}") from exc
    return proposal_id, content[:12000]


def capability_proposal_snapshot(item: dict, proposal_root: str | Path) -> str:
    """Render a linked proposal without modifying it."""
    try:
        proposal_id, content = load_capability_proposal(item, proposal_root)
    except ValueError as exc:
        return str(exc)
    return (
        f"JARVIS / CAPABILITY PROPOSAL\nPROPOSAL ID  {proposal_id}"
        f"\nMODE  READ-ONLY / OWNER REVIEW\n\n{content}"
    )


def create_capability_development_task(
    capability_registry: Any, task_store: Any, item: dict,
    proposal_root: str | Path,
) -> dict:
    """Create an owner-reviewable task from a proposal; never execute or activate it."""
    capability_id = item.get("capability_id")
    name = item.get("name") or capability_id
    if not isinstance(capability_id, str) or not capability_id.strip():
        raise ValueError("能力标识无效")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("能力名称无效")
    proposal_id, proposal_content = load_capability_proposal(item, proposal_root)
    linked_task_id = item.get("development_task_id")
    if isinstance(linked_task_id, str) and linked_task_id.strip():
        try:
            existing = task_store.get(linked_task_id)
        except (ValueError, KeyError):
            existing = None
        if existing is not None and existing.get("status") in {"pending", "in_progress", "blocked"}:
            reused = dict(existing)
            reused["_reused"] = True
            return reused
    goal = f"能力开发审阅：{name.strip()}（{capability_id.strip()}）"
    steps = [
        "只读检查 JARVIS 当前架构、相关模块和现有能力，确认提案缺口仍然存在。",
        "分析关联提案，明确实现范围、输入输出、依赖和失败处理。",
        "形成最小实施方案与可检查的验收标准，优先考虑 Windows 使用。",
        "将实施方案提交主人审阅；在获得明确批准前不得修改产品代码或执行外部操作。",
        "仅在主人批准后实施，并补充针对性测试与 Windows 验证。",
        "核验实现和验收证据，汇报结果；能力激活仍须单独经过主人批准。",
    ]
    task = task_store.create(
        goal, steps,
        context={
            "kind": "capability_development",
            "capability_id": capability_id.strip(),
            "proposal_id": proposal_id,
            "proposal_content": proposal_content[:10000],
            "capability_verification_step_index": 6,
        },
    )
    linked = capability_registry.link_development_task(capability_id, task["id"])
    task["_capability_linked"] = linked.get("development_task_id") == task["id"]
    return task


def filter_capability_items(items: list[dict], status: str = "all", query: str = "") -> list[dict]:
    """Filter persisted capability records for the Windows growth center."""
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise ValueError("能力清单必须是字典列表")
    if not isinstance(status, str) or not isinstance(query, str):
        raise ValueError("能力筛选条件必须是文本")
    normalized_status = status.strip().casefold() or "all"
    if normalized_status not in {"all", "planned", "available", "degraded", "retired"}:
        raise ValueError("无效能力状态")
    needle = query.strip().casefold()
    fields = ("capability_id", "name", "description", "status", "version",
              "proposal_id", "development_task_id")
    return [
        item for item in items
        if (normalized_status == "all" or str(item.get("status", "unknown")).casefold() == normalized_status)
        and (not needle or any(needle in str(item.get(field) or "").casefold() for field in fields))
    ]


def task_detail_snapshot(task: dict) -> str:
    lines = [f"TASK  {task.get('goal', '未命名任务')}", f"ID  {task.get('id', 'unknown')}",
             f"STATUS  {task.get('status', 'unknown')}", ""]
    for step in task.get("steps", [])[:50]:
        lines.append(f"[{step.get('index', '?')}] {step.get('status', '?')}  {step.get('description', '')}")
        for key, label in (("block_reason", "BLOCKED"), ("last_result", "REPORT"),
                           ("completion_evidence", "OWNER CONFIRMATION")):
            if step.get(key):
                lines.append(f"  {label}: {str(step[key])[:1000]}")
        for attempt in step.get("execution_attempts", [])[-5:]:
            lines.append(f"  ATTEMPT {attempt.get('id', '?')} / {attempt.get('status', '?')}")
            if attempt.get("input_summary"):
                lines.append(f"    INPUT: {str(attempt['input_summary'])[:500]}")
            if attempt.get("summary"):
                lines.append(f"    OUTPUT: {str(attempt['summary'])[:500]}")
            for event in attempt.get("tool_events", [])[:20]:
                lines.append(f"    TOOL {event.get('tool_name', '?')} / {event.get('status', '?')}")
        from .execution_verifier import verify_execution_evidence
        try:
            checked = verify_execution_evidence(step)
            lines.append(f"  EVIDENCE CHECK: {checked.get('status')} / goal_completed={checked.get('goal_completed', False)}")
            lines.extend(f"    REVIEW: {str(issue)[:250]}" for issue in checked.get("issues", [])[:6])
        except (TypeError, ValueError):
            lines.append("  EVIDENCE CHECK: needs_review")
        lines.append("")
    return "\n".join(lines)[:16000]



def task_workspace_snapshots(task: dict, step_index: int | None = None) -> dict[str, str]:
    """Build consistent workspace views, optionally scoped to one persisted step."""
    scoped_task = task
    if step_index is not None:
        if isinstance(step_index, bool) or not isinstance(step_index, int):
            raise ValueError("步骤编号必须是整数")
        matching = [step for step in task.get("steps", []) if step.get("index") == step_index]
        if not matching:
            raise ValueError("任务中不存在所选步骤")
        scoped_task = {**task, "steps": matching}
    return {
        "detail": task_detail_snapshot(scoped_task),
        "timeline": task_execution_timeline_snapshot(scoped_task),
        "evidence": task_evidence_review_snapshot(scoped_task),
    }


def task_evidence_review_snapshot(task: dict) -> str:
    """Show persisted evidence and owner-review state without mutations."""
    from .execution_verifier import verify_execution_evidence
    lines = ["JARVIS / EVIDENCE REVIEW", f"TASK  {task.get('goal', '未命名任务')}",
             f"ID  {task.get('id', 'unknown')}  /  {str(task.get('status', 'unknown')).upper()}",
             "MODE  READ-ONLY / OWNER DECISION REQUIRED", ""]
    steps = task.get('steps', [])[:50]
    if not steps: lines.append('暂无任务步骤。')
    for step in steps:
        index = step.get('index', '?')
        lines.append(f"STEP {index}  {str(step.get('status', 'unknown')).upper()}  {str(step.get('description', ''))[:160]}")
        required = step.get('required_evidence', [])
        lines.append(f"REQUIRED EVIDENCE  {', '.join(str(item) for item in required) or 'NONE RECORDED'}")
        expectation = step.get("browser_expectation")
        if isinstance(expectation, dict):
            lines.append(
                f"OWNER-CONFIRMED BROWSER EXPECTATION  {expectation.get('id', 'unknown')} "
                f"/ {expectation.get('recorded_at', '时间未记录')}"
            )
            lines.append(f"  {str(expectation.get('text', ''))[:300]}")
        else:
            lines.append("OWNER-CONFIRMED BROWSER EXPECTATION  NOT SET")
        file_expectation = step.get("file_content_expectation")
        if isinstance(file_expectation, dict) and file_expectation.get("owner_confirmed") is True:
            lines.append(
                f"OWNER-CONFIRMED FILE CONTENT EXPECTATION  {file_expectation.get('id', 'unknown')} "
                f"/ {file_expectation.get('recorded_at', '时间未记录')}"
            )
            lines.append(
                f"  PATH {str(file_expectation.get('path', ''))[:300]} / REQUIRED TEXT "
                f"{str(file_expectation.get('text', ''))[:300]}"
            )
        else:
            lines.append("OWNER-CONFIRMED FILE CONTENT EXPECTATION  NOT SET")
        batches = step.get("owner_approved_repair_batches", [])
        latest_batch = batches[-1] if isinstance(batches, list) and batches and isinstance(batches[-1], dict) else None
        latest_batch_id = latest_batch.get("batch_id") if latest_batch else None
        latest_verification = latest_batch.get("latest_verification") if latest_batch else None
        verification_history = latest_batch.get("verification_history", []) if latest_batch else []
        latest_batch_verified = (
            latest_batch is not None
            and latest_batch.get("status") == "verified"
            and isinstance(latest_verification, dict)
            and latest_verification.get("status") == "matched"
            and isinstance(verification_history, list)
            and bool(verification_history)
            and verification_history[-1] == latest_verification
        )
        latest_files = latest_batch.get("files", []) if latest_batch else []
        approved_file_hashes = {
            item.get("path"): item.get("proposed_sha256")
            for item in latest_files
            if isinstance(item, dict) and item.get("write_status") == "written"
        } if isinstance(latest_files, list) else {}
        for verification in step.get("file_content_verifications", [])[-5:]:
            if not isinstance(verification, dict):
                continue
            is_current = (
                isinstance(file_expectation, dict)
                and file_expectation.get("owner_confirmed") is True
                and file_expectation.get("source") == "owner_cli_confirmation"
                and verification.get("owner_expectation_confirmed") is True
                and verification.get("expectation_id") == file_expectation.get("id")
                and latest_batch_verified
                and verification.get("batch_id") == latest_batch_id
                and verification.get("current_sha256") == approved_file_hashes.get(verification.get("path"))
                and verification.get("read_only") is True
                and verification.get("task_completion_authorized") is False
            )
            freshness = "CURRENT" if is_current else "HISTORICAL / STALE"
            lines.append(
                f"FILE CONTENT VERIFICATION  {freshness} / {verification.get('status', 'unknown')} "
                f"/ {verification.get('id', 'unknown')} / {verification.get('path', '')} "
                f"/ batch {verification.get('batch_id', 'none')}"
            )
        for delivery in step.get("document_deliveries", [])[-5:]:
            if not isinstance(delivery, dict):
                continue
            lines.append(
                f"DOCUMENT DELIVERY  {delivery.get('id', 'unknown')} / "
                f"{delivery.get('artifact_format', 'unknown')} / {delivery.get('operation', 'unknown')}"
            )
            lines.append(
                f"  {delivery.get('path', '')} / SHA-256 {delivery.get('sha256', '')} / "
                f"APPROVED {delivery.get('owner_approved') is True} / "
                f"POST-WRITE VERIFIED {delivery.get('post_write_verified') is True}"
            )
        current_expectation_id = expectation.get("id") if isinstance(expectation, dict) else None
        browser_records = step.get("browser_evidence", [])
        latest_browser_record = (
            browser_records[-1]
            if browser_records and isinstance(browser_records[-1], dict)
            else None
        )
        latest_browser_evidence_id = latest_browser_record.get("id") if latest_browser_record else None
        for verification in step.get("browser_verifications", [])[-5:]:
            if isinstance(verification, dict):
                is_current = (
                    verification.get("expectation_owner_confirmed") is True
                    and verification.get("expectation_id") == current_expectation_id
                    and verification.get("evidence_id") == latest_browser_evidence_id
                    and latest_browser_evidence_id is not None
                )
                freshness = "CURRENT" if is_current else "HISTORICAL / STALE"
                lines.append(
                    f"BROWSER VERIFICATION  {freshness} / {verification.get('status', 'unknown')} "
                    f"/ {verification.get('id', 'unknown')} "
                    f"/ expectation {verification.get('expectation_id', 'none')} "
                    f"/ evidence {verification.get('evidence_id', 'none')}"
                )
                lines.append(f"  {str(verification.get('reason', ''))[:300]}")
        if step.get('last_result'): lines.append(f"LATEST STEP REPORT  {str(step['last_result'])[:1000]}")
        browser_records = step.get("browser_evidence", [])
        for record in browser_records[-3:]:
            if not isinstance(record, dict):
                continue
            lines.append(
                f"BROWSER REVIEW  {record.get('id', 'unknown')} / {record.get('recorded_at', '时间未记录')}"
            )
            lines.append(f"  {str(record.get('evidence', ''))[:1200]}")
            if record.get("truncated"):
                lines.append("  [浏览器证据已截断]")
        attempts = step.get('execution_attempts', [])
        latest = attempts[-1] if attempts else None
        lines.append(f"LATEST ATTEMPT  {latest.get('id', 'unknown')} / {latest.get('status', 'unknown')}" if latest else 'LATEST ATTEMPT  NONE')
        for attempt in attempts[-5:]:
            lines.append(f"  ATTEMPT {attempt.get('id', 'unknown')} / {attempt.get('status', 'unknown')} / START {attempt.get('started_at', '未记录')} / END {attempt.get('ended_at', '未记录')}")
            if attempt.get('input_summary'): lines.append(f"    INPUT SUMMARY  {str(attempt['input_summary'])[:500]}")
            if attempt.get('summary'): lines.append(f"    OUTPUT SUMMARY  {str(attempt['summary'])[:500]}")
            for event in attempt.get('tool_events', [])[:20]:
                if not isinstance(event, dict):
                    continue
                evidence = event.get('result_evidence')
                evidence_kind = (
                    evidence.get('kind', 'tool_return')
                    if isinstance(evidence, dict) else 'no structured evidence'
                )
                lines.append(
                    f"    TOOL  {str(event.get('tool_name', 'unknown'))[:80]} / "
                    f"{str(event.get('status', 'unknown'))[:20]} / {evidence_kind}"
                )
                result_length = event.get('result_length')
                if isinstance(result_length, int) and not isinstance(result_length, bool):
                    lines.append(f"      RESULT LENGTH  {max(0, result_length)}")
                error_type = event.get('error_type')
                if isinstance(error_type, str) and error_type:
                    lines.append(f"      ERROR TYPE  {error_type[:80]}")
                if isinstance(evidence, dict):
                    details = []
                    for key in ("result_status", "target", "path", "url", "final_url"):
                        value = evidence.get(key)
                        if isinstance(value, str) and value:
                            details.append(f"{key}={value[:180]}")
                    title = evidence.get("title")
                    if isinstance(title, str) and title:
                        details.append(f"title_untrusted={title[:120]}")
                    for key in ("content_chars", "link_count", "control_count", "http_status"):
                        value = evidence.get(key)
                        if isinstance(value, int) and not isinstance(value, bool):
                            details.append(f"{key}={value}")
                    for key in ("content_truncated", "controls_truncated"):
                        value = evidence.get(key)
                        if isinstance(value, bool):
                            details.append(f"{key}={value}")
                    for key in ("sha256", "before_sha256", "after_sha256",
                                "current_sha256", "proposed_sha256"):
                        value = evidence.get(key)
                        if isinstance(value, str) and len(value) == 64:
                            details.append(f"{key}={value[:16]}…")
                    exit_code = evidence.get("exit_code")
                    if isinstance(exit_code, int) and not isinstance(exit_code, bool):
                        details.append(f"exit_code={exit_code}")
                    duration = evidence.get("duration_seconds")
                    if isinstance(duration, (int, float)) and not isinstance(duration, bool):
                        details.append(f"duration_seconds={duration}")
                    write_performed = evidence.get("write_performed")
                    if isinstance(write_performed, bool):
                        details.append(f"write_performed={write_performed}")
                    if details:
                        lines.append("      TOOL EVIDENCE  " + " / ".join(details)[:900])
        if step.get('completion_evidence'):
            lines.append(f"OWNER CONFIRMATION  {str(step['completion_evidence'])[:1000]}")
            lines.append(f"CONFIRMED AT  {step.get('completion_confirmed_at', '时间未记录')}")
        for repair in step.get('owner_approved_repairs', [])[-10:]:
            if isinstance(repair, dict):
                lines.append(f"OWNER-APPROVED REPAIR  {repair.get('approval_id', 'unknown')} / {repair.get('status', 'unknown')} / {repair.get('verification_status', 'unknown')} / {repair.get('path', '')}")
        try:
            checked = verify_execution_evidence(step)
            lines.append(f"EVIDENCE STATUS  {checked.get('status', 'needs_review')}  / READY FOR OWNER REVIEW={bool(checked.get('ready_for_owner_review'))}  / GOAL COMPLETED={bool(checked.get('goal_completed', False))}")
            for item in checked.get('verified_checks', [])[:10]: lines.append(f"  VERIFIED  {str(item)[:300]}")
            for issue in checked.get('issues', [])[:10]: lines.append(f"  ISSUE  {str(issue)[:300]}")
        except (TypeError, ValueError): lines.append('EVIDENCE STATUS  needs_review')
        lines.append('')
    lines.append('核验只评估最近一次已保存尝试；不会执行工具、修改步骤状态或替主人确认目标完成。')
    return '\n'.join(lines)[:18000]

def task_execution_timeline_snapshot(task: dict) -> str:
    """Render persisted task events using the actual TaskStore timestamp schema."""
    events: list[tuple[str, int, str]] = []
    goal = str(task.get("goal", "未命名任务"))

    def add(timestamp: Any, order: int, description: str) -> None:
        if timestamp:
            events.append((str(timestamp), order, description))

    for change in task.get("priority_history", [])[-50:]:
        if isinstance(change, dict):
            add(change.get("at"), 0,
                f"TASK PRIORITY  {change.get('from', '?')} -> {change.get('to', '?')}")

    for revision in task.get("plan_revision_history", [])[-20:]:
        if isinstance(revision, dict):
            revision_steps = revision.get("steps", [])
            add(revision.get("at"), 0,
                f"PLAN REVISION ARCHIVED  {revision.get('revision_id', 'unknown')} / "
                f"PRIOR GOAL={str(revision.get('goal', '未记录'))[:180]} / "
                f"PRIORITY={revision.get('priority', '未记录')} / STEPS={len(revision_steps) if isinstance(revision_steps, list) else 'unknown'}")
            if isinstance(revision_steps, list):
                for prior_step in revision_steps[:50]:
                    if isinstance(prior_step, dict):
                        add(revision.get("at"), 1,
                            f"PLAN REVISION STEP {prior_step.get('index', '?')}  "
                            f"{str(prior_step.get('description', ''))[:180]} / "
                            f"STATUS={prior_step.get('status', 'unknown')} / "
                            f"DEPENDS ON={prior_step.get('depends_on', [])}")

    for step in task.get("steps", [])[:50]:
        index = step.get("index", "?")
        description = str(step.get("description", ""))[:100]
        for change in step.get("status_history", [])[-100:]:
            if not isinstance(change, dict):
                continue
            event_type = change.get("type", "status")
            timestamp = change.get("at")
            if event_type == "status":
                transition = f"{change.get('from') or 'INITIAL'} -> {change.get('to', 'unknown')}"
                detail = f"STEP {index}  STATUS  {transition}  {description}"
                if change.get("reason"):
                    detail += f"\n  REASON: {str(change['reason'])[:240]}"
                if change.get("evidence"):
                    detail += f"\n  OWNER DECISION: COMPLETION CONFIRMED"
                    detail += f"\n  OWNER CONFIRMATION: {str(change['evidence'])[:500]}"
                    detail += f"\n  CONFIRMED AT: {timestamp or '时间未记录'}"
                add(timestamp, 1, detail)
            elif event_type == "execution_report":
                add(step.get("result_updated_at") or timestamp, 3,
                    f"STEP {index}  EXECUTION REPORT\n  {str(step.get('last_result') or '报告事件已记录')[:700]}")
            elif event_type == "owner_approved_repair_linked":
                add(timestamp, 3,
                    f"STEP {index}  OWNER-APPROVED REPAIR LINKED  {change.get('approval_id', 'unknown')}")
        for repair in step.get("owner_approved_repairs", [])[-20:]:
            if isinstance(repair, dict):
                repair_detail = (
                    f"STEP {index}  OWNER-APPROVED REPAIR RESULT  "
                    f"{repair.get('approval_id', 'unknown')} / "
                    f"{repair.get('status', 'unknown')} / "
                    f"{repair.get('verification_status', 'unknown')} / "
                    f"{repair.get('path', '')}"
                )
                if repair.get("verification_target"):
                    repair_detail += f" / TARGET={str(repair['verification_target'])[:160]}"
                if repair.get("exit_code") is not None:
                    repair_detail += f" / EXIT={repair['exit_code']}"
                if repair.get("duration_seconds") is not None:
                    repair_detail += f" / DURATION={repair['duration_seconds']}s"
                if repair.get("proposed_sha256"):
                    repair_detail += f" / SHA256={repair['proposed_sha256']}"
                add(repair.get("recorded_at"), 3, repair_detail)

        for attempt in step.get("execution_attempts", [])[-20:]:
            if not isinstance(attempt, dict):
                continue
            attempt_id = str(attempt.get("id", "unknown"))
            started = attempt.get("started_at")
            ended = attempt.get("ended_at")
            add(started, 2, f"STEP {index}  ATTEMPT STARTED  {attempt_id}")
            if attempt.get("input_summary"):
                add(started, 3,
                    f"STEP {index}  INPUT SUMMARY\n  {str(attempt['input_summary'])[:700]}")
            if ended:
                add(ended, 4,
                    f"STEP {index}  ATTEMPT {str(attempt.get('status', 'unknown')).upper()}  {attempt_id}")
                if attempt.get("summary"):
                    add(ended, 5,
                        f"STEP {index}  OUTPUT SUMMARY\n  {str(attempt['summary'])[:700]}")
            assessment = attempt.get("tool_call_assessment")
            if isinstance(assessment, dict) and ended:
                add(ended, 5,
                    f"STEP {index}  TOOL CALL ASSESSMENT  "
                    f"CALLS {assessment.get('call_count', '?')} / "
                    f"SUCCESS {assessment.get('successful_returns', '?')} / "
                    f"FAILED {assessment.get('failed_calls', '?')}")
            for tool_event in attempt.get("tool_events", [])[:20]:
                if not isinstance(tool_event, dict):
                    continue
                evidence = tool_event.get("result_evidence")
                label = (f"STEP {index}  TOOL {tool_event.get('tool_name', 'unknown')} / "
                         f"{tool_event.get('status', 'unknown')}")
                if isinstance(evidence, dict):
                    kind = evidence.get("kind")
                    label += f" / EVIDENCE {kind or 'unknown'}"
                    for key in ("result_status", "target", "path", "exit_code",
                                "duration_seconds", "sha256", "before_sha256", "after_sha256"):
                        value = evidence.get(key)
                        if value is not None:
                            label += f" / {key}={str(value)[:120]}"
                if tool_event.get("error_type"):
                    label += f" / ERROR {tool_event['error_type']}"
                # TaskStore deliberately stores no per-tool timestamp. Anchor this
                # record to attempt closure without pretending it has an exact time.
                add(ended, 6, label + "  (工具级时间未单独记录)")

        attempts = step.get("execution_attempts", [])
        latest_attempt = attempts[-1] if attempts and isinstance(attempts[-1], dict) else None
        if latest_attempt and latest_attempt.get("ended_at"):
            try:
                from .execution_verifier import verify_execution_evidence
                review = verify_execution_evidence(step)
                add(latest_attempt.get("ended_at"), 7,
                    f"STEP {index}  EVIDENCE REVIEW  {review.get('status', 'needs_review')} / "
                    f"READY FOR OWNER REVIEW={bool(review.get('ready_for_owner_review'))} / "
                    f"GOAL COMPLETED={bool(review.get('goal_completed', False))}")
                for check in review.get("verified_checks", [])[:10]:
                    add(latest_attempt.get("ended_at"), 8,
                        f"STEP {index}  VERIFIED EVIDENCE  {check.get('type', 'unknown')} / "
                        f"{str(check.get('message', ''))[:240]}")
                for issue in review.get("issues", [])[:10]:
                    add(latest_attempt.get("ended_at"), 9,
                        f"STEP {index}  EVIDENCE ISSUE  {str(issue)[:300]}")
            except (TypeError, ValueError):
                add(latest_attempt.get("ended_at"), 7,
                    f"STEP {index}  EVIDENCE REVIEW  needs_review / 数据格式异常")

    events.sort(key=lambda item: (item[0], item[1]))
    lines = [
        "JARVIS / EXECUTION TIMELINE",
        f"TASK  {goal}",
        f"ID  {task.get('id', 'unknown')}  /  {str(task.get('status', 'unknown')).upper()}",
        "MODE  READ-ONLY / OWNER-DIRECTED",
        "",
    ]
    if not events:
        lines.append("暂无可用的状态历史或执行事件。")
    else:
        for timestamp, _, description in events:
            lines.append(f"{timestamp}  |  {description}")
    lines.extend([
        "",
        "说明：工具调用仅保存摘要，不含独立调用时间；时间线不会伪造时间戳。",
        "该视图只展示已持久化事件；不执行工具、不重试任务，也不代表目标已完成。",
    ])
    return "\n".join(lines)[:18000]


def task_execution_timeline_events(snapshot: str) -> list[dict[str, Any]]:
    """Parse the persisted timeline rendering into selectable, read-only event records."""
    if not isinstance(snapshot, str):
        raise ValueError("时间线快照必须是文本")
    events: list[dict[str, Any]] = []
    for line in snapshot.splitlines():
        if "  |  " not in line:
            continue
        timestamp, detail = line.split("  |  ", 1)
        upper = detail.upper()
        if "OWNER DECISION" in upper or "OWNER CONFIRMATION" in upper or "OWNER-APPROVED REPAIR" in upper:
            event_type = "owner"
        elif "TOOL CALL ASSESSMENT" in upper or " TOOL " in upper or upper.startswith("TOOL "):
            # Tool events may contain structured EVIDENCE payload fields.
            event_type = "tool"
        elif "EVIDENCE REVIEW" in upper or "VERIFIED EVIDENCE" in upper or "EVIDENCE ISSUE" in upper:
            event_type = "evidence"
        elif "ATTEMPT" in upper or "INPUT SUMMARY" in upper or "OUTPUT SUMMARY" in upper:
            event_type = "attempt"
        elif "PLAN REVISION" in upper or "TASK PRIORITY" in upper:
            event_type = "plan"
        elif " STATUS " in upper:
            event_type = "status"
        else:
            event_type = "event"
        step_index = None
        if detail.startswith("STEP "):
            token = detail[5:].split(None, 1)[0]
            if token.isdigit():
                step_index = int(token)
        events.append({
            "timestamp": timestamp,
            "timestamp_recorded": bool(timestamp.strip()),
            "event_type": event_type,
            "step_index": step_index,
            "title": detail.splitlines()[0][:180],
            "detail": detail[:1200],
            "evidence_refs": [value for value in ("test_report", "file_write", "file_inspection")
                              if value in detail],
        })
    return events



def task_activity_feed(tasks: list[dict], limit: int = 100) -> list[dict[str, Any]]:
    """Combine recent persisted timeline events across tasks into one read-only feed."""
    if not isinstance(tasks, list):
        raise ValueError("任务集合必须是列表")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError("活动数量必须在 1 到 500 之间")
    feed: list[dict[str, Any]] = []
    sequence = 0
    for task in tasks:
        if not isinstance(task, dict):
            continue
        snapshot = task_execution_timeline_snapshot(task)
        for event in task_execution_timeline_events(snapshot):
            item = dict(event)
            item["task_id"] = str(task.get("id", "unknown"))
            item["task_goal"] = str(task.get("goal", "未命名任务"))[:160]
            item["_sequence"] = sequence
            sequence += 1
            feed.append(item)
    feed.sort(
        key=lambda item: (item.get("timestamp", ""), item["_sequence"]),
        reverse=True,
    )
    result = feed[:limit]
    for item in result:
        item.pop("_sequence", None)
    return result


def filter_task_timeline_snapshot(
    snapshot: str, event_filter: str = "all", query: str = "",
) -> str:
    """Filter already-rendered timeline events without changing persisted task data."""
    categories = {"all", "owner", "attempts", "evidence", "tools", "plans", "status"}
    if event_filter not in categories:
        raise ValueError("不支持的时间线事件筛选类型")
    if not isinstance(query, str):
        raise ValueError("时间线搜索词必须是文本")
    lines = snapshot.splitlines()
    event_blocks: list[list[str]] = []
    header: list[str] = []
    footer: list[str] = []
    current: list[str] | None = None
    in_footer = False
    for line in lines:
        if "  |  " in line:
            if current is not None:
                event_blocks.append(current)
            current = [line]
            in_footer = False
        elif current is not None and not in_footer:
            if line.startswith("说明：") or line.startswith("该视图只展示"):
                event_blocks.append(current)
                current = None
                footer.append(line)
                in_footer = True
            else:
                current.append(line)
        elif in_footer:
            footer.append(line)
        else:
            header.append(line)
    if current is not None:
        event_blocks.append(current)

    markers = {
        "owner": ("OWNER DECISION", "OWNER CONFIRMATION", "OWNER-APPROVED REPAIR"),
        "attempts": ("ATTEMPT STARTED", "ATTEMPT ", "INPUT SUMMARY", "OUTPUT SUMMARY"),
        "evidence": ("EVIDENCE REVIEW", "VERIFIED EVIDENCE", "EVIDENCE ISSUE"),
        "tools": (" TOOL ", "TOOL CALL ASSESSMENT"),
        "plans": ("PLAN REVISION", "TASK PRIORITY"),
        "status": (" STATUS ",),
    }
    needle = query.strip().casefold()
    selected = []
    for block in event_blocks:
        rendered = "\n".join(block)
        if event_filter != "all" and not any(
            marker in rendered for marker in markers[event_filter]
        ):
            continue
        if needle and needle not in rendered.casefold():
            continue
        selected.append(block)
    result = header[:]
    if selected:
        for block in selected:
            result.extend(block)
    else:
        result.append("没有符合当前事件类型和搜索条件的记录。")
    result.extend(footer)
    return "\n".join(result)[:18000]


def task_lifecycle_snapshot(task_store: Any, limit: int = 10) -> str:
    """Summarize persisted task, step, attempt, and evidence states without mutations."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        raise ValueError("任务数量必须在 1 到 50 之间")
    from collections import Counter
    from .execution_verifier import verify_execution_evidence

    try:
        tasks = task_store.list_tasks(limit=limit)
    except Exception as exc:
        return f"任务生命周期暂不可读：{type(exc).__name__}"
    if not tasks:
        return "暂无持久化任务。"

    task_counts = Counter(str(task.get("status", "unknown")) for task in tasks)
    step_counts: Counter[str] = Counter()
    attempt_counts: Counter[str] = Counter()
    review_ready = 0
    lines = [
        "JARVIS / TASK LIFECYCLE",
        f"TASKS  {len(tasks)}  " + "  ".join(f"{key.upper()} {value}" for key, value in sorted(task_counts.items())),
    ]
    for task in tasks:
        steps = task.get("steps", [])
        next_step = next((step for step in steps if step.get("status") != "completed"), None)
        lines.extend(["", f"TASK  {str(task.get('goal', '未命名任务'))[:100]}",
                      f"ID  {task.get('id', 'unknown')}  /  {str(task.get('status', 'unknown')).upper()}"])
        for step in steps[:50]:
            status = str(step.get("status", "unknown"))
            step_counts[status] += 1
            lines.append(f"  STEP {step.get('index', '?')}  {status.upper()}  {str(step.get('description', ''))[:100]}")
            if step.get("block_reason"):
                lines.append(f"    BLOCKED: {str(step['block_reason'])[:240]}")
            browser_records = step.get("browser_evidence", [])
            if browser_records:
                latest_browser = browser_records[-1]
                lines.append(
                    f"    BROWSER REVIEWS {len(browser_records)}  /  LATEST {latest_browser.get('recorded_at', '时间未记录')}"
                )
            attempts = step.get("execution_attempts", [])
            for attempt in attempts[-5:]:
                outcome = str(attempt.get("status", "unknown"))
                attempt_counts[outcome] += 1
                lines.append(f"    ATTEMPT {attempt.get('id', '?')}  {outcome.upper()}: {str(attempt.get('summary', ''))[:180]}")
                for event in attempt.get("tool_events", [])[:10]:
                    lines.append(f"      TOOL {event.get('tool_name', '?')} / {event.get('status', '?')}")
            if attempts:
                try:
                    checked = verify_execution_evidence(step)
                    if checked.get("ready_for_owner_review"):
                        review_ready += 1
                    lines.append(
                        f"    EVIDENCE {checked.get('status', 'needs_review')}  "
                        f"OWNER_REVIEW={bool(checked.get('ready_for_owner_review'))}  "
                        f"GOAL_COMPLETED={bool(checked.get('goal_completed', False))}"
                    )
                    for issue in checked.get("issues", [])[:3]:
                        lines.append(f"      REVIEW: {str(issue)[:180]}")
                except (TypeError, ValueError):
                    lines.append("    EVIDENCE needs_review")
            elif step.get("completion_evidence"):
                lines.append(f"    OWNER CONFIRMATION: {str(step['completion_evidence'])[:240]}")
        if next_step:
            lines.append(f"  NEXT STEP: {str(next_step.get('description', '待确定'))[:120]}")
        else:
            lines.append("  NEXT STEP: 无未完成步骤")
    lines.insert(2, "STEPS  " + ("  ".join(f"{key.upper()} {value}" for key, value in sorted(step_counts.items())) or "0"))
    lines.insert(3, "ATTEMPTS  " + ("  ".join(f"{key.upper()} {value}" for key, value in sorted(attempt_counts.items())) or "0"))
    lines.insert(4, f"READY FOR OWNER REVIEW  {review_ready}")
    lines.append("")
    lines.append("说明：执行报告和证据核验不会自动把任务标记为完成；最终完成仍需主人确认。")
    return "\n".join(lines)[:18000]



def global_ready_queue_candidate_snapshot(item: dict) -> str:
    """Render one fresh global-queue candidate for explicit owner selection."""
    if not isinstance(item, dict):
        raise ValueError("全局就绪队列项目必须是字典")
    return "\n".join([
        f"TASK  {item.get('goal', '未命名任务')}",
        f"TASK ID  {item.get('task_id', 'unknown')}",
        f"PRIORITY  {str(item.get('task_priority', 'normal')).upper()}",
        f"TASK STATUS  {str(item.get('task_status', 'unknown')).upper()}",
        f"STEP  {item.get('step_index', '?')} / {str(item.get('step_status', 'unknown')).upper()}",
        f"DESCRIPTION  {item.get('step_description', '')}",
        f"DEPENDS ON  {', '.join(str(value) for value in item.get('depends_on', [])) or 'NONE'}",
        f"LAST ATTEMPT  {str(item.get('latest_attempt_status') or 'NONE').upper()}",
        f"RETRY AUTHORIZED  {'YES' if item.get('retry_authorized') else 'NO'}",
        f"LAST TASK START  {item.get('last_started_at') or 'NEVER'}",
        "",
        "This queue is a read-only snapshot. The selected step is revalidated before execution.",
        "Execution remains limited to one step and requires the normal owner confirmation.",
    ])


def task_scheduler_snapshot(task_store: Any, limit: int = 20) -> str:
    """Read-only next-action guidance with priority and dependency awareness."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        raise ValueError("任务数量必须在 1 到 50 之间")
    from .execution_verifier import verify_execution_evidence

    try:
        tasks = task_store.list_tasks(limit=limit)
    except Exception as exc:
        return f"任务调度暂不可读：{type(exc).__name__}"
    if not tasks:
        return "JARVIS / TASK SCHEDULER\n暂无持久化任务。"

    priority_rank = {"urgent": 0, "high": 1, "normal": 2, "low": 3}
    tasks = sorted(tasks, key=lambda task: priority_rank.get(task.get("priority", "normal"), 2))
    lines = ["JARVIS / TASK SCHEDULER", "MODE  READ-ONLY / OWNER-DIRECTED"]
    recommendations = []
    for task in tasks:
        task_id = str(task.get("id", "unknown"))
        goal = str(task.get("goal", "未命名任务"))[:100]
        priority = task.get("priority", "normal")
        if priority not in {"urgent", "high", "normal", "low"}:
            priority = "normal"
        lines.extend(["", f"TASK  {goal}",
                      f"ID  {task_id}  /  {str(task.get('status', 'unknown')).upper()}",
                      f"PRIORITY  {priority.upper()}"])
        steps = task.get("steps", [])[:50]
        step_by_index = {item.get("index"): item for item in steps}
        decision = "DONE"
        recommendation = "所有步骤均已完成；无需调度。"
        for step in steps:
            status = step.get("status")
            if status == "completed":
                continue
            index = step.get("index", "?")
            description = str(step.get("description", "未命名步骤"))[:120]
            attempts = step.get("execution_attempts", [])
            latest = attempts[-1] if attempts else None
            if any(item.get("status") == "running" for item in attempts if isinstance(item, dict)):
                decision = "OWNER ACTION"
                recommendation = f"步骤 {index}「{description}」存在未结束执行尝试；先核对外部副作用，再由主人决定是否中断。禁止自动重跑。"
            elif status == "blocked":
                decision = "WAITING"
                recommendation = f"步骤 {index}「{description}」被阻塞：{str(step.get('block_reason') or '等待主人处理')[:180]}。先补齐条件或解除阻塞。"
            elif latest and latest.get("status") == "reported":
                checked = verify_execution_evidence(step)
                decision = "OWNER ACTION"
                if checked.get("ready_for_owner_review"):
                    recommendation = f"步骤 {index}「{description}」的证据已满足审阅条件；请主人检查 /task-verify，再决定是否 /task-confirm。证据通过不等于目标完成。"
                else:
                    recommendation = f"步骤 {index}「{description}」已有执行报告但证据尚不完整；先审阅报告与核验问题，不要自动重跑。"
            elif latest and latest.get("status") == "interrupted":
                decision = "OWNER ACTION"
                recommendation = (
                    f"步骤 {index}「{description}」最近尝试异常中断；先核对文件、网页和网络请求等外部状态，"
                    "再使用 /task-attempt-retry-authorize 记录主人核对并生成一次性重试授权。禁止直接重跑。"
                )
            elif latest and latest.get("status") in {"failed", "blocked"}:
                decision = "OWNER ACTION"
                recommendation = f"步骤 {index}「{description}」最近尝试为 {str(latest.get('status')).upper()}；先审阅原因，再由主人决定是否重置步骤。"
            elif (
                task.get("status") == "pending" and status == "pending" and not attempts
                and all(item.get("status", "pending") == "pending"
                        and not item.get("execution_attempts") for item in steps)
            ):
                decision = "PLAN REVIEW"
                dependencies = step.get("depends_on", [])
                dependency_text = ("；步骤依赖：" + "、".join(str(dep) for dep in dependencies)
                                   if dependencies else "；当前没有前置步骤依赖")
                recommendation = (
                    f"计划「{goal}」尚未开始，建议主人先在 Windows HUD 的"
                    f"「审阅 / 修改计划」中检查目标、优先级和步骤{dependency_text}；"
                    "审阅或恢复历史版本都不会自动执行。"
                )
            else:
                dependencies = step.get("depends_on", [])
                unfinished = [dep for dep in dependencies
                              if dep not in step_by_index or step_by_index[dep].get("status") != "completed"]
                if unfinished:
                    dependency_text = "、".join(str(dep) for dep in unfinished)
                    decision = "WAITING"
                    recommendation = f"步骤 {index}「{description}」依赖步骤 {dependency_text}；依赖尚未由主人确认完成，当前不可执行。"
                elif status == "in_progress":
                    decision = "READY TO RUN"
                    recommendation = f"步骤 {index}「{description}」依赖已满足且处于 in_progress；主人可发起 /task-work。"
                elif status == "pending":
                    decision = "WAITING"
                    recommendation = f"步骤 {index}「{description}」尚未启动；主人先将其设为 in_progress，再发起 /task-work。"
                else:
                    decision = "OWNER ACTION"
                    recommendation = f"步骤 {index}「{description}」状态为 {status!r}，需要主人检查任务数据。"
            break
        lines.append(f"DECISION  {decision}")
        lines.append(f"NEXT ACTION  {recommendation}")
        action_rank = {"OWNER ACTION": 0, "READY TO RUN": 1, "WAITING": 2, "PLAN REVIEW": 2, "DONE": 3}
        recommendations.append((
            action_rank.get(decision, 4), priority_rank.get(priority, 2),
            str(task.get("created_at", "")), goal, task_id, decision, recommendation,
        ))
    if recommendations:
        best = min(recommendations)
        lines.extend(["", "GLOBAL RECOMMENDATION",
                      f"TASK  {best[3]}  /  {best[4]}",
                      f"DECISION  {best[5]}",
                      f"WHY / NEXT  {best[6]}"])
    lines.append("")
    lines.append("PRIORITY ORDER  urgent > high > normal > low；仅提供排序提示，不自动抢占或执行。")
    lines.append("GUARDRAILS  不自动重试遗留执行、不自动执行工具、不批准修复、不确认任务完成。")
    lines.append("所有真实执行沿用持久化 attempt 记录；证据核验不等于目标完成，完成仍需主人核验。")
    return "\n".join(lines)[:16000]


def task_scheduler_recommendations(task_store: Any, limit: int = 20) -> list[dict]:
    """Return structured, read-only task recommendations linked to their exact step."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit 必须在 1 到 100 之间")
    tasks = task_store.list_tasks(limit=limit)
    priority_rank = {"urgent": 0, "high": 1, "normal": 2, "low": 3}
    recommendations = []
    for task in tasks:
        task_id = str(task.get("id", "unknown"))
        goal = str(task.get("goal", "未命名任务"))[:100]
        priority = task.get("priority", "normal")
        if priority not in priority_rank:
            priority = "normal"
        steps = task.get("steps", [])[:50]
        step_by_index = {item.get("index"): item for item in steps}
        decision, reason, step_index, step_description, command = "DONE", "所有步骤均已完成；无需调度。", None, "", ""
        step_status = None
        depends_on = []
        unfinished_dependencies = []
        latest_attempt_status = None
        for step in steps:
            if step.get("status") == "completed":
                continue
            step_index = step.get("index")
            step_description = str(step.get("description", "未命名步骤"))[:120]
            status = step.get("status")
            step_status = status
            depends_on = list(step.get("depends_on", []))
            unfinished_dependencies = [
                dep for dep in depends_on
                if dep not in step_by_index or step_by_index[dep].get("status") != "completed"
            ]
            attempts = step.get("execution_attempts", [])
            latest = attempts[-1] if attempts else None
            latest_attempt_status = latest.get("status") if latest else None
            if any(item.get("status") == "running" for item in attempts if isinstance(item, dict)):
                decision = "OWNER ACTION"
                reason = f"步骤 {step_index}「{step_description}」存在未结束执行尝试；先核对外部副作用，再由主人决定是否中断。禁止自动重跑。"
                command = f"/task-attempt-interrupt {task_id} {step_index} <尝试ID> | <核对结论>"
            elif status == "blocked":
                decision = "WAITING"
                reason = f"步骤 {step_index}「{step_description}」被阻塞：{str(step.get('block_reason') or '等待主人处理')[:180]}。先补齐条件或解除阻塞。"
            elif latest and latest.get("status") == "reported":
                checked = verify_execution_evidence(step)
                decision = "OWNER ACTION"
                if checked.get("ready_for_owner_review"):
                    reason = f"步骤 {step_index}「{step_description}」的证据已满足审阅条件；请主人检查 /task-verify，再决定是否 /task-confirm。证据通过不等于目标完成。"
                    command = f"/task-verify {task_id} {step_index}"
                else:
                    reason = f"步骤 {step_index}「{step_description}」已有执行报告但证据尚不完整；先审阅报告与核验问题，不要自动重跑。"
                    command = f"/task-show {task_id}"
            elif latest and latest.get("status") in {"failed", "interrupted", "blocked"}:
                decision = "OWNER ACTION"
                reason = f"步骤 {step_index}「{step_description}」最近尝试为 {str(latest.get('status')).upper()}；先审阅外部状态并记录主人核对，再决定是否重试。"
                command = (
                    f"/task-attempt-retry-authorize {task_id} {step_index} {latest.get('id')} | "
                    "<20-1000字外部状态核对说明>"
                    if latest.get("status") == "interrupted" else f"/task-show {task_id}"
                )
            elif task.get("status") == "pending" and status == "pending" and not attempts and all(
                item.get("status", "pending") == "pending" and not item.get("execution_attempts") for item in steps
            ):
                decision = "PLAN REVIEW"
                deps = step.get("depends_on", [])
                dep_text = ("；步骤依赖：" + "、".join(str(dep) for dep in deps) if deps else "；当前没有前置步骤依赖")
                reason = f"计划「{goal}」尚未开始，建议主人先在 Windows HUD 的「审阅 / 修改计划」中检查目标、优先级和步骤{dep_text}；审阅不会自动执行。"
                command = "打开 Windows HUD 的「审阅 / 修改计划」"
            else:
                if unfinished_dependencies:
                    decision = "WAITING"
                    reason = f"步骤 {step_index}「{step_description}」依赖步骤 {'、'.join(str(dep) for dep in unfinished_dependencies)}；依赖尚未由主人确认完成，当前不可执行。"
                elif status == "in_progress":
                    decision = "READY TO RUN"
                    reason = f"步骤 {step_index}「{step_description}」依赖已满足且处于 in_progress；主人可发起 /task-work。"
                    command = f"/task-work {task_id}"
                elif status == "pending":
                    decision = "WAITING"
                    reason = f"步骤 {step_index}「{step_description}」尚未启动；主人先将其设为 in_progress，再发起 /task-work。"
                    command = f"/task-step {task_id} {step_index} in_progress"
                else:
                    decision = "OWNER ACTION"
                    reason = f"步骤 {step_index}「{step_description}」状态为 {status!r}，需要主人检查任务数据。"
                    command = f"/task-show {task_id}"
            break
        rank = {"OWNER ACTION": 0, "READY TO RUN": 1, "WAITING": 2, "PLAN REVIEW": 2, "DONE": 3}.get(decision, 4)
        recommendations.append({
            "task_id": task_id, "goal": goal, "task_status": task.get("status", "unknown"),
            "priority": priority, "decision": decision, "step_index": step_index,
            "step_description": step_description, "step_status": step_status,
            "depends_on": depends_on, "unfinished_dependencies": unfinished_dependencies,
            "latest_attempt_status": latest_attempt_status, "reason": reason,
            "suggested_action": command,
            "_rank": (rank, priority_rank[priority], str(task.get("created_at", "")), goal, task_id),
        })
    recommendations.sort(key=lambda item: item["_rank"])
    for item in recommendations:
        item.pop("_rank", None)
    return recommendations


def task_command_center_metrics(tasks: list[dict]) -> dict[str, int]:
    """Aggregate task, step, active-attempt, and owner-review signals read-only."""
    from .execution_verifier import verify_execution_evidence

    metrics = {
        "tasks": len(tasks), "pending": 0, "in_progress": 0,
        "blocked": 0, "completed": 0, "steps": 0,
        "running_attempts": 0, "owner_review": 0, "evidence_ready": 0,
    }
    for task in tasks:
        status = str(task.get("status", "unknown"))
        if status in metrics:
            metrics[status] += 1
        for step in task.get("steps", [])[:50]:
            metrics["steps"] += 1
            attempts = step.get("execution_attempts", [])
            if not isinstance(attempts, list):
                attempts = []
            running = any(
                isinstance(attempt, dict) and attempt.get("status") == "running"
                for attempt in attempts
            )
            latest = attempts[-1] if attempts and isinstance(attempts[-1], dict) else None
            if running:
                metrics["running_attempts"] += 1
                metrics["owner_review"] += 1
            elif latest and latest.get("status") in {"reported", "failed", "interrupted", "blocked"}:
                metrics["owner_review"] += 1
            if latest and latest.get("status") == "reported":
                try:
                    checked = verify_execution_evidence(step)
                    if checked.get("ready_for_owner_review"):
                        metrics["evidence_ready"] += 1
                except (TypeError, ValueError):
                    pass
    return metrics


def task_scheduler_status_counts(tasks: list[dict]) -> dict[str, int]:
    """Count task lifecycle states in the currently loaded command-center window."""
    counts = {status: 0 for status in ("pending", "in_progress", "blocked", "completed", "other")}
    for task in tasks:
        status = str(task.get("status", "unknown"))
        counts[status if status in counts else "other"] += 1
    counts["total"] = len(tasks)
    return counts


def filter_task_items(tasks: list[dict], status_filter: str = "all", query: str = "") -> list[dict]:
    """Filter loaded task records by lifecycle state and searchable task context."""
    allowed = {"all", "pending", "in_progress", "blocked", "completed"}
    if status_filter not in allowed:
        raise ValueError("不支持的任务状态筛选")
    needle = " ".join(str(query).split()).casefold()
    result = []
    for task in tasks:
        if status_filter != "all" and task.get("status") != status_filter:
            continue
        searchable = " ".join([
            str(task.get("id", "")), str(task.get("goal", "")),
            *(str(step.get(key, "")) for step in task.get("steps", [])
              for key in ("description", "block_reason", "last_result")),
        ]).casefold()
        if needle and needle not in searchable:
            continue
        result.append(task)
    return result


def task_scheduler_task_label(task: dict) -> str:
    """Create a compact, stable task-list label for the Windows command center."""
    goal = " ".join(str(task.get("goal", "未命名任务")).split())[:42]
    priority = str(task.get("priority", "normal")).upper()
    status = str(task.get("status", "unknown")).upper()
    steps = task.get("steps", [])
    next_step = next((step for step in steps if step.get("status") != "completed"), None)
    next_label = str(next_step.get("description", "待确定"))[:28] if next_step else "全部完成"
    return f"[{priority}] [{status}] {goal}  →  {next_label}"


def capability_detail_snapshot(item: dict) -> str:
    lines = [f"CAPABILITY  {item.get('name') or item.get('capability_id', 'unknown')}",
             f"ID  {item.get('capability_id', 'unknown')}", f"VERSION  {item.get('version', '未登记')}",
             f"STATUS  {item.get('status', 'unknown')}", f"VERIFICATION  {item.get('verification_status', 'not_verified')}",
             f"PROPOSAL  {item.get('proposal_id') or '无关联提案'}",
             f"DEVELOPMENT TASK  {item.get('development_task_id') or '无关联开发任务'}",
             f"OWNER APPROVED AT  {item.get('owner_approved_at') or '未批准'}",
             f"DEPENDENCIES  {', '.join(item.get('dependencies', [])) or '无'}", "",
             "PROPOSAL HISTORY"]
    proposal_history = item.get("proposal_history", [])
    lines.extend("  " + str(value) for value in proposal_history[-20:])
    if not proposal_history:
        lines.append("  暂无提案历史")
    lines.extend(["", "ACCEPTANCE CHECKS"])
    lines.extend("  - " + str(check)[:240] for check in item.get("acceptance_checks", [])[:20])
    lines.append("VERIFICATION HISTORY")
    history = item.get("verification_history", [])
    if not history:
        lines.append("  暂无验收记录")
    for record in history[-10:]:
        lines.append(f"  {record.get('status', '?')} | {record.get('version', '?')} | {record.get('target', '?')} | exit={record.get('exit_code', '?')} | {record.get('duration_seconds', '?')}s")
        if record.get("summary"):
            lines.append("    " + str(record["summary"])[:400])
    lines.extend("DEVELOPMENT TASK HISTORY: " + str(x) for x in item.get("development_task_history", [])[-10:])
    return "\n".join(lines)[:12000]


def memory_detail_snapshot(memory: Any) -> str:
    """Build a bounded, read-only view of current facts and their provenance."""
    stats = memory.fact_stats()
    lines = [
        "JARVIS / LONG-TERM MEMORY",
        f"CURRENT FACTS  {stats.get('total', 0)}",
        f"ARCHIVED VERSIONS  {stats.get('history_total', 0)}",
        "CATEGORIES  " + " | ".join(
            f"{name.upper()} {stats.get(name, 0)}"
            for name in ("goal", "preference", "experience", "person", "other")
        ),
        "",
        "CURRENT FACTS / RECENT 30",
    ]
    facts = memory.list_facts(limit=30)
    if not facts:
        lines.append("暂无长期记忆事实。")
    for fact in facts:
        lines.extend([
            "",
            f"[{fact.get('category', 'other').upper()}] {fact.get('key', 'unknown')}",
            f"CONTENT: {str(fact.get('content', ''))[:1000]}",
            f"UPDATED: {fact.get('updated_at', 'unknown')}",
            f"FRESHNESS: {fact.get('review_status', 'unreviewed')}",
            f"LAST REVIEW: {fact.get('reviewed_at') or '未审阅'}",
        ])
        history = memory.fact_history(fact["key"], limit=3)
        if history:
            lines.append("PREVIOUS VERSIONS:")
            for version in history:
                lines.append(
                    f"  - {version.get('archived_at', '?')} / "
                    f"{version.get('category', 'other')}: "
                    f"{str(version.get('content', ''))[:500]}"
                )
        lifecycle = memory.fact_lifecycle_history(fact["key"], limit=3)
        for event in lifecycle:
            lines.append(
                f"LIFECYCLE: {event.get('action', '?')} / "
                f"{event.get('occurred_at', '?')} / {str(event.get('reason', ''))[:250]}"
            )
    pending = memory.pending_fact_approvals()
    lines.extend(["", f"OWNER APPROVAL QUEUE  {len(pending)}"])
    for proposal in pending[:10]:
        lines.append(
            f"  {proposal.get('approval_id', '?')} / {proposal.get('operation', 'update')} / "
            f"{proposal.get('key', '?')} / {proposal.get('category', 'other')}"
        )
        lines.append(f"    PROPOSED: {str(proposal.get('content', ''))[:500]}")
    decisions = memory.fact_approval_history(limit=10)
    lines.extend(["", "RECENT OWNER APPROVAL OUTCOMES"])
    if not decisions:
        lines.append("  暂无审批历史")
    for decision in decisions:
        lines.append(
            f"  {decision.get('outcome', '?')} / {decision.get('key', '?')} / "
            f"{decision.get('reviewed_at', '?')}"
        )
    return "\n".join(lines)[:24000]


def owner_approval_snapshot(proposals: list[dict[str, Any]]) -> str:
    """Summarize pending owner decisions without applying any proposal."""
    if not proposals:
        return "当前没有等待主人处理的记忆提案。"
    lines = [f"PENDING OWNER DECISIONS  {len(proposals)}"]
    for proposal in proposals[:20]:
        operation = "CREATE" if proposal.get("operation") == "create" else "UPDATE"
        lines.extend([
            "",
            f"{operation}  {proposal.get('key', 'unknown')}  [{proposal.get('category', 'other')}]",
            f"APPROVAL ID  {proposal.get('approval_id', 'unknown')}",
            f"PROPOSED CONTENT  {str(proposal.get('content', ''))[:1000]}",
            f"CREATED  {proposal.get('created_at', 'unknown')}",
        ])
        if proposal.get("expected_content") is not None:
            lines.append(f"CURRENT CONTENT  {str(proposal.get('expected_content', ''))[:1000]}")
    return "\n".join(lines)[:16000]


def repair_approval_snapshot(repairs: list[dict[str, Any]]) -> str:
    """Render staged repair previews without exposing an execution action."""
    if not repairs:
        return "当前没有等待主人审阅的文件修复预览。"
    lines = [f"PENDING REPAIR REVIEWS  {len(repairs)}"]
    for item in repairs[:20]:
        lines.extend([
            "",
            f"REPAIR  {item.get('path', 'unknown')}  [{item.get('status', 'unknown')}]",
            f"APPROVAL ID  {item.get('approval_id', 'unknown')}",
            f"TEST TARGET  {item.get('test_target', 'unknown')}",
            f"OWNER COMMAND  {item.get('approval_command', 'not available')}",
            f"TASK CONTEXT  {item.get('task_context') or 'not linked'}",
            "",
            str(item.get("diff", "Diff unavailable"))[:12000],
            "",
            "注意：桌面端不会直接执行修复。只有完整审阅 diff 后，在本地终端输入 OWNER COMMAND 才会进入现有复核流程。",
        ])
    return "\n".join(lines)[:16000]


def owner_approval_history_snapshot(memory: Any, repair_events: list[dict[str, Any]]) -> str:
    """Combine durable memory decisions and repair decisions in chronological display."""
    lines = ["OWNER DECISION HISTORY"]
    try:
        for item in memory.fact_approval_history(limit=20):
            lines.append(
                f"MEMORY  {item.get('reviewed_at', 'unknown')}  {item.get('outcome', 'unknown')}  "
                f"{item.get('key', 'unknown')}  [{item.get('approval_id', 'unknown')}]"
            )
    except Exception as exc:
        lines.append(f"MEMORY HISTORY UNAVAILABLE  {type(exc).__name__}")
    for item in repair_events[-20:]:
        event = item.get("event")
        if event == "owner_repair_approval_decision":
            lines.append(
                f"REPAIR  {item.get('timestamp', 'unknown')}  {item.get('decision', 'unknown')}  "
                f"{item.get('path', 'unknown')}  [{item.get('approval_id', 'unknown')}]"
            )
        elif event == "repair_execution_completed":
            lines.append(
                f"REPAIR RESULT  {item.get('timestamp', 'unknown')}  {item.get('status', 'unknown')}  "
                f"{item.get('path', 'unknown')}"
            )
    return "\n".join(lines[:42])



def task_plan_summary(task: dict) -> str:
    """Render a persisted plan without implying that any step has been executed."""
    lines = [
        "JARVIS / TASK PLAN",
        f"GOAL  {task.get('goal', '未命名任务')}",
        f"ID  {task.get('id', 'unknown')}",
        f"PRIORITY  {str(task.get('priority', 'normal')).upper()}",
        f"STATUS  {str(task.get('status', 'pending')).upper()}",
        "",
    ]
    for step in task.get('steps', []):
        index = step.get('index', '?')
        dependencies = step.get('depends_on', [])
        suffix = f"  /  DEPENDS ON {', '.join(str(value) for value in dependencies)}" if dependencies else ""
        lines.append(f"{index}. {step.get('description', '未命名步骤')}{suffix}")
    lines.extend(["", "EXISTING PLAN REUSED" if task.get("_reused") else "PLAN SAVED / NOT EXECUTED", "主人审阅后再通过任务控制入口推进。"])
    return chr(10).join(lines)

def plan_revision_comparison_snapshot(comparison: dict) -> str:
    """Render a bounded, read-only owner-facing plan revision diff."""
    previous = comparison.get("previous", {})
    current = comparison.get("current", {})
    lines = ["JARVIS / PLAN REVISION COMPARISON",
             f"REVISION  {comparison.get('revision_id', 'unknown')}",
             f"PREVIOUS GOAL  {previous.get('goal', '')}",
             f"CURRENT GOAL  {current.get('goal', '')}",
             f"PREVIOUS PRIORITY  {previous.get('priority', 'normal')}",
             f"CURRENT PRIORITY  {current.get('priority', 'normal')}", "", "DIFFERENCES"]
    differences = comparison.get("differences", [])
    if not differences:
        lines.append("两个版本内容一致。")
    for item in differences:
        if item.get("field") == "step":
            lines.extend([f"STEP {item.get('index', '?')}",
                          f"  PREVIOUS  {item.get('previous') or '（无）'}",
                          f"  CURRENT   {item.get('current') or '（无）'}"])
        else:
            lines.append(f"{str(item.get('field', 'field')).upper()}  "
                         f"{item.get('previous')!r}  ->  {item.get('current')!r}")
    lines.extend(["", "只读对比；恢复历史版本需要主人明确确认，且不会执行计划。"])
    return "\n".join(lines)[:12000]


def pending_plan_review_snapshot(task_store: Any, limit: int = 100) -> list[dict]:
    """Return untouched pending plans eligible for owner review and editing."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError("limit 必须在 1 到 500 之间")
    eligible = []
    for task in task_store.list_tasks(limit=limit):
        steps = task.get("steps", [])
        if task.get("status") != "pending" or not steps:
            continue
        if all(
            step.get("status", "pending") == "pending"
            and not step.get("execution_attempts")
            for step in steps
        ):
            eligible.append(task)
    return eligible


class JarvisDesktop:
    """Small native desktop shell; model/tool work runs off the Tk event loop."""

    def __init__(self, root: Any, brain: Any, memory: Any, tools: Any):
        import tkinter as tk
        from tkinter import scrolledtext, ttk

        self.root = root
        self.brain = brain
        self.memory = memory
        self.tools = tools
        self.capabilities = CapabilityRegistry()
        self.evolution = Evolution()
        self._tk = tk
        self._queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self._busy = False
        self._closed = False
        self._pending_chat_tool_names: list[str] | None = None
        self._model_test_running = False
        self._browser_panel = BrowserPanel(root, tools, on_evidence=self._send_browser_evidence)
        self._document_delivery_panel = DocumentDeliveryPanel(root, tools)

        root.title("JARVIS V2")
        root.geometry("1180x820")
        root.minsize(820, 620)
        root.configure(bg="#07111f")

        style = ttk.Style(root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Jarvis.TFrame", background="#07111f")
        style.configure("Jarvis.TLabel", background="#07111f", foreground="#9bdcf5")
        style.configure(
            "Jarvis.TButton", padding=(16, 9), background="#075985",
            foreground="#ffffff",
        )
        style.map("Jarvis.TButton", background=[("active", "#0e7490")])

        shell = ttk.Frame(root, style="Jarvis.TFrame", padding=18)
        shell.pack(fill="both", expand=True)
        header = ttk.Frame(shell, style="Jarvis.TFrame")
        header.pack(fill="x", pady=(0, 12))
        ttk.Label(
            header, text="JARVIS", font=("Segoe UI Semibold", 20),
            style="Jarvis.TLabel",
        ).pack(side="left")
        ttk.Label(
            header, text="PRIVATE INTELLIGENCE", font=("Segoe UI", 9),
            style="Jarvis.TLabel",
        ).pack(side="left", padx=(12, 0), pady=(8, 0))
        self.model_test_button = ttk.Button(
            header, text="MODEL TEST", style="Jarvis.TButton",
            command=self._test_model_connection,
        )
        self.model_test_button.pack(side="right", padx=(0, 8))
        self.local_model_button = ttk.Button(
            header, text="本地模型", style="Jarvis.TButton",
            command=lambda: open_local_model_panel(self.root),
        )
        self.local_model_button.pack(side="right", padx=(0, 8))
        ttk.Button(
            header, text="DOCS", style="Jarvis.TButton",
            command=self._open_document_delivery_panel,
        ).pack(side="right", padx=(0, 8))
        ttk.Button(
            header, text="BROWSER", style="Jarvis.TButton",
            command=self._open_browser_panel,
        ).pack(side="right")
        self.recovery_button = ttk.Button(
            header, text="RECOVERY", style="Jarvis.TButton",
            command=self._show_startup_recovery_center,
        )
        self.recovery_button.pack(side="right", padx=(0, 8))
        hud = ttk.Frame(shell, style="Jarvis.TFrame")
        hud.pack(fill="x", pady=(0, 12))
        self.hud = tk.Canvas(hud, height=190, bg="#07111f",
                             highlightthickness=1, highlightbackground="#164e63")
        self.hud.pack(side="left", fill="both", expand=True)
        self.hud.bind("<Configure>", lambda _event: self._draw_hud())
        telemetry = ttk.Frame(hud, style="Jarvis.TFrame", padding=(14, 8))
        telemetry.pack(side="right", fill="y")
        ttk.Label(telemetry, text="SYSTEM TELEMETRY", font=("Segoe UI", 9, "bold"),
                  style="Jarvis.TLabel").pack(anchor="w", pady=(2, 10))
        self.mode_value = ttk.Label(telemetry, text="STANDBY", font=("Consolas", 11),
                                    style="Jarvis.TLabel")
        self.mode_value.pack(anchor="w", pady=3)
        ttk.Label(telemetry, text="MEMORY", font=("Segoe UI", 8),
                  style="Jarvis.TLabel").pack(anchor="w", pady=(10, 0))
        ttk.Label(telemetry, text="LOCAL / PERSISTENT", font=("Consolas", 8),
                  style="Jarvis.TLabel").pack(anchor="w", pady=2)
        ttk.Label(telemetry, text="CONTROL", font=("Segoe UI", 8),
                  style="Jarvis.TLabel").pack(anchor="w", pady=(10, 0))
        ttk.Label(telemetry, text="OWNER DIRECTED", font=("Consolas", 8),
                  style="Jarvis.TLabel").pack(anchor="w", pady=2)
        self.status = ttk.Label(shell, text=startup_message(brain, memory),
                                style="Jarvis.TLabel", justify="left")
        self.status.pack(fill="x", pady=(0, 10))

        dashboard = ttk.Frame(shell, style="Jarvis.TFrame")
        dashboard.pack(fill="x", pady=(0, 10))
        task_card = ttk.Frame(dashboard, style="Jarvis.TFrame", padding=(10, 7))
        task_card.pack(side="left", fill="both", expand=True, padx=(0, 6))
        task_heading = ttk.Frame(task_card, style="Jarvis.TFrame")
        task_heading.pack(fill="x")
        ttk.Label(task_heading, text="RECENT TASKS  /  PERSISTENT", font=("Consolas", 9, "bold"),
                  style="Jarvis.TLabel").pack(side="left", anchor="w")
        ttk.Button(task_heading, text="规划任务", style="Jarvis.TButton",
                   command=self._open_task_planner).pack(side="right", padx=(6, 0))
        ttk.Button(task_heading, text="审阅 / 修改计划", style="Jarvis.TButton",
                   command=self._open_plan_review).pack(side="right", padx=(6, 0))
        ttk.Button(task_heading, text="任务生命周期", style="Jarvis.TButton",
                   command=self._show_task_lifecycle).pack(side="right", padx=(6, 0))
        ttk.Button(task_heading, text="全局活动", style="Jarvis.TButton",
                   command=self._show_global_activity).pack(side="right", padx=(6, 0))
        ttk.Button(task_heading, text="任务调度", style="Jarvis.TButton",
                   command=self._show_task_scheduler).pack(side="right", padx=(6, 0))
        ttk.Button(task_heading, text="Brain 计划提案", style="Jarvis.TButton",
                   command=self._show_task_plan_proposals).pack(side="right", padx=(6, 0))
        ttk.Button(task_heading, text="最近任务详情", style="Jarvis.TButton",
                   command=self._show_latest_task_detail).pack(side="right", padx=(6, 0))
        ttk.Button(task_heading, text="刷新", style="Jarvis.TButton",
                   command=self._refresh_dashboard).pack(side="right")
        self.tasks_value = ttk.Label(task_card, text="读取任务…", style="Jarvis.TLabel",
                                     justify="left", wraplength=460)
        self.tasks_value.pack(anchor="w", fill="x", pady=(5, 0))
        self.recovery_summary_value = ttk.Label(
            task_card, text="", style="Jarvis.TLabel",
            justify="left", wraplength=460, font=("Consolas", 8),
        )
        self.recovery_summary_value.pack(anchor="w", fill="x", pady=(5, 0))
        self.operations_value = ttk.Label(
            task_card, text="", style="Jarvis.TLabel",
            justify="left", wraplength=460, font=("Consolas", 8),
        )
        self.operations_value.pack(anchor="w", fill="x", pady=(8, 0))
        self.tool_activity_value = ttk.Label(
            task_card, text="", style="Jarvis.TLabel", justify="left",
            wraplength=460, font=("Consolas", 8),
        )
        self.tool_activity_value.pack(anchor="w", fill="x", pady=(7, 0))
        intelligence_card = ttk.Frame(dashboard, style="Jarvis.TFrame", padding=(10, 7))
        intelligence_card.pack(side="left", fill="both", expand=True, padx=(6, 0))
        intelligence_heading = ttk.Frame(intelligence_card, style="Jarvis.TFrame")
        intelligence_heading.pack(fill="x")
        ttk.Label(intelligence_heading, text="CAPABILITIES  /  MEMORY", font=("Consolas", 9, "bold"),
                  style="Jarvis.TLabel").pack(side="left", anchor="w")
        ttk.Button(intelligence_heading, text="主人审批", style="Jarvis.TButton",
                   command=self._show_owner_approval_center).pack(side="right", padx=(6, 0))
        ttk.Button(intelligence_heading, text="记忆详情", style="Jarvis.TButton",
                   command=self._show_memory_detail).pack(side="right", padx=(6, 0))
        ttk.Button(intelligence_heading, text="能力详情", style="Jarvis.TButton",
                   command=self._show_capability_center).pack(side="right")
        self.capabilities_value = ttk.Label(intelligence_card, text="读取能力…", style="Jarvis.TLabel",
                                            justify="left", wraplength=460)
        self.capabilities_value.pack(anchor="w", fill="x", pady=(5, 0))
        self.growth_value = ttk.Label(
            intelligence_card, text="", style="Jarvis.TLabel", justify="left",
            wraplength=460, font=("Consolas", 8),
        )
        self.growth_value.pack(anchor="w", fill="x", pady=(7, 0))
        self.memory_value = ttk.Label(intelligence_card, text="", style="Jarvis.TLabel")
        self.memory_value.pack(anchor="w", pady=(5, 0))
        self.owner_queue_value = ttk.Label(intelligence_card, text="", style="Jarvis.TLabel",
                                           font=("Consolas", 9, "bold"))
        self.owner_queue_value.pack(anchor="w", pady=(5, 0))
        self.activity_value = ttk.Label(
            intelligence_card, text="", style="Jarvis.TLabel",
            justify="left", wraplength=460, font=("Consolas", 8),
        )
        self.activity_value.pack(anchor="w", pady=(8, 0))
        self.model_value = ttk.Label(
            intelligence_card, text="", style="Jarvis.TLabel",
            justify="left", wraplength=460, font=("Consolas", 8),
        )
        self.model_value.pack(anchor="w", pady=(5, 0))
        self._refresh_dashboard()

        self._hud_state = "STANDBY"
        self._draw_hud()

        self.transcript = scrolledtext.ScrolledText(
            shell, wrap="word", state="disabled", height=20,
            bg="#081827", fg="#d8f3ff", insertbackground="#ffffff",
            relief="flat", borderwidth=0, padx=14, pady=14,
            font=("Segoe UI", 10),
        )
        self.transcript.pack(fill="both", expand=True)
        self.transcript.tag_configure("owner", foreground="#93c5fd", spacing1=10)
        self.transcript.tag_configure("jarvis", foreground="#86efac", spacing1=10)
        self.transcript.tag_configure("system", foreground="#9ca3af", spacing1=8)
        self._append("system", "会话已就绪。直接输入问题即可；对话会保存到本地长期记忆。")

        composer = ttk.Frame(shell, style="Jarvis.TFrame")
        composer.pack(fill="x", pady=(12, 0))
        self.input = tk.Entry(
            composer, font=("Segoe UI", 11), relief="flat",
            bg="#102638", fg="#e0f7ff", insertbackground="#ffffff",
        )
        self.input.pack(side="left", fill="x", expand=True, ipady=12, padx=(0, 10))
        self.send_button = ttk.Button(
            composer, text="发送", style="Jarvis.TButton", command=self.send,
        )
        self.send_button.pack(side="right")
        self.input.bind("<Return>", self._on_return)
        self.input.focus_set()
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._poll_queue()

    def _open_document_delivery_panel(self) -> None:
        """Open the owner-only document diff and approval panel."""
        self._document_delivery_panel.open()

    def _test_model_connection(self) -> None:
        """Run an explicit owner-triggered model probe without blocking the UI."""
        if self._model_test_running or self._busy:
            return
        self._model_test_running = True
        self.model_test_button.configure(state="disabled")
        self.send_button.configure(state="disabled")
        self.status.configure(text="正在测试模型连接；本次会发送一条最小测试请求…")

        def work() -> None:
            try:
                result = self.brain.test_connection()
            except Exception as exc:
                result = f"模型连接测试失败：{type(exc).__name__}: {exc}"
            self._queue.put(("model_test", result))

        threading.Thread(
            target=work, name="jarvis-model-connection-test", daemon=True,
        ).start()

    def _open_browser_panel(self) -> None:
        """Open the dedicated browser panel without blocking the chat HUD."""
        self._browser_panel.open()

    def _refresh_dashboard(self) -> None:
        """Refresh local read-only panels; never perform model or tool work here."""
        snapshot = dashboard_snapshot(
            self.tools.task_store, self.capabilities, self.memory, self.brain
        )
        self.tasks_value.configure(text=snapshot["tasks"])
        self.operations_value.configure(text=snapshot["operations"])
        self.tool_activity_value.configure(text=snapshot["tool_activity"])
        self.capabilities_value.configure(text=snapshot["capabilities"])
        self.growth_value.configure(text=snapshot["growth"])
        self.memory_value.configure(text=snapshot["memory"])
        self.owner_queue_value.configure(text=snapshot["owner_queue"])
        self.activity_value.configure(text=snapshot["activity"])
        self.model_value.configure(text=snapshot["model"])
        self._refresh_recovery_status()


    def _refresh_recovery_status(self) -> list[dict]:
        """Read unfinished attempts and update the startup recovery indicator."""
        try:
            attempts = self.tools.task_store.list_unfinished_attempts()
        except (ValueError, OSError, RuntimeError) as exc:
            self.recovery_button.configure(text="RECOVERY (?)")
            self.recovery_button.configure(state="normal")
            self.recovery_summary_value.configure(
                text="无法读取未结束执行记录；请打开恢复中心检查任务存储。"
            )
            return []
        self.recovery_button.configure(text=f"RECOVERY ({len(attempts)})")
        self.recovery_summary_value.configure(
            text=format_startup_recovery_summary(attempts)
        )
        return attempts

    def _show_startup_recovery_center(self) -> None:
        """Show persisted unfinished attempts for explicit owner review only."""
        from tkinter import messagebox, ttk

        try:
            attempts = self.tools.task_store.list_unfinished_attempts()
        except (ValueError, OSError, RuntimeError) as exc:
            messagebox.showerror(
                "JARVIS / RECOVERY",
                f"读取遗留执行记录失败：{type(exc).__name__}: {exc}",
                parent=self.root,
            )
            return

        popup = self._tk.Toplevel(self.root)
        popup.title("JARVIS / STARTUP RECOVERY CENTER")
        popup.geometry("980x600")
        popup.configure(bg="#07111f")
        panel = ttk.Frame(popup, style="Jarvis.TFrame", padding=14)
        panel.pack(fill="both", expand=True)
        ttk.Label(
            panel, text="STARTUP RECOVERY / OWNER REVIEW",
            style="Jarvis.TLabel", font=("Consolas", 12, "bold"),
        ).pack(anchor="w")
        ttk.Label(
            panel,
            text=(
                "启动检查只读取持久化记录，不会自动中断、重试或完成任务。"
                "running 不代表原进程仍在运行；标记中断前必须由主人核实原进程已停止，"
                "并检查文件、网页、网络请求等外部状态。"
            ),
            style="Jarvis.TLabel", wraplength=920, justify="left",
        ).pack(anchor="w", pady=(6, 12))
        body = ttk.Frame(panel, style="Jarvis.TFrame")
        body.pack(fill="both", expand=True)
        choices = self._tk.Listbox(
            body, width=58, bg="#081827", fg="#d8f3ff",
            selectbackground="#075985", relief="flat", exportselection=False,
        )
        choices.pack(side="left", fill="y", padx=(0, 12))
        detail = self._tk.Text(
            body, wrap="word", bg="#081827", fg="#d8f3ff",
            relief="flat", padx=12, pady=12,
        )
        detail.pack(side="left", fill="both", expand=True)
        detail.configure(state="disabled")
        feedback = ttk.Label(panel, text="", style="Jarvis.TLabel")
        feedback.pack(anchor="w", pady=(8, 0))

        def show_selected(_event: Any = None) -> None:
            selected = choices.curselection()
            if not selected or selected[0] >= len(attempts):
                return
            detail.configure(state="normal")
            detail.delete("1.0", "end")
            detail.insert("1.0", format_unfinished_attempts_review([attempts[selected[0]]]))
            detail.configure(state="disabled")

        def refresh() -> None:
            nonlocal attempts
            try:
                attempts = self.tools.task_store.list_unfinished_attempts()
            except (ValueError, OSError, RuntimeError) as exc:
                feedback.configure(text=f"刷新失败：{type(exc).__name__}")
                return
            choices.delete(0, "end")
            for item in attempts:
                choices.insert(
                    "end",
                    f"TASK {item.get('task_id')} / STEP {item.get('step_index')} "
                    f"/ {item.get('started_at', '')}",
                )
            if attempts:
                choices.selection_set(0)
                show_selected()
            else:
                detail.configure(state="normal")
                detail.delete("1.0", "end")
                detail.insert("1.0", "没有遗留的未结束执行记录。")
                detail.configure(state="disabled")
            feedback.configure(text=f"未结束记录：{len(attempts)}")
            self._refresh_recovery_status()

        def mark_interrupted() -> None:
            selected = choices.curselection()
            if not selected or selected[0] >= len(attempts):
                return
            item = attempts[selected[0]]
            if not messagebox.askyesno(
                "确认中断执行记录",
                f"任务：{item.get('goal', '')}\n步骤：{item.get('step_index')} "
                f"{item.get('step_description', '')}\n尝试：{item.get('id')}\n\n"
                "请确认原执行进程已经停止，并已核对相关外部状态。"
                "确认后只会标记 interrupted，不会重试或完成任务。",
                parent=popup,
            ):
                return
            try:
                self.tools.task_store.interrupt_step_attempt(
                    item["task_id"], item["step_index"], item["id"],
                    "主人在启动恢复中心核实原执行进程已停止，并确认本次仅标记 interrupted；未自动重试。",
                )
                feedback.configure(text="已标记 interrupted；任务步骤仍未完成。")
                refresh()
            except (ValueError, OSError, RuntimeError) as exc:
                messagebox.showerror(
                    "JARVIS / RECOVERY",
                    f"标记中断失败：{type(exc).__name__}: {exc}",
                    parent=popup,
                )

        choices.bind("<<ListboxSelect>>", show_selected)
        controls = ttk.Frame(panel, style="Jarvis.TFrame")
        controls.pack(fill="x", pady=(10, 0))
        ttk.Button(controls, text="刷新", command=refresh).pack(side="left")
        ttk.Button(
            controls, text="确认进程已停止并标记中断",
            command=mark_interrupted,
        ).pack(side="right")
        refresh()

    def _show_detail_window(self, title: str, content: str) -> None:
        from tkinter import scrolledtext, ttk
        window = self._tk.Toplevel(self.root)
        window.title(title)
        window.geometry("760x620")
        window.configure(bg="#07111f")
        view = scrolledtext.ScrolledText(window, wrap="word", bg="#081827", fg="#d8f3ff",
            insertbackground="#ffffff", relief="flat", padx=16, pady=14, font=("Consolas", 10))
        view.pack(fill="both", expand=True, padx=12, pady=12)
        view.insert("1.0", content)
        view.configure(state="disabled")
        ttk.Button(window, text="关闭", command=window.destroy).pack(anchor="e", padx=12, pady=(0, 12))

    def _open_task_planner(self) -> None:
        from tkinter import messagebox, ttk

        if self._busy:
            messagebox.showinfo("JARVIS", "当前请求尚未完成，请稍后再规划任务。")
            return
        if not getattr(self.brain, "is_configured", False):
            messagebox.showwarning("JARVIS", "请先配置模型连接，再使用自然语言任务规划。")
            return
        window = self._tk.Toplevel(self.root)
        self._plan_window = window
        window.title("JARVIS / NATURAL LANGUAGE TASK PLANNER")
        window.geometry("680x360")
        window.configure(bg="#07111f")
        shell = ttk.Frame(window, style="Jarvis.TFrame", padding=16)
        shell.pack(fill="both", expand=True)
        ttk.Label(shell, text="DEFINE THE OBJECTIVE", style="Jarvis.TLabel",
                  font=("Consolas", 11, "bold")).pack(anchor="w")
        ttk.Label(shell, text="描述你希望 JARVIS 完成的目标。模型只生成并保存计划，不会自动执行。",
                  style="Jarvis.TLabel").pack(anchor="w", pady=(6, 12))
        goal = self._tk.Text(shell, height=7, wrap="word", bg="#081827", fg="#d8f3ff",
                             insertbackground="#ffffff", relief="flat", padx=10, pady=10)
        goal.pack(fill="both", expand=True)
        goal.focus_set()
        submit = ttk.Button(shell, text="生成并保存计划", style="Jarvis.TButton")
        submit.pack(anchor="e", pady=(12, 0))

        def generate() -> None:
            objective = goal.get("1.0", "end").strip()
            if not objective:
                messagebox.showwarning("JARVIS", "请先输入任务目标。", parent=window)
                return
            submit.configure(state="disabled")
            goal.configure(state="disabled")
            self._busy = True
            self.send_button.configure(state="disabled")
            self.status.configure(text="JARVIS 正在分析目标并构建任务依赖…")
            self._hud_state = "ANALYZING"
            self.mode_value.configure(text=self._hud_state)
            self._draw_hud()

            def work() -> None:
                try:
                    task = create_task_plan(self.brain, self.tools.task_store, objective)
                    self._queue.put(("task_plan", task_plan_summary(task)))
                except Exception as exc:
                    self._queue.put(("error", f"任务规划失败：{type(exc).__name__}: {exc}"))

            threading.Thread(target=work, name="jarvis-task-planner", daemon=True).start()

        submit.configure(command=generate)
        window.protocol("WM_DELETE_WINDOW", lambda: None)

    def _open_plan_review(self) -> None:
        from tkinter import messagebox, ttk

        window = self._tk.Toplevel(self.root)
        window.title("JARVIS / OWNER PLAN REVIEW")
        window.geometry("920x660")
        window.configure(bg="#07111f")
        shell = ttk.Frame(window, style="Jarvis.TFrame", padding=14)
        shell.pack(fill="both", expand=True)
        ttk.Label(shell, text="OWNER PLAN REVIEW  /  PENDING ONLY",
                  style="Jarvis.TLabel", font=("Consolas", 11, "bold")).pack(anchor="w")
        ttk.Label(shell, text="仅展示尚未开始且没有执行尝试的计划。每行一个步骤；可选格式：步骤描述 | depends: 1,2",
                  style="Jarvis.TLabel").pack(anchor="w", pady=(5, 10))
        body = ttk.Frame(shell, style="Jarvis.TFrame")
        body.pack(fill="both", expand=True)
        left = ttk.Frame(body, style="Jarvis.TFrame")
        left.pack(side="left", fill="y", padx=(0, 12))
        listing = self._tk.Listbox(left, width=34, bg="#081827", fg="#d8f3ff",
                                   selectbackground="#075985", relief="flat")
        listing.pack(fill="y", expand=True)
        right = ttk.Frame(body, style="Jarvis.TFrame")
        right.pack(side="left", fill="both", expand=True)
        ttk.Label(right, text="OBJECTIVE", style="Jarvis.TLabel").pack(anchor="w")
        objective = self._tk.Entry(right, bg="#102638", fg="#e0f7ff",
                                   insertbackground="#ffffff", relief="flat")
        objective.pack(fill="x", pady=(4, 10), ipady=7)
        ttk.Label(right, text="PRIORITY", style="Jarvis.TLabel").pack(anchor="w")
        priority = ttk.Combobox(right, values=("urgent", "high", "normal", "low"), state="readonly")
        priority.pack(fill="x", pady=(4, 10))
        ttk.Label(right, text="STEPS / DEPENDENCIES", style="Jarvis.TLabel").pack(anchor="w")
        steps_editor = self._tk.Text(right, height=16, wrap="word", bg="#081827",
                                     fg="#d8f3ff", insertbackground="#ffffff",
                                     relief="flat", padx=9, pady=9)
        steps_editor.pack(fill="both", expand=True, pady=(4, 10))
        current: list[dict] = []

        def load_selected(_event: Any = None) -> None:
            selection = listing.curselection()
            if not selection:
                return
            task = current[selection[0]]
            objective.delete(0, "end")
            objective.insert(0, task.get("goal", ""))
            priority.set(task.get("priority", "normal"))
            steps_editor.delete("1.0", "end")
            for step in task.get("steps", []):
                deps = step.get("depends_on", [])
                suffix = f" | depends: {','.join(str(value) for value in deps)}" if deps else ""
                steps_editor.insert("end", f"{step.get('description', '')}{suffix}\n")

        def refresh(selected_id: str | None = None) -> None:
            current.clear()
            current.extend(pending_plan_review_snapshot(self.tools.task_store))
            listing.delete(0, "end")
            for task in current:
                listing.insert("end", f"{task.get('goal', '未命名')}  [{task.get('id', '')}]")
            if current:
                index = next((i for i, task in enumerate(current) if task.get("id") == selected_id), 0)
                listing.selection_set(index)
                load_selected()
            else:
                objective.delete(0, "end")
                priority.set("")
                steps_editor.delete("1.0", "end")

        def show_history() -> None:
            selection = listing.curselection()
            if not selection:
                messagebox.showinfo("JARVIS", "请先选择一个计划。", parent=window)
                return
            task = current[selection[0]]
            history = list(reversed(task.get("plan_revision_history", [])))
            if not history:
                messagebox.showinfo("JARVIS", "该计划暂无历史版本。", parent=window)
                return
            history_window = self._tk.Toplevel(window)
            history_window.title("JARVIS / REVISION ARCHIVE")
            history_window.geometry("820x620")
            history_window.configure(bg="#07111f")
            panel = ttk.Frame(history_window, style="Jarvis.TFrame", padding=12)
            panel.pack(fill="both", expand=True)
            ttk.Label(panel, text="REVISION ARCHIVE  /  COMPARE & RESTORE",
                      style="Jarvis.TLabel", font=("Consolas", 10, "bold")).pack(anchor="w")
            ttk.Label(panel, text="选择历史版本查看差异；恢复前会再次确认。",
                      style="Jarvis.TLabel").pack(anchor="w", pady=(4, 8))
            revision_list = self._tk.Listbox(panel, height=7, bg="#081827", fg="#d8f3ff",
                                             selectbackground="#075985", relief="flat")
            revision_list.pack(fill="x")
            for revision in history:
                revision_list.insert("end", f"{revision.get('revision_id', '?')}  |  "
                                     f"{revision.get('at', '')}  |  {revision.get('goal', '')}")
            diff_view = self._tk.Text(panel, wrap="word", bg="#081827", fg="#d8f3ff",
                                      relief="flat", padx=10, pady=10)
            diff_view.pack(fill="both", expand=True, pady=(8, 10))
            selected_revision: list[dict | None] = [None]

            def render_comparison(_event: Any = None) -> None:
                chosen = revision_list.curselection()
                if not chosen:
                    return
                revision = history[chosen[0]]
                selected_revision[0] = revision
                try:
                    comparison = self.tools.task_store.compare_plan_revision(
                        task["id"], revision.get("revision_id", ""),
                    )
                    content = plan_revision_comparison_snapshot(comparison)
                except (ValueError, OSError) as exc:
                    content = f"版本对比失败：{exc}"
                diff_view.configure(state="normal")
                diff_view.delete("1.0", "end")
                diff_view.insert("1.0", content)
                diff_view.configure(state="disabled")

            def restore_selected() -> None:
                revision = selected_revision[0]
                if revision is None:
                    messagebox.showinfo("JARVIS", "请先选择一个历史版本。", parent=history_window)
                    return
                if not messagebox.askyesno(
                    "确认恢复历史版本",
                    "确认将所选历史版本恢复为当前计划？当前版本会先归档。\n\n"
                    "仅允许尚未开始的计划；恢复不会执行任何步骤。",
                    parent=history_window,
                ):
                    return
                try:
                    restored = self.tools.task_store.restore_plan_revision(
                        task["id"], revision.get("revision_id", ""),
                    )
                except (ValueError, OSError) as exc:
                    messagebox.showerror("JARVIS", f"历史版本恢复失败：{exc}", parent=history_window)
                    refresh(task["id"])
                    return
                history_window.destroy()
                self._refresh_dashboard()
                refresh(restored["id"])
                messagebox.showinfo("JARVIS", "历史版本已恢复；当前计划仍未执行。", parent=window)

            revision_list.bind("<<ListboxSelect>>", render_comparison)
            controls = ttk.Frame(panel, style="Jarvis.TFrame")
            controls.pack(fill="x")
            ttk.Button(controls, text="重新对比", command=render_comparison).pack(side="left")
            ttk.Button(controls, text="确认恢复所选版本", style="Jarvis.TButton",
                       command=restore_selected).pack(side="right")
            revision_list.selection_set(0)
            render_comparison()

        def save_revision() -> None:
            selection = listing.curselection()
            if not selection:
                messagebox.showinfo("JARVIS", "请先选择一个计划。", parent=window)
                return
            goal_text = objective.get().strip()
            parsed_steps: list[str] = []
            dependencies: dict[int, list[int]] = {}
            for raw in steps_editor.get("1.0", "end").splitlines():
                line = raw.strip()
                if not line:
                    continue
                description, dep_values = line, []
                if "| depends:" in line.lower():
                    description, dep_text = line.rsplit("|", 1)
                    if not dep_text.strip().lower().startswith("depends:"):
                        messagebox.showwarning("JARVIS", f"依赖格式无效：{line}", parent=window)
                        return
                    try:
                        dep_values = [int(value.strip()) for value in dep_text.split(":", 1)[1].split(",")
                                      if value.strip()]
                    except ValueError:
                        messagebox.showwarning("JARVIS", f"依赖编号必须是整数：{line}", parent=window)
                        return
                description = description.strip()
                if not description:
                    messagebox.showwarning("JARVIS", "步骤描述不能为空。", parent=window)
                    return
                parsed_steps.append(description)
                if dep_values:
                    dependencies[len(parsed_steps)] = dep_values
            if not goal_text or not parsed_steps:
                messagebox.showwarning("JARVIS", "目标和至少一个步骤不能为空。", parent=window)
                return
            task = current[selection[0]]
            if not messagebox.askyesno("确认修改计划",
                    "确认保存这份计划修改？旧版本会保留在历史中。\n\n此操作只修改计划，不会执行任何步骤。",
                    parent=window):
                return
            try:
                revised = self.tools.task_store.revise_pending_task(
                    task["id"], goal_text, parsed_steps, priority.get() or "normal",
                    step_dependencies=dependencies,
                )
            except (ValueError, OSError) as exc:
                messagebox.showerror("JARVIS", f"计划修改失败：{exc}", parent=window)
                refresh(task["id"])
                return
            self._refresh_dashboard()
            refresh(revised["id"])
            messagebox.showinfo("JARVIS", "计划已保存，旧版本已归档。任务尚未执行。", parent=window)

        listing.bind("<<ListboxSelect>>", load_selected)
        actions = ttk.Frame(shell, style="Jarvis.TFrame")
        actions.pack(fill="x", pady=(12, 0))
        ttk.Button(actions, text="查看版本历史", command=show_history).pack(side="left")
        ttk.Button(actions, text="重新读取", command=lambda: refresh()).pack(side="left", padx=8)
        ttk.Button(actions, text="保存修改", style="Jarvis.TButton", command=save_revision).pack(side="right")
        refresh()

    def _show_global_activity(self) -> None:
        """Show a read-only cross-task activity feed from persisted task history."""
        from tkinter import ttk

        try:
            tasks = self.tools.task_store.list_tasks(limit=50)
            events = task_activity_feed(tasks, limit=200)
        except Exception as exc:
            self._show_detail_window(
                "JARVIS / GLOBAL ACTIVITY",
                f"活动时间线暂不可读：{type(exc).__name__}",
            )
            return

        window = self._tk.Toplevel(self.root)
        window.title("JARVIS / GLOBAL ACTIVITY")
        window.geometry("980x640")
        window.configure(bg="#07111f")
        panel = ttk.Frame(window, style="Jarvis.TFrame", padding=12)
        panel.pack(fill="both", expand=True)
        heading = ttk.Label(
            panel, text=f"GLOBAL ACTIVITY  /  {len(events)} EVENTS",
            style="Jarvis.TLabel", font=("Consolas", 11, "bold"),
        )
        heading.pack(anchor="w", pady=(0, 8))
        controls = ttk.Frame(panel, style="Jarvis.TFrame")
        controls.pack(fill="x", pady=(0, 8))
        filter_var = self._tk.StringVar(value="all")
        filter_picker = ttk.Combobox(
            controls, textvariable=filter_var, width=12, state="readonly",
            values=("all", "owner", "attempt", "evidence", "tool", "plan", "status"),
        )
        filter_picker.pack(side="left", padx=(0, 8))
        query_var = self._tk.StringVar(value="")
        query_entry = ttk.Entry(controls, textvariable=query_var, width=34)
        query_entry.pack(side="left", padx=(0, 8))
        listing_frame = ttk.Frame(panel, style="Jarvis.TFrame")
        listing_frame.pack(fill="both", expand=True, pady=(0, 8))
        listing = self._tk.Listbox(
            listing_frame, height=13, bg="#081827", fg="#d8f3ff",
            selectbackground="#075985", relief="flat",
            font=("Consolas", 9), exportselection=False,
        )
        scrollbar = ttk.Scrollbar(listing_frame, orient="vertical", command=listing.yview)
        listing.configure(yscrollcommand=scrollbar.set)
        listing.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        detail = self._tk.Text(
            panel, wrap="word", bg="#081827", fg="#d8f3ff",
            insertbackground="#ffffff", relief="flat",
            padx=12, pady=12, font=("Consolas", 9), height=9,
        )
        detail.pack(fill="both", expand=True)
        detail.configure(state="disabled")
        colors = {
            "owner": "#f6c85f", "evidence": "#70d6ff", "tool": "#80ed99",
            "attempt": "#a0c4ff", "plan": "#cdb4db", "status": "#d8f3ff",
        }
        visible: list[dict[str, Any]] = []

        def show_event(_event: Any = None) -> None:
            selection = listing.curselection()
            if not selection or selection[0] >= len(visible):
                return
            item = visible[selection[0]]
            content = (
                f"TASK  {item['task_goal']}\\n"
                f"TASK ID  {item['task_id']}\\n"
                f"EVENT TYPE  {item['event_type']}\\n"
                f"TIMESTAMP  {item['timestamp']}\\n"
                f"STEP  {item['step_index'] if item['step_index'] is not None else 'task-level'}\\n"
                f"EVIDENCE HINTS  {', '.join(item['evidence_refs']) or 'none'}\\n\\n"
                f"{item['detail']}\\n\\n"
                "READ-ONLY FEED / event timestamps are shown only when persisted."
            )
            detail.configure(state="normal")
            detail.delete("1.0", "end")
            detail.insert("1.0", content)
            detail.configure(state="disabled")

        def refresh(*_args: Any) -> None:
            category = filter_var.get()
            needle = query_var.get().strip().casefold()
            visible.clear()
            visible.extend(
                item for item in events
                if (category == "all" or item["event_type"] == category)
                and (not needle or needle in " ".join(
                    str(item.get(key, "")) for key in
                    ("task_id", "task_goal", "title", "detail", "timestamp", "event_type")
                ).casefold())
            )
            listing.delete(0, "end")
            for item in visible:
                listing.insert(
                    "end",
                    f"[{item['event_type'].upper()}] {item['timestamp']}  "
                    f"{item['task_goal'][:42]}  /  {item['title'][:70]}",
                )
                listing.itemconfig("end", foreground=colors.get(item["event_type"], "#d8f3ff"))
            heading.configure(text=f"GLOBAL ACTIVITY  /  {len(visible)} OF {len(events)} EVENTS")
            if visible:
                listing.selection_set(0)
                show_event()
            else:
                detail.configure(state="normal")
                detail.delete("1.0", "end")
                detail.insert("1.0", "没有符合当前筛选条件的活动记录。")
                detail.configure(state="disabled")

        def open_task() -> None:
            selection = listing.curselection()
            if not selection:
                return
            item = visible[selection[0]]
            try:
                task = self.tools.task_store.get(item["task_id"])
                self._show_detail_window(
                    "JARVIS / GLOBAL ACTIVITY / TASK DETAIL",
                    task_detail_snapshot(task),
                )
            except Exception as exc:
                self._show_detail_window(
                    "JARVIS / GLOBAL ACTIVITY",
                    f"任务详情暂不可读：{type(exc).__name__}",
                )

        listing.bind("<<ListboxSelect>>", show_event)
        filter_picker.bind("<<ComboboxSelected>>", refresh)
        query_entry.bind("<Return>", refresh)
        ttk.Button(controls, text="搜索", style="Jarvis.TButton",
                   command=refresh).pack(side="left", padx=(0, 8))
        ttk.Button(controls, text="打开任务详情", style="Jarvis.TButton",
                   command=open_task).pack(side="left")
        refresh()

    def _show_task_lifecycle(self) -> None:
        content = task_lifecycle_snapshot(self.tools.task_store)
        self._show_detail_window("JARVIS / TASK LIFECYCLE", content)

    def _show_task_plan_proposals(self) -> None:
        """Review persisted Brain plan proposals and apply only explicit owner approvals."""
        from tkinter import messagebox, simpledialog, ttk

        window = self._tk.Toplevel(self.root)
        window.title("JARVIS / BRAIN PLAN PROPOSALS")
        window.geometry("1080x720")
        window.configure(bg="#07111f")
        shell = ttk.Frame(window, style="Jarvis.TFrame", padding=14)
        shell.pack(fill="both", expand=True)
        ttk.Label(
            shell, text="BRAIN PLAN PROPOSALS  /  OWNER REVIEW",
            style="Jarvis.TLabel", font=("Consolas", 11, "bold"),
        ).pack(anchor="w")
        ttk.Label(
            shell,
            text="展示 Brain 的计划调整提案和执行后判断。revise_plan 可追加计划步骤；带有 evidence_steps 的 gather_evidence 可追加只读证据收集步骤，均须主人明确批准且不会自动执行。ask_owner 可由主人提交一个明确回答，保存后供 Brain 后续判断参考，不会改变计划或授予额外权限。",
            style="Jarvis.TLabel",
        ).pack(anchor="w", pady=(4, 10))
        body = ttk.Frame(shell, style="Jarvis.TFrame")
        body.pack(fill="both", expand=True)
        listing = self._tk.Listbox(
            body, width=48, bg="#081827", fg="#d8f3ff",
            selectbackground="#075985", relief="flat",
            font=("Consolas", 9), exportselection=False,
        )
        listing.pack(side="left", fill="y", padx=(0, 12))
        right = ttk.Frame(body, style="Jarvis.TFrame")
        right.pack(side="left", fill="both", expand=True)
        detail = self._tk.Text(
            right, wrap="word", bg="#081827", fg="#d8f3ff",
            relief="flat", padx=12, pady=12, font=("Consolas", 9),
        )
        detail.pack(fill="both", expand=True)
        detail.configure(state="disabled")
        ttk.Label(right, text="主人审阅说明（批准步骤至少 10 字；回答 Brain 问题至少 3 字）", style="Jarvis.TLabel").pack(anchor="w", pady=(8, 3))
        note = self._tk.Text(
            right, height=4, wrap="word", bg="#081827", fg="#d8f3ff",
            insertbackground="#ffffff", relief="flat", padx=8, pady=8,
            font=("Consolas", 9),
        )
        note.pack(fill="x")
        state: dict[str, Any] = {"items": []}

        def set_detail(content: str) -> None:
            detail.configure(state="normal")
            detail.delete("1.0", "end")
            detail.insert("1.0", content)
            detail.configure(state="disabled")

        def selected_item() -> dict | None:
            selection = listing.curselection()
            if not selection or selection[0] >= len(state["items"]):
                return None
            return state["items"][selection[0]]

        def show_selected(_event: Any = None) -> None:
            item = selected_item()
            if item is None:
                return
            proposal = item["proposal"]
            approve_button.configure(
                state="normal" if proposal.get("status") == "pending_review"
                and proposal.get("decision") in {"revise_plan", "gather_evidence"}
                and bool(proposal.get("proposed_steps") or proposal.get("evidence_steps")) else "disabled"
            )
            answer_button.configure(
                state="normal" if proposal.get("status") == "advisory"
                and proposal.get("decision") == "ask_owner"
                and isinstance(proposal.get("questions"), list)
                and len(proposal.get("questions", [])) == 1
                and not isinstance(proposal.get("owner_response"), dict) else "disabled"
            )
            set_detail(task_plan_proposal_snapshot(item["task"], proposal))

        def refresh(select_first: bool = True) -> None:
            try:
                items = brain_plan_proposal_owner_items(
                    self.tools.task_store.list_tasks(limit=100)
                )
            except Exception as exc:
                state["items"] = []
                listing.delete(0, "end")
                set_detail(f"提案队列暂不可读：{type(exc).__name__}: {exc}")
                return
            state["items"] = items
            listing.delete(0, "end")
            for item in items:
                task, proposal = item["task"], item["proposal"]
                listing.insert(
                    "end",
                    f"{str(task.get('goal', '未命名任务'))[:26]} / {str(proposal.get('decision', 'unknown')).upper()} / {proposal.get('proposal_id', 'unknown')}",
                )
            if items and select_first:
                listing.selection_set(0)
                show_selected()
            elif not items:
                approve_button.configure(state="disabled")
                answer_button.configure(state="disabled")
                set_detail("当前没有 Brain 计划调整提案或执行后判断。")

        def approve_selected() -> None:
            item = selected_item()
            if item is None:
                messagebox.showinfo("JARVIS", "请先选择一项 Brain 判断。", parent=window)
                return
            proposal = item["proposal"]
            if proposal.get("status") != "pending_review" or proposal.get("decision") not in {"revise_plan", "gather_evidence"} or not (
                proposal.get("proposed_steps") or proposal.get("evidence_steps")
            ):
                messagebox.showinfo(
                    "Brain 判断",
                    "这是一项信息性建议，不支持批准或直接执行。请按其理由和开放问题决定后续行动。",
                    parent=window,
                )
                return
            review_note = note.get("1.0", "end").strip()
            if len(review_note) < 10:
                messagebox.showinfo("主人审阅", "请填写至少 10 个字符的审阅说明。", parent=window)
                return
            task, proposal = item["task"], item["proposal"]
            if not messagebox.askyesno(
                "主人明确批准",
                "确认批准该提案并将建议步骤追加到现有计划？\n\n"
                f"任务：{task.get('goal', '')}\n提案：{proposal.get('proposal_id')}\n"
                "这不会启动或执行新增步骤。",
                parent=window,
            ):
                return
            try:
                updated = approve_desktop_task_plan_proposal(
                    self.tools.task_store, task["id"], proposal["proposal_id"], review_note,
                )
            except Exception as exc:
                messagebox.showerror("JARVIS", f"提案未应用：{type(exc).__name__}: {exc}", parent=window)
                return
            messagebox.showinfo(
                "JARVIS",
                f"提案已批准并追加 {len(updated.get('steps', [])) - len(task.get('steps', []))} 个步骤；尚未执行。",
                parent=window,
            )
            note.delete("1.0", "end")
            self._refresh_dashboard()
            refresh()

        def answer_selected() -> None:
            item = selected_item()
            if item is None:
                messagebox.showinfo("JARVIS", "请先选择一项 Brain 问题。", parent=window)
                return
            task, proposal = item["task"], item["proposal"]
            if proposal.get("decision") != "ask_owner" or proposal.get("status") != "advisory":
                messagebox.showinfo("Brain 问题", "当前选择不是待回答的主人问题。", parent=window)
                return
            questions = proposal.get("questions")
            if not isinstance(questions, list) or len(questions) != 1:
                messagebox.showinfo("Brain 问题", "当前提案没有一个有效的待回答问题。", parent=window)
                return
            response = note.get("1.0", "end").strip()
            if len(response) < 3:
                messagebox.showinfo("主人回答", "请填写至少 3 个字符的回答。", parent=window)
                return
            if not messagebox.askyesno(
                "保存主人回答",
                "确认将回答保存到该任务，供 Brain 后续动态判断参考？\n\n"
                f"问题：{questions[0]}\n回答：{response[:1000]}\n\n"
                "这不会批准计划变更或执行任何步骤。",
                parent=window,
            ):
                return
            try:
                respond_desktop_task_plan_question(
                    self.tools.task_store, task["id"], proposal["proposal_id"], response,
                )
            except Exception as exc:
                messagebox.showerror("JARVIS", f"主人回答未保存：{type(exc).__name__}: {exc}", parent=window)
                return
            messagebox.showinfo("JARVIS", "主人回答已保存；Brain 会在后续动态判断中参考。", parent=window)
            note.delete("1.0", "end")
            self._refresh_dashboard()
            refresh()

        listing.bind("<<ListboxSelect>>", show_selected)
        actions = ttk.Frame(shell, style="Jarvis.TFrame")
        actions.pack(fill="x", pady=(10, 0))
        approve_button = ttk.Button(
            actions, text="明确批准并追加步骤", style="Jarvis.TButton",
            command=approve_selected,
        )
        approve_button.pack(side="left")
        answer_button = ttk.Button(
            actions, text="提交主人回答", style="Jarvis.TButton",
            command=answer_selected,
        )
        answer_button.pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="刷新提案", style="Jarvis.TButton",
                   command=lambda: refresh(False)).pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="关闭", style="Jarvis.TButton",
                   command=window.destroy).pack(side="right")
        refresh()

    def _show_task_scheduler(self) -> None:
        from tkinter import ttk

        window = self._tk.Toplevel(self.root)
        window.title("JARVIS / TASK COMMAND CENTER")
        window.geometry("1040x700")
        window.configure(bg="#07111f")
        shell = ttk.Frame(window, style="Jarvis.TFrame", padding=14)
        shell.pack(fill="both", expand=True)
        ttk.Label(shell, text="TASK COMMAND CENTER  /  OWNER-DIRECTED",
                  style="Jarvis.TLabel", font=("Consolas", 11, "bold")).pack(anchor="w")
        ttk.Label(shell, text="选择任务查看真实详情；全局推荐只提供决策提示，不会自动启动任务。",
                  style="Jarvis.TLabel").pack(anchor="w", pady=(4, 8))
        filters = ttk.Frame(shell, style="Jarvis.TFrame")
        filters.pack(fill="x", pady=(0, 8))
        search_var = self._tk.StringVar()
        status_var = self._tk.StringVar(value="all")
        summary = ttk.Label(filters, text="TASKS  0", style="Jarvis.TLabel")
        summary.pack(side="left", padx=(0, 12))
        search_entry = ttk.Entry(filters, textvariable=search_var, width=34)
        search_entry.pack(side="left", padx=(0, 8))
        search_entry.insert(0, "")
        ttk.Button(
            filters, text="GLOBAL ACTIVITY", style="Jarvis.TButton",
            command=self._show_global_activity,
        ).pack(side="right")


        status_picker = ttk.Combobox(
            filters, textvariable=status_var, width=14, state="readonly",
            values=("all", "pending", "in_progress", "blocked", "completed"),
        )
        status_picker.pack(side="left")
        body = ttk.Frame(shell, style="Jarvis.TFrame")
        body.pack(fill="both", expand=True)
        listing = self._tk.Listbox(body, width=42, bg="#081827", fg="#d8f3ff",
                                   selectbackground="#075985", relief="flat",
                                   font=("Consolas", 9), exportselection=False)
        listing.pack(side="left", fill="y", padx=(0, 12))
        workspace_panel = ttk.Frame(body, style="Jarvis.TFrame")
        workspace_panel.pack(side="left", fill="both", expand=True)
        step_scope = ttk.Frame(workspace_panel, style="Jarvis.TFrame")
        step_scope.pack(fill="x", pady=(0, 6))
        ttk.Label(step_scope, text="STEP SCOPE", style="Jarvis.TLabel").pack(side="left", padx=(0, 8))
        step_filter_var = self._tk.StringVar(value="all")
        step_picker = ttk.Combobox(
            step_scope, textvariable=step_filter_var, width=28, state="readonly",
            values=("all",),
        )
        step_picker.pack(side="left")
        workspace = ttk.Notebook(workspace_panel)
        workspace.pack(fill="both", expand=True)
        detail_tab = ttk.Frame(workspace, style="Jarvis.TFrame")
        timeline_tab = ttk.Frame(workspace, style="Jarvis.TFrame")
        evidence_tab = ttk.Frame(workspace, style="Jarvis.TFrame")
        workspace.add(detail_tab, text="任务详情")
        workspace.add(timeline_tab, text="执行时间线")
        workspace.add(evidence_tab, text="证据审阅")
        timeline_controls = ttk.Frame(timeline_tab, style="Jarvis.TFrame")
        timeline_controls.pack(fill="x", padx=10, pady=(8, 2))
        ttk.Label(timeline_controls, text="EVENT FILTER", style="Jarvis.TLabel").pack(side="left")
        timeline_filter_var = self._tk.StringVar(value="all")
        timeline_filter = ttk.Combobox(
            timeline_controls, textvariable=timeline_filter_var, width=12,
            state="readonly", values=("all", "owner", "attempts", "evidence", "tools", "plans", "status"),
        )
        timeline_filter.pack(side="left", padx=(8, 10))
        timeline_query_var = self._tk.StringVar(value="")
        timeline_query = ttk.Entry(timeline_controls, textvariable=timeline_query_var, width=28)
        timeline_query.pack(side="left", padx=(0, 8))
        ttk.Label(timeline_controls, text="时间 / 关键词", style="Jarvis.TLabel").pack(side="left")

        def make_workspace_text(parent: Any) -> Any:
            widget = self._tk.Text(parent, wrap="word", bg="#081827", fg="#d8f3ff",
                                   insertbackground="#ffffff", relief="flat",
                                   padx=12, pady=12, font=("Consolas", 9))
            widget.pack(fill="both", expand=True)
            widget.configure(state="disabled")
            return widget

        detail = make_workspace_text(detail_tab)
        timeline_events = self._tk.Listbox(
            timeline_tab, height=8, bg="#081827", fg="#d8f3ff",
            selectbackground="#075985", relief="flat",
            font=("Consolas", 9), exportselection=False,
        )
        timeline_events.pack(fill="x", padx=10, pady=(4, 2))
        timeline_detail = make_workspace_text(timeline_tab)
        evidence_detail = make_workspace_text(evidence_tab)
        workspace_text = {
            "detail": (detail_tab, detail),
            "timeline": (timeline_tab, timeline_detail),
            "evidence": (evidence_tab, evidence_detail),
        }
        state: dict[str, Any] = {"tasks": [], "visible_tasks": [], "timeline_snapshot": "", "timeline_events": [], "visible_timeline_events": [], "evidence_snapshot": ""}

        def set_workspace_text(widget: Any, content: str) -> None:
            widget.configure(state="normal")
            widget.delete("1.0", "end")
            widget.insert("1.0", content)
            widget.configure(state="disabled")

        def show_content(content: str, view: str = "detail") -> None:
            tab, widget = workspace_text.get(view, workspace_text["detail"])
            set_workspace_text(widget, content)
            workspace.select(tab)

        def render_task_workspace(task: dict) -> None:
            steps = task.get("steps", [])[:50]
            choices = ("all",) + tuple(str(step.get("index")) for step in steps)
            step_picker.configure(values=choices)
            if step_filter_var.get() not in choices:
                step_filter_var.set("all")
            selected_step = None if step_filter_var.get() == "all" else int(step_filter_var.get())
            snapshots = task_workspace_snapshots(task, selected_step)
            state["timeline_snapshot"] = snapshots["timeline"]
            state["timeline_events"] = task_execution_timeline_events(snapshots["timeline"])
            state["evidence_snapshot"] = snapshots["evidence"]
            for key, content in snapshots.items():
                if key != "timeline":
                    set_workspace_text(workspace_text[key][1], content)
            apply_timeline_filters()

        def apply_timeline_filters(_event: Any = None) -> None:
            content = filter_task_timeline_snapshot(
                state.get("timeline_snapshot", ""),
                timeline_filter_var.get(), timeline_query_var.get(),
            )
            set_workspace_text(timeline_detail, content)
            timeline_events.delete(0, "end")
            selected_lines = {line for line in content.splitlines() if "  |  " in line}
            visible_events = [
                event for event in state.get("timeline_events", [])
                if f"{event['timestamp']}  |  {event['detail']}" in selected_lines
            ]
            state["visible_timeline_events"] = visible_events
            for event in visible_events:
                step = f"STEP {event['step_index']}" if event["step_index"] is not None else "TASK"
                timeline_events.insert("end", f"[{event['event_type'].upper()}] {step}  {event['timestamp']}  {event['title'][:90]}")
                timeline_events.itemconfig("end", foreground={
                    "owner": "#f6c85f", "evidence": "#70d6ff", "tool": "#80ed99",
                    "attempt": "#a0c4ff", "plan": "#cdb4db", "status": "#d8f3ff",
                }.get(event["event_type"], "#d8f3ff"))

        def open_timeline_event(_event: Any = None) -> None:
            selection = timeline_events.curselection()
            if not selection:
                return
            visible_events = state.get("visible_timeline_events", [])
            if selection[0] >= len(visible_events):
                return
            selected_event = visible_events[selection[0]]
            if selected_event["step_index"] is not None:
                step_filter_var.set(str(selected_event["step_index"]))
                task = selected_task()
                if task is not None:
                    current = self.tools.task_store.get(task["id"])
                    render_task_workspace(current)
            set_workspace_text(timeline_detail, selected_event["detail"])
            if selected_event["event_type"] == "evidence":
                evidence_content = "SELECTED TIMELINE EVENT\\n" + selected_event["timestamp"] + "  |  " + selected_event["detail"] + "\\n\\n" + state.get("evidence_snapshot", "")
                set_workspace_text(evidence_detail, evidence_content)
                workspace.select(evidence_tab)

        timeline_events.bind("<<ListboxSelect>>", open_timeline_event)
        timeline_filter.bind("<<ComboboxSelected>>", apply_timeline_filters)
        timeline_query.bind("<Return>", apply_timeline_filters)
        ttk.Button(timeline_controls, text="筛选", command=apply_timeline_filters).pack(side="left")

        def show_step_scope(_event: Any = None) -> None:
            task = selected_task()
            if task is None:
                return
            try:
                current = self.tools.task_store.get(task["id"])
                render_task_workspace(current)
            except Exception as exc:
                show_content(f"步骤视图暂不可读：{type(exc).__name__}")

        def selected_task() -> dict | None:
            selection = listing.curselection()
            if not selection:
                return None
            return state["visible_tasks"][selection[0]]

        def apply_filters(*_args: Any) -> None:
            state["visible_tasks"] = filter_task_items(
                state["tasks"], status_var.get(), search_var.get()
            )
            listing.delete(0, "end")
            for task in state["visible_tasks"]:
                listing.insert("end", task_scheduler_task_label(task))
            metrics = task_command_center_metrics(state["tasks"])
            summary.configure(text=(
                f"TASKS {metrics['tasks']}  PENDING {metrics['pending']}  "
                f"ACTIVE {metrics['in_progress']}  BLOCKED {metrics['blocked']}  "
                f"DONE {metrics['completed']}  OWNER REVIEW {metrics['owner_review']}  "
                f"EVIDENCE READY {metrics['evidence_ready']}"
            ))
            if state["visible_tasks"]:
                listing.selection_set(0)
                show_selected()
            else:
                show_content("没有符合当前搜索条件和状态筛选的任务。")

        def show_selected(_event: Any = None) -> None:
            task = selected_task()
            if task is None:
                return
            try:
                current = self.tools.task_store.get(task["id"])
                step_filter_var.set("all")
                timeline_filter_var.set("all")
                timeline_query_var.set("")
                render_task_workspace(current)
                workspace.select(detail_tab)
            except Exception as exc:
                show_content(f"任务详情暂不可读：{type(exc).__name__}")

        def refresh() -> None:
            try:
                state["tasks"] = self.tools.task_store.list_tasks(limit=50)
                apply_filters()
                if not state["tasks"]:
                    show_content(task_scheduler_snapshot(self.tools.task_store))
            except Exception as exc:
                state["tasks"] = []
                state["visible_tasks"] = []
                listing.delete(0, "end")
                summary.configure(text="TASKS UNAVAILABLE")
                show_content(f"任务列表暂不可读：{type(exc).__name__}")

        listing.bind("<<ListboxSelect>>", show_selected)
        step_picker.bind("<<ComboboxSelected>>", show_step_scope)
        search_var.trace_add("write", apply_filters)
        status_picker.bind("<<ComboboxSelected>>", apply_filters)
        actions = ttk.Frame(shell, style="Jarvis.TFrame")
        actions.pack(fill="x", pady=(10, 0))
        def open_recommendations() -> None:
            from tkinter import ttk

            recommendations = task_scheduler_recommendations(self.tools.task_store)
            popup = self._tk.Toplevel(window)
            popup.title("JARVIS / GLOBAL RECOMMENDATIONS")
            popup.geometry("900x600")
            popup.configure(bg="#07111f")
            panel = ttk.Frame(popup, style="Jarvis.TFrame", padding=14)
            panel.pack(fill="both", expand=True)
            ttk.Label(panel, text="GLOBAL RECOMMENDATIONS  /  READ-ONLY",
                      style="Jarvis.TLabel", font=("Consolas", 11, "bold")).pack(anchor="w")
            ttk.Label(panel, text="每条建议关联具体任务和步骤；建议命令仅供主人审阅，不会自动执行。",
                      style="Jarvis.TLabel").pack(anchor="w", pady=(4, 10))
            body = ttk.Frame(panel, style="Jarvis.TFrame")
            body.pack(fill="both", expand=True)
            choices = self._tk.Listbox(body, width=48, bg="#081827", fg="#d8f3ff",
                                       selectbackground="#075985", relief="flat", exportselection=False)
            choices.pack(side="left", fill="y", padx=(0, 12))
            explanation = self._tk.Text(body, wrap="word", bg="#081827", fg="#d8f3ff",
                                        relief="flat", padx=12, pady=12)
            explanation.pack(side="left", fill="both", expand=True)
            explanation.configure(state="disabled")
            for item in recommendations:
                step = f" / STEP {item['step_index']}" if item["step_index"] is not None else ""
                choices.insert("end", f"[{item['decision']}] {item['goal'][:34]}{step}")
            def show_recommendation(_event: Any = None) -> None:
                selected = choices.curselection()
                if not selected:
                    return
                item = recommendations[selected[0]]
                content = "\n".join([
                    f"TASK  {item['goal']}", f"TASK ID  {item['task_id']}",
                    f"TASK STATUS  {str(item['task_status']).upper()}",
                    f"PRIORITY  {item['priority'].upper()}", f"DECISION  {item['decision']}",
                    f"STEP  {item['step_index'] if item['step_index'] is not None else 'NONE'}",
                    f"STEP STATUS  {str(item['step_status'] or 'none').upper()}",
                    f"DESCRIPTION  {item['step_description'] or '全部完成'}",
                    f"DEPENDS ON  {', '.join(str(value) for value in item['depends_on']) or 'NONE'}",
                    f"UNFINISHED DEPENDENCIES  {', '.join(str(value) for value in item['unfinished_dependencies']) or 'NONE'}",
                    f"LATEST ATTEMPT  {str(item['latest_attempt_status'] or 'NONE').upper()}",
                    "", "WHY / NEXT",
                    item["reason"], "", "SUGGESTED ACTION (NOT EXECUTED)",
                    item["suggested_action"] or "无需操作"])
                explanation.configure(state="normal")
                explanation.delete("1.0", "end")
                explanation.insert("1.0", content)
                explanation.configure(state="disabled")
            def open_task() -> None:
                selected = choices.curselection()
                if not selected:
                    return
                task_id = recommendations[selected[0]]["task_id"]
                for index, task in enumerate(state["visible_tasks"]):
                    if task.get("id") == task_id:
                        listing.selection_clear(0, "end")
                        listing.selection_set(index)
                        listing.see(index)
                        show_selected()
                        popup.destroy()
                        return
                show_content(f"任务 {task_id} 不在当前列表中；请刷新任务列表后重试。")
            choices.bind("<<ListboxSelect>>", show_recommendation)
            controls = ttk.Frame(panel, style="Jarvis.TFrame")
            controls.pack(fill="x", pady=(10, 0))
            action_feedback = ttk.Label(controls, text="建议操作不会自动执行。",
                                        style="Jarvis.TLabel")
            action_feedback.pack(side="left")
            def copy_suggested_action() -> None:
                selected = choices.curselection()
                if not selected:
                    return
                action = recommendations[selected[0]]["suggested_action"]
                if not action:
                    action_feedback.configure(text="当前事项无需复制操作命令。")
                    return
                try:
                    popup.clipboard_clear()
                    popup.clipboard_append(action)
                    action_feedback.configure(text="建议操作已复制；尚未执行。")
                except self._tk.TclError:
                    action_feedback.configure(text="无法访问系统剪贴板。")
            ttk.Button(controls, text="复制建议操作",
                       command=copy_suggested_action).pack(side="right", padx=(0, 8))
            ttk.Button(controls, text="打开关联任务", style="Jarvis.TButton",
                       command=open_task).pack(side="right")
            if recommendations:
                choices.selection_set(0)
                show_recommendation()
            else:
                explanation.configure(state="normal")
                explanation.insert("1.0", "暂无任务推荐。")
                explanation.configure(state="disabled")
        def open_global_ready_queue() -> None:
            from tkinter import messagebox, ttk

            candidates: list[dict] = []
            popup = self._tk.Toplevel(window)
            popup.title("JARVIS / GLOBAL READY QUEUE")
            popup.geometry("940x620")
            popup.configure(bg="#07111f")
            panel = ttk.Frame(popup, style="Jarvis.TFrame", padding=14)
            panel.pack(fill="both", expand=True)
            ttk.Label(
                panel, text="GLOBAL READY QUEUE  /  OWNER-DIRECTED",
                style="Jarvis.TLabel", font=("Consolas", 11, "bold"),
            ).pack(anchor="w")
            ttk.Label(
                panel,
                text="跨任务按优先级排序；同优先级优先调度较久未启动的任务。只列出依赖已满足且无需额外审阅的步骤。",
                style="Jarvis.TLabel", wraplength=880,
            ).pack(anchor="w", pady=(4, 10))
            body = ttk.Frame(panel, style="Jarvis.TFrame")
            body.pack(fill="both", expand=True)
            choices = self._tk.Listbox(
                body, width=48, bg="#081827", fg="#d8f3ff",
                selectbackground="#075985", relief="flat", exportselection=False,
            )
            choices.pack(side="left", fill="y", padx=(0, 12))
            explanation = self._tk.Text(
                body, wrap="word", bg="#081827", fg="#d8f3ff",
                relief="flat", padx=12, pady=12,
            )
            explanation.pack(side="left", fill="both", expand=True)
            explanation.configure(state="disabled")
            def show_candidate(_event: Any = None) -> None:
                selected = choices.curselection()
                if not selected:
                    return
                item = candidates[selected[0]]
                content = global_ready_queue_candidate_snapshot(item)
                explanation.configure(state="normal")
                explanation.delete("1.0", "end")
                explanation.insert("1.0", content)
                explanation.configure(state="disabled")

            def refresh_candidates() -> None:
                selected = choices.curselection()
                previous = None
                if selected and selected[0] < len(candidates):
                    current = candidates[selected[0]]
                    previous = (current.get("task_id"), current.get("step_index"))
                try:
                    refreshed = self.tools.task_store.global_ready_steps(limit=100)
                except Exception as exc:
                    messagebox.showerror(
                        "JARVIS", f"全局就绪队列刷新失败：{type(exc).__name__}: {exc}",
                        parent=popup,
                    )
                    return
                candidates[:] = refreshed
                choices.delete(0, "end")
                for item in candidates:
                    choices.insert(
                        "end",
                        f"[{str(item['task_priority']).upper()}] "
                        f"{str(item['goal'])[:30]} / STEP {item['step_index']}",
                    )
                match = next((
                    index for index, item in enumerate(candidates)
                    if previous == (item.get("task_id"), item.get("step_index"))
                ), 0 if candidates else None)
                if match is not None:
                    choices.selection_set(match)
                    choices.see(match)
                    show_candidate()
                else:
                    explanation.configure(state="normal")
                    explanation.delete("1.0", "end")
                    explanation.insert(
                        "1.0",
                        "当前没有可直接执行的步骤。可能原因：计划尚待主人审阅、前置依赖未完成、已有执行尝试等待审阅，或所有任务已完成。",
                    )
                    explanation.configure(state="disabled")

            def execute_candidate() -> None:
                selected = choices.curselection()
                if not selected:
                    messagebox.showinfo("JARVIS", "请先选择一个可执行步骤。", parent=popup)
                    return
                item = candidates[selected[0]]
                popup.destroy()
                self._execute_task(item["task_id"], item["step_index"])

            choices.bind("<<ListboxSelect>>", show_candidate)
            controls = ttk.Frame(panel, style="Jarvis.TFrame")
            controls.pack(fill="x", pady=(10, 0))
            ttk.Label(
                controls, text="执行前会重新检查依赖、尝试状态和主人授权。",
                style="Jarvis.TLabel",
            ).pack(side="left")
            ttk.Button(
                controls, text="刷新队列", command=refresh_candidates,
            ).pack(side="right", padx=(0, 8))
            ttk.Button(
                controls, text="执行所选步骤", style="Jarvis.TButton",
                command=execute_candidate,
            ).pack(side="right")
            refresh_candidates()

        ttk.Button(actions, text="全局可执行队列", command=open_global_ready_queue).pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="全局推荐", command=open_recommendations).pack(side="left")
        ttk.Button(actions, text="打开所选任务详情", style="Jarvis.TButton",
                   command=show_selected).pack(side="left", padx=8)
        def execute_selected_task() -> None:
            task = selected_task()
            if task is None:
                show_content("请先选择一个任务。")
                return
            selected_scope = step_filter_var.get()
            try:
                selected_index = None if selected_scope == "all" else int(selected_scope)
            except (TypeError, ValueError):
                show_content("所选步骤编号无效。")
                return
            self._execute_task(task["id"], selected_index)
        ttk.Button(actions, text="执行所选任务下一步", style="Jarvis.TButton",
                   command=execute_selected_task).pack(side="left", padx=8)
        def review_unfinished_attempts() -> None:
            from tkinter import messagebox

            task = selected_task()
            if task is None:
                show_content("请先选择一个任务。")
                return
            try:
                attempts = self.tools.task_store.list_unfinished_attempts(task["id"])
            except (ValueError, OSError, RuntimeError) as exc:
                messagebox.showerror("JARVIS", f"读取未结束执行记录失败：{exc}", parent=window)
                return
            popup = self._tk.Toplevel(window)
            popup.title("JARVIS / UNFINISHED EXECUTION REVIEW")
            popup.geometry("900x560")
            popup.configure(bg="#07111f")
            panel = ttk.Frame(popup, style="Jarvis.TFrame", padding=14)
            panel.pack(fill="both", expand=True)
            ttk.Label(
                panel, text="UNFINISHED ATTEMPTS / OWNER REVIEW",
                style="Jarvis.TLabel", font=("Consolas", 11, "bold"),
            ).pack(anchor="w")
            ttk.Label(
                panel,
                text="running 只代表持久化记录未结束，不代表原进程已退出。请先确认原执行进程已停止；"
                     "不要中断仍在运行的操作。",
                style="Jarvis.TLabel", wraplength=840,
            ).pack(anchor="w", pady=(4, 10))
            body = ttk.Frame(panel, style="Jarvis.TFrame")
            body.pack(fill="both", expand=True)
            choices = self._tk.Listbox(
                body, width=48, bg="#081827", fg="#d8f3ff",
                selectbackground="#075985", relief="flat", exportselection=False,
            )
            choices.pack(side="left", fill="y", padx=(0, 12))
            detail_view = self._tk.Text(
                body, wrap="word", bg="#081827", fg="#d8f3ff",
                relief="flat", padx=12, pady=12,
            )
            detail_view.pack(side="left", fill="both", expand=True)
            detail_view.configure(state="disabled")
            feedback = ttk.Label(panel, text="", style="Jarvis.TLabel")
            feedback.pack(anchor="w", pady=(8, 0))

            def render_attempts() -> None:
                nonlocal attempts
                try:
                    attempts = self.tools.task_store.list_unfinished_attempts(task["id"])
                except (ValueError, OSError, RuntimeError) as exc:
                    feedback.configure(text=f"刷新失败：{type(exc).__name__}")
                    return
                choices.delete(0, "end")
                for item in attempts:
                    choices.insert(
                        "end",
                        f"STEP {item.get('step_index')} / {item.get('id')} / {item.get('started_at', '')}",
                    )
                detail_view.configure(state="normal")
                detail_view.delete("1.0", "end")
                detail_view.insert("1.0", format_unfinished_attempts_review(attempts))
                detail_view.configure(state="disabled")
                if attempts:
                    choices.selection_set(0)
                    show_attempt()
                feedback.configure(text=f"未结束记录：{len(attempts)}")

            def show_attempt(_event: Any = None) -> None:
                selected = choices.curselection()
                if not selected or selected[0] >= len(attempts):
                    return
                detail_view.configure(state="normal")
                detail_view.delete("1.0", "end")
                detail_view.insert("1.0", format_unfinished_attempts_review([attempts[selected[0]]]))
                detail_view.configure(state="disabled")

            def mark_interrupted() -> None:
                selected = choices.curselection()
                if not selected or selected[0] >= len(attempts):
                    return
                item = attempts[selected[0]]
                if not messagebox.askyesno(
                    "确认中断执行记录",
                    f"任务：{item.get('goal', '')}\n步骤：{item.get('step_index')} {item.get('step_description', '')}\n"
                    f"尝试：{item.get('id')}\n\n"
                    "请确认你已核实原执行进程已经停止，且该操作没有仍在后台运行。"
                    "确认后只会将记录标记为 interrupted，不会重试操作，也不会完成任务步骤。",
                    parent=popup,
                ):
                    return
                try:
                    self.tools.task_store.interrupt_step_attempt(
                        task["id"], item["step_index"], item["id"],
                        "主人确认原执行进程已停止；本次尝试标记为 interrupted，未自动重试。",
                    )
                    feedback.configure(text="执行尝试已标记为 interrupted；任务步骤仍未完成。")
                    render_attempts()
                    current = self.tools.task_store.get(task["id"])
                    render_task_workspace(current)
                except (ValueError, OSError, RuntimeError) as exc:
                    messagebox.showerror("JARVIS", f"标记中断失败：{exc}", parent=popup)

            choices.bind("<<ListboxSelect>>", show_attempt)
            controls = ttk.Frame(panel, style="Jarvis.TFrame")
            controls.pack(fill="x", pady=(10, 0))
            ttk.Button(controls, text="刷新记录", command=render_attempts).pack(side="left")
            ttk.Button(
                controls, text="确认进程已停止并标记中断",
                command=mark_interrupted,
            ).pack(side="right")
            render_attempts()

        ttk.Button(
            actions, text="检查未结束执行", command=review_unfinished_attempts,
        ).pack(side="left", padx=8)
        def authorize_interrupted_retry() -> None:
            from tkinter import messagebox, simpledialog

            task = selected_task()
            if task is None:
                show_content("请先选择一个任务。")
                return
            selected_scope = step_filter_var.get()
            if selected_scope == "all":
                messagebox.showinfo("JARVIS", "请先在 STEP SCOPE 中选择具体步骤。", parent=window)
                return
            try:
                step_index = int(selected_scope)
                current = self.tools.task_store.get(task["id"])
                step = next(item for item in current.get("steps", []) if item.get("index") == step_index)
                attempts = step.get("execution_attempts", [])
                latest = attempts[-1] if attempts else None
                if not latest or latest.get("status") != "interrupted":
                    messagebox.showinfo(
                        "JARVIS", "所选步骤最近一次执行尝试不是 interrupted。", parent=window,
                    )
                    return
                if isinstance(latest.get("retry_authorization"), dict):
                    messagebox.showinfo(
                        "JARVIS", "该中断尝试已经获得过一次重试授权。", parent=window,
                    )
                    return
            except (ValueError, OSError, RuntimeError, StopIteration) as exc:
                messagebox.showerror("JARVIS", f"读取步骤失败：{exc}", parent=window)
                return
            reconciliation = simpledialog.askstring(
                "中断后的外部状态核对",
                f"任务：{current.get('goal', task['id'])}\n步骤：{step.get('description', '')}\n"
                f"尝试：{latest.get('id')}\n\n"
                "请记录你核对过的外部状态（例如文件是否已写入、网页是否已提交、请求是否已生效）。"
                "至少20个字符。此操作只授权一次显式重试，不会自动执行。",
                parent=window,
            )
            if not reconciliation or len(reconciliation.strip()) < 20:
                return
            if not messagebox.askyesno(
                "确认一次性重试授权",
                f"核对结论：\n{reconciliation.strip()[:700]}\n\n"
                "确认后只生成一次性授权；下一次明确执行时才消费。任务不会自动重试或完成。",
                parent=window,
            ):
                return
            try:
                self.tools.task_store.authorize_interrupted_retry(
                    task["id"], step_index, latest["id"], reconciliation.strip(),
                )
                current = self.tools.task_store.get(task["id"])
                render_task_workspace(current)
                show_content(
                    f"OWNER-AUTHORIZED RETRY\nTASK {task['id']} / STEP {step_index}\n"
                    f"INTERRUPTED ATTEMPT {latest['id']}\n"
                    f"RECONCILIATION {reconciliation.strip()}\n"
                    "已生成一次性重试授权。JARVIS 不会自动执行；需主人再次明确点击执行。",
                    "evidence",
                )
                messagebox.showinfo("JARVIS", "一次性重试授权已保存；尚未执行任何操作。", parent=window)
            except (ValueError, OSError, RuntimeError) as exc:
                messagebox.showerror("JARVIS", f"授权失败：{exc}", parent=window)

        ttk.Button(
            actions, text="审阅并授权重试", command=authorize_interrupted_retry,
        ).pack(side="left", padx=8)
        def set_selected_browser_expectation() -> None:
            from tkinter import messagebox, simpledialog

            task = selected_task()
            if task is None:
                show_content("请先选择一个任务。")
                return
            selected_step = step_filter_var.get()
            if selected_step == "all":
                messagebox.showinfo("JARVIS", "请先在 STEP SCOPE 中选择一个具体步骤。", parent=window)
                return
            try:
                step_index = int(selected_step)
                current = self.tools.task_store.get(task["id"])
                step = next(item for item in current.get("steps", []) if item.get("index") == step_index)
            except (ValueError, OSError, RuntimeError, StopIteration) as exc:
                messagebox.showerror("JARVIS", f"无法读取所选步骤：{exc}", parent=window)
                return
            existing = step.get("browser_expectation")
            initial = existing.get("text", "") if isinstance(existing, dict) else ""
            expected = simpledialog.askstring(
                "设置浏览器验收文本",
                f"任务：{current.get('goal', task['id'])}\n步骤：{step.get('description', '')}\n\n"
                "请输入你亲自指定的页面可见文本（最多300字符）。JARVIS 模型不能代替你设置此标准。",
                initialvalue=initial, parent=window,
            )
            if not expected or not expected.strip():
                return
            if not messagebox.askyesno(
                "确认验收标准",
                f"确认将以下文本作为本步骤的主人验收标准？\n\n{expected.strip()[:500]}\n\n"
                "此标准将持久保存；模型只能使用它进行只读比对，不能修改。",
                parent=window,
            ):
                return
            try:
                saved = self.tools.task_store.set_browser_expectation(
                    task["id"], step_index, expected.strip(),
                )
                current = self.tools.task_store.get(task["id"])
                render_task_workspace(current)
                show_content(
                    f"OWNER-CONFIRMED BROWSER EXPECTATION\nTASK {task['id']} / STEP {step_index}\n"
                    f"EXPECTATION {saved['id']}\nTEXT {saved['text']}\n"
                    "来源：桌面任务中心主人明确确认。模型不可修改。",
                    "evidence",
                )
                messagebox.showinfo("JARVIS", "主人验收标准已保存。", parent=window)
            except (ValueError, OSError, RuntimeError) as exc:
                messagebox.showerror("JARVIS", f"保存验收标准失败：{exc}", parent=window)

        ttk.Button(actions, text="设置浏览器验收标准", style="Jarvis.TButton",
                   command=set_selected_browser_expectation).pack(side="left", padx=8)
        def set_selected_file_content_expectation() -> None:
            from tkinter import messagebox, simpledialog

            task = selected_task()
            if task is None:
                show_content("请先选择一个任务。")
                return
            selected_step = step_filter_var.get()
            if selected_step == "all":
                messagebox.showinfo("JARVIS", "请先在 STEP SCOPE 中选择一个具体步骤。", parent=window)
                return
            try:
                step_index = int(selected_step)
                current = self.tools.task_store.get(task["id"])
                step = next(item for item in current.get("steps", []) if item.get("index") == step_index)
            except (ValueError, OSError, RuntimeError, StopIteration) as exc:
                messagebox.showerror("JARVIS", f"无法读取所选步骤：{exc}", parent=window)
                return
            existing = step.get("file_content_expectation")
            initial_path = existing.get("path", "") if isinstance(existing, dict) else ""
            batches = step.get("owner_approved_repair_batches", [])
            latest_batch = batches[-1] if isinstance(batches, list) and batches and isinstance(batches[-1], dict) else None
            latest_files = latest_batch.get("files", []) if latest_batch else []
            if not isinstance(latest_files, list):
                latest_files = []
            approved_paths = [
                str(item.get("path", "")) for item in latest_files
                if isinstance(item, dict) and item.get("write_status") == "written"
            ]
            path = simpledialog.askstring(
                "设置文件内容验收路径",
                f"任务：{current.get('goal', task['id'])}\n步骤：{step.get('description', '')}\n"
                "请输入本步骤交付文件的工作区相对路径。"
                + ("\n最近批准批次文件：" + "、".join(approved_paths[:20]) if approved_paths else ""),
                initialvalue=initial_path, parent=window,
            )
            if not path or not path.strip():
                return
            expected = simpledialog.askstring(
                "设置文件内容验收文本",
                f"文件：{path.strip()}\n\n请输入主人亲自指定的必需字面文本（最多300字符）。"
                "JARVIS 模型不能代替你设置或修改此标准。",
                initialvalue=existing.get("text", "") if isinstance(existing, dict) else "",
                parent=window,
            )
            if not expected or not expected.strip():
                return
            if not messagebox.askyesno(
                "确认文件内容验收标准",
                f"路径：{path.strip()}\n必需文本：\n{expected.strip()[:500]}\n\n"
                "确认后标准将持久保存。匹配只证明文件包含该字面文本，不代表语义或事实准确。",
                parent=window,
            ):
                return
            try:
                saved = self.tools.task_store.set_file_content_expectation(
                    task["id"], step_index, path.strip(), expected.strip(),
                )
                current = self.tools.task_store.get(task["id"])
                render_task_workspace(current)
                show_content(
                    f"OWNER-CONFIRMED FILE CONTENT EXPECTATION\nTASK {task['id']} / STEP {step_index}\n"
                    f"EXPECTATION {saved['id']}\nPATH {saved['path']}\nREQUIRED TEXT {saved['text']}\n"
                    "来源：桌面任务中心主人明确确认。只进行字面文本匹配，不代表语义或事实验收。",
                    "evidence",
                )
                messagebox.showinfo("JARVIS", "主人文件内容验收标准已保存；尚未执行核验。", parent=window)
            except (ValueError, OSError, RuntimeError) as exc:
                messagebox.showerror("JARVIS", f"保存文件内容验收标准失败：{exc}", parent=window)

        ttk.Button(actions, text="设置文件内容验收", style="Jarvis.TButton",
                   command=set_selected_file_content_expectation).pack(side="left", padx=8)
        def confirm_selected_step() -> None:
            from tkinter import messagebox, simpledialog

            task = selected_task()
            if task is None:
                show_content("请先选择一个任务。")
                return
            selected_step = step_filter_var.get()
            if selected_step == "all":
                messagebox.showinfo("JARVIS", "请先在 STEP SCOPE 中选择一个具体步骤。", parent=window)
                return
            try:
                step_index = int(selected_step)
                review = prepare_desktop_step_confirmation(
                    self.tools.task_store, task["id"], step_index,
                )
            except (ValueError, OSError, RuntimeError) as exc:
                messagebox.showerror("JARVIS", f"无法读取步骤审阅状态：{exc}", parent=window)
                return
            if not review["ready"]:
                details = "\n".join(f"• {item}" for item in review["issues"][:8])
                set_workspace_text(
                    evidence_detail,
                    f"OWNER CONFIRMATION BLOCKED\nTASK {task['id']} / STEP {step_index}\n\n{details}",
                )
                workspace.select(evidence_tab)
                messagebox.showwarning(
                    "尚不能确认", "当前步骤未达到主人确认门槛。请先处理证据审阅中的问题。",
                    parent=window,
                )
                return
            step = review["step"]
            verification = review["verification"]
            verified = "\n".join(
                f"• {item.get('message', item.get('type', '已核验'))}"
                for item in verification.get("verified_checks", [])
            ) or "已达到主人审阅门槛。"
            prompt = (
                f"任务：{task.get('goal', task['id'])}\n"
                f"步骤：{step.get('description', '')}\n"
                f"最近执行结果：{str(step.get('last_result') or review['latest_attempt'].get('summary') or '无文本摘要')[:1200]}\n"
                f"独立证据：\n{verified}\n\n"
                "请填写你亲自核对的完成证据。此操作会把该步骤标记为完成，但不会自动执行下一步。"
            )
            evidence = simpledialog.askstring(
                "主人确认步骤完成", prompt, parent=window,
            )
            if not evidence or not evidence.strip():
                return
            if not messagebox.askyesno(
                "最终确认",
                f"确认第 {step_index} 步已真实完成？\n\n主人证据：{evidence.strip()[:800]}\n\n"
                "只有确认后才会更新任务状态；不会自动运行下一步。",
                parent=window,
            ):
                return
            try:
                result = confirm_desktop_task_step(
                    self.tools.task_store, ExperienceStore(),
                    task["id"], step_index, evidence.strip(),
                )
                self._refresh_dashboard()
                refresh()
                if result["experience_warning"]:
                    messagebox.showwarning("JARVIS", result["experience_warning"], parent=window)
                elif result["next_step"] is None:
                    messagebox.showinfo("JARVIS", "主人确认已保存；该任务所有步骤均已完成。", parent=window)
                else:
                    next_step = result["next_step"]
                    messagebox.showinfo(
                        "JARVIS",
                        f"第 {step_index} 步已由主人确认。下一步：{next_step['index']} / "
                        f"{next_step['description']}。JARVIS 不会自动执行下一步。",
                        parent=window,
                    )
            except (ValueError, OSError, RuntimeError) as exc:
                messagebox.showerror("JARVIS", f"步骤确认失败：{exc}", parent=window)
        ttk.Button(actions, text="确认所选步骤完成", style="Jarvis.TButton",
                   command=confirm_selected_step).pack(side="left", padx=8)
        def open_timeline() -> None:
            task = selected_task()
            if task is None:
                show_content("请先选择一个任务。")
                return
            try:
                current = self.tools.task_store.get(task["id"])
                render_task_workspace(current)
                workspace.select(timeline_tab)
            except Exception as exc:
                show_content(f"执行时间线暂不可读：{type(exc).__name__}", "timeline")
        def open_evidence_review() -> None:
            task = selected_task()
            if task is None:
                show_content("请先选择一个任务。")
                return
            try:
                current = self.tools.task_store.get(task["id"])
                render_task_workspace(current)
                workspace.select(evidence_tab)
            except Exception as exc:
                show_content(f"证据审阅暂不可读：{type(exc).__name__}", "evidence")
        ttk.Button(actions, text="执行时间线",
                   command=open_timeline).pack(side="left", padx=8)
        ttk.Button(actions, text="证据审阅",
                   command=open_evidence_review).pack(side="left", padx=8)
        ttk.Button(actions, text="打开计划审阅",
                   command=self._open_plan_review).pack(side="left")
        ttk.Button(actions, text="刷新", command=refresh).pack(side="right")
        refresh()

    def _execute_task(self, task_id: str, step_index: int | None = None) -> None:
        """Run one owner-selected task step off the Tk event loop."""
        from tkinter import messagebox

        if self._busy:
            messagebox.showinfo("JARVIS", "当前请求尚未完成，请稍后再执行任务。")
            return
        if not getattr(self.brain, "is_configured", False):
            messagebox.showwarning(
                "JARVIS", "当前尚未配置真实模型；为避免把本地演示回复误当作任务执行，已停止。",
            )
            return
        if not messagebox.askyesno(
            "确认执行任务",
            "JARVIS 将只执行所选任务的一个可执行步骤，并可能调用当前已开放的本地工具。"
            "代码修改仍须主人在本地终端单独审批；步骤不会自动确认为完成。是否继续？",
        ):
            return
        self._busy = True
        self.send_button.configure(state="disabled")
        self.status.configure(text=f"JARVIS 正在执行任务 {task_id} 的一个步骤…")
        self._hud_state = "EXECUTING"
        self.mode_value.configure(text=self._hud_state)
        self._draw_hud()

        def work() -> None:
            try:
                result = execute_desktop_task_step(
                    self.brain, self.memory, self.tools,
                    self.capabilities, self.evolution, task_id, step_index,
                )
                self._queue.put(("task_work", result))
            except Exception as exc:
                self._queue.put(("error", f"任务执行失败：{type(exc).__name__}: {exc}"))

        threading.Thread(
            target=work, name="jarvis-task-execution", daemon=True,
        ).start()

    def _show_latest_task_detail(self) -> None:
        try:
            tasks = self.tools.task_store.list_tasks(limit=1)
            content = task_detail_snapshot(self.tools.task_store.get(tasks[0]["id"])) if tasks else "暂无持久化任务。"
        except Exception as exc:
            content = f"任务详情暂不可读：{type(exc).__name__}"
        self._show_detail_window("JARVIS / TASK DETAIL", content)

    def _show_latest_capability_detail(self) -> None:
        """Backward-compatible entry point for the capability center."""
        self._show_capability_center()

    def _show_capability_center(self) -> None:
        """Browse persisted capabilities and navigate to their linked development task."""
        from tkinter import messagebox, ttk

        window = self._tk.Toplevel(self.root)
        window.title("JARVIS / CAPABILITY GROWTH CENTER")
        window.geometry("1040x680")
        window.configure(bg="#07111f")
        shell = ttk.Frame(window, style="Jarvis.TFrame", padding=14)
        shell.pack(fill="both", expand=True)
        ttk.Label(
            shell, text="CAPABILITY GROWTH CENTER  /  OWNER-DIRECTED",
            style="Jarvis.TLabel", font=("Consolas", 11, "bold"),
        ).pack(anchor="w")
        ttk.Label(
            shell,
            text="浏览能力版本、提案、开发任务与验收记录。此中心只读，不会自动创建、批准或执行能力。",
            style="Jarvis.TLabel",
        ).pack(anchor="w", pady=(5, 10))
        body = ttk.Frame(shell, style="Jarvis.TFrame")
        body.pack(fill="both", expand=True)
        controls = ttk.Frame(shell, style="Jarvis.TFrame")
        controls.pack(fill="x", pady=(0, 8))
        search_var = self._tk.StringVar(value="")
        status_var = self._tk.StringVar(value="all")
        ttk.Label(controls, text="SEARCH", style="Jarvis.TLabel").pack(side="left")
        search_entry = ttk.Entry(controls, textvariable=search_var, width=34)
        search_entry.pack(side="left", padx=(6, 14))
        ttk.Label(controls, text="STATUS", style="Jarvis.TLabel").pack(side="left")
        status_filter = ttk.Combobox(
            controls, textvariable=status_var, state="readonly", width=16,
            values=("all", "available", "planned", "degraded", "retired"),
        )
        status_filter.pack(side="left", padx=6)
        listing = self._tk.Listbox(
            body, width=38, bg="#081827", fg="#d8f3ff",
            selectbackground="#155e75", relief="flat",
            font=("Consolas", 9), exportselection=False,
        )
        listing.pack(side="left", fill="y", padx=(0, 12))
        detail = self._tk.Text(
            body, wrap="word", bg="#081827", fg="#d8f3ff",
            insertbackground="#ffffff", relief="flat",
            padx=12, pady=12, font=("Consolas", 9),
        )
        detail.pack(side="left", fill="both", expand=True)
        detail.configure(state="disabled")
        state: dict[str, Any] = {"items": [], "visible_items": [], "tasks": []}

        def set_detail(content: str) -> None:
            detail.configure(state="normal")
            detail.delete("1.0", "end")
            detail.insert("1.0", content)
            detail.configure(state="disabled")

        def selected_item() -> dict[str, Any] | None:
            selection = listing.curselection()
            if not selection or selection[0] >= len(state["visible_items"]):
                return None
            return state["visible_items"][selection[0]]

        def show_selected(_event: Any = None) -> None:
            item = selected_item()
            if item is None:
                return
            content = capability_detail_snapshot(item)
            task_id = item.get("development_task_id")
            if task_id:
                task = next((entry for entry in state["tasks"] if entry.get("id") == task_id), None)
                content += "\n\nLINKED DEVELOPMENT TASK"
                if task is None:
                    content += "\n任务未出现在最近读取的任务窗口中；未推断其状态。"
                else:
                    content += "\n" + task_detail_snapshot(task)
            set_detail(content)

        def refresh(select_first: bool = True) -> None:
            try:
                state["items"] = self.capabilities.list_capabilities(limit=200)
            except Exception as exc:
                state["items"] = []
                set_detail(f"能力清单暂不可读：{type(exc).__name__}")
            try:
                state["tasks"] = self.tools.task_store.list_tasks(limit=100)
            except Exception:
                state["tasks"] = []
            listing.delete(0, "end")
            try:
                state["visible_items"] = filter_capability_items(
                    state["items"], status_var.get(), search_var.get(),
                )
            except ValueError:
                state["visible_items"] = []
            for item in state["visible_items"]:
                name = str(item.get("name") or item.get("capability_id") or "unknown")
                listing.insert(
                    "end",
                    f"[{str(item.get('status', 'unknown')).upper()}] {name[:48]}",
                )
            if state["visible_items"] and select_first:
                listing.selection_set(0)
                show_selected()
            elif not state["visible_items"]:
                set_detail(
                    "没有匹配的能力记录。\n\n"
                    "可清除关键词或切换状态筛选；不会虚构能力记录。"
                )

        def open_proposal() -> None:
            item = selected_item()
            if item is None:
                messagebox.showinfo("JARVIS", "请先选择一项能力。", parent=window)
                return
            set_detail(capability_proposal_snapshot(item, self.evolution.proposals))

        def open_development_task() -> None:
            item = selected_item()
            if item is None:
                messagebox.showinfo("JARVIS", "请先选择一项能力。", parent=window)
                return
            task_id = item.get("development_task_id")
            if not task_id:
                messagebox.showinfo("JARVIS", "当前能力没有关联开发任务。", parent=window)
                return
            task = next((entry for entry in state["tasks"] if entry.get("id") == task_id), None)
            if task is None:
                messagebox.showwarning(
                    "JARVIS",
                    "关联任务不在最近读取的任务窗口中；不会猜测任务状态。\n\n" + str(task_id),
                    parent=window,
                )
                return
            self._show_detail_window(
                "JARVIS / CAPABILITY DEVELOPMENT TASK",
                task_detail_snapshot(task),
            )

        def create_development_task() -> None:
            item = selected_item()
            if item is None:
                messagebox.showinfo("JARVIS", "请先选择一项能力。", parent=window)
                return
            try:
                task = create_capability_development_task(
                    self.capabilities, self.tools.task_store, item, self.evolution.proposals,
                )
            except Exception as exc:
                messagebox.showerror(
                    "JARVIS", f"无法创建能力开发任务：{type(exc).__name__}: {exc}",
                    parent=window,
                )
                return
            refresh(False)
            self._show_detail_window(
                "JARVIS / CAPABILITY DEVELOPMENT TASK",
                task_detail_snapshot(task),
            )
            if task.get("_reused"):
                messagebox.showinfo(
                    "JARVIS", "已存在关联开发任务，已打开现有任务；未创建重复任务。",
                    parent=window,
                )
            elif task.get("_capability_linked"):
                messagebox.showinfo(
                    "JARVIS",
                    "开发任务已创建并关联。任务仍为 pending，未执行、未修改代码、未激活能力。",
                    parent=window,
                )
            else:
                messagebox.showwarning(
                    "JARVIS",
                    "开发任务已创建，但能力关联未能确认。请检查任务上下文；任务尚未执行。",
                    parent=window,
                )

        listing.bind("<<ListboxSelect>>", show_selected)
        search_entry.bind("<KeyRelease>", lambda _event: refresh())
        status_filter.bind("<<ComboboxSelected>>", lambda _event: refresh())
        actions = ttk.Frame(shell, style="Jarvis.TFrame")
        actions.pack(fill="x", pady=(10, 0))
        ttk.Button(
            actions, text="查看关联提案", style="Jarvis.TButton",
            command=open_proposal,
        ).pack(side="left")
        ttk.Button(
            actions, text="打开关联开发任务", style="Jarvis.TButton",
            command=open_development_task,
        ).pack(side="left", padx=(8, 0))
        ttk.Button(
            actions, text="从提案创建开发任务", style="Jarvis.TButton",
            command=create_development_task,
        ).pack(side="left", padx=(8, 0))
        ttk.Button(
            actions, text="刷新能力清单", style="Jarvis.TButton",
            command=lambda: refresh(False),
        ).pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="关闭", style="Jarvis.TButton",
                   command=window.destroy).pack(side="right")
        refresh()


    def _show_memory_detail(self) -> None:
        try:
            content = memory_detail_snapshot(self.memory)
        except Exception as exc:
            content = f"记忆详情暂不可读：{type(exc).__name__}"
        self._show_detail_window("JARVIS / LONG-TERM MEMORY", content)


    def _show_owner_approval_center(self) -> None:
        from tkinter import messagebox, ttk

        window = self._tk.Toplevel(self.root)
        window.title("JARVIS / OWNER CONTROL CENTER")
        window.geometry("900x680")
        window.configure(bg="#07111f")
        shell = ttk.Frame(window, style="Jarvis.TFrame", padding=14)
        shell.pack(fill="both", expand=True)
        ttk.Label(shell, text="OWNER CONTROL / DECISION QUEUE",
                  style="Jarvis.TLabel", font=("Consolas", 11, "bold")).pack(anchor="w")
        ttk.Label(shell, text="记忆提案可在此批准或拒绝；文件修复只展示预览，执行仍须本地终端审批。",
                  style="Jarvis.TLabel").pack(anchor="w", pady=(5, 12))
        body = ttk.Frame(shell, style="Jarvis.TFrame")
        body.pack(fill="both", expand=True)
        listing = self._tk.Listbox(body, width=38, bg="#081827", fg="#d8f3ff",
                                   selectbackground="#155e75", relief="flat",
                                   font=("Consolas", 9), exportselection=False)
        listing.pack(side="left", fill="y", padx=(0, 12))
        detail = self._tk.Text(body, wrap="word", bg="#081827", fg="#d8f3ff",
                               relief="flat", padx=12, pady=12, font=("Consolas", 9))
        detail.pack(side="left", fill="both", expand=True)
        detail.configure(state="disabled")
        state: dict[str, Any] = {"items": []}

        def set_detail(content: str) -> None:
            detail.configure(state="normal")
            detail.delete("1.0", "end")
            detail.insert("1.0", content)
            detail.configure(state="disabled")

        def show_selected(_event: Any = None) -> None:
            selected = listing.curselection()
            if not selected:
                return
            kind, item = state["items"][selected[0]]
            if kind == "memory":
                content = owner_approval_snapshot([item])
            else:
                content = repair_approval_snapshot([item])
            set_detail(content)

        def refresh(select_first: bool = True) -> None:
            items: list[tuple[str, dict[str, Any]]] = []
            try:
                items.extend(("memory", item) for item in self.memory.pending_fact_approvals())
            except Exception:
                pass
            try:
                items.extend(("repair", item) for item in list_pending_repair_approvals())
            except Exception:
                pass
            state["items"] = items
            listing.delete(0, "end")
            for kind, item in items:
                if kind == "memory":
                    operation = "新增记忆" if item.get("operation") == "create" else "更新记忆"
                    listing.insert("end", f"MEMORY / {operation} / {item.get('key', 'unknown')}")
                else:
                    listing.insert("end", f"REPAIR / {item.get('path', 'unknown')} / {item.get('status', 'unknown')}")
            if items and select_first:
                listing.selection_set(0)
                show_selected()
            elif not items:
                set_detail("当前没有待处理的记忆提案或文件修复预览。")

        def decide(approved: bool) -> None:
            selected = listing.curselection()
            if not selected:
                messagebox.showinfo("JARVIS", "请先选择一项待处理事项。", parent=window)
                return
            kind, item = state["items"][selected[0]]
            if kind == "repair" and approved:
                messagebox.showinfo(
                    "JARVIS / OWNER APPROVAL",
                    f"请先审阅完整差异。文件修复仍通过本地终端执行：\n\n{item.get('approval_command')}\n\n桌面端不会绕过现有审批流程。",
                    parent=window,
                )
                return
            if kind == "repair":
                action = "丢弃此修复预览"
                target = item.get("path", "unknown")
            else:
                action = "批准并写入记忆" if approved else "拒绝并记录决定"
                target = item.get("key", "unknown")
            if not messagebox.askyesno("主人确认", f"确定要{action}？\n\n{target}", parent=window):
                return
            try:
                if kind == "repair":
                    result = reject_pending_repair_approval(item["approval_id"])
                else:
                    result = (self.memory.approve_fact_update(item["approval_id"]) if approved
                              else self.memory.reject_fact_approval(item["approval_id"]))
            except Exception as exc:
                messagebox.showerror("JARVIS", f"处理失败：{type(exc).__name__}", parent=window)
                return
            messagebox.showinfo("JARVIS", f"处理结果：{result.get('status', 'unknown')}", parent=window)
            self._refresh_dashboard()
            refresh()

        listing.bind("<<ListboxSelect>>", show_selected)
        actions = ttk.Frame(shell, style="Jarvis.TFrame")
        actions.pack(fill="x", pady=(12, 0))
        ttk.Button(actions, text="批准记忆 / 查看修复命令", style="Jarvis.TButton",
                   command=lambda: decide(True)).pack(side="left")
        ttk.Button(actions, text="拒绝 / 丢弃", style="Jarvis.TButton",
                   command=lambda: decide(False)).pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="审批历史", style="Jarvis.TButton",
                   command=self._show_owner_approval_history).pack(side="right", padx=(8, 0))
        ttk.Button(actions, text="刷新队列", style="Jarvis.TButton",
                   command=lambda: refresh(False)).pack(side="right")
        refresh()

    def _show_owner_approval_history(self) -> None:
        try:
            raw = read_repair_history(100)
            events = []
            if raw and raw != "暂无修复记录。":
                for line in raw.splitlines():
                    try:
                        item = __import__("json").loads(line)
                    except (ValueError, TypeError):
                        continue
                    if isinstance(item, dict):
                        events.append(item)
            content = owner_approval_history_snapshot(self.memory, events)
        except Exception as exc:
            content = f"审批历史暂不可读：{type(exc).__name__}"
        self._show_detail_window("JARVIS / OWNER DECISION HISTORY", content)

    def _draw_hud(self) -> None:
        """Draw a restrained sci-fi HUD tied to the actual interaction state."""
        canvas = self.hud
        canvas.delete("all")
        width = max(canvas.winfo_width(), 360)
        height = 190
        cx, cy = width * 0.5, 91
        canvas.create_text(18, 18, anchor="w", text="J.A.R.V.I.S. / INTELLIGENCE CORE",
                           fill="#67e8f9", font=("Consolas", 9, "bold"))
        canvas.create_text(width - 18, 18, anchor="e", text="LOCAL CONTROL NODE",
                           fill="#38bdf8", font=("Consolas", 8))
        for x in range(0, width, 32):
            canvas.create_line(x, 34, x, height, fill="#102b40")
        for y in range(40, height, 24):
            canvas.create_line(0, y, width, y, fill="#102b40")
        accent = "#fbbf24" if self._hud_state == "ANALYZING" else "#22d3ee"
        for radius in (54, 43, 31):
            canvas.create_oval(cx-radius, cy-radius, cx+radius, cy+radius,
                               outline="#155e75", width=1)
        canvas.create_arc(cx-54, cy-54, cx+54, cy+54, start=25, extent=105,
                          style="arc", outline=accent, width=3)
        canvas.create_arc(cx-43, cy-43, cx+43, cy+43, start=195, extent=115,
                          style="arc", outline="#0e7490", width=2)
        canvas.create_oval(cx-19, cy-19, cx+19, cy+19, outline=accent, width=2)
        canvas.create_text(cx, cy, text="J", fill="#cffafe",
                           font=("Segoe UI Semibold", 18))
        canvas.create_text(cx, 158, text=self._hud_state, fill=accent,
                           font=("Consolas", 10, "bold"))
        canvas.create_line(18, 176, width-18, 176, fill="#164e63")

    def _append(self, speaker: str, message: str) -> None:
        self.transcript.configure(state="normal")
        labels = {"owner": "主人", "jarvis": "JARVIS", "system": "系统"}
        self.transcript.insert("end", f"{labels.get(speaker, speaker)}\n", speaker)
        self.transcript.insert("end", message.rstrip() + "\n\n")
        self.transcript.configure(state="disabled")
        self.transcript.see("end")

    def _on_return(self, _event: Any):
        self.send()
        return "break"

    def send(self) -> None:
        if self._busy:
            return
        message = self.input.get().strip()
        if not message:
            return
        self.input.delete(0, "end")
        tool_names = self._pending_chat_tool_names
        self._pending_chat_tool_names = None
        self._submit_message(message, tool_names=tool_names)

    def _send_browser_evidence(
        self, message: str, task_id: str | None = None, step_index: int | None = None,
    ) -> None:
        """Submit owner-requested browser evidence and optionally persist its task link."""
        if task_id is not None or step_index is not None:
            if not task_id or step_index is None:
                self.status.configure(text="任务关联信息不完整；证据未发送。")
                return
            try:
                self.tools.task_store.record_browser_evidence(task_id, step_index, message)
            except (AttributeError, ValueError, OSError, RuntimeError) as exc:
                self.status.configure(text=f"任务证据关联失败，未发送分析请求：{type(exc).__name__}: {exc}")
                return
            message = (
                f"本次浏览器复查证据已持久关联到任务 {task_id} 的步骤 {step_index}。"
                "该记录不会改变任务步骤状态，也不代表步骤完成。\n\n" + message
            )
        if self._busy:
            self.input.delete(0, "end")
            self.input.insert(0, message)
            self._pending_chat_tool_names = []
            self.status.configure(text="JARVIS 正忙；复查证据已放入输入框，请稍后发送。")
            return
        self._submit_message(message, tool_names=[])

    def _submit_message(self, message: str, *, tool_names: list[str] | None = None) -> None:
        if self._busy or not isinstance(message, str) or not message.strip():
            return
        self._append("owner", message)
        self._busy = True
        self.send_button.configure(state="disabled")
        self.status.configure(text="JARVIS 正在分析请求；工具仅在需要时调用…")
        self._hud_state = "ANALYZING"
        self.mode_value.configure(text=self._hud_state)
        self._draw_hud()

        def work() -> None:
            try:
                answer = ask_jarvis(
                    self.brain, self.memory, self.tools, message, tool_names=tool_names,
                )
                self._queue.put(("answer", answer or "（没有收到文本回复）"))
            except Exception as exc:
                self._queue.put(("error", f"{type(exc).__name__}: {exc}"))

        threading.Thread(target=work, name="jarvis-chat", daemon=True).start()

    def _poll_queue(self) -> None:
        if self._closed:
            return
        try:
            while True:
                kind, value = self._queue.get_nowait()
                if kind == "model_test":
                    self._model_test_running = False
                    self.model_test_button.configure(state="normal")
                self._append("jarvis" if kind in {"answer", "task_plan", "task_work"} else "system", value)
                if kind in {"task_plan", "error"} and self._plan_window is not None:
                    try:
                        self._plan_window.destroy()
                    except self._tk.TclError:
                        pass
                    self._plan_window = None
                self._busy = False
                self.send_button.configure(state="normal")
                self.status.configure(text=f"运行模式：{self.brain.status()}  |  记忆：{self.memory.path}")
                self._refresh_dashboard()
                self._hud_state = "STANDBY"
                self.mode_value.configure(text=self._hud_state)
                self._draw_hud()
                self.input.focus_set()
        except queue.Empty:
            pass
        self.root.after(100, self._poll_queue)

    def close(self) -> None:
        self._closed = True
        try:
            self._document_delivery_panel.close()
        except Exception:
            pass
        self.root.destroy()


def main() -> None:
    try:
        brain, memory, tools = create_runtime()
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"JARVIS 桌面端启动失败：{exc}")
        print("请检查模型环境变量、JARVIS_HOME 目录及读写权限。")
        return

    try:
        import tkinter as tk
    except ImportError:
        print("当前 Python 未包含 Tkinter。Windows 官方 Python 安装通常自带 Tkinter，请修复或重新安装 Python 后重试。")
        return

    root = tk.Tk()
    JarvisDesktop(root, brain, memory, tools)
    root.mainloop()


if __name__ == "__main__":
    main()
