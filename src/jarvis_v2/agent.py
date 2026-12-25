"""Single-step agent orchestration over JARVIS's existing task and tool systems."""
from __future__ import annotations

from collections.abc import Callable
import re
from pathlib import Path
from typing import Any

from .dynamic_planner import DynamicExecutionPlanner


class AgentOrchestrator:
    """Coordinate plan selection, execution, observation, and persistence.

    This class deliberately does not decide that a goal is complete. It runs
    at most one saved step, records the model/tool report, and leaves evidence
    verification and owner confirmation to the existing task workflow.
    """

    def __init__(self, task_store: Any, planner: Any | None = None, dynamic_planner: Any | None = None, growth_engine: Any | None = None, experience_store: Any | None = None, knowledge_reasoner: Any | None = None, task_replanner: Any | None = None) -> None:
        self.task_store = task_store
        self.planner = planner
        self.dynamic_planner = dynamic_planner or DynamicExecutionPlanner()
        self.growth_engine = growth_engine
        self.experience_store = experience_store
        self.knowledge_reasoner = knowledge_reasoner
        self.task_replanner = task_replanner

    def _ensure_capability_development_task(self, proposal: dict) -> dict | None:
        """Persist one owner-reviewable development plan for a generated growth proposal."""
        if not isinstance(proposal, dict) or proposal.get("status") not in {
            "proposal_created", "proposal_reused",
        }:
            return None
        proposal_id = proposal.get("proposal_id")
        proposal_path = proposal.get("path")
        if (
            not isinstance(proposal_id, str) or not proposal_id.strip()
            or Path(proposal_id).name != proposal_id
            or "/" in proposal_id or chr(92) in proposal_id
            or not isinstance(proposal_path, str) or not proposal_path.strip()
        ):
            return None
        proposal_root = getattr(getattr(self.growth_engine, "evolution", None), "proposals", None)
        if proposal_root is None:
            return None
        root = Path(proposal_root).resolve()
        path = Path(proposal_path).resolve()
        if path.parent != root or path.name != f"{proposal_id}.md" or not path.is_file():
            return None

        linked = proposal.get("linked_capabilities", [])
        capability_names = [
            str(item.get("capability_id")) for item in linked
            if isinstance(item, dict) and isinstance(item.get("capability_id"), str)
        ]
        registry = getattr(self.growth_engine, "capability_registry", None)
        for existing in self.task_store.list_tasks(limit=100):
            context = existing.get("context")
            if isinstance(context, dict) and (
                context.get("type") == "capability_proposal"
                and context.get("proposal_id") == proposal_id
            ):
                if registry is not None:
                    for capability_id in dict.fromkeys(capability_names):
                        if registry.get(capability_id).get("development_task_id") != existing["id"]:
                            registry.link_development_task(capability_id, existing["id"])
                return {"status": "task_reused", "task_id": existing["id"]}

        proposal_text = path.read_text(encoding="utf-8")
        if len(proposal_text) > 12000:
            return {"status": "task_not_created", "reason": "proposal_too_large"}
        display_name = "、".join(capability_names) or "待补充能力"
        goal_match = re.search(r"^## 目标\s*\n(.+)$", proposal_text, re.MULTILINE)
        proposal_goal = goal_match.group(1).strip() if goal_match else display_name
        goal = f"开发能力：{display_name}（提案 {proposal_id}）— {proposal_goal[:300]}"
        unique_capability_ids = list(dict.fromkeys(capability_names))
        capability_versions = {}
        if registry is not None:
            for capability_id in unique_capability_ids:
                capability_versions[capability_id] = registry.get(capability_id).get("version")
        steps = [
            "只读检查当前 Windows 优先架构、相关源码、现有工具接口与依赖，确认能力缺口仍然存在。",
            "制定最小实现方案，明确输入输出、错误处理、权限边界和可替换接口；记录验收标准。",
            "在主人批准具体代码变更后实现能力，并补充针对性测试；未经批准不得写入代码或接入外部服务。",
            "运行最小相关测试并记录结构化结果；单次测试超过 300 秒按异常处理，不得判定通过；"
            "主人必须在确认本步骤前完成运行时模块绑定、能力验收和明确批准。",
            "汇总文件变更、测试证据、未解决风险和 Windows 使用方式，等待主人审阅与能力验收批准。",
        ]
        task = self.task_store.create(
            goal,
            steps,
            context={
                "type": "capability_proposal",
                "proposal_id": proposal_id,
                "proposal_text": proposal_text,
                "capability_ids": unique_capability_ids,
                "capability_versions": capability_versions,
                "capability_verification_step_index": 4,
            },
            step_dependencies={
                2: [1],
                3: [2],
                4: [3],
                5: [4],
            },
            step_evidence_requirements={
                1: ["file_inspection"],
                2: ["file_inspection"],
                3: ["file_batch"],
                4: ["test_report"],
                5: ["file_inspection"],
            },
            step_execution_policies={
                1: "read_only_evidence",
                2: "read_only_evidence",
                3: "owner_approved_repair_proposal",
                5: "read_only_evidence",
            },
        )
        if registry is not None:
            for capability_id in dict.fromkeys(capability_names):
                if registry.get(capability_id).get("development_task_id") != task["id"]:
                    registry.link_development_task(capability_id, task["id"])
        return {"status": "task_created", "task_id": task["id"], "step_count": len(steps)}

    def run_one_step(
        self,
        task_id: str,
        *,
        prepare_step: Callable[[Any, str], dict],
        build_prompt: Callable[[dict, dict], str],
        execute: Callable[[str, list[dict], dict | None], str],
        verify_evidence: Callable[[dict], dict],
    ) -> dict:
        """Run one eligible step and return a structured observation.

        Non-ready preparation states are returned unchanged. A started attempt
        is always closed as reported or failed; it is never auto-retried.
        """
        prepared = prepare_step(self.task_store, task_id)
        state = prepared.get("status")
        if state != "ready":
            return prepared

        task = prepared["task"]
        step = prepared["step"]
        prompt_step = dict(step)
        capability_plan = None
        if self.planner is not None:
            capability_plan = self.planner.plan(f"{task.get('goal', '')} {step.get('description', '')}")
            prompt_step["capability_plan_context"] = self.planner.prompt_context(capability_plan)
        knowledge_analysis = None
        if self.knowledge_reasoner is not None:
            try:
                knowledge_query = f"{task.get('goal', '')} {step.get('description', '')}"
                knowledge_analysis = self.knowledge_reasoner.analyze(knowledge_query)
                prompt_step["knowledge_context"] = self.knowledge_reasoner.prompt_context(knowledge_query)
            except (OSError, ValueError, TypeError):
                knowledge_analysis = None
                prompt_step["knowledge_context"] = "知识关联分析暂不可用；请独立核对长期记忆和当前证据。"
        related_experience_ids: list[str] = []
        if self.experience_store is not None:
            try:
                experience_query = f"{task.get('goal', '')} {step.get('description', '')}"
                related_experience_ids = [
                    item["experience_id"]
                    for item in self.experience_store.search(experience_query, 5, statuses={"verified", "unverified"})
                ]
                context = self.experience_store.prompt_context(experience_query)
                if context:
                    prompt_step["experience_context"] = context
            except (OSError, ValueError):
                prompt_step["experience_context"] = "历史经验检索暂不可用；请独立核验当前环境。"
        prompt = build_prompt(task, prompt_step)
        attempt = self.task_store.start_step_attempt(task_id, step["index"])
        tool_events: list[dict] = []
        try:
            result = execute(prompt, tool_events, capability_plan)
            updated_task = self.task_store.finish_step_attempt(
                task_id,
                step["index"],
                attempt["id"],
                "reported",
                result,
                tool_events=tool_events,
            )
        except Exception as exc:
            self.task_store.finish_step_attempt(
                task_id,
                step["index"],
                attempt["id"],
                "failed",
                f"{type(exc).__name__}: {exc}",
                tool_events=tool_events,
            )
            if self.experience_store is not None:
                try:
                    self.experience_store.record_attempt(
                        task_id=task_id, attempt_id=attempt["id"],
                        goal=task.get("goal", ""), step=step.get("description", ""),
                        outcome="failed", verification_status="not_run",
                        tool_events=[*tool_events, {
                            "tool_name": "agent_execution", "status": "failed",
                            "error_type": type(exc).__name__,
                        }],
                    )
                except (OSError, ValueError):
                    pass
            raise

        updated_step = next(
            item for item in updated_task["steps"]
            if item["index"] == step["index"]
        )
        try:
            verification = verify_evidence(updated_step)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            verification = {
                "status": "needs_review",
                "verified_checks": [],
                "issues": [f"执行证据核验器暂不可用：{type(exc).__name__}"],
                "ready_for_owner_review": False,
                "goal_completed": False,
            }
        experience_id = None
        if self.experience_store is not None:
            try:
                experience_id = self.experience_store.record_attempt(
                    task_id=task_id, attempt_id=attempt["id"],
                    goal=task.get("goal", ""), step=step.get("description", ""),
                    outcome="reported", verification_status=verification.get("status", "unknown"),
                    tool_events=tool_events,
                    related_experience_ids=related_experience_ids,
                )
            except (OSError, ValueError):
                experience_id = None
        execution_review = self.dynamic_planner.review(
            updated_task, updated_step, verification, capability_plan, knowledge_analysis
        )
        replanning_proposal = None
        replanning_error = None
        if self.task_replanner is not None:
            try:
                replanning_proposal = self.task_replanner.propose(
                    updated_task, updated_step, updated_step["execution_attempts"][-1],
                    verification, execution_review,
                )
            except (OSError, ValueError, RuntimeError, TypeError) as exc:
                replanning_error = f"{type(exc).__name__}: {exc}"
        growth_proposal = None
        growth_development_task = None
        growth_development_task_error = None
        if self.growth_engine is not None:
            growth_proposal = self.growth_engine.propose_for_gap(
                task.get("goal", ""), capability_plan, execution_review
            )
            if growth_proposal:
                try:
                    growth_development_task = self._ensure_capability_development_task(growth_proposal)
                except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
                    growth_development_task_error = f"{type(exc).__name__}: {exc}"
        return {
            "status": "reported",
            "task": updated_task,
            "step": updated_step,
            "attempt": updated_step["execution_attempts"][-1],
            "verification": verification,
            "execution_review": execution_review,
            "replanning_proposal": replanning_proposal,
            "replanning_error": replanning_error,
            "growth_proposal": growth_proposal,
            "growth_development_task": growth_development_task,
            "growth_development_task_error": growth_development_task_error,
            "experience_id": experience_id,
            "related_experience_ids": related_experience_ids,
            "result": result,
        }
