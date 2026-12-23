"""Single-step agent orchestration over JARVIS's existing task and tool systems."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .dynamic_planner import DynamicExecutionPlanner


class AgentOrchestrator:
    """Coordinate plan selection, execution, observation, and persistence.

    This class deliberately does not decide that a goal is complete. It runs
    at most one saved step, records the model/tool report, and leaves evidence
    verification and owner confirmation to the existing task workflow.
    """

    def __init__(self, task_store: Any, planner: Any | None = None, dynamic_planner: Any | None = None, growth_engine: Any | None = None, experience_store: Any | None = None, knowledge_reasoner: Any | None = None) -> None:
        self.task_store = task_store
        self.planner = planner
        self.dynamic_planner = dynamic_planner or DynamicExecutionPlanner()
        self.growth_engine = growth_engine
        self.experience_store = experience_store
        self.knowledge_reasoner = knowledge_reasoner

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
                    for item in self.experience_store.search(experience_query, 5)
                    if item["status"] != "revoked"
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
            self.task_store.record_step_result(task_id, step["index"], result)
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
        except Exception as exc:
            # The execution report is already durable. Keep the attempt reported,
            # persist a conservative review-needed result, and never re-run the step.
            verification = {
                "status": "needs_review",
                "verified_checks": [],
                "issues": [f"执行证据核验器暂不可用：{type(exc).__name__}"],
                "ready_for_owner_review": False,
                "goal_completed": False,
            }
        updated_task = self.task_store.record_step_verification(
            task_id, step["index"], attempt["id"], verification
        )
        updated_step = next(item for item in updated_task["steps"] if item["index"] == step["index"])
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
        growth_proposal = None
        if self.growth_engine is not None:
            growth_proposal = self.growth_engine.propose_for_gap(
                task.get("goal", ""), capability_plan, execution_review
            )
        return {
            "status": "reported",
            "task": updated_task,
            "step": updated_step,
            "attempt": updated_step["execution_attempts"][-1],
            "verification": verification,
            "execution_review": execution_review,
            "growth_proposal": growth_proposal,
            "experience_id": experience_id,
            "related_experience_ids": related_experience_ids,
            "result": result,
        }
