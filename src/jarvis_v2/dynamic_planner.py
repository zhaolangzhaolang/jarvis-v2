"""Evidence-aware next-action planning without auto-completing task steps."""
from __future__ import annotations


class DynamicExecutionPlanner:
    """Recommend the next safe action from persisted execution evidence.

    This planner is advisory and read-only: it never changes task status,
    retries tools, or advances to another step.
    """

    def review(
        self,
        task: dict,
        step: dict,
        verification: dict,
        capability_plan: dict | None = None,
        knowledge_analysis: dict | None = None,
    ) -> dict:
        attempts = step.get("execution_attempts", [])
        attempt = attempts[-1] if attempts else {}
        events = attempt.get("tool_events", [])
        failed_tools = [
            event.get("tool_name", "unknown")
            for event in events
            if isinstance(event, dict) and event.get("status") == "failed"
        ]
        gaps = (capability_plan or {}).get("capability_gaps", [])
        verified = verification.get("status") == "evidence_verified"
        ready = bool(verification.get("ready_for_owner_review"))

        if gaps:
            decision = "capability_gap"
            action = "主人评估并补充所需能力；当前不应重复执行"
            reason = "任务涉及当前未接入的能力：" + "、".join(gaps)
        elif failed_tools:
            decision = "investigate_tool_failure"
            action = "检查失败工具及其错误原因，核实是否产生部分副作用后再决定是否重试"
            reason = "本次执行存在失败工具：" + "、".join(dict.fromkeys(failed_tools))
        elif verified and ready:
            decision = "owner_review"
            action = "请主人复核当前步骤的执行证据；确认后再进入下一步"
            reason = "当前步骤的必需证据已核验，但系统不会替主人确认完成"
        else:
            decision = "gather_evidence"
            action = "根据核验问题补充真实执行证据；核验前不要推进下一步"
            issues = verification.get("issues", [])
            reason = "当前证据不足以支持步骤完成" + (
                "：" + "；".join(str(item) for item in issues[:3]) if issues else ""
            )

        current_index = step.get("index")
        # Only expose a follow-up step when evidence is verified and the
        # decision is explicitly awaiting owner review. A failed tool,
        # capability gap, or missing evidence must not imply progression.
        next_step = None
        if decision == "owner_review":
            completed_indices = {
                item.get("index")
                for item in task.get("steps", [])
                if isinstance(item, dict) and item.get("status") == "completed"
            }
            if isinstance(current_index, int):
                completed_indices.add(current_index)
            next_step = next(
                (
                    item for item in task.get("steps", [])
                    if isinstance(item, dict)
                    and item.get("index") != current_index
                    and item.get("status", "pending") == "pending"
                    and all(
                        dependency in completed_indices
                        for dependency in item.get("depends_on", [])
                    )
                ),
                None,
            )
        knowledge_advisory = None
        if knowledge_analysis is not None:
            fact_conflicts = knowledge_analysis.get("fact_conflicts", [])
            experience_conflicts = knowledge_analysis.get("experience_conflicts", [])
            experiences = knowledge_analysis.get("experiences", [])
            facts = knowledge_analysis.get("facts", [])
            stale_count = sum(1 for item in experiences if item.get("status") == "stale")
            unverified_count = sum(1 for item in experiences if item.get("status") == "unverified")
            aged_fact_count = sum(
                1 for item in facts if item.get("freshness") == "aged_over_180_days"
            )
            if fact_conflicts or experience_conflicts or stale_count or unverified_count or aged_fact_count:
                knowledge_advisory = {
                    "status": "review_signal",
                    "fact_conflict_count": len(fact_conflicts),
                    "experience_conflict_count": len(experience_conflicts),
                    "stale_experience_count": stale_count,
                    "unverified_experience_count": unverified_count,
                    "aged_fact_count": aged_fact_count,
                    "message": "知识来源包含潜在冲突、较旧记忆或未经主人确认的经验；执行前应核对原始记录、时间和当前环境。该提示仅供审阅，不改变任务状态、证据核验结果或执行决策。",
                }

        return {
            "decision": decision,
            "knowledge_advisory": knowledge_advisory,
            "recommended_action": action,
            "reason": reason,
            "may_advance": False,
            "next_step_after_owner_confirmation": (
                {"index": next_step["index"], "description": next_step["description"]}
                if next_step else None
            ),
        }
